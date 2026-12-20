"""Install a verified, user-local whisper.cpp and English model without touching system tools."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

VERSION = "1.8.2"
SOURCE = (f"https://codeload.github.com/ggml-org/whisper.cpp/tar.gz/refs/tags/v{VERSION}",
          7584994, "bcee25589bb8052d9e155369f6759a05729a2022d2a8085c1aa4345108523077")
MODEL = ("https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin",
         77704715, "921e4cf8686fdd993dcd081a5da5b6c365bfde1162e72b08d75ac75289920b1f")
MODEL_NAME = "ggml-tiny.en.bin"
ROOT = Path.home() / ".local/share/aiov2_ctl/speech"
REQUIRES = {"cmake": "cmake", "make": "build-essential", "g++": "build-essential", "gcc": "build-essential"}


def missing_packages():
    return sorted({pkg for tool, pkg in REQUIRES.items() if not shutil.which(tool)})


def installed():
    try:
        target = (ROOT / "current").resolve(strict=True)
        tool, model = target / "whisper-cli", target / MODEL_NAME
        if (target.parent == ROOT.resolve() and tool.is_file() and os.access(tool, os.X_OK)
                and model.is_file() and model.stat().st_size == MODEL[1] and os.access(model, os.R_OK)):
            return str(tool), str(model)
    except (OSError, RuntimeError):
        pass
    return None


def _download(spec, destination):
    url, size, expected = spec
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60) as response, destination.open("xb") as output:
        if not response.geturl().startswith("https://"):
            raise ValueError("Speech download left HTTPS")
        remaining = size
        while chunk := response.read(min(1048576, remaining + 1)):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Speech download exceeded its expected size")
            digest.update(chunk)
            output.write(chunk)
        if remaining or digest.hexdigest() != expected:
            raise ValueError("Speech download incomplete or checksum mismatch")
        output.flush()
        os.fsync(output.fileno())


def _build(work):
    archive = work / "source.tar.gz"
    _download(SOURCE, archive)
    with tarfile.open(archive, "r:gz") as source:
        # Only the exact pinned archive reaches extraction. Skip links and special files.
        for member in source:
            if not member.isfile():
                continue
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("Unexpected path in speech source")
            target = work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as data, target.open("xb") as out:
                shutil.copyfileobj(data, out)
    src = work / f"whisper.cpp-{VERSION}"
    build = work / "build"
    for command in (["cmake", "-S", str(src), "-B", str(build), "-G", "Unix Makefiles",
                     "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF", "-DWHISPER_CURL=OFF",
                     "-DGGML_NATIVE=OFF", "-DWHISPER_BUILD_TESTS=OFF"],
                    ["cmake", "--build", str(build), "--target", "whisper-cli", "-j", "2"]):
        result = subprocess.run(command, cwd=work, capture_output=True, timeout=1800, check=False)
        if result.returncode:
            raise RuntimeError("Whisper build failed. " + result.stderr.decode(errors="replace")[-400:])
    return build / "bin/whisper-cli", src / "samples/jfk.wav"


def install():
    from .persistence import sync_directory
    from .transcribe import _recognise, build_command
    if os.geteuid() == 0:
        raise PermissionError("Run speech setup as your desktop user.")
    missing = missing_packages()
    if missing:
        raise RuntimeError("Missing build packages: " + ", ".join(missing))
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(ROOT).free < 1024 ** 3:
        raise RuntimeError("Free at least 1 GiB for speech setup.")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".build-") as folder:
        work = Path(folder)
        bundle = work / "bundle"
        bundle.mkdir()
        model = bundle / MODEL_NAME
        _download(MODEL, model)
        binary, sample = _build(work)
        tool = bundle / "whisper-cli"
        binary.rename(tool)
        tool.chmod(0o700)
        with tool.open("rb") as f:
            os.fsync(f.fileno())
        command = build_command(str(tool), str(model), str(sample))
        def check(argv, **options):
            options["timeout"] = 180
            return subprocess.run(argv, **options)

        _recognise(command, check, benchmark_only=True)
        sync_directory(bundle)
        # Keep the previous version reachable until the tested pair is published.
        destination = ROOT / f"whisper-{VERSION}-{work.name[7:]}"
        bundle.rename(destination)
        link = work / "current"
        link.symlink_to(destination)
        os.replace(link, ROOT / "current")
        sync_directory(ROOT)
    return str(destination)


CONTROLLER = "/usr/local/bin/aiov2_ctl"


def package_review():
    """Ask the installed controller for its fixed list of build tools and exact apt changes."""
    import json
    import re
    result = subprocess.run([CONTROLLER, "--features", "speech-build", "--preview"],
                            capture_output=True, text=True, timeout=180, check=False)
    try:
        report = json.loads(result.stdout)
        token = report["token"]
        if report["version"] != 1 or not re.fullmatch("[a-f0-9]{64}", token):
            raise ValueError()
        details = "\n".join(report["notes"] + report["errors"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Update the installed controller to preview speech build packages.") from exc
    if result.returncode or report["errors"]:
        raise RuntimeError(details or "Package preview failed.")
    if not report.get("transactions"):
        raise RuntimeError("The build tools are outside the app's PATH. Check /usr/bin and restart Ops.")
    prefix = {"sudo": ["/usr/bin/sudo", "-n"], "pkexec": ["/usr/bin/pkexec"]}.get(report.get("root"))
    if not prefix:
        raise RuntimeError("Package installation needs sudo or desktop authentication.")
    return details, [*prefix, CONTROLLER, "--features", "speech-build", "--approve-plan=" + token]


def install_reviewed(argv):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=3600, check=False)
    if result.returncode:
        raise RuntimeError("Speech prerequisites did not install. " + (result.stderr or result.stdout)[-500:])
    return install()
