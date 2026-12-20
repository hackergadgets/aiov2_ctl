"""Synthetic public orbits only. No internet, receiver or real GPS."""
import io
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import capture_schedule, satlib, satpass
from ops_gui import files_panel, satpass_panel as panel


def orbit(now, number=59051):
    return ("\n".join(satlib.made_up_tle("Meteor-M2 4", number, now)) + "\n").encode()


@pytest.fixture
def weather(tmp_path, monkeypatch):
    path = tmp_path / "weather.tle"
    monkeypatch.setattr(satlib, "TLE_FILE", str(path))
    return path


def test_offline_reasons_and_orbit_checks(weather):
    now = time.time()
    assert "no saved" in panel.meteor_status(now)[1]
    weather.write_bytes(orbit(now - 3 * 86400))
    assert "48 h" in panel.meteor_status(now)[1]
    valid = orbit(now)
    other = orbit(now, 57166)
    bad_pair = valid.split(b"\n2 ")[0] + b"\n2 " + other.split(b"\n2 ")[1]
    for data in (b"oops", valid.replace(b"1 59051", b"1 59052"), bad_pair,
                 orbit(now, 12345), b"x" * (satlib.MAX_DOWNLOAD + 1)):
        weather.write_bytes(data)
        assert not panel.cached_meteor(now)


def test_failed_or_stale_response_preserves_previous_orbits(weather):
    now = time.time()
    original = orbit(now)
    weather.write_bytes(original)
    for reply in (b"<html>", orbit(now - 3 * 86400), original + b"x" * satlib.MAX_DOWNLOAD):
        assert panel.refresh_weather(lambda req, timeout: io.BytesIO(reply))
        assert weather.read_bytes() == original
    assert panel.refresh_weather(Mock(side_effect=OSError("offline")))
    assert weather.read_bytes() == original


def test_manual_refresh_runs_off_thread_without_ephem_or_receiver(weather, tmp_path, monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtTest import QTest
    app = widgets.QApplication.instance() or widgets.QApplication([])
    cache = satpass.TleCache(path=str(tmp_path / "absent"))
    cache.refresh = Mock()
    monkeypatch.setattr(satpass, "TleCache", lambda: cache)
    monkeypatch.setattr(satpass, "have_sgp4_package", lambda: False)
    monkeypatch.setattr(satlib, "have_ephem", lambda: False)
    schedule = capture_schedule.Schedule(str(tmp_path / "schedule"))
    monkeypatch.setattr(capture_schedule, "Schedule", lambda: schedule)
    monkeypatch.setattr(files_panel, "store_roots",
                        lambda: {"satpass": (str(tmp_path / "pictures"), "sat", False)})
    monkeypatch.setattr(panel.time, "time", lambda: 1760000000)
    requests = []

    def reply(req, timeout):
        requests.append((req.full_url, threading.current_thread(), timeout))
        return io.BytesIO(orbit(time.time()))

    monkeypatch.setattr(satlib.urllib.request, "urlopen", reply)
    gps = SimpleNamespace(current_fix=lambda: {"lat": 52, "lon": 0})
    window = SimpleNamespace(gps=gps, sdr=Mock())
    widget, activate, deactivate = panel.build_panel(window)
    try:
        widget.resize(1280, 380)
        widget.show()
        activate()
        app.processEvents()
        assert "no saved" in widget.weather_note.text()
        assert not requests
        widget.weather_b.click()
        widget.weather_b.click()
        for _ in range(200):
            QTest.qWait(10)
            if widget.weather_b.isEnabled():
                break
        assert widget.weather_b.isEnabled()
        assert len(requests) == 1
        url, worker, timeout = requests[0]
        assert url == satlib.TLE_URL and 0 < timeout <= 20
        assert worker != threading.current_thread()
        assert "1 of 2" in widget.weather_note.text()
        assert any(p["norad"] == 59051 for p in widget._passes)
        cache.refresh.assert_called_once()
        assert not window.sdr.mock_calls and not schedule.list()
        assert widget.width() == 1280
        for w in (widget.weather_b, widget.weather_note, widget.status):
            assert widget.rect().contains(w.geometry())
        assert not widget.weather_b.geometry().intersects(widget.weather_note.geometry())
    finally:
        deactivate()
        widget.close()
        widget.deleteLater()


def test_duplicate_weather_orbits_keep_nearest_epoch_and_warn_on_stale_second_satellite():
    now = 1760000000
    recent, older = orbit(now), orbit(now - 86400)
    expired = orbit(now - 3 * 86400, 57166)
    for pair in (recent + older, older + recent):
        entries, note = panel.meteor_orbits((pair + expired).decode(), now)
        assert len(entries) == 1 and entries[0][1] == recent.decode().splitlines()[1]
        assert "1 of 2" in note and "48 h" in note


@pytest.mark.parametrize("outcome", ["fetched", "offline", "deactivated"])
def test_amateur_refresh_uses_cached_passes_while_waiting(weather, tmp_path, monkeypatch, outcome):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    now = 1760000000
    monkeypatch.setattr(panel.time, "time", lambda: now)
    path = tmp_path / "amateur.tle"
    path.write_bytes(orbit(now, 25544))
    started, release = threading.Event(), threading.Event()
    workers = []

    def delayed(req, timeout):
        workers.append(threading.current_thread())
        started.set()
        if threading.current_thread() is threading.main_thread() or not release.wait(3):
            raise OSError("would block")
        if outcome == "offline":
            raise OSError("offline")
        return io.BytesIO(b"".join(orbit(now, number) for number in (43017, 27607, 43678)))

    cache = satpass.TleCache(path=str(path), max_age=0, opener=delayed)
    monkeypatch.setattr(satpass, "TleCache", lambda: cache)
    schedule = capture_schedule.Schedule(str(tmp_path / "schedule"))
    monkeypatch.setattr(capture_schedule, "Schedule", lambda: schedule)
    monkeypatch.setattr(files_panel, "store_roots",
                        lambda: {"satpass": (str(tmp_path / "pictures"), "sat", False)})
    predict = Mock(wraps=satpass.passes)
    monkeypatch.setattr(satpass, "passes", predict)
    fix = {"lat": 52, "lon": 0}
    window = SimpleNamespace(gps=SimpleNamespace(current_fix=lambda: fix), sdr=Mock())
    widget, activate, deactivate = panel.build_panel(window)
    try:
        activate()
        assert started.wait(1) and workers[0] is not threading.current_thread()
        assert set(widget._sat_by_norad) == {25544}
        widget._last_compute = 0
        widget.tick()
        assert len(workers) == 1
        if outcome == "deactivated":
            deactivate()
        fix["lat"] = 52.001  # same rounded key, only a fresh file should trigger calculation
        predict.reset_mock()
        release.set()
        workers[0].join(2)
        assert not workers[0].is_alive()
        app.processEvents()
        if outcome == "deactivated":
            assert set(widget._sat_by_norad) == {25544}
            assert not widget.timer.isActive()
        else:
            widget.tick()
            assert set(widget._sat_by_norad) == ({25544} if outcome == "offline" else {43017, 27607, 43678})
            if outcome == "offline":
                predict.assert_not_called()
            else:
                assert predict.call_args.args[1] == fix["lat"]
        assert len(workers) == 1
        assert not window.sdr.mock_calls
    finally:
        release.set()
        deactivate()
        widget.close()
        widget.deleteLater()
