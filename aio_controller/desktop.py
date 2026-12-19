from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Literal
import json
import os
import stat
import subprocess
import time


# ---- one backend, three ways in -----------------------------------------------------------------------------------
# The tray, the command line and the ops app all switch the same rails. Whichever one does it leaves a mark (a small
# file in the user's runtime folder) so the others can show the change at once instead of at their next refresh.
# The tray also opens the ops app and the ops console, through the same shortcuts the start menu uses.

OPS_STARTUP_FILE = "uconsole-ops-fullscreen.desktop"   # written by the app (ops_gui/startup.py), in ~/.config/autostart
OPS_SHORTCUTS = (("gui", "uconsole-ops-gui.desktop", "Open uConsole Ops"),
                 ("console", "uconsole-ops-console.desktop", "Open Ops Console"))
OPS_GUI_PROCESS = "python3 -m ops_gui"
OPS_GUI_WINDOW = "uConsole AIO"


def rails_stamp_path(environ: Mapping[str, str] | None = None, uid: int | None = None) -> str:
    """The file touched whenever a rail is switched. Under sudo it is still the calling user's file, since that
    user's tray and app are the ones watching it."""
    env = os.environ if environ is None else environ
    if uid is None:
        sudo_uid = env.get("SUDO_UID", "")
        uid = int(sudo_uid) if sudo_uid.isdigit() else os.getuid()
    base = Path("/run/user") / str(uid)
    try:
        if base.is_dir():
            return str(base / "aiov2_ctl.rails")
    except OSError:
        pass
    return str(Path("/tmp") / f"aiov2_ctl-{uid}.rails")


def shared_owner_uid(environ: Mapping[str, str] | None = None, euid: int | None = None) -> int:
    """Whose files the mark and the kept status are: the user who ran sudo, otherwise whoever is running this."""
    env = os.environ if environ is None else environ
    euid = os.geteuid() if euid is None else euid
    sudo_uid = env.get("SUDO_UID", "")
    return int(sudo_uid) if euid == 0 and sudo_uid.isdigit() else euid


def folder_is_private(st: os.stat_result, uid: int) -> bool:
    """True for a real folder that belongs to `uid` and that nobody else can write into. Only there is it safe
    for root to leave a file for that user: anywhere else someone could have put a trap in the way."""
    return stat.S_ISDIR(st.st_mode) and st.st_uid == uid and not stat.S_IMODE(st.st_mode) & 0o022


def write_private_file(path: str | os.PathLike[str], text: str, uid: int | None = None) -> None:
    """Write `text` to `path` whole, for the user `uid`, without ever trusting a name in that folder.

    This may run as root (sudo) writing into the calling user's folder. The old way wrote to a name that could be
    guessed and then changed its owner by name, so a link planted under that name made root empty, and hand over,
    some other file. Now: the folder is opened once and must be a real folder owned by that user and writable by
    nobody else; the temporary file gets a random name and is only ever created new (never opened through a
    link); its owner is changed through the open file, not its name; and it is moved over the real name inside
    that same opened folder. Anything going wrong removes the temporary file. Raises OSError when refused."""
    uid = shared_owner_uid() if uid is None else uid
    raw = os.fspath(path)
    # Path normalises a trailing slash or '/.' away. Neither names a file.
    if raw.rsplit(os.sep, 1)[-1] in ("", ".", ".."):
        raise OSError("no file name")
    target = Path(raw)
    folder, name = target.parent, target.name
    dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not folder_is_private(os.fstat(dfd), uid):
            raise OSError(f"{folder} is not a private folder of user {uid}")
        tmp = f".{name}.{os.urandom(8).hex()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        try:
            try:
                if os.geteuid() == 0 and uid != 0:
                    os.fchown(fd, uid, -1)
                pending = memoryview(text.encode())
                while pending:
                    count = os.write(fd, pending)
                    if count <= 0:
                        raise OSError("Incomplete private file write")
                    pending = pending[count:]
            finally:
                os.close(fd)
            os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise
    finally:
        os.close(dfd)


def read_private_file(path: str | os.PathLike[str], uid: int | None = None, limit: int = 1 << 20) -> str:
    """The text of `path`, only if it is an ordinary file (not a link, not a pipe) that belongs to `uid` or to
    root and that nobody else can write. Raises OSError otherwise."""
    uid = shared_owner_uid() if uid is None else uid
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in (uid, 0) or stat.S_IMODE(st.st_mode) & 0o022:
            raise OSError(f"{path} is not a private file of user {uid}")
        return os.read(fd, limit).decode("utf-8", "replace")
    finally:
        os.close(fd)


def mark_rails_changed(path: str | os.PathLike[str] | None = None, uid: int | None = None,
                       now: float | None = None) -> bool:
    """Leave the mark. Written beside and moved into place, so a watcher never sees half a file and a mark left
    by root can be replaced by the user. Never raises: failing to tell the others must not stop a rail switching."""
    try:
        path = path or rails_stamp_path(uid=uid)
        write_private_file(path, f"{time.time() if now is None else now:.3f}\n")
        return True
    except (OSError, ValueError):
        return False


STATUS_SHARE_SECONDS = 2.0          # how long one reading of the hardware serves everyone who asks
MENU_OPEN_LIMIT = 60.0              # a tray menu "open" for longer than this is taken to have closed unseen


