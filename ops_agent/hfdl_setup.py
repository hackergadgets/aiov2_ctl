"""Review HFDL prerequisites, then build the verified sources as the desktop user."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

from .persistence import sync_directory

ROOT = Path.home() / ".local/share/aiov2_ctl/hfdl"
CONTROLLER = "/usr/local/bin/aiov2_ctl"
SOURCES = (
    ("libacars", "2.2.3", "88402846bd0521627503e13c7c69e513f37979a0", 327820,
     "c4ce057d3e7c71e5816c2f5e135231b7ea7f19bd7a82e5b0d2367b8e160f5d28"),
    ("dumphfdl", "1.7.0", "bb7234bdf12ff1ca5f1dc99a5710555f968c4e6e", 522003,
     "827833e385245f83f9f1a26ee234195dace731959788436290e1c60cdf9ab7d4"),
)


def local_binary():
    return find_decoder(ROOT, "dumphfdl")


def find_decoder(root, executable, *, needs_libacars=True):
    try:
        target = (root / "current").resolve(strict=True)
        binary = target / "bin" / executable
        if (target.parent == root.resolve() and binary.is_file() and os.access(binary, os.X_OK)
                and (not needs_libacars or (target / "lib/libacars-2.so.2").is_file())):
            return str(binary)
    except (OSError, RuntimeError):
        pass
    return None


def _url(name, revision):
    owner = {"acarsdec": "TLeconte", "AIS-catcher": "jvde-github"}.get(name, "szpajder")
    return f"https://codeload.github.com/{owner}/{name}/tar.gz/{revision}"


def review_packages(kind, label):
    try:
        result = subprocess.run([CONTROLLER, "--features", kind, "--preview"],
                                capture_output=True, text=True, timeout=180, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Package preview timed out. Check APT and try again.") from exc
    except OSError as exc:
        raise RuntimeError("Cannot start the installed controller. Check the Ops installation and try again.") from exc
    try:
        report = json.loads(result.stdout)
        token = report["token"]
        if type(report["version"]) is not int or report["version"] != 1 or not re.fullmatch("[a-f0-9]{64}", token):
            raise ValueError()
        details, errors = report["notes"], report["errors"]
        unavailable = report.get("unavailable", [])
        for lines in (details, errors, unavailable):
            if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
                raise ValueError()
        changes = report["transactions"]
        if not isinstance(changes, list):
            raise ValueError()
        for transaction in changes:
            argv = transaction["argv"]
            if (not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv)
                    or not isinstance(transaction["changes"], dict) or not any(line.strip() for line in details)):
                raise ValueError()
    except (KeyError, ValueError, TypeError, RecursionError) as exc:
        raise RuntimeError(f"Update the installed controller to preview {label} packages.") from exc
    if unavailable:
        raise RuntimeError("Unavailable packages: " + ", ".join(unavailable) + ". Refresh APT and try again.")
    if result.returncode or errors:
        raise RuntimeError("\n".join(errors or details) or "Package preview failed. Check APT and try again.")
    command = []
    if changes:
        prefix = {"sudo": ["/usr/bin/sudo", "-n"], "pkexec": ["/usr/bin/pkexec"]}.get(report.get("root"))
        if not prefix:
            raise RuntimeError("Package installation needs sudo or desktop authentication.")
        command = [*prefix, CONTROLLER, "--features", kind, "--approve-plan=" + token]
    else:
        details.append("No system package changes needed.")
    return details, command


def preview():
    details, command = review_packages("hfdl-build", "HFDL")
    details.append(f"Build under {ROOT} as your desktop user. Downloads are checked against SHA-256.")
    for name, version, rev, size, digest in SOURCES:
        details.append(f"{name} {version} ({size:,} bytes)\n{_url(name, rev)}\n{digest}")
    return "\n".join(details), command


def _source(work, spec):
    name, _, revision, size, digest = spec
    archive = work / (name + ".tar.gz")
    with urllib.request.urlopen(_url(name, revision), timeout=60) as response:
        if not response.geturl().startswith("https://"):
            raise ValueError("Decoder download left HTTPS")
        data = response.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"{name} source download incomplete or checksum mismatch")
    archive.write_bytes(data)
    with tarfile.open(archive, "r:gz") as source:
        for member in source:
            if not member.isfile():
                continue
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("Unexpected decoder source path")
            dest = work / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as inp, dest.open("xb") as out:
                shutil.copyfileobj(inp, out)
    return work / (name + "-" + revision)


def _run(command, env, timeout=1200):
    result = subprocess.run(command, capture_output=True, text=True, errors="replace",
                            timeout=timeout, env=env, check=False)
    if result.returncode:
        raise RuntimeError(f"{command[0]} failed. " + (result.stderr or result.stdout)[-500:])
    return result.stdout + result.stderr


def _build(work, target):
    env = os.environ.copy()
    env["PKG_CONFIG_PATH"] = str(target / "lib/pkgconfig") + os.pathsep + env.get("PKG_CONFIG_PATH", "")
    for spec in SOURCES:
        src = _source(work, spec)
        build = src / "build"
        config = _run(["cmake", "-S", str(src), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release",
                       f"-DCMAKE_INSTALL_PREFIX={target}", "-DCMAKE_INSTALL_LIBDIR=lib",
                       f"-DCMAKE_INSTALL_RPATH={target}/lib"], env)
        if spec[0] == "dumphfdl" and not re.search(r"soapysdr:.*enabled: TRUE", config):
            raise RuntimeError("HFDL build is missing SoapySDR support.")
        _run(["cmake", "--build", str(build), "-j2"], env)
        _run(["cmake", "--install", str(build)], env)
    binary = str(target / "bin/dumphfdl")
    if "dumphfdl 1.7.0 (libacars 2.2.3)" not in _run([binary, "--version"], env, 15):
        raise RuntimeError("Unexpected HFDL decoder version.")
    blank = work / "blank.iq"
    blank.write_bytes(bytes(512000))
    _run([binary, "--iq-file", str(blank), "--sample-format", "CU8", "--sample-rate", "256000",
          "--centerfreq", "133900", "--output", "decoded:json:file:path=-", "133894", "133912"], env, 45)


def install_packages(command, kind):
    if command:
        if (command[:-1] not in ([*prefix, CONTROLLER, "--features", kind]
                                for prefix in (["/usr/bin/sudo", "-n"], ["/usr/bin/pkexec"]))
                or not re.fullmatch("--approve-plan=[0-9a-f]{64}", command[-1])):
            raise ValueError("Review the package plan again.")
        _run(command, os.environ.copy(), 3600)


def install(command):
    return install_decoder(command, ROOT, "HFDL", "hfdl-build", SOURCES[-1], _build)


def install_decoder(command, root, label, kind, spec, build, *, needs_libacars=True):
    name, version = spec[:2]
    if os.geteuid() == 0:
        raise PermissionError(f"Run {label} setup as your desktop user.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(root).free < 512 * 1024 ** 2:
        raise RuntimeError(f"Free at least 512 MiB for the {label} build.")
    install_packages(command, kind)
    with tempfile.TemporaryDirectory(dir=root, prefix=".build-") as folder:
        work = Path(folder)
        # Keep the final path stable for the dynamic linker's embedded search path.
        target = Path(tempfile.mkdtemp(dir=root, prefix=f"{name}-{version}-"))
        try:
            build(work, target)
            files = [target / "bin" / name]
            if needs_libacars:
                files.append(target / "lib/libacars-2.so.2")
            for path in files:
                with path.open("rb") as f:
                    os.fsync(f.fileno())
                sync_directory(path.parent)
            sync_directory(target)
            link = work / "current"
            link.symlink_to(target)
            os.replace(link, root / "current")
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        sync_directory(root)
    return str(target / "bin" / name)


if __name__ == "__main__":
    try:
        details, command = preview()
        print(details)
        if input("Install these packages and build HFDL? [y/N] ").strip().lower() in ("y", "yes"):
            print(install(command))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, EOFError) as exc:
        sys.exit(f"HFDL setup failed: {exc}")
