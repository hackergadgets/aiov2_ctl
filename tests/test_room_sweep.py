"""The Room check (#475): what is picked out, what is left alone, the report, and the page with mocked radios."""
import os
import re
import stat
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import macmakers, occupancy, room_sweep as rs

MAKER = {"44:19:b6:00:00:01": "Hangzhou Hikvision Digital Technology Co.,Ltd.", "b8:27:eb:00:00:01": "Raspberry Pi"}.get


# ---- makers

def test_the_camera_list_matches_the_real_register_and_little_else():
    names = {n for size in (6, 7, 9) for n in macmakers.load()[size].values()}
    for pattern, short, site in rs.CAMERA_MAKERS:
        assert any(re.search(pattern, n, re.I) for n in names), short
        assert "." in site
    for other in ("Raspberry Pi", "Apple, Inc.", "Shanghai Dahua Scale Factory", "ARLOTTO COMNET, INC.", "EBlink",
                  "JOREX LOREX INDIA PRIVATE LIMITED", "BlinkPipe Ltd", "", None):
        assert rs.camera_maker(other) == ""


def test_a_camera_maker_is_worth_a_look_with_a_reason():
    snap = {"t": 100, "aps": [{"bssid": "44:19:b6:00:00:01", "ssid": "Kitchen", "rssi": -50, "last": 99},
                              {"bssid": "b8:27:eb:00:00:01", "ssid": "Pi", "last": 99}],
            "stations": [{"mac": "44:19:b6:00:00:01", "rssi": -40, "last": 98}, "bad"], "probes": None}
    [f] = rs.camera_findings("wifi", rs.wifi_devices(snap, 90), "heard on Wi-Fi", MAKER)
    assert "Hikvision" in f["what"] and "neighbour" in f["why"] and f["name"] == "Kitchen" and f["strength"] == -40
    assert rs.wifi_devices(snap, 100) == [] and rs.wifi_devices(None) == []
    assert rs.camera_findings("wifi", [{"mac": None}], "", MAKER) == []


# ---- the walk

def walk(**signals):
    """signals: address -> (in, out, back) dBm, None for not heard."""
    w = rs.Walk()
    for n, leg in enumerate(rs.LEGS):
        start = 1000 * (n + 1)
        w.start(leg, start)
        for i in range(5):
            t = start + rs.SETTLE + 1 + i
            devices = [{"addr": a, "name": a, "maker": "", "rssi": v[n], "last": t, **extra(a)}
                       for a, v in signals.items() if v[n] is not None]
            w.feed({"t": t, "devices": devices})
    return w


def extra(addr):
    return {"service_data": {"fcb2": "0100"}} if addr.startswith("tag") else {}


def test_only_what_stays_in_the_room_is_picked_out():
    w = walk(tv=(-60, -85, -62), gone=(-60, None, -60), watch=(-50, -50, -50), passer=(-60, None, None),
             near=(-60, -65, -60), street=(None, -60, None))
    assert {f["name"] for f in rs.walk_findings(w)} == {"tv", "gone"}
    assert {f["name"] for f in rs.walk_findings(w, mine=lambda a: a == "tv")} == {"gone"}


def test_a_scan_that_heard_nothing_outside_proves_nothing():
    w = walk(tv=(-60, None, -62))
    assert not w.complete() and rs.walk_findings(w) == []


def test_readings_from_before_a_leg_do_not_count():
    w = rs.Walk()
    w.start("in", 1000)
    w.feed({"t": 1020, "devices": [{"addr": "a", "rssi": -50, "last": 1005}, {"addr": "b", "rssi": None, "last": 1015}]})
    w.feed(None)
    assert w.devices == {}


def test_trackers_say_whether_they_moved_with_you():
    w = walk(tagroom=(-60, None, -60), tagbag=(-50, -50, -50), tv=(-60, -90, -60))
    why = sorted(f["why"] for f in rs.tracker_findings(w))
    assert len(why) == 2 and any("check what you carry" in x for x in why) and any("stayed in or near the room" in x for x in why)
    assert {f["name"] for f in rs.walk_findings(w)} == {"tv"}            # not listed twice


