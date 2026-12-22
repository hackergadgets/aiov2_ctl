"""Light sleep (#547). Every file is a fake in a temporary folder: the real /sys is never written."""
import errno
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import aiov2_ctl as a

CPU = "sys/devices/system/cpu/cpufreq"
LIGHT = "sys/class/backlight/backlight@0/bl_power"
KEYS = "sys/bus/usb/devices/1-1.1"


def put(root, path, text):
    target = Path(root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text + "\n")


@pytest.fixture
def kit(tmp_path):
    root = tmp_path / "root"
    for policy, low in (("policy0", "600000"), ("policy4", "700000")):
        for key, value in {"scaling_governor": "ondemand", "scaling_min_freq": "1000000",
                           "scaling_max_freq": "1800000", "cpuinfo_min_freq": low, "cpuinfo_max_freq": "2400000",
                           "scaling_available_governors": "ondemand powersave performance",
                           "scaling_setspeed": "<unsupported>"}.items():
            put(root, f"{CPU}/{policy}/{key}", value)
    put(root, LIGHT, "0")
    put(root, "sys/class/backlight/backlight@0/brightness", "5")
    for key, value in {"idVendor": "1eaf", "idProduct": "0024", "product": "uConsole", "power/control": "on",
                       "power/autosuspend_delay_ms": "2000"}.items():
        put(root, f"{KEYS}/{key}", value)
    put(root, "sys/class/input/event0/device/name", "axp20x-pek")
    put(root, "sys/class/input/event1/device/name", "uConsole Keyboard")
    put(root, "sys/class/input/event1/device/capabilities/key",
        "1000000000007 ff9f207ac14057ff febeffdfffefffff fffffffffffffffe")
    (root / "dev/input").mkdir(parents=True)
    for name in ("event0", "event1"):
        os.mkfifo(root / "dev/input" / name)
    return root


def snapshot(root):
    return {str(p.relative_to(root)): p.read_text().strip() for p in root.joinpath("sys").rglob("*") if p.is_file()}


def value(root, path):
    return (Path(root) / path).read_text().strip()


def test_enter_and_leave_put_back_exactly_what_was_there(kit, tmp_path):
    before = snapshot(kit)
    code, lines, token = a.sleep_enter(kit, tmp_path / "run", keyboard=True)
    assert (code, bool(token)) == (0, True), lines
    assert value(kit, LIGHT) == "4"
    assert value(kit, f"{CPU}/policy0/scaling_governor") == "powersave"
    assert value(kit, f"{CPU}/policy4/scaling_min_freq") == "700000"
    assert value(kit, f"{KEYS}/power/control") == "auto"
    assert value(kit, "sys/class/backlight/backlight@0/brightness") == "5"
    assert a.sleep_leave(kit, tmp_path / "run")[0] == 0
    assert snapshot(kit) == before
    code, lines = a.sleep_leave(kit, tmp_path / "run")           # twice is safe
    assert code == 0 and "nothing to put back" in lines[0] and snapshot(kit) == before


def test_entering_twice_keeps_the_first_record(kit, tmp_path):
    before = snapshot(kit)
    a.sleep_enter(kit, tmp_path / "run", keyboard=True)
    saved = (tmp_path / "run/light_sleep.json").read_text()
    code, lines, _ = a.sleep_enter(kit, tmp_path / "run", keyboard=True)
    assert code == 1 and "already" in lines[0]
    assert (tmp_path / "run/light_sleep.json").read_text() == saved
    a.sleep_leave(kit, tmp_path / "run")
    assert snapshot(kit) == before


@pytest.mark.parametrize("after", range(0, 7))
def test_a_crash_at_any_write_can_be_undone(kit, tmp_path, after):
    before, made = snapshot(kit), []

    def writer(path, text):
        assert (tmp_path / "run/light_sleep.json").exists()      # saved before anything changes
        if len(made) == after:
            raise KeyboardInterrupt
        made.append(path)
        Path(path).write_text(text)

    with pytest.raises(KeyboardInterrupt):
        a.sleep_enter(kit, tmp_path / "run", keyboard=True, writer=writer)
    assert "halfway" in a.sleep_status(kit, tmp_path / "run")[0]
    assert a.sleep_leave(kit, tmp_path / "run")[0] == 0
    assert snapshot(kit) == before


def test_nothing_changes_when_the_state_cannot_be_saved(kit, tmp_path, monkeypatch):
    before = snapshot(kit)

    def full(*_a, **_k):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(a, "_atomic_write", full)
    assert a.sleep_enter(kit, tmp_path / "run")[0] == 1
    assert snapshot(kit) == before


