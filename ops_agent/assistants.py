"""Find, install, sign in to and connect the Claude Code and Codex command-line tools. No Qt here.

Each tool looks after its own account. Nothing here reads, prints or keeps a key, a code or a credentials file, and
the output of the sign-in checks is thrown away because it can hold part of a key or an email address.

Where the commands come from (checked December 2026):
  Claude Code  https://code.claude.com/docs/en/setup  /cli-reference  /mcp
  Codex        https://github.com/openai/codex  https://learn.chatgpt.com/docs/auth  /docs/extend/mcp

Both makers have an installer for 64-bit Arm Linux that needs neither root nor Node, so npm is never used here. A
copy somebody already put in with npm is still found.
"""
from collections import namedtuple
from functools import lru_cache
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile

Assistant = namedtuple("Assistant", "title url shell download_mb disk_mb remove note")
KNOWN = {
    "claude": Assistant("Claude Code", "https://claude.ai/install.sh", "bash", 350, 1100, "claude mcp remove aio",
                        "Its makers ask for 4 GB of memory and a paid Claude plan or a Console account."),
    "codex": Assistant("ChatGPT / Codex", "https://chatgpt.com/codex/install.sh", "sh", 200, 900,
                       "codex mcp remove aio",
                       "Its installer may also add ~/.local/bin to the PATH in your shell's start-up file."),
}
SERVER = "aio"
MACHINES = ("aarch64", "arm64", "x86_64", "amd64")
STATUS_TIMEOUT = 20
INSTALL_TIMEOUT = 3600
_ANSI = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|.)")


# ---- finding them
@lru_cache(maxsize=1)
def _npm_prefix():
    """The folder npm installs global packages in, or None. Asked once: npm takes a second or two to answer."""
    npm = shutil.which("npm")
    if not npm:
        return None
    try:
        out = subprocess.run([npm, "config", "get", "prefix"], stdin=subprocess.DEVNULL, capture_output=True,
                             text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    return out if os.path.isabs(out) else None


def path(name):
    """Where the tool is, or None. PATH first, then the folders its installers use, as the app is often started
    from a menu whose PATH leaves them out."""
    if name not in KNOWN:
        raise ValueError(f"Unknown assistant: {name}")
    found = shutil.which(name)
    if found:
        return found
    home = os.path.expanduser("~")
    prefixes = [os.path.join(home, ".local"), os.environ.get("NPM_CONFIG_PREFIX"), os.path.join(home, ".npm-global")]
    for prefix in prefixes:
        if prefix and (found := shutil.which(name, path=os.path.join(prefix, "bin"))):
            return found
    prefix = _npm_prefix()
    return shutil.which(name, path=os.path.join(prefix, "bin")) if prefix else None


def state(name):
    """'missing', 'signed-out', 'ready', or 'unknown' when the tool did not give a clear answer. Starts the tool,
    so call it away from the interface thread."""
    program = path(name)
    if not program:
        return "missing"
    argv = [program, "auth", "status"] if name == "claude" else [program, "login", "status"]
    try:
        code = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              cwd=os.path.expanduser("~"), timeout=STATUS_TIMEOUT, check=False).returncode
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return {0: "ready", 1: "signed-out"}.get(code, "unknown")


# ---- installing
def download_question(name):
    """Asked on its own after the plan, as every big download is."""
    tool = KNOWN[name]
    return (f"This is a big download: about {tool.download_mb} MB. It can use up a mobile data allowance and take a long "
            "time on a slow connection.\n\nDo you want to download it?")


def install_plan(name):
    """What install() will do, as plain lines to show first."""
    tool = KNOWN[name]
    return [f"Download the official installer from {tool.url}",
            f"Run it as you, not as root. It downloads about {tool.download_mb} MB and checks it.",
            f"It puts {name} in ~/.local/bin and its files in your home folder. {tool.note}",
            "Nothing is signed in. You do that yourself afterwards."]