# ---- the radio

def session(key="ism433", carriers=(), passes=4, on=4):
    name, lo, hi, width, gain = occupancy.BANDS[key]
    s = occupancy.Session(lo, hi, width, name=name, gain=gain)
    for p in range(passes):
        row = bytearray(s.cols)
        for c, db in carriers:
            row[c] = int(db / occupancy.DB_STEP) if p < on else 0
        s.add(p, None, bytes(row))
    return s


def test_a_carrier_only_stands_out_against_another_look():
    here = rs.make_look({"ism433": session(carriers=[(50, 30), (51, 28), (90, 25)])}, "here", 1)
    there = rs.make_look({"ism433": session(carriers=[(90, 22)])}, "another room", 1)
    [f] = rs.carrier_findings(here, there)                              # two columns, one carrier
    assert "433." in f["what"] and "another room" in f["why"]
    assert rs.carrier_findings(here, None) == []
    assert rs.carrier_findings(there, here) == []


def test_a_burst_or_another_grid_is_not_a_steady_carrier():
    burst = rs.make_look({"ism433": session(carriers=[(50, 30)], on=1)}, "here", 1)
    quiet = rs.make_look({"ism433": session()}, "x", 1)
    assert rs.carrier_findings(burst, quiet) == []
    look = rs.make_look({"ism433": session(carriers=[(50, 30)])}, "here", 1)
    odd = {"where": "x", "bands": {"ism433": {"lo": 1, "hi": 2, "levels": [0]}}}
    assert rs.carriers(look, odd) == [] and rs.carriers(look, {"where": "x", "bands": {}}) == []


def test_saved_looks_survive_damage():
    good = rs.make_look({"ism433": session()}, "x", 5)
    assert rs.clean_looks([good, None, {"t": "x"}, {"t": 1, "bands": {"ism433": {"lo": 1, "hi": 2, "levels": ["a"]}}}]) == [good]
    assert rs.clean_looks("nope") == [] and len(rs.clean_looks([good] * 9)) == rs.KEEP_LOOKS


# ---- the report

def test_the_report_holds_no_name_unless_ticked_and_no_address():
    s = rs.Sweep()
    s.done("wifi", "2 addresses heard.", rs.camera_findings("wifi", [{"mac": "44:19:b6:00:00:01", "name": "Smith family"}],
                                                          "heard on Wi-Fi", MAKER))
    s.skip("radio", "No SDR.")
    text = s.report(0)
    assert "Smith" not in text and "44:19" not in text
    assert "Worth a look" in text and "cannot show that a room is clear" in text
    assert "Radio carriers: skipped. No SDR." in text and "Network: not run." in text
    assert not re.search("[\u2013\u2014]|bug found", text)
    s.name("wifi", 0, True)
    assert 'It calls itself "Smith family"' in s.report(0)
    s.done("wifi", "again", s.found["wifi"])
    assert "Smith" not in s.report(0)                                   # a new result starts unticked
    assert s.next() == "bt"


# ---- the page