def status_cache_path(environ: Mapping[str, str] | None = None, uid: int | None = None) -> str:
    """Where the last full status reading is kept, beside the rails mark."""
    return str(Path(rails_stamp_path(environ, uid)).with_suffix(".status.json"))


def status_cache_fresh(written: float | None, now: float, mark_time: float | None, max_age: float) -> bool:
    """True when a reading taken at `written` can still be used at `now`: it is no older than `max_age`, it is
    not from the future, and no rail has been switched since it was taken (`mark_time` is when the rails mark
    last changed, or None when there is no mark)."""
    if written is None or max_age <= 0:
        return False
    if not 0 <= now - written <= max_age:
        return False
    return mark_time is None or mark_time <= written


def _mtime(path: str | os.PathLike[str]) -> float | None:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def read_shared_status(max_age: float = STATUS_SHARE_SECONDS, now: float | None = None,
                       path: str | os.PathLike[str] | None = None,
                       mark: str | os.PathLike[str] | None = None) -> dict[str, object] | None:
    """The last full status reading, if someone took one recently enough; otherwise None."""
    path = path or status_cache_path()
    try:
        kept = json.loads(read_private_file(path))     # never a link, never someone else's file
        written, status = kept.get("written"), kept.get("status")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(status, dict) or "rails" not in status or not isinstance(written, (int, float)):
        return None
    now = time.time() if now is None else now
    mark_time = _mtime(mark or rails_stamp_path())
    return status if status_cache_fresh(written, now, mark_time, max_age) else None


def write_shared_status(status: dict[str, object], now: float | None = None,
                        path: str | os.PathLike[str] | None = None) -> bool:
    """Keep a reading for the others. Private to the user, moved into place whole. Never raises."""
    try:
        path = path or status_cache_path()
        write_private_file(path, json.dumps({"written": time.time() if now is None else now, "status": status}))
        return True
    except (OSError, TypeError, ValueError):
        return False


def shared_status(max_age: float = STATUS_SHARE_SECONDS, build: Callable[[], dict[str, object]] | None = None,
                  now: float | None = None, path: str | os.PathLike[str] | None = None,
                  mark: str | os.PathLike[str] | None = None) -> dict[str, object]:
    """The status of the board, for the tray, the command line and the ops app alike. If one of them read the
    hardware within `max_age` seconds and no rail has been switched since, that reading is handed out again;
    otherwise the hardware is read once (status_data) and the reading kept for the others. max_age 0 always
    reads the hardware."""
    from .status import status_data
    kept = read_shared_status(max_age, now, path, mark) if max_age > 0 else None
    if kept is not None:
        return kept
    stamp = time.time() if now is None else now      # taken before reading: a switch during the read outdates it
    mark = mark or rails_stamp_path()
    before = _mtime(mark)
    status = (build or status_data)()
    # A rail switched while the board was being read: this reading may show it either way. The one who asked
    # still gets it, but it is not kept for the others, so the next one to ask reads the board again.
    if _mtime(mark) == before:
        write_shared_status(status, stamp, path)
    return status


def menu_counts_as_open(active: bool, opened_at: float | None, now: float, limit: float = MENU_OPEN_LIMIT) -> bool:
    """Whether the tray menu should still be treated as open. Some desktops never tell the tray its menu closed,
    which left the tray reading the hardware every second for hours; an "open" menu is believed for a minute."""
    return bool(active) and opened_at is not None and 0 <= now - opened_at <= limit


def status_max_age(args: Sequence[str]) -> float:
    """The --max-age SECONDS given with --status, or 0 (always read the hardware) when absent or not a number."""
    if "--max-age" in args:
        at = args.index("--max-age")
        try:
            return max(0.0, float(args[at + 1]))
        except (IndexError, ValueError):
            return 0.0
    return 0.0


def ops_shortcut_dir(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    base = env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return str(Path(base) / "applications")


def ops_shortcuts(directory: str | os.PathLike[str] | None = None) -> list[tuple[str, str, str]]:
    """[(kind, path, label)] for the ops app and ops console shortcuts that are installed. The ops app writes them
    (python3 -m ops_gui --install-launchers); with none there the tray offers nothing it cannot open."""
    folder = Path(directory or ops_shortcut_dir())
    shortcuts = []
    for kind, name, label in OPS_SHORTCUTS:
        path = folder / name
        try:
            if path.is_file():
                shortcuts.append((kind, str(path), label))
        except OSError:
            continue
    return shortcuts


def ops_launch_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a shortcut is started with: the tray's own, minus the Qt platform it was forced onto, so
    the app starts exactly as it does from the start menu."""
    env = dict(os.environ if environ is None else environ)
    env.pop("QT_QPA_PLATFORM", None)
    return env


def ops_gui_running(runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> bool:
    try:
        return runner(["pgrep", "-f", OPS_GUI_PROCESS], capture_output=True, text=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def ops_open(kind: str, path: str | os.PathLike[str], runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
             popen: Callable[..., object] = subprocess.Popen) -> Literal["opened", "already", "failed"]:
    """Open a shortcut. Returns 'opened', 'already' (the app is running: it is brought forward if the desktop
    allows, never started twice) or 'failed'."""
    if kind == "gui" and ops_gui_running(runner):
        try:
            runner(["wmctrl", "-a", OPS_GUI_WINDOW], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        return "already"
    try:
        popen(["gio", "launch", path], env=ops_launch_env(), start_new_session=True,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "opened"
    except OSError:
        return "failed"
