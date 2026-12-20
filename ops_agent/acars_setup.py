"""Install the optional ACARS receiver in a private versioned directory."""
import os
from pathlib import Path
import wave
import subprocess
import sys

from . import hfdl_setup as common

ROOT = Path.home() / ".local/share/aiov2_ctl/acars"
SOURCES = (
    common.SOURCES[0],
    ("acarsdec", "3.7", "9edcce08838634c9452c6c9e2453136ee20a6ea8", 320560,
     "accd0de11c71876d579895527b36e6551ed1f907f59ffe36eb34c912b8ca9500"),
)


def local_binary():
    return common.find_decoder(ROOT, "acarsdec")


def install(command):
    return common.install_decoder(command, ROOT, "ACARS", "acars-build", SOURCES[-1], _build)


def preview():
    details, command = common.review_packages("acars-build", "ACARS")
    details.append(f"Build under {ROOT} as your desktop user. Downloads are checked against SHA-256.")
    details.append("Apply a local fix to distinguish the end of a recording from a read error.")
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
        if spec[0] == "acarsdec":
            # Upstream 3.7 returns -1 at clean EOF as well as on read errors.
            # Only accept EOF when libsndfile confirms there was no error.
            source = src / "soundfile.c"
            text = source.read_text()
            eof = "if (nbi == 0) {\n\t\t\treturn -1;"
            if text.count(eof) != 1:
                raise RuntimeError("Unexpected ACARS playback source.")
            source.write_text(text.replace(eof, eof.replace("-1", "sf_error(insnd) == SF_ERR_NO_ERROR ? 0 : -1")))
            options = ["-Drtl=ON", f"-DCMAKE_EXE_LINKER_FLAGS=-L{target}/lib"]
        config = common._run(["cmake", "-S", str(src), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release",
                       f"-DCMAKE_INSTALL_PREFIX={target}", "-DCMAKE_INSTALL_LIBDIR=lib",
                       f"-DCMAKE_INSTALL_RPATH={target}/lib", *options], env)
        if spec[0] == "acarsdec" and ("Using libacars" not in config or "Using libsnd" not in config):
            raise RuntimeError("ACARS build is missing libacars or sound file support.")
        common._run(["cmake", "--build", str(build), "-j2"], env)
        common._run(["cmake", "--install", str(build)], env)
    binary = str(target / "bin/acarsdec")
    blank = work / "blank.wav"
    with wave.open(str(blank), "wb") as audio:
        audio.setparams((1, 2, 12500, 0, "NONE", ""))
        audio.writeframes(bytes(25000))
    common._run([binary, "-o", "4", "-f", str(blank)], env, 45)


if __name__ == "__main__":
    try:
        details, command = preview()
        print(details)
        if input("Install these packages and build ACARS? [y/N] ").strip().lower() in ("y", "yes"):
            print(install(command))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, EOFError) as exc:
        sys.exit(f"ACARS setup failed: {exc}")
