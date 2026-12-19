import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from ops_agent import spaceweather as sw
from ops_gui import spaceweather_view as view

KP_3H = [["time_tag", "Kp", "a_running", "station_count"],
         ["2026-12-18 18:00:00.000", "2.33", "9", "8"],
         ["2026-12-18 21:00:00.000", "3.00", "15", "8"]]
KP_1M = [{"time_tag": "2026-12-18T21:58:00", "kp_index": 3, "estimated_kp": 3.33, "kp": "3P"},
         {"time_tag": "2026-12-18T21:59:00", "kp_index": 3, "estimated_kp": 3.67, "kp": "4M"}]
F107 = [{"time_tag": "2026-12-17T20:00:00", "frequency": 2800, "flux": 141.0},
        {"time_tag": "2026-12-18T20:00:00", "frequency": 2800, "flux": 152.4}]


def test_parse_fixtures():
    assert sw.parse_kp_3h(KP_3H) == (3.0, 15.0)
    assert sw.parse_kp_1m(KP_1M) == 3.67
    assert sw.parse_f107(F107) == 152.4
    assert sw.parse(KP_3H, KP_1M, F107, now=100) == {"sfi": 152.4, "kp": 3.67, "a": 15.0, "fetched_at": 100, "sfi_at": 1797624000, "kp_at": 1797631140}


def test_parse_falls_back_and_rejects_empty():
    assert sw.parse(KP_3H, None, F107, now=1)["kp"] == 3.0
    with pytest.raises(ValueError):
        sw.parse([], [], [], now=1)


def test_fetch_mocked_tolerates_missing_1m():
    def fetcher(url, timeout):
        if url == sw.KP_1M_URL:
            raise OSError("down")
        return {sw.KP_3H_URL: KP_3H, sw.F107_URL: F107}[url]
    assert sw.fetch(fetcher, now=5) == {"sfi": 152.4, "kp": 3.0, "a": 15.0, "fetched_at": 5, "sfi_at": 1797624000, "kp_at": 1797627600}


def test_cache_round_trip_and_age(tmp_path):
    path = str(tmp_path / "a" / "sw.json")
    assert sw.load_cache(path) == (None, None)
    data = {"sfi": 120.0, "kp": 2.0, "a": 7.0, "fetched_at": 1000.0}
    sw.save_cache(data, path)
    assert json.load(open(path)) == data
    assert sw.load_cache(path, now=1000.0 + 7200) == (data, 7200.0)
    assert os.listdir(os.path.dirname(path)) == ["sw.json"]       # no temp file left behind


def test_age_text():
    assert sw.age_text(None) == "no data yet"
    assert sw.age_text(10) == "just now"
    assert sw.age_text(600) == "10 min old"
    assert sw.age_text(3 * 3600 + 5) == "3h old"
    assert sw.age_text(5 * 86400) == "5 days old"


@pytest.mark.parametrize("sfi,kp,day,expect", [
    (160, 1, True, ("fair", "good", "good")),
    (120, 2, True, ("fair", "good", "fair")),
    (65, 1, True, ("fair", "poor", "poor")),
    (160, 1, False, ("good", "fair", "poor")),
    (80, 4, False, ("fair", "poor", "poor")),
    (160, 5, True, ("poor", "fair", "fair")),
    (200, 7, False, ("poor", "poor", "poor")),
])
def test_band_summary(sfi, kp, day, expect):
    assert tuple(sw.band_summary(sfi, kp, day)[b] for b in sw.BANDS) == expect


@pytest.mark.parametrize("lat,lon,when", [
    (51.5074, -0.1278, datetime(2024, 6, 21, 3, 43, tzinfo=timezone.utc)),     # London sunrise
    (51.5074, -0.1278, datetime(2024, 6, 21, 20, 21, tzinfo=timezone.utc)),    # London sunset
    (40.7128, -74.006, datetime(2024, 12, 21, 12, 17, tzinfo=timezone.utc)),   # New York sunrise
    (0.0, 0.0, datetime(2024, 3, 20, 6, 4, tzinfo=timezone.utc)),              # equinox at the equator
])
def test_greyline_at_sunrise_and_sunset(lat, lon, when):
    g = sw.greyline(lat, lon, when)
    assert abs(g["elevation"] - (-0.833)) < 0.6
    assert g["in_grey_line"] and "grey line" in g["text"]


