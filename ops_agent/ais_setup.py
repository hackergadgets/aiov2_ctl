"""Install the optional AIS receiver in a private versioned directory."""
import os
from pathlib import Path
import subprocess
import sys

from . import hfdl_setup as common

ROOT = Path.home() / ".local/share/aiov2_ctl/ais"
SOURCES = (
    ("AIS-catcher", "0.71", "a3cb3bf8f30b462dff58c9b874dd9d932b45406a", 2697229,
     "64874260bb10e8525568f6fa16bfb6281733237f9fa5af0f91e0e52480f4058d"),
)


def local_binary():
    return common.find_decoder(ROOT, "AIS-catcher", needs_libacars=False)


def install(command):
    return common.install_decoder(command, ROOT, "AIS", "ais-build", SOURCES[-1], _build, needs_libacars=False)


def preview():
    details, command = common.review_packages("ais-build", "AIS")
    details.append(f"Build under {ROOT} as your desktop user. Downloads are checked against SHA-256.")
    for name, version, rev, size, digest in SOURCES:
        details.append(f"{name} {version} ({size:,} bytes)\n{common._url(name, rev)}\n{digest}")
    return "\n".join(details), command


def _build(work, target):
    env = os.environ.copy()
    src = common._source(work, SOURCES[0])
    build = src / "build"
    disabled = ("SOAPYSDR", "AIRSPY", "SDRPLAY", "AIRSPYHF", "HACKRF", "HYDRASDR",
                "SOXR", "ZLIB", "SAMPLERATE", "ZMQ", "PSQL", "SQLITE", "OPENSSL",
                "NMEA2000", "WEBVIEWER", "API", "DELIVERY")
    config = common._run(["cmake", "-S", str(src), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release",
                          f"-DCMAKE_INSTALL_PREFIX={target}", "-DRTLSDR=ON",
                          *(f"-D{option}=OFF" for option in disabled)], env)
    if "RTLSDR: found -" not in config:
        raise RuntimeError("AIS build is missing RTL-SDR support.")
    common._run(["cmake", "--build", str(build), "-j2"], env)
    common._run(["cmake", "--install", str(build)], env)
    binary = str(target / "bin/AIS-catcher")
    blank = work / "blank.iq"
    blank.write_bytes(bytes([128]) * 576000)
    common._run([binary, "-r", "CU8", str(blank), "-s", "288000", "-o", "1"], env, 45)


if __name__ == "__main__":
    try:
        details, command = preview()
        print(details)
        if input("Install these packages and build AIS? [y/N] ").strip().lower() in ("y", "yes"):
            print(install(command))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, EOFError) as exc:
        sys.exit(f"AIS setup failed: {exc}")
