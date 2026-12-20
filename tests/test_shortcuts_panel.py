"""Offline navigation and editing. No tab is opened and no real settings are read."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

qt = pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402

from ops_gui import data, dialogs, shortcuts_panel as shortcuts, style  # noqa: E402


@pytest.fixture
def ui(monkeypatch):
    app = qt.QApplication.instance() or qt.QApplication([])
    disk = {"theme": "light"}
    monkeypatch.setattr(data, "load_settings", lambda: disk.copy())

    def save(values):
        disk.clear()
        disk.update(values)
        return True

    monkeypatch.setattr(data, "save_settings", save)
    win = SimpleNamespace(names=["Home", "Shortcuts", *shortcuts.PREFERRED, "Help"], settings={}, goto=Mock())
    page = shortcuts.build_panel(win)
    page.resize(1280, 480)
    page.show()
    app.processEvents()
    yield page, win, disk, app
    page.close()
    page.deleteLater()
    app.processEvents()


def choose(monkeypatch, caption, target=None):
    def show(dialog):
        picker = dialog.findChild(qt.QComboBox)
        assert picker.findText("Shortcuts") == -1
        if target:
            assert picker.findText(target) >= 0
            picker.setCurrentText(target)
        button = next(b for b in dialog.findChildren(qt.QPushButton) if b.text() == caption)
        assert button.isEnabled()
        button.click()
        return dialog.result()

    monkeypatch.setattr(qt.QDialog, "exec", show)


def test_visible_names_are_resolved_at_press_and_on_refresh(ui):
    page, win, disk, app = ui
    assert page.values == list(shortcuts.PREFERRED)
    win.names.reverse()
    page.tiles[0].click()
    win.goto.assert_called_once_with(win.names.index("GPS"))
    page.tiles[1].setFocus()
    page.refresh()
    page.refresh()
    assert page.tiles[1].hasFocus()
    win.settings[shortcuts.KEY] = page.values.copy()
    win.names.remove("GPS")
    page.tiles[0].click()
    assert "Unavailable" in page.tiles[0].accessibleName()
    assert win.goto.call_count == 1 and shortcuts.KEY not in disk
    win.names.insert(0, "GPS")
    page.refresh()
    QTest.keyClick(page.tiles[0], Qt.Key.Key_Return)
    win.goto.assert_called_with(0)


def test_assign_swap_clear_reset_and_cancel(ui, monkeypatch):
    from PyQt6.QtGui import QContextMenuEvent
    page, win, disk, app = ui
    choose(monkeypatch, "Assign", "Help")
    event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, page.tiles[0].rect().center())
    app.sendEvent(page.tiles[0], event)
    assert disk[shortcuts.KEY][0] == "Help" and disk["theme"] == "light"
    page.edit.click()
    choose(monkeypatch, "Move")
    page.tiles[0].click()
    page.tiles[2].click()
    assert disk[shortcuts.KEY][:3] == ["Decoders", "Radio", "Help"]
    choose(monkeypatch, "Clear")
    page.tiles[1].click()
    assert disk[shortcuts.KEY][1] == ""
    choose(monkeypatch, "Cancel", "GPS")
    page.tiles[1].click()
    assert disk[shortcuts.KEY][1] == ""
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: False)
    page.reset.click()
    assert page.values[1] == ""
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **k: True)
    page.reset.click()
    assert shortcuts.KEY not in disk and shortcuts.KEY not in win.settings
    assert page.values == list(shortcuts.PREFERRED)
    win.goto.assert_not_called()


def test_no_false_save_or_arbitrary_target(ui, monkeypatch):
    page, win, disk, app = ui
    win.settings[shortcuts.KEY] = ["not-a-tab", {}, None] + [""] * 6
    page.refresh()
    assert page.values[1:3] == ["", ""]
    choose(monkeypatch, "Assign", "Help")
    warn = Mock()
    monkeypatch.setattr(dialogs, "info", warn)
    monkeypatch.setattr(data, "save_settings", lambda _: False)
    page.tiles[0].click()
    warn.assert_called_once()
    assert page.values[0] == "not-a-tab" and shortcuts.KEY not in disk
    win.goto.assert_not_called()


@pytest.mark.parametrize("height", [320, 480, 720])
@pytest.mark.parametrize("depth", [True, False])
def test_three_rows_and_keyboard_scroll(ui, height, depth):
    page, win, disk, app = ui
    previous = style.DEPTH_CONTROLS, style.SPECTRAL, style.theme()
    try:
        style.set_depth_controls(depth)
        style.switch(app, None, "dark" if depth else "light", save=False)
        page.resize(1280, height)
        page.edit.click()
        for _ in range(4):
            app.processEvents()
        viewport = page.scroll.viewport()
        assert page.size().height() == height
        assert all(viewport.rect().contains(t.geometry()) for t in page.tiles)
        assert page.scroll.horizontalScrollBar().maximum() == 0
        assert page.scroll.verticalScrollBar().maximum() == 0
        page.add.click()
        app.processEvents()
        assert len(disk[shortcuts.KEY]) == 12
        assert page.scroll.verticalScrollBar().maximum() > 0
        page.tiles[0].setFocus()
        for i in (0, 3, 6):
            QTest.keyClick(page.tiles[i], Qt.Key.Key_Down)
            app.processEvents()
        assert page.tiles[9].hasFocus()
        assert viewport.rect().contains(page.tiles[9].mapTo(viewport, page.tiles[9].rect().bottomRight()))
        assert page.edit.isVisible()
        win.goto.assert_not_called()
    finally:
        style.set_depth_controls(previous[0])
        style.switch(app, previous[1], previous[2], save=False)
