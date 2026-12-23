import os
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication

from ops_gui import data, device_check as dc, kit_test as kt


def make(root, route, vendor="1234", product="5678", interfaces=(), **fields):
    """A USB device in a pretend /sys."""
    home = root / "bus/usb/devices" / route
    home.mkdir(parents=True)
    for name, value in {"idVendor": vendor, "idProduct": product, "speed": "480", "removable": "removable", **fields}.items():
        (home / name).write_text(f"{value}\n")
    for number, (cls, sub, proto) in enumerate(interfaces):
        part = home / f"{route}:1.{number}"
        part.mkdir()
        for name, value in zip(("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol"), (cls, sub, proto)):
            (part / name).write_text(value)
    return home


DISK, KEYS, SOUND = ("08", "06", "50"), ("03", "01", "01"), ("01", "01", "00")
SOCKETS = {"edge_glow_usb": {"usb-a": "1-1.2", "usb-c": "1-2"}}


def test_each_kind_has_a_test_and_each_step_is_its_own():
    keys = [check.key for name in kt.DEVICES for check in kt.GROUPS[name][2]]
    assert len(keys) == len(set(keys))
    assert not any(check.rail for name in kt.DEVICES for check in kt.GROUPS[name][2])          # they switch nothing
    assert {dc.group_of(kind) for kind in (*dc.OWN, *dc.OTHERS)} == set(kt.DEVICES)
    assert "u2014" not in ascii(kt.GROUPS)


def test_only_what_is_on_the_sockets_counts_as_plugged_in(tmp_path):
    make(tmp_path, "1-1.1", interfaces=[KEYS])                          # the uConsole's own keyboard, on no socket
    make(tmp_path, "1-1.2", interfaces=[DISK])
    make(tmp_path, "1-9", "0483", "5740", [("02", "02", "01")])         # a Flipper is a Flipper wherever it is
    assert dc.plugged(SOCKETS, tmp_path) == {"storage", "flipper"}
    assert dc.plugged({}, tmp_path) == {"flipper"}


def test_what_is_on_a_hub_is_what_they_plugged_in(tmp_path):
    make(tmp_path, "1-2", interfaces=[("09", "00", "00")])
    make(tmp_path, "1-2.1", interfaces=[DISK])
    make(tmp_path, "1-2.4", interfaces=[KEYS])
    assert dc.in_sockets(SOCKETS, tmp_path) == {"1-2.1": "storage", "1-2.4": "keyboard"}


def test_nothing_plugged_in_is_said_once(monkeypatch):
    monkeypatch.setattr(dc, "is_there", lambda win, group: False)
    assert len(kt.checks_for(SimpleNamespace(names=()), "FLIPPER")) == 1
    monkeypatch.setattr(dc, "routes_of", lambda kind, root="/sys": [])
    assert dc.on_usb("flipper")() == ("skip", "no Flipper is plugged in")
    monkeypatch.setattr(dc, "is_there", lambda win, group: True)
    assert len(kt.checks_for(SimpleNamespace(names=()), "FLIPPER")) == 9


def test_the_flipper_says_how_it_is_and_never_its_name(monkeypatch):
    from ops_agent import flipper
    status = {"mode": "cli", "device": {"firmware_version": "1.4.3", "hardware_name": "Rosebud"},
              "battery": {"charge.level": "81"}, "sd_card": "present"}
    monkeypatch.setattr(flipper, "get_status", lambda: status)
    assert dc.flipper_talk() == ("pass", "firmware 1.4.3, battery 81%, SD card in")
    assert dc.flipper_board()[0] == "skip"
    monkeypatch.setattr(flipper, "get_status", lambda: {})
    assert dc.flipper_talk()[0] == "fail"


def test_the_flipper_clock_and_listen(monkeypatch):
    monkeypatch.setattr(dc, "run", lambda argv, timeout=20: (0, "Flipper clock: 2026-12-23 01:00:05\nThis computer: 2026-12-23 01:00:00\n"))
    assert dc.flipper_clock() == ("pass", "Flipper clock is 5 s ahead of this computer")
    monkeypatch.setattr(dc, "run", lambda argv, timeout=20: (127, ""))
    assert dc.flipper_clock()[0] == "fail" and dc.flipper_listen()[0] == "fail"
    seen = []
    monkeypatch.setattr(dc, "run", lambda argv, timeout=20: seen.append(argv) or (
        0, "Princeton 24bit\nKey:0x00AABBCC\nPackets received 2\nListened on 433920000 Hz for 5 s. Receive only: nothing was sent.\n"))
    state, words = dc.flipper_listen()
    assert state == "pass" and "2 packets" in words and "AABB" not in words
    assert seen[0][:4] == ["aiov2_ctl", "--flipper", "listen", "subghz"]