@pytest.fixture
def page(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication
    from ops_gui import bt_panel, room_sweep_page as rp, sense
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    text = lambda: SimpleNamespace(text=lambda: "Why it did not start.")

    def scan():
        p = SimpleNamespace(feed=None, waiting=0, last_snap=None, state=text(), detail=text(), memory=SimpleNamespace(is_mine=lambda a: False))
        p.start = Mock(side_effect=lambda: setattr(p, "feed", True))
        p.stop = Mock(side_effect=lambda: setattr(p, "feed", None))
        return p
    bt, survey = scan(), scan()
    win = SimpleNamespace(pages={"Bluetooth": bt}, wifi_panel=SimpleNamespace(survey=survey), rail_busy=False,
                          offer_rail=Mock(return_value=""), theme="dark")
    monkeypatch.setattr(sense, "air_available", lambda: True)
    monkeypatch.setattr(bt_panel, "adapter_available", lambda: True)
    monkeypatch.setattr(rp.shutil, "which", lambda name: "/usr/bin/" + name)
    clock = SimpleNamespace(now=10000.0)
    monkeypatch.setattr(rp.time, "time", lambda: clock.now)
    p = rp.build(win)
    p.timer.start = lambda ms: None
    p.win, p.bt, p.survey, p.clock, p.app = win, bt, survey, clock, app
    p.show()
    yield p
    p.run += 1
    p.close()
    p.deleteLater()
    app.processEvents()


def settle(page, seconds=5):
    end = time.monotonic() + seconds
    while page.busy and time.monotonic() < end:
        page.app.processEvents()
    page.app.processEvents()
    assert not page.busy


def test_wifi_uses_the_survey_and_gives_it_back(page):
    page.go.click()
    assert page.win.offer_rail.call_args.args == ("The room check", "USB") and page.busy == "wifi"
    assert page.halt.isVisible() and not page.go.isVisible()
    page.clock.now += 61
    page.survey.last_snap = {"t": page.clock.now, "aps": [{"bssid": "44:19:b6:00:00:01", "ssid": "Cam", "rssi": -44,
                                                          "last": page.clock.now}], "stations": [], "probes": []}
    page.tick()
    settle(page)
    assert page.sweep.state["wifi"][0] == "done" and len(page.sweep.found["wifi"]) == 1 and page.step == "bt"
    page.survey.stop.assert_called_once()
    from PyQt6.QtWidgets import QCheckBox
    tick = next(c for c in page.findChildren(QCheckBox) if "Cam" in c.text())
    assert not tick.isChecked()
    page.show_b.click()
    assert '"Cam"' not in page.paper.toPlainText()
    tick.click()
    assert '"Cam"' in page.paper.toPlainText()


def test_a_scan_that_was_already_running_is_left_running(page):
    page.survey.feed = True
    page.go.click()
    page.clock.now += 61
    page.tick()                                                         # and nothing heard is not "all clear"
    assert not page.survey.start.called and not page.survey.stop.called
    assert page.sweep.state["wifi"][0] == "todo" and "Nothing was heard" in page.status.text()


def test_a_step_without_its_hardware_is_skipped_and_said(page, monkeypatch):
    from ops_gui import room_sweep_page as rp, sense
    monkeypatch.setattr(sense, "air_available", lambda: False)
    page.go.click()
    assert page.sweep.state["wifi"] == ("skipped", "The internal Wi-Fi card is not there.") and page.step == "bt"
    page.win.offer_rail.return_value = "The room check needs the USB rail on."          # the person said no
    page.go.click()
    assert page.sweep.state["bt"][0] == page.sweep.state["trackers"][0] == "skipped" and not page.bt.start.called
    page.win.offer_rail.return_value = ""
    monkeypatch.setattr(rp.shutil, "which", lambda name: None)
    page.go.click()
    assert "rtl_power is not installed" in page.sweep.report()


def test_a_rail_coming_up_is_waited_for(page, monkeypatch):
    from ops_gui import sense
    page.win.offer_rail.return_value, page.win.rail_busy = "Turning the USB rail on.", True
    page.go.click()
    assert page.sweep.state["wifi"][0] == "todo" and "Turning" in page.status.text()
    page.win.offer_rail.return_value, page.win.rail_busy = "", False
    monkeypatch.setattr(sense, "air_available", lambda: False)
    page.go.click()
    assert page.sweep.state["wifi"][0] == "todo" and "still starting" in page.status.text()


def test_the_walk_goes_through_three_parts(page):
    page.pick("bt")
    for leg, rssi in (("Listen", -60), ("outside", -90), ("back", -60)):
        assert leg in page.go.text()
        page.go.click()
        for _ in range(5):
            page.clock.now += 12
            now = page.clock.now
            page.bt.last_snap = {"t": now, "devices": [{"addr": "tv", "name": "TV", "maker": "Acme", "rssi": rssi, "last": now}]}
            page.tick()
        page.clock.now += 1
        page.tick()
    assert page.sweep.state["bt"][0] == page.sweep.state["trackers"][0] == "done"
    assert [f["name"] for f in page.sweep.found["bt"]] == ["TV"]
    page.bt.start.assert_called_once()
    page.bt.stop.assert_called_once()


def test_a_scan_that_dies_or_is_stopped_can_be_done_again(page):
    page.pick("bt")
    page.go.click()
    page.bt.feed = None
    page.tick()
    assert "stopped early" in page.status.text() and not page.busy and page.sweep.state["bt"][0] == "todo"
    page.go.click()
    page.halt.click()
    assert not page.busy and page.bt.feed is None and page.go.isVisible()


def test_the_radio_look_compares_and_is_kept_privately(page, monkeypatch):
    from ops_gui import room_sweep_page as rp
    looks = [rs.make_look({"ism433": session()}, "another room", 1), rs.make_look({"ism433": session(carriers=[(50, 30)])}, "here", 2)]
    monkeypatch.setattr(rp, "take_look", lambda where, *a, **k: (looks.pop(0), ""))
    page.pick("radio")
    page.other.click()
    settle(page)
    assert page.sweep.state["radio"][0] == "todo" and "ready to compare" in page.status.text()
    page.go.click()
    settle(page)
    assert len(page.sweep.found["radio"]) == 1
    assert stat.S_IMODE(os.stat(rp.looks_path()).st_mode) == 0o600 and len(rp.load_looks()) == 2
    from ops_gui import reports
    reports.clear_all()
    assert not os.path.exists(rp.looks_path())


def test_take_look_failures_are_said(monkeypatch):
    from ops_gui import room_sweep_page as rp
    assert rp.take_look("x", present=lambda: []) == (None, rp.NO_SDR)
    assert "in use" in rp.take_look("x", present=lambda: [1], lock=Mock(side_effect=OSError))[1]
    fd = lambda: os.open(os.devnull, os.O_RDONLY)
    broken = Mock(return_value=Mock(record=Mock(side_effect=RuntimeError("usb_claim_interface error"))))
    assert "usb_claim" in rp.take_look("x", present=lambda: [1], lock=fd, recorder=broken)[1]
    assert rp.take_look("x", begin=lambda rec: False, present=lambda: [1], lock=fd)[0] is None

    def recorder(s, interval):
        return SimpleNamespace(record=lambda passes: s.add(1, None, bytes(s.cols)))
    look, why = rp.take_look("x", present=lambda: [1], lock=fd, recorder=recorder)
    assert why == "" and set(look["bands"]) == set(rs.SWEEP_BANDS)


def test_the_network_step(page, monkeypatch):
    from ops_gui import room_sweep_page as rp
    real = rp.read_neighbours
    for rows, why, state in ((None, "It broke.", "todo"), ([], "", "skipped"),
                             ([{"mac": "44:19:b6:00:00:01", "ip": "10.0.0.9"}], "", "done")):
        monkeypatch.setattr(rp, "read_neighbours", lambda rows=rows, why=why: (rows, why))
        page.pick("wired")
        page.go.click()
        settle(page)
        assert page.sweep.state["wired"][0] == state
    assert len(page.sweep.found["wired"]) == 1 and "10.0.0.9" not in page.sweep.report()
    assert real(run=Mock(side_effect=OSError("no")))[0] is None
    assert real(run=lambda *a, **k: SimpleNamespace(stdout="[]", stderr="", returncode=0)) == ([], "")


def test_the_report_is_saved_privately(tmp_path):
    from ops_agent.files_store import Denied, FilesStore
    from ops_gui import room_sweep_page as rp
    store = FilesStore({"notes": (str(tmp_path / "notes"), "", True)})
    name = rp.save_report("hello\n", 0, store)
    path = tmp_path / "notes" / name
    assert path.read_text() == "hello\n" and stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(Denied):
        rp.save_report("again", 0, store)


def test_a_fading_broadcast_station_does_not_stand_out():
    def look(key, level):
        return {"t": 1, "where": "x", "bands": {key: {"lo": 100.0, "hi": 104.0, "levels": [0.0, level, 0.0, 0.0]}}}
    assert rs.carriers(look("ism433", 11.0), look("ism433", 0.0))
    assert not rs.carriers(look("fm", 11.0), look("fm", 0.0)) and rs.carriers(look("fm", 25.0), look("fm", 0.0))
