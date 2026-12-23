"""Start aiov2_ctl without reading its whole source again.

The command is one very large file, and Python compiles a script from scratch every time it runs: the best part of a
second on a uConsole. The app asks it for a status every few seconds, so this keeps the compiled copy in the user's
own cache and runs that. The copy is only used for the exact file it was made from. Commands run through sudo never
come this way, and with no usable cache the command runs as it always did.
"""
import importlib.util
import marshal
import os
import shutil
import sys
import types


def argv(*args):
    """The command line for a read of aiov2_ctl: through this file when it can help, the plain command when not."""
    program = shutil.which("aiov2_ctl")
    try:
        with open(program or "", "rb") as f:
            first = f.readline(80)
        python = first.startswith(b"#!") and b"python3" in first
    except OSError:
        python = False
    if not python or os.geteuid() == 0:
        return ["aiov2_ctl", *args]
    return ["/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable,
            os.path.abspath(__file__), os.path.realpath(program), *args]


def _cache_path(program):
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "aiov2_ctl", f"{os.path.basename(program)}.{sys.implementation.cache_tag}")


def _mark(program):
    st = os.stat(program)
    return (importlib.util.MAGIC_NUMBER, program, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)


def load(program):
    """The compiled program, from the cache when it still matches the file."""
    path, mark = _cache_path(program), _mark(program)
    try:
        with open(path, "rb") as f:
            if os.fstat(f.fileno()).st_uid == os.geteuid():
                kept = marshal.load(f)
                if isinstance(kept, tuple) and len(kept) == 2 and kept[0] == mark:
                    return kept[1]
    except (OSError, ValueError, EOFError, TypeError):
        pass
    with open(program, "rb") as f:
        code = compile(f.read(), program, "exec")
    if mark == _mark(program):                          # not replaced by an update while it was read
        part = f"{path}.{os.getpid()}"
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                marshal.dump((mark, code), f)
            os.replace(part, path)
        except OSError:
            pass
    return code


def main():
    program = sys.argv[1]
    code = load(program)
    sys.argv = sys.argv[1:]
    sys.path[0] = os.path.dirname(program)              # as if the command itself had been run
    module = types.ModuleType("__main__")
    module.__file__ = program
    sys.modules["__main__"] = module
    exec(code, module.__dict__)


if __name__ == "__main__":
    main()
