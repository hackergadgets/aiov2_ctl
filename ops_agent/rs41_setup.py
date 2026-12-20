"""Install the RS41 weather balloon decoder for this user, without accessing the radio."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request

from .hfdl_setup import install_packages, review_packages
from .persistence import sync_directory

ROOT = Path.home() / ".local/share/aiov2_ctl/rs41"
REVISION = "a69621005be4ffc174ca7ae172c9183661097f2a"
BASE = f"https://raw.githubusercontent.com/rs1729/RS/{REVISION}/demod/mod/"
FILES = {
    "bch_ecc_mod.c": (34597, "1dcbab846ab2cb8be38ff401c32d67bb90c7532a8e455cc2e1e352bfe0449519"),
    "bch_ecc_mod.h": (3120, "9393d533f12aeac8f91265c8f66a4f4c3e9ab5484e4e0dca4ace2961d9cee1e5"),
    "demod_mod.c": (51628, "0d6f0670ffdeefd67a85574438e2b6ab47fcbf9d8934190f83b68472e4b825a1"),
    "demod_mod.h": (3555, "9f88e429dee50d81d1a9d5af712302ba3ea6284e8bb81976c4ff5e6dc01096e5"),
    "rs41mod.c": (105190, "9ab85b89efcea0b8d19469d46462740f591f0a7d23bc1a192fb6cbf0b7d0e348"),
}


def local_binary():
    tool = ROOT / "rs41mod"
    if tool.is_file() and not tool.is_symlink() and os.access(tool, os.X_OK):
        return str(tool)
    return None


def preview():
    details, command = review_packages("rs41-build", "RS41")
    existing = shutil.which("rs41mod") or local_binary()
    if existing:
        details.append(f"Use the existing decoder at {existing}. No source downloads.")
    else:
        details.append(f"Build rs41mod as your desktop user under {ROOT}. Source files from {BASE}")
        details.extend(f"{name} ({size:,} bytes) SHA-256 {digest}" for name, (size, digest) in FILES.items())
    return "\n".join(details), (command, existing)


def _build(folder):
    for name, (size, digest) in FILES.items():
        with urllib.request.urlopen(BASE + name, timeout=60) as response:
            if not response.geturl().startswith("https://"):
                raise ValueError("RS41 download left HTTPS")
            data = response.read(size + 1)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"{name} incomplete or checksum mismatch")
        (folder / name).write_bytes(data)
    tool = folder / "rs41mod"
    result = subprocess.run(["gcc", "-O3", "rs41mod.c", "demod_mod.c", "bch_ecc_mod.c", "-lm", "-o", str(tool)],
                            cwd=folder, capture_output=True, timeout=300, check=False)
    if result.returncode:
        raise RuntimeError("RS41 build failed. " + result.stderr.decode(errors="replace")[-400:])
    return tool


def _verify(tool):
    from .decoders import sonde_command
    _, sox, decoder = sonde_command(403)
    wav = subprocess.run(sox, input=bytes(96000), capture_output=True, check=True, timeout=20).stdout
    if not wav.startswith(b"RIFF") or len(wav) < 96000:
        raise RuntimeError("SoX failed the RS41 audio check.")
    subprocess.run([tool, *decoder[1:]], input=wav, capture_output=True, timeout=20, check=True)


def install(plan):
    if os.geteuid() == 0:
        raise PermissionError("Run RS41 setup as your desktop user.")
    command, existing = plan
    install_packages(command, "rs41-build")
    if not shutil.which("rtl_fm") or not shutil.which("sox"):
        raise RuntimeError("RS41 requires rtl_fm and SoX. Check the system packages.")
    if existing:
        if existing != (shutil.which("rs41mod") or local_binary()):
            raise RuntimeError("The selected RS41 tool changed. Review setup again.")
        _verify(existing)
        return existing
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        tool = _build(Path(folder))
        _verify(tool)
        with tool.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(tool, ROOT / "rs41mod")
        sync_directory(ROOT)
    return str(ROOT / "rs41mod")


if __name__ == "__main__":
    try:
        details, plan = preview()
        print(details)
        if input("Set up RS41? [y/N] ").strip().lower() in ("y", "yes"):
            print(install(plan))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, EOFError) as exc:
        sys.exit(f"RS41 setup failed: {exc}")
