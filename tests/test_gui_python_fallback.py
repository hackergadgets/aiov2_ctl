"""Exercise the tray import failure without starting a desktop or touching hardware."""
import builtins
import os
import sys
from unittest.mock import patch

import pytest

import aiov2_ctl as controller


@pytest.mark.parametrize("retried", [False, True])
def test_symlinked_venv_retries_system_python_once(tmp_path, retried, capsys):
    python = tmp_path / "python3"
    python.symlink_to("/usr/bin/python3")
    real_import = builtins.__import__

    def missing_qt(name, *args, **kwargs):
        if name.startswith("PyQt6"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    with patch.object(sys, "executable", str(python)), \
         patch.object(sys, "argv", ["aiov2_ctl.py", "--gui"]), \
         patch.object(controller, "has_desktop_session", return_value=True), \
         patch.object(controller.os, "geteuid", return_value=1000), \
         patch.dict(os.environ), patch("builtins.__import__", side_effect=missing_qt), \
         patch.object(controller.os, "execv", side_effect=SystemExit(0)) as retry:
        os.environ.pop("AIOV2_CTL_REEXEC", None)
        if retried:
            os.environ["AIOV2_CTL_REEXEC"] = "1"
        with pytest.raises(SystemExit) as result:
            controller.run_gui()
        if retried:
            assert result.value.code == 1
            retry.assert_not_called()
            assert "PyQt6 could not be imported" in capsys.readouterr().out
        else:
            assert result.value.code == 0
            retry.assert_called_once_with("/usr/bin/python3",
                                          ["/usr/bin/python3", controller.__file__, "--gui"])
            assert os.environ["AIOV2_CTL_REEXEC"] == "1"


@pytest.mark.parametrize("desktop,gnome", [("ubuntu:GNOME", True), ("XFCE", False)])
def test_no_tray_window_shows_desktop_help_and_keeps_actions(monkeypatch, desktop, gnome):
    from unittest.mock import Mock
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    if not isinstance(app, widgets.QApplication):
        pytest.skip("Requires a widget application")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
    lock, launch, session = object(), Mock(), Mock()

    def inspect_window():
        window = next(w for w in app.topLevelWidgets() if w.isVisible() and w.windowTitle() == "AIOv2 Tools")
        try:
            assert window._instance_lock is lock
            label = window.findChild(widgets.QLabel)
            assert label.wordWrap()
            assert ("gnome-shell-extension-appindicator" in label.text()) == gnome
            buttons = {b.text(): b for b in window.findChildren(widgets.QPushButton)}
            buttons["Open Ops"].click()
            launch.assert_called_once_with("ops", "/fake")
            buttons["Quit"].click()
            session.quit.assert_called_once_with()
        finally:
            window.close()
        return 0

    session.exec.side_effect = inspect_window
    assert controller.run_tray_fallback_window(session, lock, [("ops", "/fake", "Open Ops")], launch) == 0


def test_gnome_guidance_and_shortcut_failure_fit_large_fonts(monkeypatch):
    from unittest.mock import Mock
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    session = Mock()
    launch = Mock(side_effect=["failed", "already", "opened"])
    original = widgets.QWidget

    class LargeFontWindow(original):
        def __init__(self):
            super().__init__()
            self.setStyleSheet("QLabel, QPushButton { font-size: 14pt; }")

    monkeypatch.setattr(widgets, "QWidget", LargeFontWindow)

    def inspect_window():
        window = next(w for w in app.topLevelWidgets() if isinstance(w, LargeFontWindow))
        try:
            label = window.findChild(widgets.QLabel)
            buttons = {b.text(): b for b in window.findChildren(widgets.QPushButton)}
            for expected in (None, "Could not open", "already open", ""):
                if expected is not None:
                    buttons["Open uConsole Ops"].click()
                window.layout().activate()
                assert "gnome-shell-extension-appindicator" in label.text()
                assert ("Could not open" in label.text()) == (expected == "Could not open")
                assert ("already open" in label.text()) == (expected == "already open")
                assert label.heightForWidth(label.width()) <= label.height()
                assert window.height() <= 480
            assert launch.call_count == 3
        finally:
            window.close()
            window.deleteLater()
        return 0

    session.exec.side_effect = inspect_window
    assert controller.run_tray_fallback_window(session, object(), controller.OPS_SHORTCUTS, launch) == 0


def test_no_tray_window_opens_both_shortcuts_and_quits():
    """Use a separate event loop so Quit cannot interrupt another GUI test."""
    import subprocess
    from pathlib import Path
    pytest.importorskip("PyQt6.QtWidgets")
    script = """
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QPushButton
import aiov2_ctl as controller

app = QApplication([])
lock = object()
opened = []
shortcuts = [('app', '/fake/app', 'Ops'), ('console', '/fake/console', 'Console')]
def exercise():
    window, = app.topLevelWidgets()
    assert window.isVisible() and window._instance_lock is lock
    buttons = {button.text(): button for button in window.findChildren(QPushButton)}
    for name in ('Ops', 'Console', 'Quit'):
        buttons[name].click()
QTimer.singleShot(0, exercise)
QTimer.singleShot(3000, lambda: app.exit(2))
assert controller.run_tray_fallback_window(app, lock, shortcuts, lambda *a: opened.append(a)) == 0
assert opened == [('app', '/fake/app'), ('console', '/fake/console')]
"""
    subprocess.run([sys.executable, "-c", script], cwd=Path(controller.__file__).parent,
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), check=True, timeout=15)
