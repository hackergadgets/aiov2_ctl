"""Finishing an update that the original aiov2_ctl started.

The original (hackergadgets/aiov2_ctl) updates itself by pulling its checkout and copying one file, this program,
over the installed one. Nothing else of this version is set up by that: no Ops app, no packages, no install record.
None of the original's code runs the new file afterwards either, so the first command that does carries the update
on, once, in the installer window. See docs/wiki/Installation.md, "Coming from the original aiov2_ctl".
"""
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any
import importlib.util
import json
import os
import subprocess
import sys
import time
from . import CONTROLLER_PATH
from .common import get_git_branch, is_ssh_session
from .config import INSTALL_RESULT_PATH, INSTALLED_PATH, load_install_meta
from .install import (
    _checkout_directory, _run_text, close_processes, desktop_running, fetch_update_target, file_stamp, invoking_user,
    is_tray_process, privileged_lock_busy, process_table, release_matches, resolve_verified_commit, run_installer,
    signed_updates_required, source_stamp, update_branch
)
from .release_check import load_release_check


# All the original ever wrote in install.json. This project's installer adds a journal before its first step.
ORIGINAL_META_KEYS = frozenset(("repo_path", "remote", "branch"))
CARRY_ON_NAME = str(Path(".config") / "aiov2_ctl" / "carry_on.json")
CARRY_ON_NOTICE = ("Your update has been downloaded, but not all of it is installed yet.\n"
                   "Choose what to install and finish with: aiov2_ctl --finish-update")
CARRY_ON_OPENING = "Your update has been downloaded. Choose what to install in the window that is opening."
# The original's own commands: what its menu entry, login entry and tray run, and what its owner types. Commands
# that install, update or remove something themselves are not here.
CARRY_ON_COMMANDS = (None, "--gui", "--status", "--power", "--watch", "--help", "-h", "--check-update", "--measure",
                     "--mesh-on-boot", "--mesh-off-boot", "--boot-rail", "--boot-rails-status", "--autostart",
                     "--no-autostart", "GPS", "LORA", "SDR", "USB")
SESSION_NAMES = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE",
                 "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS", "LANG", "LC_ALL")
NETWORK_WAIT = 90.0          # a uConsole that has just logged in may still be joining its Wi-Fi


def installed_by_original(meta: object, installed: Callable[[], str | None], checkout: Callable[[], str | None],
                          result_there: Callable[[], bool]) -> bool:
    """True when the original's installer put this version in place and this project's never ran here.

    The record has to hold what the original writes and nothing else, the installed program has to be the one in
    its checkout, and there must be no result of an install of ours. The files are only read once the record fits,
    so every other computer pays for one small look."""
    if not isinstance(meta, dict) or not set(meta) <= ORIGINAL_META_KEYS:
        return False
    if not all(isinstance(meta.get(key), str) and meta[key] for key in ("repo_path", "branch")):
        return False
    if result_there():
        return False
    stamp = installed()
    return bool(stamp) and stamp == checkout()


def handover_waiting() -> bool:
    """True when this is the installed program, the original put it here, and nobody is installing right now."""
    if Path(CONTROLLER_PATH) != Path(os.path.realpath(INSTALLED_PATH)):
        return False
    meta = load_install_meta()
    return (installed_by_original(meta, lambda: file_stamp(INSTALLED_PATH), lambda: source_stamp(meta),
                                  lambda: os.path.lexists(INSTALL_RESULT_PATH))
            and not privileged_lock_busy())


# ---- once only -------------------------------------------------------------------------------------------------

def carry_on_path(home: str | Path | None = None) -> Path:
    return Path(home or os.path.expanduser("~")) / CARRY_ON_NAME


def carry_on_tried(home: str | Path | None = None) -> bool:
    return os.path.lexists(carry_on_path(home))


def carry_on_later(home: str | Path | None = None) -> bool:
    """True when the window was closed with nothing installed. Starting the tray, by hand or at login, offers it again."""
    try:
        return json.loads(carry_on_path(home).read_text(encoding="utf-8")).get("outcome") == "later"
    except (OSError, ValueError, AttributeError):
        return False


