"""Exercise the Debug page using temporary settings and synthetic report data."""
import subprocess
import threading
from unittest.mock import Mock

from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QFileDialog, QLabel, QPushButton

from ops_gui import app, data, dialogs, reports


def test_debug_preview_protects_exports_and_explains_deletion(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=FileNotFoundError))
    monkeypatch.setattr(data, "has_ethernet", lambda: False)
    monkeypatch.setattr(data, "fetch_snapshot", Mock(side_effect=AssertionError))
    monkeypatch.setattr(reports, "clear_all", Mock())
    monkeypatch.setattr(dialogs, "info", Mock())
    data.save_settings({"guided_tour_seen": True, "theme": "dark", "debug_log": False})
    win = app.build_window()
    try:
        settings = win.pages["Settings"]
        debug = next(settings.widget(i) for i in range(settings.count()) if settings.tabText(i) == "Debug")
        buttons = {b.text(): b for b in debug.findChildren(QPushButton)}
        assert any("on for beta" in lab.text() for lab in debug.findChildren(QLabel))
        win.ask = Mock(return_value=False)
        buttons["Delete"].click()
        for term in ("Bluetooth", "Everything", "recovery", "CSV", "GPX", "GeoJSON", "encyclopedia"):
            assert term in win.ask.call_args.args[0]
        reports.clear_all.assert_not_called()

        target = tmp_path / "report.txt"
        target.write_text("old")
        target.chmod(0o644)
        choose = Mock(return_value=(str(target), ""))
        monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
        assert not buttons["Save to file"].isEnabled()
        win.bridge.report.emit("Temporary report")
        buttons["Save to file"].click()
        assert target.read_text() == "Temporary report"
        assert target.stat().st_mode & 0o777 == 0o600
        link = tmp_path / "link.txt"
        link.symlink_to(target)
        choose.return_value = (str(link), "")
        win.bridge.report.emit("Replacement")
        buttons["Save to file"].click()
        dialogs.info.assert_called_once()
        assert link.is_symlink() and target.read_text() == "Temporary report"
    finally:
        win.close()
        win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
