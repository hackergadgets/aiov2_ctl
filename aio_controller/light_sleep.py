from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
import fcntl
import json
import os
import re
import select
import signal
import struct
import sys
import time
from .power import PT_BACKLIGHT, PT_CPUFREQ, _pt_int, _pt_listdir, _pt_path, _pt_text, _pt_write


# ---- light sleep: --light-sleep (#547)
#
# Real suspend is compiled out of the uConsole's kernel, so this does the next best thing: backlight off, processor
# at its lowest speed, and the built-in keyboard allowed to idle. What was there is saved before anything changes.
# Two root processes stay behind: one waits for the wake key, the other puts everything back if the first one dies.
# The record is in /run on purpose. A reboot resets these settings in the kernel and clears the record with them.
# Only bl_power is used for the screen: systemd saves the brightness at shutdown, so a dark brightness could stick.

SLEEP_DIR = "/run/aiov2_ctl"
SLEEP_POWER_KEY = "axp20x-pek"
SLEEP_USB = "/sys/bus/usb/devices"
SLEEP_KEYBOARD = ("1eaf", "0024", "uConsole")     # the stock firmware; anything else is left alone
SLEEP_POLL = 2.0                                  # seconds between checks that the record is still ours
SLEEP_USAGE = "Usage: aiov2_ctl --light-sleep [status|on|off]"
SLEEP_EVENT = struct.Struct("llHHi")              # struct input_event
SLEEP_EV_KEY = 1
SLEEP_GRAB = 0x40044590                           # EVIOCGRAB
SLEEP_PATHS = re.compile(
    r"/sys/class/backlight/[^/]+/bl_power"
    r"|/sys/devices/system/cpu/cpufreq/policy\d+/scaling_(governor|min_freq|max_freq|setspeed)"
    r"|/sys/bus/usb/devices/[\d.-]+/power/(control|autosuspend_delay_ms)")

SleepWriter = Callable[[str, str], None]
SleepResult = tuple[int, list[str]]


def sleep_keyboard(root: str | Path = "") -> str | None:
    """The USB name of the built-in keyboard, only when exactly one device matches in full."""
    found = [name for name in _pt_listdir(root, SLEEP_USB)
             if tuple(_pt_text(root, f"{SLEEP_USB}/{name}/{key}")
                      for key in ("idVendor", "idProduct", "product")) == SLEEP_KEYBOARD]
    return found[0] if len(found) == 1 else None


def sleep_inputs(root: str | Path = "") -> tuple[list[str], list[str]]:
    """(power key devices, keyboards) as /dev/input paths."""
    power, keyboards = [], []
    base = "/sys/class/input"
    for name in _pt_listdir(root, base):
        if not re.fullmatch(r"event\d+", name):
            continue
        if _pt_text(root, f"{base}/{name}/device/name") == SLEEP_POWER_KEY:
            power.append(f"/dev/input/{name}")
            continue
        try:
            keys = int((_pt_text(root, f"{base}/{name}/device/capabilities/key") or "0").split()[-1], 16)
        except (ValueError, IndexError):
            continue
        if keys & (1 << 28):                      # KEY_ENTER: a keyboard, not a lid or a headphone socket
            keyboards.append(f"/dev/input/{name}")
    return power, keyboards


def sleep_grab(fd: int) -> None:
    """Keep the wake press to ourselves, so the desktop does not also take it as "shut down"."""
    fcntl.ioctl(fd, SLEEP_GRAB, 1)


