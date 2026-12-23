"""Trackers near me (#474): what each advertisement says, and which ones stayed. Synthetic adverts only."""
import re

import pytest

from ops_agent import trackers as tr

APPLE = "1219" + "10" + "00" * 24


def dev(addr="c0:00:00:00:00:01", last=0.0, rssi=-60, **data):
    return {"addr": addr, "kind": "random (fixed)", "last": last, "rssi": rssi, **data}


def svc(key, value):
    return {"service_data": {key: value}}


@pytest.mark.parametrize("data,label,state", [
    (svc("fcb2", "0100"), "shared", tr.AWAY),
    (svc("fcb2", "0101"), "shared", tr.NEAR),
    ({"mfr_data": {"004c": APPLE}}, "AirTag", tr.AWAY),
    ({"mfr_data": {"004c": "1219d0" + "00" * 24}}, "AirTag", tr.AWAY),      # battery bits do not matter
    ({"mfr_data": {"004c": "121918" + "00" * 24}}, "AirPods", tr.AWAY),
    ({"mfr_data": {"004c": "12021003"}}, "Find My", tr.NEAR),
    (svc("feaa", "41" + "00" * 20), "Google", tr.AWAY),
    (svc("feaa", "40" + "00" * 20), "Google", tr.UNKNOWN),
    (svc("fd5a", "13" + "00" * 19), "Samsung", tr.AWAY),
    (svc("fd5a", "12" + "00" * 19), "Samsung", tr.AWAY),
    (svc("fd5a", "11" + "00" * 19), "Samsung", tr.NEAR),
    (svc("fd5a", "15" + "00" * 19), "Samsung", tr.NEAR),
    (svc("feed", "0200"), "Tile", tr.UNKNOWN),
])
def test_what_an_advertisement_says(data, label, state):
    found = tr.read(dev(**data))
    assert label in found["label"] and found["state"] == state


@pytest.mark.parametrize("data", [
    {}, svc("fcb2", "01"), svc("fcb2", "zz"), svc("feaa", "10aa"), svc("feaa", ""), svc("fd5a", "20"),
    {"mfr_data": {"004c": "121900" + "00" * 24}},            # an offline phone or laptop is not a tag
    {"mfr_data": {"004c": "1007"}}, {"mfr_data": None}, {"service_data": {"fcb2": 5}},
])
def test_anything_else_is_not_named(data):
    assert tr.read(dev(**data)) is None
    assert tr.read(None) is None


def run(watch, times, addr="c0:00:00:00:00:01", data=None):
    for t in times:
        watch.feed({"t": t, "devices": [dev(addr, last=t, **(data or svc("fcb2", "0100")))]})


def test_an_away_tracker_has_to_stay_before_it_is_marked():
    w = tr.Watch()
    run(w, range(1000, 1000 + 7 * 60, 30))
    assert not w.rows(1390)[0]["stayed"] and "so far" in tr.near_text(w.rows(1390)[0])
    run(w, range(1420, 1000 + 9 * 60, 30))
    row = w.rows(1520)[0]
    assert row["stayed"] and "Stayed near" in tr.near_text(row) and "Worth a look" in tr.summary(w.rows(1520))
    assert not w.rows(1520 + 600)[0]["stayed"]               # gone quiet: not still near
    assert w.rows(1520, mine=lambda a: True) == []


def test_two_hearings_far_apart_are_not_staying():
    w = tr.Watch()
    run(w, (1000, 1000 + 20 * 60))
    assert not w.rows(1000 + 20 * 60)[0]["stayed"]
    run(w, (1000 + 60 * 60,))                                # a long gap starts again
    assert w.rows(1000 + 60 * 60)[0]["seconds"] == 0


def test_a_changed_address_starts_again_and_time_with_the_owner_does_not_count():
    w = tr.Watch()
    run(w, range(0, 360, 30))
    run(w, range(360, 720, 30), addr="c0:00:00:00:00:02")
    assert not any(r["stayed"] for r in w.rows(700))
    w = tr.Watch()
    run(w, range(0, 600, 30), data=svc("fcb2", "0101"))
    run(w, range(600, 700, 30))
    assert w.rows(700)[0]["seconds"] < 120 and not w.rows(700)[0]["stayed"]


def test_bad_snapshots_are_ignored_and_an_old_row_does_not_look_fresh():
    w = tr.Watch()
    for snap in (None, {}, {"t": "x"}, {"t": 5, "devices": None}, {"t": 5, "devices": [dev(last=None, **svc("fcb2", "0100"))]}):
        w.feed(snap)
    assert w.seen == {}
    for t in range(100, 1000, 60):                          # still in the snapshot, last heard long ago
        w.feed({"t": t, "devices": [dev(last=100, **svc("fcb2", "0100"))]})
    assert not w.rows(1000)[0]["here"]


def test_the_words_claim_nothing_and_nothing_connects():
    words = tr.CAUTION + tr.WHAT_TO_DO
    assert "not proof" in words and "not an all clear" in words and "never connects" in words
    assert not re.search("[\u2013\u2014]", words + tr.summary([]))
    source = open(tr.__file__, encoding="utf-8").read()
    assert not re.search(r"import (socket|subprocess|os)|WriteValue", source)


def test_the_bluetooth_page_lists_them(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from PyQt6.QtWidgets import QApplication
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    from ops_gui import bt_panel
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(bt_panel.time, "time", lambda: 1600.0)
    win = SimpleNamespace(theme="dark", snap={"rails": {}}, activity=Mock(), notify_user=Mock(), pages={}, settings={})
    page = bt_panel.build_page(win)
    try:
        for t in range(1000, 1601, 30):
            page.show_snapshot({"t": float(t), "devices": [dev(last=float(t), **svc("fcb2", "0100"))]})
        page.trackers_btn.setChecked(True)
        view = page.trackers_page
        assert page.stack.currentWidget() is view and view.table.rowCount() == 1
        assert view.table.item(0, 1).text() == "Away from its owner" and "Stayed near" in view.table.item(0, 2).text()
        assert "Worth a look" in view.head.text()
        page.drones_btn.setChecked(True)
        assert not page.trackers_btn.isChecked() and page.stack.currentWidget() is page.drones_page
        page.trackers_btn.setChecked(True)
        assert not page.drones_btn.isChecked() and page.stack.currentWidget() is view
        page.trackers_btn.setChecked(False)
        assert page.stack.currentWidget() is page.table
    finally:
        page.context_timer.stop()
        page.close()
        page.deleteLater()
        app.processEvents()
