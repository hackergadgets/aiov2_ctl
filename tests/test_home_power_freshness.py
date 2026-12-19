from types import SimpleNamespace
from unittest.mock import Mock

from ops_gui.home_panel import _power_block


def test_failed_refresh_clears_charge_animation_draw_and_runtime_until_recovery():
    saved = {"power": {"capacity": 58, "status": "Charging", "power": 2.3}}
    win = SimpleNamespace(snap=saved, display_snapshot=lambda: saved)
    live = _power_block(win, 100, 450, 9, True)
    assert live[:3] == (58, "CHARGING", "+2.30W")
    assert live[5:7] == (True, 9)
    win.snap = {}
    win.runtime = Mock()
    assert _power_block(win, 101, 450, 10, True) == (None, "STALE", "", "dim", False, False, 0, True)
    win.runtime.estimate.assert_not_called()
    win.snap = {"power": {"capacity": 57, "status": "Discharging", "power": -1.2}}
    win.runtime = None
    recovered = _power_block(win, 102, 450, 11, True)
    assert recovered[:3] == (57, "DISCHARGING", "-1.20W")
    assert recovered[5:7] == (False, 0)


def test_no_gauge_or_no_first_sample_does_not_show_charging():
    for snap in ({}, {"power": {"status": "Charging"}}):
        win = SimpleNamespace(snap=snap, display_snapshot=lambda: snap)
        assert _power_block(win, 100, 450, 9, False) == (None, "NO READING", "", "dim", False, False, 0, False)


def test_home_ticker_uses_current_block_and_drops_stale_charge():
    from ops_gui.home_panel import _ticker_power

    saved = {"power": {"capacity": 63, "status": "Charging"}}
    win = SimpleNamespace(snap=saved, display_snapshot=lambda: saved)
    assert _ticker_power(_power_block(win, 100, 450, 1, False)) == {
        "pct": 63, "charging": True, "state": "CHARGING"}
    win.snap = {}
    assert _ticker_power(_power_block(win, 101, 450, 2, False)) == {
        "pct": None, "charging": False, "state": "STALE"}
