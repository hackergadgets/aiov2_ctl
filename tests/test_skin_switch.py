"""Live skin switches keep the visible page current and defer hidden pages."""
import pytest
from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QAbstractButton, QApplication, QLabel, QPushButton

from ops_gui import app, data, pixel, style


def test_live_skin_switch_defers_pages_and_cleans_up(monkeypatch, tmp_path, caplog, offline_layout):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark", "spectral_look": "ace_controls"})
    qt = QApplication.instance()
    win = app.build_window()
    home = win.pages["Home"]
    settings = win.pages["Settings"]
    assert style.SPECTRAL is None
    assert style.SPECTRAL_KEY not in data.load_settings()
    assert not style.DEPTH_CONTROLS
    buttons = settings.findChildren(QPushButton)
    assert "Ace Controls" not in {button.text() for button in buttons}
    depth = next(widget for widget in settings.findChildren(QAbstractButton)
                 if widget.accessibleName() == "Depth controls")
    assert not depth.isChecked()
    calls = []
    painted = []
    original_refresh = home.refresh_palette
    original_switch = style.switch

    class PaintWatcher(QObject):
        def eventFilter(self, widget, event):
            if event.type() == QEvent.Type.Paint and widget.objectName() == "skinSwitchOverlay":
                painted.append(True)
            return False

    watcher = PaintWatcher()
    qt.installEventFilter(watcher)

    def refresh_home():
        calls.append(("Home", style.SPECTRAL))
        original_refresh()

    def recolour_settings():
        calls.append(("Settings", style.SPECTRAL))
        if style.SPECTRAL == "cyber" and style.DEPTH_CONTROLS:
            raise ValueError("test page failure")

    def switch_with_overlay(*args, **kwargs):
        overlay = win.findChild(QLabel, "skinSwitchOverlay")
        assert overlay.isVisible()
        assert painted
        painted.clear()
        return original_switch(*args, **kwargs)

    monkeypatch.setattr(home, "refresh_palette", refresh_home)
    monkeypatch.setattr(settings, "recolour", recolour_settings, raising=False)
    monkeypatch.setattr(style, "switch", switch_with_overlay)

    def select(name):
        win.tabs.setCurrentIndex(win.names.index(name))

    def check_hidden_overlay():
        assert all(not label.isVisible() for label in win.findChildren(QLabel, "skinSwitchOverlay"))
        assert not win._switching_skin

    try:
        win.show()
        qt.processEvents()
        select("Settings")
        win.set_spectral_look("terminal")
        check_hidden_overlay()
        assert calls == [("Settings", "terminal")]
        assert win._needs_recolour == set(win.pages) - {"Settings"}
        select("Home")
        assert calls[-1] == ("Home", "terminal")
        assert home.pal == pixel.palette(home.mode)
        select("Settings")
        assert len(calls) == 2

        depth.click()
        assert depth.isChecked()
        assert data.load_settings()["depth_controls"] is True
        win.set_spectral_look("cyber")
        check_hidden_overlay()
        assert "Could not recolour page Settings" in caplog.text
        assert "Home" in win._needs_recolour
        win.set_spectral_look(None)
        check_hidden_overlay()
        assert calls[-1] == ("Settings", None)
        assert calls.count(("Home", "cyber")) == 0
        assert style.DEPTH_CONTROLS
        depth.click()
        assert not depth.isChecked()
        assert data.load_settings()["depth_controls"] is False
        select("Home")
        assert calls[-1] == ("Home", None)
        assert home.pal == pixel.palette(home.mode)
        assert "Home" not in win._needs_recolour

        def fail_switch(*args, **kwargs):
            raise RuntimeError("test switch failure")

        monkeypatch.setattr(style, "switch", fail_switch)
        with pytest.raises(RuntimeError, match="test switch failure"):
            win.set_spectral_look("cyber")
        check_hidden_overlay()
    finally:
        qt.removeEventFilter(watcher)
        offline_layout(win)
        style.set_depth_controls(False)
        original_switch(qt, None, save=False)
