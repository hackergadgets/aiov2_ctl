"""A closed window must stop receiving events intended for the next window."""
from unittest.mock import Mock

from PyQt6.QtCore import QCoreApplication, QEvent, QObject

from ops_gui import app, data


def test_cancelled_exit_keeps_input_but_accepted_exit_releases_it(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(data, "fetch_snapshot", lambda **kw: data.SnapshotResult({}, None, "Offline"))
    data.save_settings({"theme": "dark", "seen_tour": True})
    win = app.build_window()
    other = QObject()
    media = Mock(return_value=None)
    original = win.pages.get("Files")
    guard = Mock()
    guard.lock_for_exit.return_value = False
    try:
        win.pages["Files"] = guard
        assert not win.close()
        assert win.timer.isActive()
        if original is None:
            del win.pages["Files"]
        else:
            win.pages["Files"] = original
        monkeypatch.setattr(win, "media_page", media)
        QCoreApplication.sendEvent(other, QEvent(QEvent.Type.User))
        assert media.called
        assert win.close()
        media.reset_mock()
        QCoreApplication.sendEvent(other, QEvent(QEvent.Type.User))
        assert not media.called
        for timer in (win.timer, win.peek_timer, win.idle_timer):
            assert not timer.isActive()
    finally:
        guard.lock_for_exit.return_value = True
        if not win._closing:
            win.close()


def test_late_home_result_after_qt_deletes_the_bridge():
    from PyQt6 import sip
    from PyQt6.QtCore import pyqtSignal
    from ops_gui.home_panel import deliver_slow

    class Receiver(QObject):
        got = pyqtSignal(dict)

    received = []
    bridge = Receiver()
    bridge.got.connect(received.append)
    deliver_slow(bridge, {"sample": 1})
    sip.delete(bridge)
    deliver_slow(bridge, {"sample": 2})
    assert received == [{"sample": 1}]
