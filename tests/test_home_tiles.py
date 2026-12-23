"""Home's extra tiles: what each says, that nobody's Home changes until they ask, and that the view is remembered."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ops_agent import library
from ops_gui import home_tiles as ht

EVERY = ("Home", "Wi-Fi", "LoRa", "GPS", "Power", "Decoders", "Comms plan", "Library", "Together")


def test_an_update_adds_only_tiles_whose_optional_tab_is_already_on():
    assert ht.shown(("Home", "Wi-Fi", "LoRa", "GPS", "Power", "Decoders"), {}) == ()
    assert ht.shown(EVERY, {}) == ("Check-in", "Library")
    assert ht.shown(EVERY, {"home_tiles_hidden": ["Library"]}) == ("Check-in",)
    chosen = {ht.SHOWN_KEY: ["Sun", "Battery", "Messages", "Alerts", "World"]}
    assert ht.shown(EVERY, chosen) == tuple(ht.TABS)
    assert ht.shown(("GPS",), chosen) == ("Sun",)
    assert ht.shown(EVERY, {ht.SHOWN_KEY: "garbage", "home_tiles_hidden": 3}) == ("Check-in", "Library")
    assert ht.shown(EVERY, None) == ("Check-in", "Library")


def test_the_grid_keeps_its_size_until_more_are_chosen():
    assert [ht.columns(n) for n in (0, 6, 7, 9, 10, 12, 13)] == [(3, 2), (3, 2), (3, 3), (3, 3), (4, 3), (4, 3),
                                                                (5, 3)]
    from ops_gui.home_panel import HOME_TILES
    assert len(HOME_TILES) + len(ht.TABS) <= 15                     # there is room for every one of them


def test_messages_alerts_and_battery_never_claim_more_than_they_know():
    assert ht.messages(False, None) == ("Off", "Mesh not connected")
    assert ht.messages(True, None)[0] == "Idle"
    assert ht.messages(True, 3) == ("Unread", "3 unread") and ht.messages(True, 0) == ("Idle", "All read")
    assert ht.alerts(True, False, None) == ("Idle", "Not listening")          # not "no alert"
    assert ht.alerts(True, True, None) == ("Listening", "No alert in force")
    assert ht.alerts(True, True, "Gale warning") == ("In force", "Gale warning")
    assert ht.alerts(False, False, None)[0] == "Off"
    assert ht.battery({"pct": None}) == ("Idle", "No battery reading")
    assert ht.battery({"pct": 80, "state": "charging", "time": "1 h"}) == ("Charging", "80%, 1 h to full")
    assert ht.battery({"pct": 12, "state": "discharging", "time": "20 min"}) == ("Low", "12%, 20 min left")
    assert ht.battery({"pct": 60, "state": None, "time": ""}) == ("Idle", "60%")              # nothing says which
    assert ht.battery({"pct": 60, "state": None, "source": "battery"}) == ("On battery", "60%")
    assert ht.battery({"pct": 60, "state": "discharging", "time": "3 h"}) == ("On battery", "60%, 3 h left")
    assert ht.battery({"pct": 100, "state": "idle", "source": "mains"}) == ("Plugged in", "100%")
    assert ht.battery({"pct": 12, "state": "idle", "source": "mains"}) == ("Low", "12%")


def test_a_full_battery_on_mains_is_not_called_on_battery():
    from ops_gui import sitrep_strip
    # As the uConsole reports it: full, the charger in, and next to nothing flowing.
    power = {"source": "AC", "status": "Charging", "capacity": 100, "direction": "idle", "power_w": 0.07}
    facts = sitrep_strip.power_facts(SimpleNamespace(snap={"power": power}), 0)
    assert facts["source"] == "mains" and ht.battery(facts)[0] in ("Plugged in", "Charging")
    facts = sitrep_strip.power_facts(SimpleNamespace(snap={"power": {"source": "BAT", "capacity": 60}}), 0)
    assert facts["source"] == "battery" and ht.battery(facts) == ("On battery", "60%")


def test_sun_says_what_comes_next():
    noon = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    day = {"state": "normal", "rises": [noon - timedelta(hours=8)], "sets": [noon + timedelta(hours=8, minutes=5)]}
    state, text = ht.sun(day, noon)
    assert state == "Daylight" and text.startswith("Sunset ") and text.endswith("in 8 h 05 min")
    state, text = ht.sun(day, noon - timedelta(hours=8, minutes=30))
    assert state == "Dark" and text.startswith("Sunrise ") and text.endswith("in 30 min")
    assert ht.sun(day, noon + timedelta(hours=9)) == ("Dark", "The sun has set")
    assert ht.sun(None, noon) == ("Idle", "Waiting for a GPS fix")
    assert ht.sun({"state": "up", "rises": [], "sets": []}, noon)[0] == "Daylight"


def test_last_book_comes_from_the_saved_places():
    assert library.last_open({}) == ("Idle", "No book opened yet")
    place = library.clean_position({"section": 2, "time": 50})
    older = library.clean_position({"section": 9, "time": 10})
    state, text = library.last_open({"/b/field-guide.md": place, "/b/old.pdf": older})
    assert state == "Last read" and "part 3" in text and "/b/" not in text


def test_one_broken_tile_does_not_stop_home(monkeypatch):
    from ops_gui import comms_plan_page

    def boom(*_a):
        raise RuntimeError("boom")
    monkeypatch.setattr(comms_plan_page, "checkin_times", boom)
    monkeypatch.setattr(library.Store, "read", lambda self: {"positions": {}})
    win = SimpleNamespace(settings={}, pages={})
    assert ht.Extra().tiles(win, {}, EVERY, 0) == (
        ("Check-in", "Idle", "No reading"), ("Library", "Idle", "No book opened yet"))


def test_files_are_read_rarely():
    now, reads = [100.0], []
    extra = ht.Extra(clock=lambda: now[0])
    for step in (0, 1, 5, ht.FILE_SECONDS):
        now[0] = 100.0 + step
        extra.from_file("Library", lambda: reads.append(1))
    assert len(reads) == 2


def test_the_check_in_tile_never_says_who(tmp_path):
    from ops_agent import comms_plan as cp
    from ops_gui import comms_plan_page as page
    path = str(tmp_path / "comms" / "plan.json")
    plan, _ = cp.put_row(cp.empty(), "checkins", {"time": "18:30", "who": "SECRET", "how": "SECRET", "note": "SECRET"})
    cp.save(plan, path)
    assert page.checkin_times(path) == ["18:30"]
    assert page.checkin_tile(["18:30", "09:00"], 17 * 60) == ("Next", "18:30, in 1 h 30 min")
    assert page.checkin_tile(["18:30"], 18 * 60 + 30) == ("Now", "18:30")
    assert page.checkin_tile([], 0) == ("Idle", "No check-in times yet")


def test_the_view_is_remembered_and_the_tiles_open_their_tabs(offline_layout, tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    from ops_gui import app, data
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    qt = QApplication.instance() or QApplication([])
    assert data.save_settings({"guided_tour_seen": True, "theme": "dark", "home_tab": True,
                               ht.SHOWN_KEY: ["Sun", "Battery", "Messages"]})
    win = app.build_window()
    try:
        win.resize(1280, 720)
        win.show()
        qt.processEvents()
        home = win.pages["Home"]
        win.goto(list(win.names).index("Home"))
        assert home.tiles_view is False
        home.activate(("view", 0))
        assert home.tiles_view and data.load_settings()[ht.VIEW_KEY] is True
        names = [tile[0] for tile in home.tiles]
        assert "Battery" in names and "Alerts" not in names
        rects = home.tile_rects(True)
        assert len(rects) >= len(home.tiles) and all(h >= 76 for _, _, _, h in rects)      # three lines of words fit
        home.activate(("tile", names.index("Battery")))
        assert win.names[win.tabs.currentIndex()] == "Power"
        home.open_rails()                                           # a passing look at the rack is not a choice
        assert not home.tiles_view and data.load_settings()[ht.VIEW_KEY] is True
    finally:
        win.close()
        offline_layout(win)


def test_bluetooth_stays_on_home_while_the_usb_rail_is_off_and_asks_for_it(offline_layout, tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    from ops_gui import app, data, rail_links
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    qt = QApplication.instance() or QApplication([])
    assert data.save_settings({"guided_tour_seen": True, "theme": "dark", "home_tab": True, ht.VIEW_KEY: True})
    win = app.build_window()
    try:
        card, asked, switched = [False], [], []
        win.bt_available = lambda: card[0]
        monkeypatch.setattr(win, "ask", lambda text: (asked.append(text), len(asked) > 1)[1])
        monkeypatch.setattr(win, "arbitrate_rail", lambda rail, on: switched.append((rail, on)))
        win.resize(1280, 720)
        win.show()
        qt.processEvents()

        def rail(state, at):
            win.show_snapshot(data.SnapshotResult({"rails": {"USB": state}}, at, None))
            home.refresh(True)
            return {tile[0]: (i, tile[1]) for i, tile in enumerate(home.tiles)}

        home = win.pages["Home"]
        win.goto(list(win.names).index("Home"))
        tiles = rail("off", 100)
        assert "Bluetooth" not in win.names and tiles["Bluetooth"][1] == "Off"
        press = ("tile", tiles["Bluetooth"][0])
        home.activate(press)
        assert len(asked) == 1 and rail_links.USB_DROPS in asked[0] and not switched       # no: left alone
        home.activate(press)
        assert switched == [("USB", True)] and win.pending_tab[0] == "Bluetooth"
        assert "Bluetooth" not in rail("on", 101)                   # on, and the card has not been seen yet
        assert win.pending_tab[0] == "Bluetooth"                    # still waiting: a snapshot must not drop it
        card[0] = True
        rail("on", 102)
        qt.processEvents()
        assert win.current_name() == "Bluetooth" and win.pending_tab is None
    finally:
        win.close()
        offline_layout(win)