def claim_carry_on(again: bool = False) -> bool:
    """Take the one try there is. False when it has been used, or cannot be written down: a try that cannot be
    remembered could come back with every command. `again`: a person asked for another."""
    path = carry_on_path()
    try:
        if again or carry_on_later():
            path.unlink(missing_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="utf-8") as stream:
            json.dump({"outcome": "started", "when": time.time()}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        return True
    except OSError:
        return False


def note_carry_on(outcome: str) -> None:
    """Write down how it ended, for anyone who looks. The file being there is what stops a second try."""
    try:
        carry_on_path().write_text(json.dumps({"outcome": outcome, "when": time.time()}), encoding="utf-8")
    except OSError:
        pass


# ---- the first command after the handover ------------------------------------------------------------------------

def can_open_window() -> bool:
    """A screen of this device's own, and what the window needs to be drawn with."""
    return desktop_running() and not is_ssh_session() and importlib.util.find_spec("PyQt6") is not None


def carry_on_argv() -> list[str]:
    return ["/usr/bin/python3", INSTALLED_PATH, "--carry-on"]


def other_trays(uid: int | None = None) -> list[int]:
    """The trays this user has running, apart from this process."""
    uid = os.getuid() if uid is None else uid
    return [pid for pid, owner, _, argv, cwd in process_table()
            if owner == uid and pid != os.getpid() and is_tray_process(argv, cwd)]


def session_of(pid: int, proc: str | Path = "/proc") -> dict[str, str]:
    """The desktop session a process belongs to, from its environment."""
    pairs = (item.partition(b"=") for item in (Path(proc) / str(pid) / "environ").read_bytes().split(b"\0"))
    found = {os.fsdecode(name): os.fsdecode(value) for name, _, value in pairs if value}
    return {name: found[name] for name in SESSION_NAMES if name in found}


def open_for_tray_owner(popen: Callable[..., object] = subprocess.Popen) -> bool:
    """The original's tray changes a boot rail by running this program as root, which is the only time it runs it.
    Open the window as the person who pressed it, on the desktop their tray is on, never as root."""
    try:
        who = invoking_user()
        if who is None or carry_on_tried(who.pw_dir) or not handover_waiting():
            return False
        session = next((s for s in map(session_of, other_trays(who.pw_uid))
                        if s.get("DISPLAY") or s.get("WAYLAND_DISPLAY")), None)
        if session is None:
            return False
        popen(carry_on_argv(), user=who.pw_uid, group=who.pw_gid,
              extra_groups=os.getgrouplist(who.pw_name, who.pw_gid), cwd=who.pw_dir, start_new_session=True,
              env={"HOME": who.pw_dir, "USER": who.pw_name, "LOGNAME": who.pw_name,
                   "PATH": "/usr/local/bin:/usr/bin:/bin", **session},
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False                    # the rail is what was asked for: that goes ahead whatever happens here


def carry_on_from(arg: str | None, rest: Sequence[str], popen: Callable[..., object] = subprocess.Popen) -> str:
    """Called for every command. '' nearly always. 'opened' when it opened the window that finishes the original's
    update, 'told' when it could only say how. What it says goes to stderr, so the command's own answer is as it was."""
    if arg not in CARRY_ON_COMMANDS or "--json" in rest:
        return ""
    if os.geteuid() == 0:
        switching = arg == "--boot-rail" and rest and rest[-1].lower() in ("on", "off")
        return "opened" if switching and open_for_tray_owner(popen) else ""
    if not handover_waiting():
        return ""
    if can_open_window() and (not carry_on_tried() or (arg == "--gui" and carry_on_later())):
        try:
            popen(carry_on_argv(), start_new_session=True, stdin=subprocess.DEVNULL,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if sys.stderr.isatty():
                print(CARRY_ON_OPENING + "\n", file=sys.stderr)
            return "opened"
        except OSError:
            pass
    if sys.stderr.isatty():
        print(CARRY_ON_NOTICE + "\n", file=sys.stderr)
    return "told"


# ---- the window --------------------------------------------------------------------------------------------------

def handover_problem(repo: str | None, branch: str, wait: float = NETWORK_WAIT,
                     sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> str:
    """Why the downloaded version must not be installed, or ''. The original's updater checked nothing, so this makes
    the checks an update makes here: nothing changed by hand, signed when that is required, and the same files as
    the release when it was published with checksums."""
    if not repo:
        return "The folder the update was downloaded to is not there any more."
    until = clock() + wait
    while True:
        try:
            fetch_update_target(repo, branch, timeout=30)
            break
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            if clock() >= until:
                return f"The project's repository could not be reached: {str(exc).strip()[:200]}"
            sleep(5)
    rc, changed, _ = _run_text(["git", "status", "--porcelain", "--untracked-files=no"], cwd=repo, timeout=30)
    if rc:
        return "The downloaded files could not be checked."
    if changed.strip():
        return "Files in the folder the update was downloaded to have been changed by hand."
    rc, head, _ = _run_text(["git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=repo, timeout=5)
    commit = head.strip()
    if rc or not commit:
        return "The downloaded version could not be read."
    if signed_updates_required():
        commit, reason = resolve_verified_commit(repo, commit, True)
        if reason:
            return reason
    if not release_matches(repo, branch, commit):
        return str((load_release_check() or {}).get("reason") or "It is not the version that was published.")
    return ""


def replace_trays(popen: Callable[..., object] = subprocess.Popen,
                  trays: Callable[[], Iterable[int]] = other_trays,
                  close: Callable[[list[int]], int] = close_processes) -> bool:
    """Close the tray that is running, which is still the old program, and start the new one in its place. Nothing
    is started when there was no tray."""
    running = list(trays())
    if not running:
        return False
    close(running)
    try:
        popen(["/usr/bin/python3", INSTALLED_PATH, "--gui"], start_new_session=True, stdin=subprocess.DEVNULL,
              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


def carry_on_finished(ok: bool, replace: Callable[[], object] = replace_trays) -> None:
    """After a good install the new tray takes over. After a bad one the tray that is there is left alone."""
    note_carry_on("done" if ok else "failed")
    if ok:
        replace()


def carry_on_command(args: Sequence[str] = (), window: Callable[..., int] = run_installer) -> int:
    """aiov2_ctl --carry-on [--again]: the window that finishes the original's update. It is opened by carry_on_from,
    and with --again by the tray's Finish now."""
    if list(args) not in ([], ["--again"]):
        print("Usage: aiov2_ctl --carry-on")
        return 2
    if os.geteuid() == 0:
        print("Run this as yourself, not with sudo: it asks for root itself.")
        return 1
    if not handover_waiting():
        print("There is no update from the original aiov2_ctl to finish. See: aiov2_ctl --update-status")
        return 0
    if not can_open_window() or not claim_carry_on(bool(args)):
        print(CARRY_ON_NOTICE)
        return 1
    meta: Mapping[str, Any] = load_install_meta()
    repo = _checkout_directory(meta["repo_path"])
    branch = update_branch(meta, get_git_branch(repo) if repo else None)
    ended: list[bool] = []

    def done(ok: bool) -> None:
        ended.append(ok)
        carry_on_finished(ok)

    code = window(carry_on=(lambda: handover_problem(repo, branch), done))
    if not ended:
        note_carry_on("later")          # closed before anything was installed
    return code
