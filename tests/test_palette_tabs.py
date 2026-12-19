"""Real offscreen palette with a simulated live tab order and no hardware."""
import subprocess
import threading
from unittest.mock import Mock

from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QDialog, QLineEdit, QListWidget

from ops_gui import app, data


def test_open_apps_from_palette_rechecks_the_visible_layout(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=FileNotFoundError))
    monkeypatch.setattr(data, "has_ethernet", lambda: False)
    monkeypatch.setattr(data, "fetch_snapshot", Mock(side_effect=AssertionError))
    data.save_settings({"guided_tour_seen": True, "theme": "dark"})
    win = app.build_window()
    original = win.names
    win.goto = Mock()
    initial = ["Home"] + [f"Page {i}" for i in range(13)] + ["Apps", "Settings"]

    def pick(dialog):
        dialog.findChild(QLineEdit).setText("Apps")
        results = dialog.findChild(QListWidget)
        assert results.count() == 1
        assert results.currentItem().text() == "Open Apps"
        win.names = changed
        dialog.findChild(QLineEdit).returnPressed.emit()

    monkeypatch.setattr(QDialog, "exec", pick)
    try:
        for changed in (initial, ["Home", "Apps"], initial[:14] + ["Settings"]):
            win.names = initial
            win.goto.reset_mock()
            win.open_palette()
            if "Apps" in changed:
                win.goto.assert_called_once_with(changed.index("Apps"))
            else:
                win.goto.assert_not_called()
    finally:
        win.names = original
        win.close()
        win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
