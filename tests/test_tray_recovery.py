"""Check the running tray can survive desktop panel restarts."""
import pytest

import aiov2_ctl as ctl


def test_panel_loss_and_return(monkeypatch):
    qt = pytest.importorskip("PyQt6.QtWidgets")
    app = qt.QApplication.instance() or qt.QApplication([])
    original = app.quitOnLastWindowClosed()
    monkeypatch.setattr(ctl, "ops_shortcuts", lambda: [])
    lock = object()
    online = False
    tick = ctl._tray_watch(app, lock, lambda: online)

    def windows():
        return [w for w in app.topLevelWidgets() if getattr(w, "_instance_lock", None) is lock and w.isVisible()]

    try:
        app.setQuitOnLastWindowClosed(False)
        for _ in range(2):
            tick()
        online = True
        tick()
        online = False
        tick()
        assert not windows()
        tick()
        tick()
        first, = windows()
        assert app.quitOnLastWindowClosed()
        tick()
        assert windows() == [first]
        online = True
        tick()
        assert not windows() and not app.quitOnLastWindowClosed()
        online = False
        for _ in range(3):
            tick()
        second, = windows()
        assert second is not first
    finally:
        online = True
        tick()
        app.setQuitOnLastWindowClosed(original)