def test_greyline_day_and_night():
    noon = sw.greyline(51.5, 0.0, datetime(2024, 6, 21, 12, 0, tzinfo=timezone.utc))
    assert 60 < noon["elevation"] < 63 and noon["is_day"] and not noon["in_grey_line"]
    night = sw.greyline(51.5, 0.0, datetime(2024, 12, 21, 0, 0, tzinfo=timezone.utc))
    assert night["elevation"] < -6 and not night["is_day"]


def test_is_online(tmp_path):
    route = tmp_path / "route"
    route.write_text("Iface\tDestination\tGateway\tFlags\n wlan0\t0000A8C0\t00000000\t0001\n")
    assert not sw.is_online(str(route))
    route.write_text("Iface\tDestination\tGateway\tFlags\nwlan0\t00000000\t0100A8C0\t0003\n")
    assert sw.is_online(str(route))
    assert not sw.is_online(str(tmp_path / "missing"))


def test_status_line():
    assert view.status_line(None, False).startswith("No data yet. Offline")
    assert view.status_line(7200, False) == "Data is 2h old. Offline, showing cache."
    assert "Fetch failed (boom)" in view.status_line(60, True, "boom")


def test_view_builds_offline(monkeypatch, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(sw, "cache_path", lambda home=None: str(tmp_path / "sw.json"))
    sw.save_cache({"sfi": 150.0, "kp": 2.0, "a": 8.0, "fetched_at": 0.0})
    monkeypatch.setattr(sw, "is_online", lambda *a: False)
    monkeypatch.setattr(sw, "fetch", lambda *a, **k: pytest.fail("must not fetch offline"))

    class Win:
        theme = "dark"
        snap = None
    w = view.build_view(Win())
    w.activate()
    w.refresh()
    assert w.values["sfi"].text() == "150"
    assert "Offline, showing cache" in w.status.text()
    assert all(lab.text() in ("good", "fair", "poor") for lab in w.band_labels.values())
    w.deactivate()
    assert app is not None


def test_live_product_shapes_and_stale_minute_feed():
    rows = [{"time_tag": "2026-12-19T06:00:00", "Kp": 1.0, "a_running": 4, "station_count": 8}]
    data = sw.parse(rows, KP_1M, F107[::-1])
    assert (data["kp"], data["sfi"], data["a"]) == (1, 152.4, 4)
    assert data["kp_at"] > data["sfi_at"]
    with pytest.raises(ValueError):
        sw.parse(rows, [], [])


def test_bad_cache(tmp_path):
    path = tmp_path / "cache.json"
    path.write_text('{"sfi": "bad", "kp": 1, "fetched_at": 1}')
    assert sw.load_cache(path) == (None, None)
    assert "Fetch failed" in view.status_line(None, True, "down")


def test_gps_tab_timers(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication, QCheckBox
    from ops_gui import gps_panel
    from types import SimpleNamespace
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sw, "is_online", lambda: False)
    class Switch(QCheckBox):
        def show_state(self, state):
            self.setChecked(state)

    panel, activate, deactivate = gps_panel.build_panel(SimpleNamespace(theme="dark", snap=None), Switch)
    monkeypatch.setattr(panel.live, "activate", lambda: None)
    panel.setCurrentWidget(panel.back)
    assert not panel.back.timer.isActive()
    activate()
    assert panel.back.timer.isActive() and not panel.propagation.timer.isActive()
    panel.setCurrentWidget(panel.propagation)
    assert not panel.back.timer.isActive() and panel.propagation.timer.isActive()
    panel.resize(1280, 480)
    panel.grab()
    deactivate()
    assert not panel.propagation.timer.isActive()
    panel.setCurrentWidget(panel.back)
    assert not panel.back.timer.isActive()
    panel.deleteLater()
    app.processEvents()
