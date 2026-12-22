"""#534: the SITREP strip on Home. Each light is a pure function; the strip only reads what is already held."""
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ops_agent import sitrep
from ops_gui import home_panel, position, radio_snapshot, sitrep_strip, statusbar


def line(function, key, **facts):
    return function({key: facts})


def test_nothing_known_is_never_green():
    for snapshot in (None, {}, {"power": None, "comms": 3}):
        rows = sitrep.report(snapshot)
        assert [name for name, _, _ in rows] == ["Power", "Comms", "Weather", "Position", "Around"]
        assert {light for _, light, _ in rows} == {"off"}
        assert all(text for _, _, text in rows)


@pytest.mark.parametrize("facts, light, text", [
    ({"pct": 52, "state": "discharging", "hours": 2.67, "time": "2 h 40 min"}, "ok", "52%, about 2 h 40 min left"),
    ({"pct": 52, "state": "discharging", "hours": 30, "time": "over 24 h"}, "ok", "52%, over 24 h left"),
    ({"pct": 52, "state": "discharging"}, "ok", "52%, working out time left"),
    ({"pct": 52, "estimated": True}, "ok", "~52%"),
    ({"pct": 30}, "ok", "30%"), ({"pct": 29}, "look", "29%"), ({"pct": 15}, "look", "15%"), ({"pct": 14}, "now", "14%"),
    ({"pct": 60, "state": "discharging", "hours": 0.9, "time": "55 min"}, "look", "60%, about 55 min left"),
    ({"pct": 60, "state": "discharging", "hours": 0.4, "time": "25 min"}, "now", "60%, about 25 min left"),
    ({"pct": 5, "state": "charging"}, "ok", "5%, charging"),
    ({"pct": 60, "state": "charging", "hours": 1, "time": "1 h"}, "ok", "60%, full in 1 h"),
    ({"pct": True}, "off", "No battery reading"), ({"pct": float("nan")}, "off", "No battery reading"),
])
def test_power(facts, light, text):
    assert line(sitrep.power_line, "power", **facts) == (light, text)


@pytest.mark.parametrize("facts, light, text", [
    ({"board": False}, "off", "No board reading"),
    ({"board": True}, "off", "No LoRa radio found"),
    ({"board": True, "rail": "off"}, "off", "LoRa power is off"),
    ({"board": True, "rail": "on", "silent": True, "connected": True}, "off", "Radio silence is on"),
    ({"board": True, "rail": "on", "mesh": "Meshtastic", "connected": True, "unread": 0}, "ok",
     "Meshtastic on air, 0 unread"),
    ({"board": True, "rail": "on", "mesh": "Meshtastic", "connected": True, "unread": 3}, "look",
     "Meshtastic on air, 3 unread"),
    ({"board": True, "rail": "on", "mesh": "Meshtastic", "connected": True, "unread": 250}, "look",
     "Meshtastic, 99+ unread"),
    ({"board": True, "rail": "on", "mesh": "MeshCore", "connected": True, "unread": None}, "ok", "MeshCore on air"),
    ({"board": True, "rail": "on", "mesh": "Meshtastic", "connected": False}, "look", "Meshtastic not connected"),
    ({"board": True, "rail": "on", "running": True}, "off", "On air, app not connected"),
    ({"board": True, "rail": "on", "installed": False}, "off", "Mesh is not installed"),
    ({"board": True, "rail": "on", "installed": True}, "off", "Not listening"),
])
def test_comms(facts, light, text):
    assert line(sitrep.comms_line, "comms", **facts) == (light, text)