def _fetch_command(url, target):
    if curl := shutil.which("curl"):
        return [curl, "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--max-time", "120", "-o", target, url]
    if wget := shutil.which("wget"):
        return [wget, "-q", "--https-only", "--timeout=60", "-O", target, url]
    raise RuntimeError("Installing needs curl. Add it with: sudo apt install curl")


def install(name, progress=lambda text: None):
    """Do what install_plan() says and return where the tool is. Raises RuntimeError with the reason if it cannot.
    `progress` is called with short lines of text. Takes minutes, so call it away from the interface thread."""
    tool = KNOWN[name]
    if os.geteuid() == 0:
        raise RuntimeError("Install this as your normal user, not as root.")
    if platform.machine().lower() not in MACHINES:
        raise RuntimeError(f"{tool.title} needs a 64-bit system.")
    home = os.path.expanduser("~")
    if shutil.disk_usage(home).free < tool.disk_mb * 1000 * 1000:
        raise RuntimeError(f"There is not enough free space. {tool.title} needs about {tool.disk_mb} MB while it installs.")
    with tempfile.TemporaryDirectory(prefix="aiov2-assistant-") as folder:
        script = os.path.join(folder, "install.sh")
        progress("Downloading the installer...")
        try:
            subprocess.run(_fetch_command(tool.url, script), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=180, check=True)
            with open(script, "rb") as f:
                if not f.read(2) == b"#!":           # a sign-in or error page, not the script
                    raise RuntimeError(f"{tool.url} did not send an installer. Try again later.")
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("The installer could not be downloaded. Check the internet connection.") from exc
        progress(f"Installing {tool.title}. This is a big download and can take several minutes...")
        last = _run_installer([tool.shell, script], dict(os.environ, CODEX_NON_INTERACTIVE="1"), folder, progress)
    found = path(name)
    if not found:
        raise RuntimeError(f"The installer finished but {name} is not there. {last}".strip())
    return found


def _run_installer(argv, env, cwd, progress):
    """Run it, passing its lines on. Returns the last line; raises RuntimeError with it if the installer failed."""
    import threading
    last = ""
    try:
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace") as proc:
            watchdog = threading.Timer(INSTALL_TIMEOUT, proc.kill)
            watchdog.daemon = True
            watchdog.start()
            try:
                for line in proc.stdout:
                    line = "".join(c for c in _ANSI.sub("", line) if c.isprintable()).strip()
                    if line:
                        last = line[:200]
                        progress(last)
            finally:
                watchdog.cancel()
    except OSError as exc:
        raise RuntimeError(f"The installer could not start: {exc}") from exc
    if proc.returncode:
        raise RuntimeError(f"The installer stopped with an error. {last}".strip())
    return last


# ---- signing in and connecting
def sign_in_command(name, with_code=False):
    """The tool's own sign-in, to run in a terminal the person can see. `with_code` picks Codex's one-time code
    sign-in; Claude Code offers to take a code by itself, so there it makes no difference."""
    program = path(name) or name
    if name == "claude":
        return [program, "auth", "login"]
    return [program, "login"] + (["--device-auth"] if with_code else [])


def server_script():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "aio-mcp.py")


def mcp_command(name):
    """The argv that gives the tool this uConsole's controls, for this user only. Safe to run again: Codex replaces
    the entry, and Claude Code, which refuses a name it already has, has the old one taken out first."""
    program = path(name) or name
    server = [sys.executable or "python3", server_script()]
    if name == "claude":
        return ["/bin/sh", "-c",
                f'"$0" mcp remove --scope user {SERVER} >/dev/null 2>&1; '
                f'exec "$0" mcp add --scope user --transport stdio {SERVER} -- "$@"', program, *server]
    return [program, "mcp", "add", SERVER, "--", *server]


def connect(name):
    """Run mcp_command(). Raises RuntimeError if the tool did not take it."""
    try:
        subprocess.run(mcp_command(name), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, cwd=os.path.expanduser("~"), timeout=60, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"{KNOWN[name].title} did not accept the uConsole's controls.") from exc
