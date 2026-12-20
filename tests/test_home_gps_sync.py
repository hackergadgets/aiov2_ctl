"""Home uses one fresh GPS reading even without an open GPS page."""
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication

from ops_gui import home_panel, pixel, position, statusbar


def test_home_gps_reentry_expiry_and_recovery(monkeypatch):
    app = QApplication.instance() or QApplication([])
    snap = {"rails": {"GPS": "on"}}
    held = position.Position()
    held.poll = Mock()
    win = SimpleNamespace(presentation_suspended=True, snap=snap, display_snapshot=lambda: snap,
                          position=held, names=("Home", "GPS"), theme="dark",
                          throttle_monitor=SimpleNamespace(snapshot=lambda: {"value": None}))
    monkeypatch.setattr(home_panel, "safe_shutdown_state", lambda: False)
    monkeypatch.setattr(statusbar, "read_stats", lambda *_: {"sample": None, "cpu": 0})
    monkeypatch.setattr(pixel, "pick_ticker", lambda msgs, _: next(
        (m for m in msgs if m[0].startswith("GPS ")), ("", "", "", False)))
    home = home_panel.build_panel(win)
    try:
        home.show()
        app.processEvents()
        home.presentation_suspended = False
        monkeypatch.setattr(home, "sample_interfaces", lambda *_: None)
        held.tpv = {"mode": 3, "lat": 51.0, "lon": 0.0}
        held.got_at = time.monotonic()
        home.refresh(True)
        held.poll.assert_called_once()
        assert home.content["rack", 0][2] == "3D FIX"
        assert home.content["ticker"][0] == "GPS 3D FIX"
        assert home.content["ticker"][1] == "POSITION FIXED"
        assert home.awareness[-1][1] == "3D"

        # A delayed slow worker from before a tab switch cannot restore an expired fix.
        held.got_at -= position.MAX_AGE + 1
        home.set_slow({"gps": (3, 7)})
        assert home.content["rack", 0][2] == "NO FIX"
        assert home.content["ticker"][0] == "GPS NO FIX"
        assert home.awareness[-1][1] == "NO FIX"

        home.tiles_view = True
        held.got_at = time.monotonic()
        home.refresh(False)
        assert home.awareness[-1][1] == "3D"
        assert "3D fix" in home.tiles[0][2]
        held.tpv = {"mode": 1}
        home.refresh(False)
        assert home.awareness[-1][1] == "NO FIX"
        assert "3D fix" not in home.tiles[0][2]
        snap["rails"]["GPS"] = "off"
        held.poll.reset_mock()
        home.refresh(True)
        held.poll.assert_not_called()
        assert home.awareness[-1][1] == "OFF"
    finally:
        home.close()
        home.deleteLater()
        app.processEvents()