def overlay(clock=lambda: 0.0, since=0.0, **win):
    held = {"settings": SOCKETS, **win}
    return SimpleNamespace(win=SimpleNamespace(**held), clock=clock, since=since, demo={})


def test_a_phone_is_waited_for_and_then_it_is_a_skip(monkeypatch):
    row = {}
    monkeypatch.setattr(dc, "tether", lambda kind, root="/sys": row or None)
    look = dc.look_tether("iphone")
    assert look(overlay()) is None
    assert look(overlay(clock=lambda: dc.WAIT + 1.0))[0] == "skip"
    row.update(state="joining", mode="iPhone USB")
    assert look(overlay(clock=lambda: dc.WAIT + 1.0))[0] == "fail"
    row.update(state="linked", name="eth1", address="172.20.10.2")
    state, words = look(overlay())
    assert state == "pass" and "172" not in words and "eth1" not in words


def test_the_phone_answers_over_its_own_cable(monkeypatch):
    monkeypatch.setattr(dc, "tether", lambda kind, root="/sys": {"state": "linked", "name": "eth1"})
    asked = []

    def run(argv, timeout=20):
        asked.append(argv)
        return (0, "default via 172.20.10.1 proto dhcp") if argv[0] == "ip" else (
            0, "rtt min/avg/max/mdev = 1.1/2.6/3.0/0.4 ms")
    monkeypatch.setattr(dc, "run", run)
    assert dc.tether_answer("iphone")() == ("pass", "the phone answered in 3 ms")
    assert asked[1][-3:] == ["-I", "eth1", "172.20.10.1"]


def test_a_bluetooth_link_is_read_and_never_made(monkeypatch):
    from ops_agent import phone_link
    ran = []

    def runner(argv, **more):
        ran.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(phone_link.Net.__init__, "__defaults__", (runner,))
    assert dc.bluetooth_link("iphone")()[0] == "skip"
    assert not any("up" in argv or "pair" in argv for argv in ran)


def test_a_drive_a_port_and_a_quiet_microphone(tmp_path):
    home = make(tmp_path, "1-1.2", interfaces=[DISK])
    assert dc.storage_line("1-1.2", tmp_path) == ("skip", "no card or disk is in it")
    disk = home / "1-1.2:1.0/block/sda"
    (disk / "sda1").mkdir(parents=True)
    (disk / "sda1/partition").write_text("1")
    (disk / "size").write_text("62500000")
    (disk / "ro").write_text("1")
    (tmp_path / "class/block").mkdir(parents=True)
    os.symlink(disk, tmp_path / "class/block/sda")
    assert dc.storage_line("1-1.2", tmp_path) == ("pass", "32 GB, 1 partition, write protected")
    tty = home / "1-1.2:1.0/tty/ttyACM0"
    tty.mkdir(parents=True)
    (tmp_path / "class/tty").mkdir()
    os.symlink(tty, tmp_path / "class/tty/ttyACM0")
    assert dc.serial_line("1-1.2", tmp_path, tmp_path)[0] == "fail"
    (tmp_path / "ttyACM0").write_text("")
    assert dc.serial_line("1-1.2", tmp_path, tmp_path) == ("pass", "its port is ready")
    card = home / "1-1.2:1.0/sound/card2"
    card.mkdir(parents=True)
    (tmp_path / "class/sound").mkdir()
    os.symlink(card, tmp_path / "class/sound/card2")
    say = lambda raw, code=0: lambda *a, **k: SimpleNamespace(returncode=code, stdout=raw)      # noqa: E731
    assert dc.sound_line("1-1.2", "microphone", tmp_path, say(b"\0" * 32000))[0] == "fail"
    assert dc.sound_line("1-1.2", "microphone", tmp_path, say(b"\0\x40" * 16000)) == (
        "pass", "its microphone hears sound, loudest 50%")
    assert dc.sound_line("1-1.2", "headset", tmp_path, say(b"", 1))[0] == "skip"
    assert dc.sound_line("1-1.2", "speaker", tmp_path)[0] == "pass"


