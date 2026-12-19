from collections.abc import Sequence
from typing import Any
import os
import re
import shutil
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


def is_trusted_file(path):
    """True if only root can modify this file (and it lives in a root owned dir)."""
    try:
        st = os.stat(path)
        parent = os.stat(os.path.dirname(os.path.realpath(path)))
    except OSError:
        return False
    unsafe = stat.S_IWGRP | stat.S_IWOTH
    return (
        st.st_uid == 0 and not st.st_mode & unsafe
        and parent.st_uid == 0 and not parent.st_mode & unsafe
    )


def rerun_with_sudo(extra_args=None, allow_untrusted=False):
    """
    Re-run this tool as root. Root only ever executes a copy that root alone
    can modify (the installed one, or this file if it is root owned), so a
    user writable checkout cannot be used to escalate. The update flow is
    the one exception, and passes allow_untrusted after the user has
    reviewed and confirmed the incoming changes.
    """
    python3 = shutil.which("python3") or "/usr/bin/python3"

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

    os.execvp("sudo", cmd)

def is_ssh_session():
    return any(
        os.environ.get(v)
        for v in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
    )


def has_desktop_session():
    return any(
        os.environ.get(v)
        for v in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE")
    )

def run_cmd(cmd, cwd=None):
    try:
        checked_command(cmd, cwd=cwd, timeout=300)
        return True
    except subprocess.SubprocessError:
        return False

def get_git_root(cwd=None):
    # Anchored to the running script by default: the caller's working
    # directory may well be an unrelated repository.
    if cwd is None and os.path.isdir(os.path.join(os.path.dirname(CONTROLLER_PATH), "ops_gui", "_assets", "img")):
        # A venv may sit inside a completely unrelated Git project.
        return None
    cwd = cwd or os.path.dirname(CONTROLLER_PATH)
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
        return cwd if os.path.isdir(os.path.join(cwd, ".git")) else None


def get_git_branch(repo):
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
            with open(os.path.join(repo, ".git", "HEAD")) as f:
                return branch_from_head(f.read())
        except OSError:
            return None


def origin_from_config(text):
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


def web_url_from_origin(origin):
    """The https://github.com/OWNER/REPO page for a git origin, or None when it is not a GitHub remote. Follows
    whatever origin points at, so it is the fork now and the original later: nothing is hardcoded."""
    m = _GITHUB_ORIGIN.match((origin or "").strip())
    return f"https://github.com/{m.group('owner')}/{m.group('repo')}" if m else None


def compare_link(web, base_sha, branch):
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


def branch_from_head(text):
    """The branch named by the text of a checkout's .git/HEAD, or None when it is not on a branch."""
    prefix = "ref: refs/heads/"
    text = (text or "").strip()
    return text[len(prefix):] if text.startswith(prefix) and len(text) > len(prefix) else None