def sleep_open_wake(root: str | Path = "", grab: Callable[[int], None] = sleep_grab) -> tuple[list[int], bool]:
    """(open devices to wait on, True when it is the power key). Any keyboard is the fallback."""
    power, keyboards = sleep_inputs(root)
    for paths, is_power in ((power, True), (keyboards, False)):
        opened = []
        for path in paths:
            try:
                fd = os.open(_pt_path(root, path), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                if is_power:
                    grab(fd)
            except OSError:
                os.close(fd)                      # somebody else holds it, so the press would never reach us
                continue
            opened.append(fd)
        if opened:
            return opened, is_power
    return [], False


def sleep_plan(root: str | Path = "", keyboard: bool = False) -> tuple[list[dict[str, str]], list[str]]:
    """(changes in the order they are made, notes). Reads only. A setting that cannot be read is not changed."""
    changes: list[dict[str, str]] = []
    notes = []

    def add(path: str, value: str) -> bool:
        was = _pt_text(root, path)
        if not was:
            return False
        if was != value:
            changes.append({"path": path, "was": was, "set": value})
        return True

    slowed = False
    for policy in _pt_listdir(root, PT_CPUFREQ):
        base = f"{PT_CPUFREQ}/{policy}"
        lowest = _pt_int(root, f"{base}/cpuinfo_min_freq")
        if not re.fullmatch(r"policy\d+", policy) or lowest is None:
            continue
        # userspace keeps its own speed, which is lost when the governor changes.
        speed = _pt_text(root, f"{base}/scaling_setspeed")
        if _pt_text(root, f"{base}/scaling_governor") == "userspace" and (speed or "").isdigit():
            changes.append({"path": f"{base}/scaling_setspeed", "was": speed, "set": str(lowest)})
        ok = add(f"{base}/scaling_min_freq", str(lowest))
        if "powersave" in (_pt_text(root, f"{base}/scaling_available_governors") or "").split():
            ok = add(f"{base}/scaling_governor", "powersave") and ok
        else:
            ok = add(f"{base}/scaling_max_freq", str(lowest)) and ok
        slowed = slowed or ok
    if not slowed:
        notes.append("Left alone: the processor speed cannot be set on this unit.")

    name = sleep_keyboard(root)
    if name is None:
        notes.append("Left alone: the keyboard was not recognised.")
    elif not keyboard:
        notes.append("Left alone: the keyboard, because the power key cannot be used to wake up.")
    else:
        # The kernel's own idle power saving. It never unplugs the keyboard, and skips one that cannot do it.
        power = f"{SLEEP_USB}/{name}/power"
        if _pt_text(root, f"{power}/control") and _pt_text(root, f"{power}/autosuspend_delay_ms"):
            add(f"{power}/autosuspend_delay_ms", "0")
            add(f"{power}/control", "auto")
        else:
            notes.append("Left alone: the keyboard has no power setting.")

    for light in _pt_listdir(root, PT_BACKLIGHT):
        path = f"{PT_BACKLIGHT}/{light}/bl_power"
        if _pt_text(root, path) is not None:
            # Always comes back lit, even if something else had already turned it off.
            changes.append({"path": path, "was": "0", "set": "4"})
    return changes, notes


def _sleep_record_path(run_dir: str | Path) -> Path:
    return Path(run_dir) / "light_sleep.json"


def read_sleep_record(run_dir: str | Path = SLEEP_DIR) -> dict[str, Any] | None:
    """The saved state, None when there is none. A damaged one is {'damaged': True}."""
    try:
        record = json.loads(_sleep_record_path(run_dir).read_text(encoding="utf-8"))
        for change in record["changes"]:
            if not SLEEP_PATHS.fullmatch(change["path"]) or not re.fullmatch(r"[\w-]+", change["was"]):
                raise ValueError("not a light sleep change")
        return record
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {"damaged": True}


class _SleepLock:
    """A lock file next to the record. `wait` seconds to get it, then `held` says whether it was."""

    def __init__(self, run_dir: str | Path, name: str, wait: float) -> None:
        self.path, self.wait, self.held, self.fd = Path(run_dir) / name, wait, False, -1

    def __enter__(self) -> "_SleepLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
        until = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.held = True
                return self
            except OSError:
                if time.monotonic() >= until:
                    return self
                time.sleep(0.05)

    def __exit__(self, *_exc: object) -> None:
        os.close(self.fd)


def sleep_watched(run_dir: str | Path = SLEEP_DIR) -> bool:
    """True while something is waiting for the wake key."""
    try:
        fd = os.open(Path(run_dir) / "light_sleep.watch", os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def sleep_enter(root: str | Path = "", run_dir: str | Path = SLEEP_DIR, keyboard: bool = False,
                writer: SleepWriter = _pt_write) -> tuple[int, list[str], str]:
    """Save the state, then change it. (code, lines, token). The caller must already be able to wake it."""
    from .install import _atomic_write
    with _SleepLock(run_dir, "light_sleep.lock", 10) as lock:
        if not lock.held:
            return 1, ["Another light sleep command is still running. Nothing was changed."], ""
        if read_sleep_record(run_dir) is not None:
            return 1, ["A light sleep is already saved. Nothing was changed."], ""
        changes, notes = sleep_plan(root, keyboard)
        if not any(c["path"].endswith("/bl_power") for c in changes):
            return 1, ["The screen cannot be turned off on this unit. Nothing was changed."], ""
        token = f"{os.getpid()}-{time.monotonic_ns()}"
        try:
            _atomic_write(_sleep_record_path(run_dir),
                          json.dumps({"token": token, "time": round(time.time()), "changes": changes}),
                          mode=0o644, strict_sync=True)
        except OSError as e:
            return 1, [f"The current settings could not be saved ({e.strerror or e}). Nothing was changed."], ""
        problem = False
        for change in changes:
            try:
                writer(str(_pt_path(root, change["path"])), change["set"])
            except OSError as e:
                notes.append(f"Problem: could not set {change['path']}: {e.strerror or e}")
                problem = problem or change["path"].endswith("/bl_power")
    if problem:
        code, lines = sleep_leave(root, run_dir, writer)
        return 1, [*notes, "The screen did not turn off, so I stopped.", *lines], ""
    return 0, ["Light sleep is on.", *notes], token


def _sleep_defaults(root: str | Path) -> list[dict[str, str]]:
    """What to put back when the record is damaged: a lit screen and the processor's full range."""
    changes = [{"path": f"{PT_BACKLIGHT}/{light}/bl_power", "was": "0"} for light in _pt_listdir(root, PT_BACKLIGHT)]
    for policy in _pt_listdir(root, PT_CPUFREQ):
        base = f"{PT_CPUFREQ}/{policy}"
        highest = _pt_text(root, f"{base}/cpuinfo_max_freq")
        if highest:
            changes.append({"path": f"{base}/scaling_max_freq", "was": highest})
        if _pt_text(root, f"{base}/scaling_governor") == "powersave":
            have = (_pt_text(root, f"{base}/scaling_available_governors") or "").split()
            better = next((g for g in ("ondemand", "schedutil", "performance") if g in have), None)
            if better:
                changes.append({"path": f"{base}/scaling_governor", "was": better})
    name = sleep_keyboard(root)
    if name:
        changes.append({"path": f"{SLEEP_USB}/{name}/power/control", "was": "on"})
    return changes


def _sleep_restore_order(path: str) -> int:
    """Light first. The speed limits go back before the governor, and a fixed speed only works after it."""
    return next(i for i, word in enumerate(("/bl_power", "/power/", "_max_freq", "_min_freq", "_governor",
                                            "_setspeed")) if word in path)


def sleep_leave(root: str | Path = "", run_dir: str | Path = SLEEP_DIR, writer: SleepWriter = _pt_write,
                token: str | None = None) -> SleepResult:
    """Put back what was saved. Safe to repeat. The record is kept until every setting is back.
    `token` limits it to one sleep, so a late guard cannot end a newer one."""
    with _SleepLock(run_dir, "light_sleep.lock", 10) as lock:
        if not lock.held:
            return 1, ["Another light sleep command is still running. Try again."]
        record = read_sleep_record(run_dir)
        if record is None or (token is not None and record.get("token") not in (token, None)):
            return 0, ["Light sleep is off. There was nothing to put back."]
        damaged = record.get("damaged") is True
        changes = _sleep_defaults(root) if damaged else record["changes"]
        problems = []
        for change in sorted(changes, key=lambda c: _sleep_restore_order(c["path"])):
            path = change["path"]
            target = _pt_path(root, path)
            if "/usb/" in path and path.split("/")[5] != sleep_keyboard(root):
                continue                          # unplugged, or a different device has its place now
            if not target.exists():
                continue
            try:
                writer(str(target), change["was"])
            except OSError as e:
                problems.append(f"Problem: could not put back {path}: {e.strerror or e}")
        if problems:
            return 1, [*problems, "Not everything is back yet. Run: sudo aiov2_ctl --light-sleep off"]
        try:
            _sleep_record_path(run_dir).unlink(missing_ok=True)
        except OSError as e:
            return 1, [f"Everything is back, but the saved record could not be removed: {e.strerror or e}"]
    if damaged:
        return 0, ["Light sleep is off. The saved settings were damaged, so I used normal ones."]
    return 0, ["Light sleep is off. Everything is back as it was."]


def sleep_wait(fds: Sequence[int], token: str, run_dir: str | Path = SLEEP_DIR, poll: float = SLEEP_POLL) -> None:
    """Return on a key press, when a device goes away, or when another command has already ended this sleep."""
    while (read_sleep_record(run_dir) or {}).get("token") == token:
        ready, _, _ = select.select(list(fds), [], [], poll)
        for fd in ready:
            try:
                data = os.read(fd, SLEEP_EVENT.size * 64)
            except BlockingIOError:
                continue
            except OSError:
                return
            if not data:
                return
            for at in range(0, len(data) - SLEEP_EVENT.size + 1, SLEEP_EVENT.size):
                _, _, kind, _, value = SLEEP_EVENT.unpack_from(data, at)
                if kind == SLEEP_EV_KEY and value == 1:
                    return


def _sleep_leave_retry(root: str | Path, run_dir: str | Path, token: str | None = None) -> None:
    for _ in range(5):
        try:
            if sleep_leave(root, run_dir, token=token)[0] == 0:
                return
        except Exception:
            pass
        time.sleep(1)


def _sleep_guard(root: str | Path, run_dir: str | Path, reply: int, grab: Callable[[int], None],
                 poll: float) -> None:
    """The background half of `on`: hold the watch lock, start the worker, and clean up however it ends."""
    def answer(code: int, lines: list[str]) -> None:
        try:
            os.write(reply, json.dumps([code, lines]).encode())
        except OSError:
            pass

    def stop(_signum: int, _frame: object) -> None:
        raise SystemExit

    with _SleepLock(run_dir, "light_sleep.watch", poll + 3) as watch:
        if not watch.held:
            answer(0, ["Light sleep is already on."])
            return
        if read_sleep_record(run_dir) is not None:
            # We hold the watch, so whoever saved this is gone.
            code, lines = sleep_leave(root, run_dir)
            if code:
                answer(code, lines)
                return
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, stop)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            worker = os.fork()
            if worker == 0:
                token = ""
                try:
                    fds, is_power = sleep_open_wake(root, grab)
                    if not fds:
                        answer(1, ["No key was found that could wake the screen. Nothing was changed."])
                        return
                    code, lines, token = sleep_enter(root, run_dir, keyboard=is_power)
                    if code == 0:
                        lines.insert(1, "Press the power key briefly to wake up." if is_power else
                                     "The power key was not found, so press any key on a keyboard to wake up.")
                    answer(code, lines)
                    os.close(reply)
                    if code == 0:
                        sleep_wait(fds, token, run_dir, poll)
                finally:
                    # Ignore a second signal now: stopping halfway is what this is here to prevent.
                    for number in (signal.SIGTERM, signal.SIGINT):
                        signal.signal(number, signal.SIG_IGN)
                    if token:
                        _sleep_leave_retry(root, run_dir, token)
                    os._exit(0)
            os.close(reply)
            os.waitpid(worker, 0)
        finally:
            for number in (signal.SIGTERM, signal.SIGINT):
                signal.signal(number, signal.SIG_IGN)
            # While the watch is held no newer sleep can exist, so this is always ours to end.
            _sleep_leave_retry(root, run_dir)


def sleep_start(root: str | Path = "", run_dir: str | Path = SLEEP_DIR,
                grab: Callable[[int], None] = sleep_grab, poll: float = SLEEP_POLL) -> SleepResult:
    """Enter the light sleep and return, leaving the guard behind to wake it."""
    if read_sleep_record(run_dir) is not None and sleep_watched(run_dir):
        return 0, ["Light sleep is already on."]
    sys.stdout.flush()
    sys.stderr.flush()
    heard, reply = os.pipe()
    guard = os.fork()
    if guard == 0:
        try:
            os.close(heard)
            os.setsid()
            # sudo and the app wait for these to close.
            null = os.open(os.devnull, os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(null, fd)
            _sleep_guard(root, run_dir, reply, grab, poll)
        finally:
            os._exit(0)
    os.close(reply)
    with os.fdopen(heard, "rb") as pipe:
        raw = pipe.read()
    try:
        code, lines = json.loads(raw)
        return code, lines
    except (ValueError, TypeError):
        return 1, ["Light sleep did not start. Run: sudo aiov2_ctl --light-sleep off"]


def sleep_status(root: str | Path = "", run_dir: str | Path = SLEEP_DIR) -> list[str]:
    record = read_sleep_record(run_dir)
    if record is None:
        lines = ["Light sleep: off"]
    elif sleep_watched(run_dir):
        lines = ["Light sleep: on"]
    else:
        lines = ["Light sleep: stopped halfway. Put everything back with: sudo aiov2_ctl --light-sleep off"]
    power, _ = sleep_inputs(root)
    known = sleep_keyboard(root) is not None
    lines.append("Power key: " + ("found" if power else "not found, any keyboard key wakes the screen"))
    lines.append("Keyboard: " + ("recognised" if known else "not recognised") + (
        ", saves power during the sleep" if known and power else ", left alone"))
    return lines


def light_sleep_command(args: Sequence[str], euid: int | None = None, root: str | Path = "",
                        run_dir: str | Path = SLEEP_DIR,
                        start: Callable[..., SleepResult] = sleep_start,
                        leave: Callable[..., SleepResult] = sleep_leave) -> int:
    what = args[0].lower() if args else "status"
    if what not in ("status", "on", "off") or len(args) > 1:
        print(SLEEP_USAGE)
        return 1
    if what == "status":
        print("\n".join(sleep_status(root, run_dir)))
        return 0
    if (os.geteuid() if euid is None else euid) != 0:
        print("This command requires sudo.")
        print(f"Run: sudo aiov2_ctl --light-sleep {what}")
        return 1
    code, lines = (start if what == "on" else leave)(root, run_dir)
    print("\n".join(lines))
    return code
