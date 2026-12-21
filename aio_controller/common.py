from collections.abc import Sequence
from pathlib import Path
from typing import Any
from typing import NoReturn
import os
import re
import stat
import subprocess
import sys
from . import CONTROLLER_PATH
from .config import INSTALLED_PATH


def command_status(argv: Sequence[str], *, timeout: float, **kwargs: Any) -> int:
    """Return the exit status unchanged. The caller decides how to handle timeouts."""
    return subprocess.run(argv, check=False, timeout=timeout, **kwargs).returncode


def checked_command(argv: Sequence[str], *, timeout: float, **kwargs: Any) -> None:
    """Keep the command's normal output streams and raise on failure."""
    subprocess.run(argv, check=True, timeout=timeout, **kwargs)


def checked_output(argv: Sequence[str], *, timeout: float, **kwargs: Any) -> str:
    """Capture decoded stdout, preserving whitespace and the caller's stderr policy."""
    return subprocess.run(argv, check=True, timeout=timeout, stdout=subprocess.PIPE, text=True, **kwargs).stdout


def call_command(argv: Sequence[str], *, timeout: float = 120, **kwargs: Any) -> int:
    """Bound synchronous commands and let callers handle a timeout as a failed exit."""
    try:
        return command_status(argv, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        print(f"{argv[0]} timed out after {timeout}s", file=sys.stderr)
        return 124


def install_call(argv: Sequence[str], **kwargs: Any) -> int:
    """Package downloads and nested installers can take much longer than service changes."""
    return call_command(argv, timeout=3600, **kwargs)


def is_trusted_file(path: str | Path) -> bool:
    """True if only root can modify this file (and it lives in a root owned dir)."""
    if not path:
        return False
    try:
        target = Path(path)
        st = target.stat()
        parent = target.resolve(strict=True).parent.stat()
    except (OSError, RuntimeError):
        return False
    unsafe = stat.S_IWGRP | stat.S_IWOTH
    return (
        st.st_uid == 0 and not st.st_mode & unsafe
        and parent.st_uid == 0 and not parent.st_mode & unsafe
    )


def rerun_with_sudo(extra_args: Sequence[str] | None = None, allow_untrusted: bool = False) -> NoReturn:
    """
    Re-run this tool as root. Root only ever executes a copy that root alone
    can modify (the installed one, or this file if it is root owned), so a
    user writable checkout cannot be used to escalate. The update flow is
    the one exception, and passes allow_untrusted after the user has
    reviewed and confirmed the incoming changes.
    """
    python3 = "/usr/bin/python3"  # Ignore virtual environments on PATH.

    script = None
    if is_trusted_file(INSTALLED_PATH):
        script = INSTALLED_PATH
    elif is_trusted_file(CONTROLLER_PATH):
        script = CONTROLLER_PATH
    elif allow_untrusted:
        script = CONTROLLER_PATH

    if script is None:
        print("Refusing to run this from a user writable location as root.")
        print("Install first:  sudo python3 ./aiov2_ctl.py --install")
        print("Then re-run:    sudo aiov2_ctl " + " ".join(extra_args or sys.argv[1:]))
        sys.exit(1)

    cmd = ["sudo", python3, script]
    if extra_args:
        cmd += extra_args
    else:
        cmd += sys.argv[1:]

    try:
        os.execvp("sudo", cmd)
    except OSError as exc:
        print(f"Cannot start sudo: {exc}", file=sys.stderr)
        sys.exit(1)

def is_ssh_session() -> bool:
    return any(
        os.environ.get(v)
        for v in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
    )


def has_desktop_session() -> bool:
    return any(
        os.environ.get(v)
        for v in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE")
    )


def ensure_utf8_locale(environ: Any = None, setlocale: Any = None) -> bool:
    """Give this process a UTF-8 locale before Qt starts. True once it has one.

    Some systems are set up with LANG such as "en_GB", with no UTF-8, which can make a Qt window fail to start
    or show the wrong characters. A UTF-8 setting is applied as it is. Otherwise the UTF-8 form of the same
    language is tried, then C.UTF-8, en_GB.UTF-8 and en_US.UTF-8, and the first the system has is put in the
    environment so that anything this process starts gets it too."""
    import locale
    environ = os.environ if environ is None else environ
    setlocale = setlocale or locale.setlocale

    def is_utf8(value: str | None) -> bool:
        upper = (value or "").upper()
        return "UTF-8" in upper or "UTF8" in upper

    configured = environ.get("LC_ALL") or environ.get("LC_CTYPE") or environ.get("LANG") or ""
    if is_utf8(configured):
        try:
            setlocale(locale.LC_CTYPE, "")
            return True
        except Exception:
            pass                      # named in the environment but not generated on this system: look further
    base = configured.split(".", 1)[0].split("@", 1)[0] if configured else ""
    candidates = [f"{base}.UTF-8", f"{base}.utf8"] if base and base not in ("C", "POSIX") else []
    candidates += ["C.UTF-8", "en_GB.UTF-8", "en_US.UTF-8"]
    for candidate in dict.fromkeys(candidates):
        try:
            setlocale(locale.LC_CTYPE, candidate)
        except Exception:
            continue
        environ["LC_CTYPE"] = candidate
        if not is_utf8(environ.get("LANG", "")):
            environ["LANG"] = candidate
        if "LC_ALL" in environ and not is_utf8(environ["LC_ALL"]):
            del environ["LC_ALL"]     # it outranks the two above, so a non UTF-8 value would undo them
        return True
    return False


UTF8_LOCALE_WARNING = "Warning: no UTF-8 locale is available on this system, so the window may fail to open."


def run_cmd(cmd: Sequence[str], cwd: str | Path | None = None) -> bool:
    try:
        checked_command(cmd, cwd=cwd, timeout=300)
        return True
    except subprocess.SubprocessError:
        return False

def _directory_exists(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def get_git_root(cwd: str | Path | None = None) -> str | Path | None:
    # Anchored to the running script by default: the caller's working
    # directory may well be an unrelated repository.
    parent = Path(CONTROLLER_PATH).parent
    if cwd is None and _directory_exists(parent / "ops_gui" / "_assets" / "img"):
        # A venv may sit inside a completely unrelated Git project.
        return None
    cwd = cwd or str(parent)
    try:
        return checked_output(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
    except (subprocess.SubprocessError, OSError):
        # git refuses to look at another user's checkout (root, started by pkexec). A .git folder beside this
        # file says the same thing without asking git.
        return cwd if _directory_exists(Path(cwd) / ".git") else None


def get_git_branch(repo: str | Path) -> str | None:
    try:
        return checked_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=repo,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
    except (subprocess.SubprocessError, OSError):
        # git refuses to look at another user's checkout (root, started by pkexec). The answer is in a file.
        try:
            return branch_from_head((Path(repo) / ".git" / "HEAD").read_text())
        except OSError:
            return None


def origin_from_config(text: str | None) -> str | None:
    """The address of the remote called origin, from the text of a checkout's .git/config, or None."""
    section = None
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == '[remote "origin"]' and re.match(r"url\s*=", line):
            return line.split("=", 1)[1].strip() or None
    return None


_GITHUB_ORIGIN = re.compile(
    r"^(?:git@|ssh://git@|git://|https?://)github\.com[:/](?P<owner>[^/]+)/(?P<repo>.+?)(?:\.git)?/?$")


def web_url_from_origin(origin: str | None) -> str | None:
    """The https://github.com/OWNER/REPO page for a git origin, or None when it is not a GitHub remote. Follows
    whatever origin points at, so it is the fork now and the original later: nothing is hardcoded."""
    m = _GITHUB_ORIGIN.match((origin or "").strip())
    return f"https://github.com/{m.group('owner')}/{m.group('repo')}" if m else None


def compare_link(web: str | None, base_sha: str | None, branch: str | None) -> str | None:
    """A link to view the incoming changes on the web, or None when there is no GitHub page to link to. Uses a
    compare view from the installed commit to the branch when the base sha is known, else the branch history."""
    if not web:
        return None
    base = (base_sha or "").strip()
    branch = (branch or "").strip()
    if base and branch:
        return f"{web}/compare/{base}...{branch}"
    if branch:
        return f"{web}/commits/{branch}"
    return web


def branch_from_head(text: str | None) -> str | None:
    """The branch named by the text of a checkout's .git/HEAD, or None when it is not on a branch."""
    prefix = "ref: refs/heads/"
    text = (text or "").strip()
    return text[len(prefix):] if text.startswith(prefix) and len(text) > len(prefix) else None