def test_a_failed_restore_keeps_the_record_so_off_can_finish(kit, tmp_path):
    before = snapshot(kit)
    a.sleep_enter(kit, tmp_path / "run", keyboard=True)

    def writer(path, text):
        if path.endswith("scaling_governor"):
            raise OSError(errno.EBUSY, "busy")
        Path(path).write_text(text)
    code, lines = a.sleep_leave(kit, tmp_path / "run", writer)
    assert code == 1 and "--light-sleep off" in lines[-1]
    assert value(kit, LIGHT) == "0"                              # the screen never waits for the rest
    assert a.sleep_leave(kit, tmp_path / "run")[0] == 0 and snapshot(kit) == before


def test_a_screen_that_will_not_go_off_undoes_the_rest(kit, tmp_path):
    before = snapshot(kit)

    def writer(path, text):
        if path.endswith("bl_power") and text == "4":
            raise OSError(errno.EIO, "no")
        Path(path).write_text(text)
    assert a.sleep_enter(kit, tmp_path / "run", writer=writer)[0] == 1
    assert snapshot(kit) == before and a.read_sleep_record(tmp_path / "run") is None


def test_missing_files(tmp_path):
    code, lines, _ = a.sleep_enter(tmp_path / "empty", tmp_path / "run")
    assert code == 1 and "cannot be turned off" in lines[0]
    put(tmp_path / "root", LIGHT, "4")                           # already dark: it must still come back lit
    code, lines, _ = a.sleep_enter(tmp_path / "root", tmp_path / "run", keyboard=True)
    assert code == 0 and "processor speed cannot be set" in " ".join(lines)
    assert a.sleep_leave(tmp_path / "root", tmp_path / "run")[0] == 0
    assert value(tmp_path / "root", LIGHT) == "0"


def test_a_setting_that_vanished_during_the_sleep_does_not_block_the_rest(kit, tmp_path):
    a.sleep_enter(kit, tmp_path / "run", keyboard=True)
    (kit / f"{CPU}/policy4/scaling_governor").unlink()
    assert a.sleep_leave(kit, tmp_path / "run")[0] == 0
    assert not (kit / f"{CPU}/policy4/scaling_governor").exists()
    assert value(kit, f"{CPU}/policy0/scaling_governor") == "ondemand"


def test_no_powersave_governor_lowers_the_limit_instead(kit, tmp_path):
    put(kit, f"{CPU}/policy0/scaling_available_governors", "ondemand")
    before = snapshot(kit)
    a.sleep_enter(kit, tmp_path / "run")
    assert value(kit, f"{CPU}/policy0/scaling_max_freq") == "600000"
    assert value(kit, f"{CPU}/policy0/scaling_governor") == "ondemand"
    a.sleep_leave(kit, tmp_path / "run")
    assert snapshot(kit) == before


def test_a_fixed_speed_comes_back_after_its_governor(kit, tmp_path):
    put(kit, f"{CPU}/policy0/scaling_governor", "userspace")
    put(kit, f"{CPU}/policy0/scaling_setspeed", "1500000")
    before, wrote = snapshot(kit), []
    a.sleep_enter(kit, tmp_path / "run")
    a.sleep_leave(kit, tmp_path / "run", lambda p, t: (wrote.append(p), Path(p).write_text(t)))
    assert snapshot(kit) == before
    assert wrote[0].endswith("bl_power") and wrote[-1].endswith("scaling_setspeed")


@pytest.mark.parametrize("key,text", [("idVendor", "feed"), ("idProduct", "0025"), ("product", "Maple")])
def test_an_unknown_keyboard_is_left_alone(kit, tmp_path, key, text):
    put(kit, f"{KEYS}/{key}", text)
    before = snapshot(kit)
    lines = a.sleep_enter(kit, tmp_path / "run", keyboard=True)[1]
    assert "not recognised" in " ".join(lines)
    assert {k: v for k, v in snapshot(kit).items() if "/usb/" in k} == {k: v for k, v in before.items() if "/usb/" in k}


def test_the_keyboard_is_left_alone_without_the_power_key(kit, tmp_path):
    lines = a.sleep_enter(kit, tmp_path / "run", keyboard=False)[1]
    assert "power key cannot be used" in " ".join(lines)
    assert value(kit, f"{KEYS}/power/control") == "on"


def test_another_device_in_the_keyboards_place_is_not_written(kit, tmp_path):
    a.sleep_enter(kit, tmp_path / "run", keyboard=True)
    put(kit, f"{KEYS}/idVendor", "feed")
    assert a.sleep_leave(kit, tmp_path / "run")[0] == 0
    assert value(kit, f"{KEYS}/power/control") == "auto"


@pytest.mark.parametrize("text", ["", "{", "[]", '{"changes": [{"path": "/etc/passwd", "was": "x"}]}',
                                  '{"changes": [{"path": "/sys/class/backlight/../x/bl_power/", "was": "0"}]}'])
