"""Install the optional VDL Mode 2 receiver in a private versioned directory."""
import os
from pathlib import Path
import re
import subprocess
import sys

from . import hfdl_setup as common

ROOT = Path.home() / ".local/share/aiov2_ctl/vdl2"
SOURCES = (
    common.SOURCES[0],
    ("dumpvdl2", "2.7.0", "686e87f2294ef6275855ba7364bd4bb9a0f8f56a", 1720903,
     "e0422f99c6b0e60841e5abc389ed79a5775ea3c0cdbdf49757cca6d4e65ab555"),
)


def local_binary():
    return common.find_decoder(ROOT, "dumpvdl2")


def install(command):
    return common.install_decoder(command, ROOT, "VDL Mode 2", "vdl2-build", SOURCES[-1], _build)


def preview():
    details, command = common.review_packages("vdl2-build", "VDL Mode 2")
    details.append(f"Build under {ROOT} as your desktop user. Downloads are checked against SHA-256.")
    for name, version, rev, size, digest in SOURCES:
        details.append(f"{name} {version} ({size:,} bytes)\n{common._url(name, rev)}\n{digest}")
    return "\n".join(details), command


def _build(work, target):
    env = os.environ.copy()
    env["PKG_CONFIG_PATH"] = str(target / "lib/pkgconfig") + os.pathsep + env.get("PKG_CONFIG_PATH", "")
    for spec in SOURCES:
        src = common._source(work, spec)
        build = src / "build"
        options = []
        if spec[0] == "dumpvdl2":
            options = ["-DRTLSDR=ON", "-DSOAPYSDR=OFF", "-DMIRISDR=OFF", "-DSDRPLAY=OFF",
                       "-DSDRPLAY3=OFF", "-DZMQ=OFF", "-DRAW_BINARY_FORMAT=OFF",
                       "-DETSY_STATSD=OFF", "-DSQLITE=OFF"]
        config = common._run(["cmake", "-S", str(src), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release",
                       f"-DCMAKE_INSTALL_PREFIX={target}", "-DCMAKE_INSTALL_LIBDIR=lib",
                       f"-DCMAKE_INSTALL_RPATH={target}/lib", *options], env)
        if spec[0] == "dumpvdl2" and not re.search(r"librtsdr:.*enabled: TRUE", config):
            raise RuntimeError("VDL Mode 2 build is missing RTL-SDR support.")
        common._run(["cmake", "--build", str(build), "-j2"], env)
        common._run(["cmake", "--install", str(build)], env)
    binary = str(target / "bin/dumpvdl2")
    if "dumpvdl2 2.7.0 (libacars 2.2.3)" not in common._run([binary, "--version"], env, 15):
        raise RuntimeError("Unexpected VDL Mode 2 decoder version.")
    blank = work / "blank.iq"
    blank.write_bytes(bytes(512000))
    common._run([binary, "--iq-file", str(blank), "--sample-format", "U8",
          "--centerfreq", "136975000", "--output", "decoded:json:file:path=-", "136975000"], env, 45)


if __name__ == "__main__":
    try:
        details, command = preview()
        print(details)
        if input("Install these packages and build VDL Mode 2? [y/N] ").strip().lower() in ("y", "yes"):
            print(install(command))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, EOFError) as exc:
        sys.exit(f"VDL Mode 2 setup failed: {exc}")