def test_a_press_is_told_by_its_reports(monkeypatch):
    count = {"n": 40}
    monkeypatch.setattr(dc, "others", lambda win, root="/sys": {"1-1.2": "gamepad"})
    monkeypatch.setattr(dc, "_read", lambda path: str(count["n"]))
    held = overlay()
    assert dc.look_press(held) is None and dc.look_press(held) is None
    count["n"] = 44
    assert dc.look_press(held) == ("pass", "Gamepad: it sent what you did")
    late = overlay(clock=lambda: dc.WAIT + 1.0)
    assert dc.look_press(late) == ("skip", "nothing was pressed or moved")


# ---- the offer

class Notes:
    def __init__(self, shows=True):
        self.shows, self.offers, self.taken = shows, [], []

    def offer(self, source, title, body, actions, level="info", key=None):
        if self.shows:
            self.offers.append((title, dict(actions)))
        return self.shows

    def withdraw(self, key):
        self.taken.append(key)


@pytest.fixture
def offers(monkeypatch):
    from PyQt6.QtWidgets import QWidget
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.settings, win.notifier, win.tour_overlay, win.rail_busy = {}, Notes(), None, False
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    kinds, saved, started = set(), [], []
    monkeypatch.setattr(dc, "plugged", lambda settings, root="/sys": set(kinds))
    monkeypatch.setattr(data, "save_settings", lambda values, path=None: saved.append(dict(values)) or True)
    monkeypatch.setattr(kt, "start", lambda win, group: started.append(group))
    made = dc.build_offers(win)
    made.timer.stop()
    yield SimpleNamespace(win=win, kinds=kinds, look=made.look, saved=saved, started=started, notes=win.notifier, app=app)
    win.deleteLater()
    app.processEvents()


def test_a_new_kind_is_offered_once_it_has_settled_and_only_once(offers):
    offers.win.settings["theme"] = "dark"
    offers.kinds.add("flipper")
    offers.look()
    assert not offers.notes.offers
    offers.look()
    offers.look()
    (title, actions), = offers.notes.offers
    assert title == "New here: Flipper"
    actions["Test it"]()
    offers.app.processEvents()
    assert offers.started == ["FLIPPER"]
    assert offers.saved == [{"theme": "dark", dc.SETTING: ["flipper"]}]                # the rest of the settings are kept
    offers.look()
    offers.look()
    assert len(offers.notes.offers) == 1


def test_not_now_is_remembered_and_starts_nothing(offers):
    offers.kinds.add("storage")
    offers.look()
    offers.look()
    offers.notes.offers[0][1]["Not now"]()
    offers.app.processEvents()
    assert not offers.started and offers.win.settings[dc.SETTING] == ["storage"]


def test_unplugging_takes_the_offer_away_and_it_may_come_back(offers):
    offers.kinds.add("iphone")
    offers.look()
    offers.look()
    offers.kinds.clear()
    offers.look()
    assert offers.notes.taken == [dc.KEY] and not offers.saved
    offers.kinds.add("iphone")
    offers.look()
    offers.look()
    assert len(offers.notes.offers) == 2


def test_no_offer_during_a_test_or_when_notices_are_off(offers):
    offers.kinds.add("android")
    offers.win.tour_overlay = object()
    offers.look()
    offers.look()
    assert not offers.notes.offers
    offers.win.tour_overlay = None
    offers.notes.shows = False
    offers.look()
    offers.notes.shows = True
    offers.look()
    assert len(offers.notes.offers) == 1


def test_an_offer_steps_aside_for_a_test_and_comes_back(offers):
    offers.kinds.add("microphone")
    offers.look()
    offers.look()
    offers.win.tour_overlay = object()
    offers.look()
    offers.look()
    assert offers.notes.taken == [dc.KEY] and len(offers.notes.offers) == 1 and not offers.saved
    offers.win.tour_overlay = None
    offers.look()
    assert len(offers.notes.offers) == 2


def test_sockets_are_read_closely_only_after_a_change(offers, monkeypatch):
    calls = []
    monkeypatch.setattr(dc, "plugged", lambda settings, root="/sys": calls.append(1) or set())
    names = [[SimpleNamespace(name="1-1")]]
    monkeypatch.setattr(dc, "_below", lambda folder: names[0])
    for _ in range(12):
        offers.look()
    assert len(calls) == dc.SETTLED
    names[0] = names[0] + [SimpleNamespace(name="1-1.2")]
    offers.look()
    assert len(calls) == dc.SETTLED + 1
