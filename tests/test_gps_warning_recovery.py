"""No daemon, GPS receiver, clock updates or saved coordinates."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from PyQt6.QtWidgets import QWidget

from ops_gui import gps_panel, gps_track, return_compass, spaceweather_view


@pytest.fixture
def live(monkeypatch):
    def track(*args):
        page = QWidget()
        page.feed = Mock()
        return page

    monkeypatch.setattr(gps_track, "build_page", track)
    monkeypatch.setattr(return_compass, "build_page", lambda *args: QWidget())
    monkeypatch.setattr(spaceweather_view, "build_view", lambda *args: QWidget())
    win = SimpleNamespace(notifier=Mock(), notify_user=Mock())
    panel, _, _ = gps_panel.build_panel(win)
    gps = SimpleNamespace(read=Mock(return_value={"mode": 3, "lat": 0, "lon": 0, "speed": 9000}),
                          connected=True, sky_data=[], sky_quality={}, last_valid_tpv=None,
                          has_live_fix=lambda _: False, get_status=lambda: "test", close=Mock())
    panel.live.gps = gps
    panel.live.tick()
    assert "speed" in panel.live.gnss_note.text()
    gps.read.return_value = None
    yield panel.live, gps, win
    panel.close()
    panel.deleteLater()


def test_warning_clears_on_disconnect_and_can_recur(live):
    page, gps, win = live
    gps.connected = False
    page.tick()
    assert not page.gnss_note.text()
    win.notifier.withdraw.assert_called_once_with("gnss:spoofing")
    gps.connected = True
    gps.read.return_value = {"mode": 3, "lat": 0, "lon": 0, "speed": 9000}
    page.tick()
    assert win.notify_user.call_count == 2


def test_deactivation_does_not_carry_warning_into_next_session(live):
    page, gps, win = live
    page.deactivate()
    assert not page.gnss_note.text()
    assert not page.gnss.verdicts()
    win.notifier.withdraw.assert_called_once_with("gnss:spoofing")
    gps.close.assert_called_once_with()


def test_sky_traffic_does_not_renew_position_warning(live, monkeypatch):
    from ops_agent.gps import FIX_TTL

    page, gps, win = live
    gps.sky_quality = {"used": 1, "visible": 1}
    gps.sky_data = [{"prn": 1, "used": True, "ss": 30}]
    time_seen = page._tpv_seen_at
    monkeypatch.setattr(gps_panel.time, "monotonic", lambda: time_seen + FIX_TTL + 1)
    page.tick()
    assert not page.gnss_note.text()
    assert page.values["sats"].text() == "1 used of 1 visible"
    win.notifier.withdraw.assert_called_once_with("gnss:spoofing")


def test_display_matches_track_height_as_3d_fix_changes(live):
    page, gps, win = live
    gps.has_live_fix = lambda _: True
    for mode, height, expected in ((3, 0, "0 m"), (2, 0, "-"), (3, -4, "-4 m"), (3, "bad", "-")):
        gps.last_valid_tpv = dict(lat=51, lon=1, mode=mode, alt=200, altMSL=height)
        page.tick()
        assert page.values["alt"].text() == expected
