"""Install a verified local model and its llama.cpp engine for this user only. Nothing here runs as root.

The engine is built on the device, as its makers publish no build for the uConsole. Every file is pinned by address,
size and SHA-256, and pip is never allowed to look anything up for itself."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from . import speech_setup

ENGINE_VERSION = "0.3.38"
ENGINE = ("https://files.pythonhosted.org/packages/6c/50/e3eba8a25c3927659da15d80bdc3f5ce8692f4f7cda16eeabde5185e1164/"
          f"llama_cpp_python-{ENGINE_VERSION}.tar.gz",
          79441646, "0570c9736b5e2a239b651da18687238eeba7fc2369dcdfd8cbb009dc1321e23f")
BUILD_TOOLS = (
    ("https://files.pythonhosted.org/packages/08/1e/0ac5e3c44ef24524b8baa4935230f1d6b30e664b33ec9bab101fe96539bb/"
     "scikit_build_core-1.2.1-py3-none-any.whl",
     300747, "e90df8cb74c7e5a8419f3228bc89001a93ec4d51e7f39c7170f2e28e76e2e998"),
    ("https://files.pythonhosted.org/packages/f1/d9/7fb5aa316bc299258e68c73ba3bddbc499654a07f151cba08f6153988714/"
     "pathspec-1.1.1-py3-none-any.whl",
     57328, "a00ce642f577bf7f473932318056212bc4f8bfdf53128c78bbd5af0b9b20b189"),
    ("https://files.pythonhosted.org/packages/ba/7b/5504f91c9c2733f693d7759e50ede5d27119d4da7e5836c46d3b5ff81d56/"
     "packaging-26.4-py3-none-any.whl",
     140049, "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2"),
)
MODEL_NAME = "qwen2.5-1.5b-instruct-q4_k_m.gguf"
MODEL = ("https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/"
         + MODEL_NAME, 1117320736, "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e")
HOME = Path.home() / ".local/share/aiov2_ctl"
RUNTIME, MODELS = HOME / "chat-runtime", HOME / "models"
FREE = 4 * 1024 ** 3
MEMORY = 3 * 10 ** 9                                        # below this the model leaves too little for the desktop
IMPORTS = "import llama_cpp, sys; sys.exit(0 if llama_cpp.__version__ == sys.argv[1] else 1)"


class NoRoom(RuntimeError):
    """This computer cannot hold it, which is not a fault in the install."""


def _run(command, limit, what, **options):
    done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=limit, check=False, **options)
    if done.returncode:
        text = (done.stdout + b"\n" + done.stderr).decode(errors="replace")
        HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
        log = HOME / "chat-setup.log"
        log.write_text(text)
        # pip ends with advice about itself, so look for the first line that gives a cause.
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        causes = [line for line in lines if re.search(r"(?i)\berror\b|not find|no such|killed|no space", line)
                  and "subprocess-exited" not in line and "end of output" not in line]
        raise RuntimeError(f"{what} failed: {(causes or lines or ['no reason given'])[0][:300]} (all of it is in {log})")


def engine_ready(runtime=None, run=subprocess.run):
    python = (runtime or RUNTIME) / "bin/python"
    if not python.is_file():
        return False
    try:
        return run([str(python), "-I", "-c", IMPORTS, ENGINE_VERSION], stdin=subprocess.DEVNULL, capture_output=True,
                   timeout=60, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def model_ready(folder=None):
    path = (folder or MODELS) / MODEL_NAME
    try:
        return not path.is_symlink() and path.is_file() and path.stat().st_size == MODEL[1] and os.access(path, os.R_OK)
    except OSError:
        return False


def memory():
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def build_jobs(cores=None, ram=None):
    """A compiler can want over a gigabyte, so memory decides as well as cores. One core is left for the desktop."""
    return max(1, min((cores or os.cpu_count() or 1) - 1, int((ram or memory()) // (1.5 * 10 ** 9))))


def install_engine(say):
    download = speech_setup._download
    with tempfile.TemporaryDirectory(dir=HOME, prefix=".chat-build-") as folder:
        work = Path(folder)
        say("Downloading the engine.")
        files = []
        for spec in (*BUILD_TOOLS, ENGINE):
            target = work / spec[0].rsplit("/", 1)[1]
            download(spec, target)
            files.append(str(target))
        # Built where it will stay, as a virtual environment cannot be moved. An older one is kept until this one works.
        old = HOME / "chat-runtime.old"
        shutil.rmtree(old, ignore_errors=True)
        if RUNTIME.is_symlink():
            raise RuntimeError(f"{RUNTIME} is a link, so it was left alone.")
        if RUNTIME.exists():
            RUNTIME.rename(old)
        try:
            RUNTIME.mkdir(mode=0o700)
            _run([sys.executable, "-m", "venv", "--system-site-packages", str(RUNTIME)], 300, "Making the environment")
            RUNTIME.chmod(0o700)
            pip = [str(RUNTIME / "bin/python"), "-m", "pip", "install", "--no-index", "--no-deps", "--no-cache-dir",
                   "--disable-pip-version-check"]
            _run([*pip, *files[:-1]], 300, "Adding the build tools")
            say("Building the engine. This can take half an hour, and the uConsole will run warm.")
            env = dict(os.environ, CMAKE_BUILD_PARALLEL_LEVEL=str(build_jobs()), TMPDIR=str(work),
                       PATH=f"{RUNTIME / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                       CMAKE_ARGS="-DGGML_NATIVE=ON -DLLAVA_BUILD=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF")
            _run([*pip, "--no-build-isolation", files[-1]], 7200, "Building the engine", env=env, cwd=work)
            if not engine_ready():
                raise RuntimeError("The engine was built but does not start.")
        except BaseException:
            shutil.rmtree(RUNTIME, ignore_errors=True)
            if old.exists():
                old.rename(RUNTIME)
            raise
        shutil.rmtree(old, ignore_errors=True)


def install_model(say):
    MODELS.mkdir(mode=0o700, parents=True, exist_ok=True)
    say(f"Downloading the model, {MODEL[1] / 1e9:.1f} GB.")
    with tempfile.TemporaryDirectory(dir=MODELS, prefix=".part-") as folder:
        part = Path(folder) / "model"
        speech_setup._download(MODEL, part)
        part.chmod(0o600)
        os.replace(part, MODELS / MODEL_NAME)


def install(say=print):
    """True when something was installed, False when it was all here already."""
    if os.geteuid() == 0:
        raise PermissionError("Run this as your desktop user, not as root.")
    engine, model = engine_ready(), model_ready()
    if engine and model:
        return False
    if memory() < MEMORY:
        raise NoRoom("This model needs a uConsole with 4 GB of memory or more.")
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(HOME).free < FREE:
        raise NoRoom("Free at least 4 GB of storage first.")
    if not engine:
        install_engine(say)                                 # first: a build that fails costs less than the model
    if not model:
        install_model(say)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m ops_agent.chat_setup")
    parser.add_argument("action", choices=("install", "check"))
    action = parser.parse_args(argv).action
    if action == "check":
        return 0 if engine_ready() and model_ready() else 1
    try:
        print("Installed." if install(lambda text: print(text, flush=True)) else "Already installed.")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc) or type(exc).__name__, file=sys.stderr)
        return 3 if isinstance(exc, NoRoom) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
