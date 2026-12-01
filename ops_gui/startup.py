"""Opening the app in full screen when the desktop starts, and getting the taskbar back while it is.

Off until it is switched on in Settings > General. Switching it on writes one file into the person's own
autostart folder, which is how a desktop is told what to open at login; switching it off removes that file.
The app is started with --fullscreen and nothing else: no rail is switched on because of it.

In full screen the app covers the desktop's taskbar. Resting the pointer on the bottom edge of the screen
takes the app out of full screen so the taskbar shows, and moving back up into the app puts it back
(peek_step). F11, Y on the gamepad and the button at the top right still leave full screen for good.

Plain Python: nothing here needs a screen."""
import os
import re
import shlex
import tempfile
from dataclasses import dataclass

from . import apps

FILE = "uconsole-ops-fullscreen.desktop"
FLAG = "--fullscreen"
EDGE = 2                # the pointer is "on the bottom edge" within this many pixels of it
HOLD = 2                # for this many looks in a row (a look is a quarter of a second), so a pass does not count
AWAY = 90               # back in the app means this far above the bottom of the window: clear of the taskbar


def repo_dir():
    """The folder the app runs from: the one that holds the ops_gui package."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def autostart_dir(home=None, env=None):
    env = os.environ if env is None else env
    home = os.path.expanduser("~") if home is None else home
    return os.path.join(env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "autostart")


def path(home=None, env=None):
    return os.path.join(autostart_dir(home, env), FILE)


def quote(text):
    return "'" + text.replace("'", "'\\''") + "'"


def desktop_arg(text):
    """One argument for a desktop file's Exec line, quoted the way the Desktop Entry rules ask: in double
    quotes with a backslash before each of " ` $ and backslash, then every backslash doubled because the
    value is a string, and % doubled because it starts a field code. Shell-style quoting inside single
    quotes is not allowed there: systemd's autostart reader refuses the whole file over it, and the app
    then never starts at login."""
    inner = re.sub(r'(["`$\\])', r"\\\1", text)
    return '"' + inner.replace("\\", "\\\\").replace("%", "%%") + '"'


def entry(repo, python="/usr/bin/python3"):
    """The autostart file. It goes to the app's folder first and does nothing if that has gone, so a file left
    behind after the app is removed starts nothing and reports nothing."""
    run = f"cd {quote(repo)} 2>/dev/null && exec {quote(python)} -m ops_gui {FLAG}"
    return ("[Desktop Entry]\nType=Application\nName=uConsole Ops (full screen)\n"
            "Comment=Open uConsole Ops in full screen when the desktop starts\n"
            f"Exec=sh -c {desktop_arg(run)}\n"
            "Icon=utilities-system-monitor\nTerminal=false\nStartupNotify=false\n"
            "X-GNOME-Autostart-enabled=true\n")


_TEMP_ROOTS = ("/tmp", "/var/tmp", "/run", "/dev/shm")


def temporary_repo(repo):
    if not repo:
        return False
    full = os.path.realpath(repo)
    return any(full == root or full.startswith(root + os.sep) for root in _TEMP_ROOTS)


def persistent_repo(repo, exists=os.path.isdir):
    """True when `repo` is a real, lasting place to run the app from: an existing directory that is not under a
    temporary or in-memory filesystem (/tmp, /var/tmp, /run, /dev/shm). A trial checkout in /tmp is gone after a
    reboot, so the autostart file must never be pointed at one, and a folder that is not there is no good either."""
    return bool(repo) and not temporary_repo(repo) and bool(exists(os.path.abspath(repo)))


def looks_like_install(repo, exists=os.path.isdir):
    """True when `repo` holds the ops_gui package, so it is a real install of the app and not just any folder."""
    return bool(repo) and bool(exists(os.path.join(repo, "ops_gui")))


def exec_repo_path(exec_line):
    """The folder an autostart Exec line runs the app from (its cd target), or None when the line is not one we
    wrote. Reads both the shape this version writes (the `sh -c "..."` desktop double-quoted argument) and the
    older refused shape it is meant to repair (`sh -c '...'` with the folder in shell single quotes)."""
    text = (exec_line or "").strip()
    if not text.startswith("sh -c "):
        return None
    rest = text[len("sh -c "):].lstrip()
    if not rest or rest[0] not in "\"'":
        return None
    if rest[0] == '"':
        argv = apps.command(exec_line)                  # desktop escaping: let the menu reader undo it
        if len(argv) < 3 or argv[0] != "sh" or argv[1] != "-c":
            return None
        cmd = argv[2]
    else:
        end = rest.rfind("'")                           # old shell form: undo the '\'' single-quote escaping
        if end <= 0:
            return None
        cmd = rest[1:end].replace("'\\''", "'")
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return None
    return parts[1] if len(parts) >= 2 and parts[0] == "cd" else None


@dataclass(frozen=True)
class Outcome:
    status: str
    path: str
    detail: str
    configured_repo: str | None = None


def diagnostic(home=None, env=None, exists=os.path.isdir):
    """Read the desktop entry and report its destination without repairing it."""
    target = path(home, env)
    try:
        with open(target, encoding="utf-8") as source:
            have = source.read()
    except FileNotFoundError:
        return Outcome("disabled", target, "Full-screen login start is off.")
    except (OSError, UnicodeError) as exc:
        return Outcome("read_failed", target, f"Could not read the login entry: {exc}")
    exec_line = next((line[5:] for line in have.splitlines() if line.startswith("Exec=")), "")
    repo = exec_repo_path(exec_line)
    if temporary_repo(repo):
        return Outcome("temporary_refused", target, "The login entry points to a temporary checkout.", repo)
    if not looks_like_install(repo, exists):
        return Outcome("no_install", target, "The login entry does not point to an AIO installation.", repo)
    argv = apps.command(exec_line) if exec_line.startswith('sh -c "') else []
    try:
        command = shlex.split(argv[2]) if len(argv) == 3 else []
    except ValueError:
        command = []
    if (len(command) != 9 or command[:2] != ["cd", repo]
            or command[2:5] != ["2>/dev/null", "&&", "exec"]
            or command[6:] != ["-m", "ops_gui", FLAG]):
        return Outcome("invalid_entry", target, "The login entry needs repair.", repo)
    return Outcome("enabled", target, "Full-screen login start is configured.", repo)


def _write_entry(target, repo, python, status, detail):
    pending = None
    try:
        directory = os.path.dirname(target)
        os.makedirs(directory, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
            pending = file.name
            file.write(entry(repo, python))
        os.replace(pending, target)
    except OSError as exc:
        if pending:
            try:
                os.unlink(pending)
            except OSError:
                pass
        return Outcome("write_failed", target, f"Could not save the login entry: {exc.strerror or exc}")
    return Outcome(status, target, detail, repo)


def _destination_problem(repo, target, exists):
    if temporary_repo(repo):
        return Outcome("temporary_refused", target, "Login start cannot use a temporary checkout.")
    if not looks_like_install(repo, exists):
        return Outcome("no_install", target, "No AIO installation was found at the running location.")
    return None


def repair(repo=None, home=None, env=None, python="/usr/bin/python3", exists=os.path.isdir):
    """Repair a broken existing entry, preserving a lasting configured installation when possible."""
    current = diagnostic(home, env, exists)
    if current.status in ("enabled", "disabled"):
        return Outcome("unchanged", current.path, current.detail, current.configured_repo)
    if current.status == "read_failed":
        return current
    use = current.configured_repo if current.status == "invalid_entry" else (repo or repo_dir())
    problem = _destination_problem(use, current.path, exists)
    if problem:
        return problem
    return _write_entry(current.path, use, python, "repaired", "Repaired the full-screen login entry.")


def enabled(home=None, env=None, exists=os.path.isfile):
    return bool(exists(path(home, env)))


def set_enabled(on, repo=None, home=None, env=None, python="/usr/bin/python3", exists=os.path.isdir):
    """Apply a login preference and report whether anything changed."""
    target = path(home, env)
    if on:
        current = diagnostic(home, env, exists)
        if current.status == "enabled":
            return Outcome("unchanged", target, "Full-screen login start is already on.", current.configured_repo)
        if current.status == "read_failed":
            return current
        use = current.configured_repo if current.status == "invalid_entry" else (repo or repo_dir())
        problem = _destination_problem(use, target, exists)
        if problem:
            return problem
        return _write_entry(target, use, python, "enabled", "Full-screen login start is on.")
    try:
        os.unlink(target)
    except FileNotFoundError:
        return Outcome("unchanged", target, "Full-screen login start is already off.")
    except OSError as exc:
        return Outcome("write_failed", target, f"Could not remove the login entry: {exc.strerror or exc}")
    return Outcome("disabled", target, "Full-screen login start is off.")


def wants_fullscreen(argv):
    return FLAG in argv


def peek_step(state, y, height, inside=True):
    """One look at the pointer while the app is in full screen or has stepped out of it for the taskbar.
    `state` is {"peeking", "count"}; `y` is the pointer's height in the window, `height` the window's, `inside`
    whether the pointer is over the window at all. Returns (new state, "peek" | "return" | None):
    "peek" to leave full screen so the taskbar shows, "return" to go back into it."""
    peeking, count = bool(state.get("peeking")), int(state.get("count", 0))
    if not peeking:
        count = count + 1 if inside and y >= height - EDGE else 0
        if count >= HOLD:
            return {"peeking": True, "count": 0}, "peek"
        return {"peeking": False, "count": count}, None
    count = count + 1 if inside and 0 <= y < height - AWAY else 0
    if count >= HOLD:
        return {"peeking": False, "count": 0}, "return"
    return {"peeking": True, "count": count}, None