def test_weather_waits_for_something_to_feed_it():
    assert sitrep.weather_line({}) == sitrep.weather_line({"weather": None}) == ("off", "Not watching")
    assert line(sitrep.weather_line, "weather", alert=None, age=60) == ("ok", "No alert in force")
    assert line(sitrep.weather_line, "weather", alert="Yellow wind", severity="Moderate", age=60) == (
        "look", "Yellow wind")
    assert line(sitrep.weather_line, "weather", alert="Red wind", severity="Extreme", age=60) == ("now", "Red wind")
    for age in (None, -5, sitrep.WEATHER_MAX_AGE + 1):
        assert line(sitrep.weather_line, "weather", alert=None, age=age) == ("off", "No recent check")


@pytest.mark.parametrize("facts, light, text", [
    ({"board": False}, "off", "No board reading"), ({"board": True}, "off", "No GPS found"),
    ({"board": True, "rail": "off", "fix": 3}, "off", "GPS power is off"),
    ({"board": True, "rail": "on"}, "look", "No fix yet"),
    ({"board": True, "rail": "on", "installed": False}, "off", "gpsd is not installed"),
    ({"board": True, "rail": "on", "fix": 3, "grid": "IO93gj"}, "ok", "3D fix, IO93gj"),
])
def test_position(facts, light, text):
    assert line(sitrep.position_line, "position", **facts) == (light, text)


@pytest.mark.parametrize("facts, light, text", [
    ({"available": False}, "off", "No Bluetooth scanner"),
    ({"available": True}, "off", "Not looked yet"),
    ({"available": True, "scanning": True}, "off", "Listening"),
    ({"available": True, "scanning": True, "age": 1}, "ok", "No stray trackers"),
    ({"available": True, "age": 185, "away": 1}, "look", "1 away from owner, 3 min ago"),
    ({"available": True, "scanning": True, "age": 1, "away": 2, "following": 1}, "now", "1 moving with you"),
    ({"available": True, "age": 3 * 3600, "following": 1}, "off", "Last look 3 h ago"),
])
def test_around(facts, light, text):
    assert line(sitrep.around_line, "around", **facts) == (light, text)


def test_spoken_says_the_light_in_words():
    words = sitrep.spoken(sitrep.report({"power": {"pct": 9}}))
    assert words.startswith("Power: 9% (wants you now). Comms: No board reading (nothing watching).")


SEPARATED = {"004c": "1219" + "10" + "00" * 24}
WITH_OWNER = {"004c": "120200" + "00"}


def bluetooth(now, rows, mine=(), following=()):
    return SimpleNamespace(feed=None, last_snap={"t": now - 60, "devices": rows},
                           memory=SimpleNamespace(is_mine=lambda addr: addr in mine),
                           travel=SimpleNamespace(tracker_facts=lambda addr: addr in following))


def test_around_counts_only_other_peoples_separated_trackers_from_the_last_look():
    now = 10_000.0
    rows = [{"addr": "stray", "last": now - 61, "mfr_data": SEPARATED},
            {"addr": "mine", "last": now - 61, "mfr_data": SEPARATED},
            {"addr": "passed", "last": now - 900, "mfr_data": SEPARATED},
            {"addr": "kept", "last": now - 61, "mfr_data": WITH_OWNER}]
    win = SimpleNamespace(names=("Bluetooth",), pages={"Bluetooth": bluetooth(now, rows, mine=("mine",))})
    around = sitrep_strip.Around()
    facts = around.facts(win, now)
    assert (facts["away"], facts["following"], facts["age"]) == (1, 0, 60)
    win.pages["Bluetooth"].memory.is_mine = lambda addr: True        # marked as mine after the scan ended
    assert around.facts(win, now)["away"] == 0
    win.names = ()
    assert not around.facts(win, now)["available"]


def test_unread_comes_from_the_engine_and_the_read_mark():
    rows = [{"kind": "text", "from_id": "!a", "packet_id": i, "stamp": i, "summary": "hi"} for i in range(4)]
    engine = SimpleNamespace(chat=rows, lock=threading.Lock())
    assert sitrep_strip.unread_messages(engine, None) == 4
    page = SimpleNamespace(messages=SimpleNamespace(read_mark=("!a", 1, 0, 1)))
    assert sitrep_strip.unread_messages(engine, page) == 2
    assert sitrep_strip.unread_messages(SimpleNamespace(), page) is None


