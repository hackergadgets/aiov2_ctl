"""A quick rail cycle with the position consumer hidden must invalidate its fix."""
from ops_gui import app, data, position


def test_snapshot_withdraws_fix_without_a_panel_poll(offline_layout):
    win = app.build_window()
    try:
        held = position.shared(win)
        win.snap = {"rails": {"GPS": "on"}}
        held.take({"mode": 3, "lat": 51, "lon": 1})
        win.show_snapshot(data.SnapshotResult({"rails": {"GPS": "on"}}, 100, None))
        assert held.current()["lat"] == 51
        win.show_snapshot(data.SnapshotResult({"rails": {"GPS": "off"}}, 101, None))
        assert held.current() is None
        win.show_snapshot(data.SnapshotResult({"rails": {"GPS": "on"}}, 102, None))
        assert held.current() is None
        held.take({"mode": 2, "lat": 52, "lon": 1})
        win.show_snapshot(data.SnapshotResult({}, None, "Board unavailable"))
        assert held.current() is None
    finally:
        offline_layout(win)