def test_a_damaged_record_still_gives_a_lit_and_quick_uconsole(kit, tmp_path, text):
    a.sleep_enter(kit, tmp_path / "run", keyboard=True)
    (tmp_path / "run/light_sleep.json").write_text(text)
    assert a.sleep_leave(kit, tmp_path / "run")[0] == 0
    assert value(kit, LIGHT) == "0" and value(kit, f"{KEYS}/power/control") == "on"
    assert value(kit, f"{CPU}/policy0/scaling_governor") == "ondemand"
    assert value(kit, f"{CPU}/policy0/scaling_max_freq") == "2400000"
    assert a.read_sleep_record(tmp_path / "run") is None


# ---- the real background processes, with pipes standing in for the input devices

def until(check, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


class Awake:
    """Holds both ends of the fake input devices open and starts a sleep."""

    def __init__(self, kit, run):
        self.kit, self.run, self.before = kit, run, snapshot(kit)
        self.fds = {n: os.open(kit / "dev/input" / n, os.O_RDWR | os.O_NONBLOCK) for n in ("event0", "event1")
                    if (kit / "dev/input" / n).exists()}

    def start(self, grab=lambda fd: None):
        return a.sleep_start(self.kit, self.run, grab=grab, poll=0.1)

    def event(self, name, value, kind=1):
        os.write(self.fds[name], a.SLEEP_EVENT.pack(0, 0, kind, 116, value))

    def back(self):
        return until(lambda: a.read_sleep_record(self.run) is None and not a.sleep_watched(self.run)) \
            and snapshot(self.kit) == self.before

    def workers(self):
        """(guard, worker) process ids: whoever has the watch file open, oldest first."""
        path, found = str(self.run / "light_sleep.watch"), []
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                if any(os.readlink(f"/proc/{pid}/fd/{fd}") == path for fd in os.listdir(f"/proc/{pid}/fd")):
                    found.append(int(pid))
            except OSError:
                continue
        parents = {p: int(Path(f"/proc/{p}/stat").read_text().rsplit(")", 1)[1].split()[1]) for p in found}
        worker = next(p for p in found if parents[p] in found)
        return parents[worker], worker


@pytest.fixture
def awake(kit, tmp_path):
    held = Awake(kit, tmp_path / "run")
    yield held
    a.sleep_leave(kit, held.run)
    assert until(lambda: not a.sleep_watched(held.run))
    for fd in held.fds.values():
        os.close(fd)


def test_the_power_key_wakes_it(awake):
    code, lines = awake.start()
    assert code == 0 and "power key" in lines[1]
    assert a.sleep_status(awake.kit, awake.run)[0] == "Light sleep: on"
    assert value(awake.kit, LIGHT) == "4"
    assert awake.start() == (0, ["Light sleep is already on."])
    awake.event("event1", 1)                                     # the keyboard is not the wake key
    awake.event("event0", 0)                                     # nor is a release, or anything but a key
    awake.event("event0", 1, kind=0)
    time.sleep(0.4)
    assert value(awake.kit, LIGHT) == "4"
    awake.event("event0", 1)
    assert awake.back()


def test_a_caller_that_captures_the_output_is_not_kept_waiting(awake):
    code = ("import aiov2_ctl as a, sys\n"
            "print(a.sleep_start(sys.argv[1], sys.argv[2], grab=lambda fd: None, poll=0.1)[0])")
    done = subprocess.run([sys.executable, "-c", code, str(awake.kit), str(awake.run)], capture_output=True, text=True,
                          timeout=20, cwd=Path(a.__file__).parent)
    assert done.stdout.strip() == "0" and a.sleep_watched(awake.run)
    awake.event("event0", 1)
    assert awake.back()


def test_off_ends_it_and_it_can_start_again(awake):
    awake.start()
    assert a.sleep_leave(awake.kit, awake.run)[0] == 0
    assert snapshot(awake.kit) == awake.before
    code, lines = awake.start()
    assert code == 0 and value(awake.kit, LIGHT) == "4", lines
    awake.event("event0", 1)
    assert awake.back()


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("number", [signal.SIGKILL, signal.SIGTERM])
def test_killing_either_process_never_leaves_it_dark(awake, which, number):
    awake.start()
    os.kill(awake.workers()[which], number)
    if which == 0 and number == signal.SIGKILL:                  # the worker is still there to wake it
        time.sleep(0.3)
        awake.event("event0", 1)
    assert awake.back()


def test_both_killed_is_reported_and_the_next_start_repairs_it_first(awake):
    awake.start()
    both = awake.workers()
    for number in (signal.SIGSTOP, signal.SIGKILL):              # held still first, so neither can tidy up
        for pid in both:
            os.kill(pid, number)
    assert until(lambda: not a.sleep_watched(awake.run))
    assert "halfway" in a.sleep_status(awake.kit, awake.run)[0]
    assert awake.start()[0] == 0
    awake.event("event0", 1)
    assert awake.back()                                          # the first values, not the sleeping ones


def test_without_the_power_key_any_keyboard_wakes_it_and_is_left_alone(awake):
    put(awake.kit, "sys/class/input/event0/device/name", "something else")
    awake.before = snapshot(awake.kit)
    code, lines = awake.start()
    assert code == 0 and "any key" in lines[1]
    assert value(awake.kit, f"{KEYS}/power/control") == "on"
    awake.event("event1", 1)
    assert awake.back()


def test_a_power_key_someone_else_holds_is_not_trusted(awake):
    def taken(_fd):
        raise OSError(errno.EBUSY, "busy")
    code, lines = awake.start(grab=taken)
    assert code == 0 and "any key" in lines[1]
    assert value(awake.kit, f"{KEYS}/power/control") == "on"
    awake.event("event1", 1)
    assert awake.back()


def test_no_way_to_wake_means_no_sleep(kit, tmp_path):
    for name in ("event0", "event1"):
        (kit / "dev/input" / name).unlink()
    before = snapshot(kit)
    code, lines = a.sleep_start(kit, tmp_path / "run", grab=lambda fd: None, poll=0.1)
    assert code == 1 and "No key was found" in lines[0] and snapshot(kit) == before


# ---- the command and the card

def test_the_command(kit, tmp_path, capsys):
    def never(*_a):
        pytest.fail("changed something")
    assert a.light_sleep_command([], root=kit, run_dir=tmp_path / "run") == 0
    out = capsys.readouterr().out
    assert "Light sleep: off" in out and "Power key: found" in out and "Keyboard: recognised" in out
    for what in ("on", "off"):
        assert a.light_sleep_command([what], euid=1000, start=never, leave=never) == 1
        assert f"sudo aiov2_ctl --light-sleep {what}" in capsys.readouterr().out
    for bad in (["now"], ["on", "off"]):
        assert a.light_sleep_command(bad, euid=0, start=never, leave=never) == 1
    assert a.light_sleep_command(["on"], euid=0, start=lambda *_: (0, ["yes"])) == 0
    assert "--light-sleep" in a.HELP_TEXT
    assert "--light-sleep" not in a.build_sudoers("shane")       # not widened


def test_the_settings_card_is_off_and_asks_first(monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QCheckBox, QLabel, QPushButton, QVBoxLayout, QWidget

    from ops_gui import data, settings_sections as ss
    _app = QApplication.instance() or QApplication([])
    holder, flags, ran, texts, made, answers = QWidget(), {}, [], {}, {}, [False, True]
    layout = QVBoxLayout(holder)

    def onoff(changed):
        box = QCheckBox()
        box.clicked.connect(changed)
        made["switch"] = box
        return box

    def button(text):
        made[text] = QPushButton(text)
        return made[text]

    win = SimpleNamespace(set_flag=flags.__setitem__, flag=flags.get, ask=lambda _q: answers.pop(0))
    ss.build_light_sleep(win, texts, layout, onoff, lambda lay, _n, _h, w: lay.addWidget(w),
                         lambda text, *_: QLabel(text), button, lambda key, args, *_a, **_k: ran.append((key, args)))
    assert not made["switch"].isChecked() and not made["Sleep now"].isEnabled() and made["Put back"].isEnabled()
    assert all(made[n].focusPolicy() == Qt.FocusPolicy.StrongFocus for n in ("Sleep now", "Put back"))
    made["switch"].click()
    assert flags == {"light_sleep": True} and made["Sleep now"].isEnabled() and not ran
    made["Sleep now"].click()
    assert not ran                                               # said no
    made["Sleep now"].click()
    made["Put back"].click()
    assert ran == [("light_sleep", ["sudo", "-n", "aiov2_ctl", "--light-sleep", what]) for what in ("on", "off")]
    assert data.SETTINGS_SCHEMA["light_sleep"] == {"kind": "bool"}
    assert "in a terminal" in ss.light_sleep_shown("sudo: a password is required").lower()
    assert ss.light_sleep_shown("Light sleep: off") == "Light sleep: off"


def test_the_record_is_plain_and_readable(kit, tmp_path):
    a.sleep_enter(kit, tmp_path / "run")
    path = tmp_path / "run/light_sleep.json"
    assert path.stat().st_mode & 0o777 == 0o644
    assert set(json.loads(path.read_text())) == {"token", "time", "changes"}