@pytest.fixture
def home(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from tests._settle import close_widget
    app = QApplication.instance() or QApplication([])
    snap = {"rails": {"GPS": "on", "LORA": "off"}, "power": {"capacity": 80, "direction": "discharging"}}
    held = position.Position()
    held.poll = Mock()
    held.tpv, held.got_at = {"mode": 3, "lat": 53.38, "lon": -1.47}, time.monotonic()
    win = SimpleNamespace(presentation_suspended=True, snap=snap, display_snapshot=lambda: snap, position=held,
                          names=("Home", "GPS"), theme="dark", settings={},
                          throttle_monitor=SimpleNamespace(snapshot=lambda: {"value": None}))
    monkeypatch.setattr(home_panel, "safe_shutdown_state", lambda: False)
    monkeypatch.setattr(statusbar, "read_stats", lambda *_: {"sample": None, "cpu": 0})
    monkeypatch.setattr(radio_snapshot, "radio_silent", lambda: False)
    monkeypatch.setattr(sitrep_strip, "installed_programs", lambda: {"mesh": True, "gps": True})
    widget = home_panel.build_panel(win)
    monkeypatch.setattr(widget, "sample_interfaces", lambda *_: None)
    widget.resize(1248, 619)
    widget.show()
    app.processEvents()
    widget.presentation_suspended = False
    widget.win = win
    yield widget
    close_widget(widget)


def test_strip_is_off_until_chosen_and_gives_its_room_back(home):
    before = dict(home.lay)
    home.refresh(True)
    assert home.sitrep.isHidden() and home.top == 0 and home.lay == before
    home.win.settings["home_sitrep"] = True
    home.refresh(True)
    assert home.sitrep.isVisible()
    home.win.settings["home_sitrep"] = False
    home.refresh(True)
    assert home.sitrep.isHidden() and home.lay == before


@pytest.mark.parametrize("theme", ("dark", "light"))
@pytest.mark.parametrize("tiles", (False, True))
def test_strip_fits_above_the_dashboard(home, theme, tiles):
    home.win.settings["home_sitrep"], home.win.theme, home.tiles_view = True, theme, tiles
    home.refresh(True)
    strip = home.sitrep.geometry()
    assert home.dashboard_scale == 1.0                   # no squeezing on the uConsole's own screen
    for target, (x, y, w, h) in home.nav_targets():
        assert y > strip.bottom() and y + h <= home.height(), target
        assert home.hit(x + 1, y + h // 2) == target
    assert not home.grab().isNull()
    assert ("Position", "ok", "3D fix, IO93gj") in home.sitrep.rows
    assert ("Comms", "off", "LoRa power is off") in home.sitrep.rows
    assert "Weather: Not watching (nothing watching)." in home.sitrep.accessibleDescription()


def test_weather_hook_feeds_the_line(home):
    home.win.settings["home_sitrep"] = True
    home.win.weather_watch = {"alert": "Yellow wind", "severity": "moderate", "checked_at": time.time()}
    home.refresh(True)
    assert ("Weather", "look", "Yellow wind") in home.sitrep.rows


def test_strip_only_reads(home):
    """Refreshing the strip itself never asks gpsd, starts a thread or leaves a timer running."""
    from PyQt6.QtCore import QTimer
    home.win.settings["home_sitrep"] = True
    home.refresh(True)
    home.win.position.poll.reset_mock()
    threads = threading.active_count()
    radio = radio_snapshot.capture(home.win, include=("gps",), summary=True)
    home.sitrep.refresh(radio, False, time.time())
    home.win.position.poll.assert_not_called()
    assert threading.active_count() == threads
    assert not home.sitrep.findChildren(QTimer)
