"""On-demand file and package checks. No model loads, prompts, recordings or downloads."""
import os
from pathlib import Path
import stat
import subprocess
import sys


def readable(path):
    try:
        return bool(path and Path(path).is_file() and os.access(path, os.R_OK) and Path(path).stat().st_size)
    except OSError:
        return False


def chat_python():
    """Only the local model worker uses the optional private environment."""
    root = Path.home() / ".local/share/aiov2_ctl/chat-runtime"
    python = root / "bin/python"
    try:
        if os.geteuid() == 0 or os.geteuid() != os.getuid():
            return sys.executable
        info = root.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or not (root / "pyvenv.cfg").is_file()):
            return sys.executable
        # Use the same interpreter via its venv entry, never an arbitrary executable.
        if python.samefile(sys.executable):
            return str(python)
    except OSError:
        pass
    return sys.executable


def chat_package():
    # Match local_chat.submit's isolated worker. A user-site package cannot satisfy it.
    script = "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('llama_cpp') else 3)"
    try:
        check = subprocess.run([chat_python(), "-I", "-B", "-c", script], timeout=5,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "check unavailable"
    return {0: "found", 3: "missing"}.get(check.returncode, "check unavailable")


def summary():
    from . import local_chat
    try:
        from ops_agent import transcribe
        tool = "found" if transcribe.find_tool() else "missing from PATH"
        model = transcribe.find_model()
        if readable(model):
            speech = "model file found"
        elif os.environ.get("AIO_WHISPER_MODEL"):
            speech = "check AIO_WHISPER_MODEL (missing, empty or unreadable)"
        else:
            speech = "check ggml-tiny.en.bin in ~/.local/share/whisper"
        first = f"Offline transcription: whisper.cpp {tool}, {speech}."
    except (ImportError, OSError):
        first = "Offline transcription check unavailable. Check Python and NumPy."
    gguf = ("GGUF file found" if any(readable(p) for p in local_chat.models())
            else "check for a readable GGUF in ~/.local/share/aiov2_ctl/models")
    return (f"{first}\nLocal chat: llama-cpp-python {chat_package()} in isolated Python, {gguf}.\n"
            "File checks only. Model compatibility and speed remain untested.")
