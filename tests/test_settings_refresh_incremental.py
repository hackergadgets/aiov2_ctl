"""Entering Settings leaves its widgets alone when nothing it shows has changed, and still updates at once when
something has. Window.paintEvent paints only the dirty rect, with the same pixels as a full paint."""
import pytest
from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtGui import QColor, QImage, QPixmap, QRegion
from PyQt6.QtWidgets import QAbstractButton, QApplication, QLabel, QPushButton, QWidget

from ops_gui import app, data, settings_ui, style, watchlist


@pytest.fixture
def win(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(watchlist, "WATCHLIST_PATH", str(tmp_path / "watchlist.json"))
    data.save_settings({"theme": "dark", "guided_tour_seen": True, "reduce_motion": True})
    qt = QApplication.instance()
    previous = style.DEPTH_CONTROLS, style.SPECTRAL, style.theme()
    w = app.build_window()
    w.resize(1280, 480)
    w.show()
    qt.processEvents()
    try:
        yield w
    finally:
        w.close()
        w.deleteLater()
        qt.processEvents()
        # Depth and Spectral belong to the whole Qt worker, even after the window closes.
        depth, look, theme = previous
        style.set_depth_controls(depth)
        style.switch(qt, look, theme, save=False)


def switch_named(w, name):
    return next(b for b in w.pages["Settings"].findChildren(QAbstractButton) if b.accessibleName() == name)


class Calls:
    """Counts setText, setChecked and setStyleSheet made on the Settings page while active."""

    def __init__(self, monkeypatch, root):
        self.calls = []
        for cls, name in ((QLabel, "setText"), (QAbstractButton, "setChecked"), (QWidget, "setStyleSheet")):
            orig = getattr(cls, name)

            def spy(widget, *a, _orig=orig, _name=name):
                if root.isAncestorOf(widget):
                    self.calls.append((_name, type(widget).__name__, a[:1]))
                return _orig(widget, *a)
            monkeypatch.setattr(cls, name, spy)


def test_unchanged_revisit_skips_the_refresh_and_a_change_still_shows(win, monkeypatch):
    settings_page = win.pages["Settings"]
    win.settings_refresh()                      # the first refresh shows everything
    calls = Calls(monkeypatch, settings_page)
    win.settings_refresh()
    assert calls.calls == []                    # nothing changed: no widget is touched

    ack = switch_named(win, "Ask for acknowledgement")
    was = ack.isChecked()
    win.set_flag("mesh_want_ack", not was)
    win.settings_refresh()
    assert ack.isChecked() is (not was)

    depth = switch_named(win, "Depth controls")
    win.set_depth_controls(not depth.isChecked())
    win.settings_refresh()
    assert depth.isChecked() is bool(win.flag(style.DEPTH_KEY))

    win.set_theme_choice("light")
    win.settings_refresh()
    light = next(b for b in settings_page.findChildren(QPushButton) if b.text() == "Light")
    assert light.isChecked()

    calls.calls.clear()
    win.settings_refresh()
    assert calls.calls == []


def test_refresh_never_sets_identical_text(win, monkeypatch):
    settings_page = win.pages["Settings"]
    win.settings_refresh()
    win.set_flag("mesh_want_ack", not win.flag("mesh_want_ack"))   # forces a full refresh
    same = []
    orig = QLabel.setText

    def spy(label, text):
        if settings_page.isAncestorOf(label) and label.text() == text:
            same.append(text)
        return orig(label, text)
    monkeypatch.setattr(QLabel, "setText", spy)
    win.settings_refresh()
    assert same == [], same


def test_set_text_helper_skips_identical():
    lab = QLabel("one")
    seen = []
    lab.setText = lambda t: seen.append(t)
    settings_ui.set_text(lab, "one")
    settings_ui.set_text(lab, "two")
    assert seen == ["two"]


def _digest(pm):
    img = pm.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    return bytes(img.constBits().asstring(img.sizeInBytes()))


@pytest.mark.parametrize("look", [None, "orbiter"])
def test_window_paint_covers_only_the_dirty_rect_with_full_paint_pixels(win, monkeypatch, look):
    if look:
        win.set_spectral_look(look)
        QApplication.instance().processEvents()
    W = type(win)
    flags = QWidget.RenderFlag.DrawWindowBackground

    def bg(region=None):
        pm = QPixmap(win.size())
        pm.fill(QColor("#ff00ff"))
        win.render(pm, QPoint(), region if region is not None else QRegion(), flags)
        return pm

    full = bg().toImage()
    rect = QRect(333, 77, 41, 23)
    boxes = []
    orig_tiled, orig_part = W._paint_tiled, W._paint_part
    monkeypatch.setattr(W, "_paint_tiled", staticmethod(lambda p, *box: (boxes.append(box[:4]), orig_tiled(p, *box))))
    monkeypatch.setattr(W, "_paint_part", staticmethod(lambda p, *box: (boxes.append(box[:4]), orig_part(p, *box))))
    part = bg(QRegion(rect)).toImage()
    assert boxes and all(b == (rect.x(), rect.y(), rect.width(), rect.height()) for b in boxes)
    for x in range(rect.left(), rect.right() + 1):
        for y in range(rect.top(), rect.bottom() + 1):
            # render() puts the source region's top left at the target offset
            assert part.pixel(x - rect.x(), y - rect.y()) == full.pixel(x, y)
    assert part.pixel(rect.width(), 0) == QColor("#ff00ff").rgba()                # outside stays untouched


def test_retention_failure_never_arms_cleanup_or_retries_save(win, monkeypatch):
    from unittest.mock import Mock
    from PyQt6.QtWidgets import QComboBox

    win.settings["capture_keep_days"] = 30
    win.settings_refresh()
    combo = next(w for w in win.pages["Settings"].findChildren(QComboBox)
                 if w.itemText(0) == "Keep indefinitely")
    save = Mock(return_value=False)
    say = Mock()
    monkeypatch.setattr(data, "save_settings", save)
    monkeypatch.setattr(win, "say", say)
    combo.setCurrentIndex(combo.findData(7))
    save.assert_called_once()
    assert win.settings["capture_keep_days"] == 0
    win.settings_refresh()
    assert combo.currentIndex() == -1
    assert "paused" in say.call_args.args[0]
    save.return_value = True
    combo.setCurrentIndex(combo.findData(0))
    assert save.call_count == 2
    combo.setCurrentIndex(combo.findData(14))
    assert save.call_count == 3
    assert win.settings["capture_keep_days"] == combo.currentData() == 14


def test_failed_display_save_reports_uncertainty(win, monkeypatch):
    from unittest.mock import Mock

    say = Mock()
    monkeypatch.setattr(win, "say", say)
    monkeypatch.setattr(data, "save_settings", lambda values: False)
    win.set_flag("reduce_motion", False)
    assert win.flag("reduce_motion") is False
    assert "save" in say.call_args.args[0]
