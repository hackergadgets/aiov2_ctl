"""Run the Settings selector wiring on real Qt controls without starting any services."""
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import screensaver

qt = pytest.importorskip("PyQt6.QtWidgets")


@pytest.fixture
def ui():
    from PyQt6.QtCore import QSignalBlocker, Qt
    from PyQt6.QtGui import QFont

    app = qt.QApplication.instance() or qt.QApplication([])
    values = {"saver_on": True, "saver_kind": "stars", "saver_minutes": 5, "saver_lock_minutes": 10}
    win = SimpleNamespace(flag=values.get, set_font_family=Mock(), set_saver=Mock(return_value=False))

    def onoff(callback):
        switch = qt.QCheckBox()
        switch.clicked.connect(callback)
        return switch

    # Isolate just these two sections, including their actual signal connections.
    path = Path(__file__).resolve().parents[1] / "ops_gui" / "settings_ui.py"
    src = path.read_text()

    def section(start, end):
        first = src.index(start)
        return dedent(src[first:src.index(end, first)])

    scope = dict(win=win, Qt=Qt, QSignalBlocker=QSignalBlocker, QFont=QFont,
                 QFontComboBox=qt.QFontComboBox, QComboBox=qt.QComboBox,
                 button=qt.QPushButton, onoff=onoff, screensaver=screensaver,
                 desktop_saver=SimpleNamespace(LOCK_MINUTES=(0, 5, 10), installed=lambda: {}),
                 setting=lambda *args: None, v=None)
    font = section("    font_box = QFontComboBox()", "    font_row.addWidget")
    exec("def build_font():\n" + indent(font, "    ") + "    return locals()\n", scope)
    scope.update(scope["build_font"]())
    exec(section("    def refresh_saver():", "    lock_wait.setEnabled("), scope)
    controls = SimpleNamespace(**scope, values=values)
    controls.refresh_font()
    controls.refresh_saver()
    yield controls
    for widget in scope.values():
        if isinstance(widget, qt.QWidget):
            widget.close()
    app.processEvents()


@pytest.mark.parametrize("name,key", [("saver_box", "saver_on"), ("saver_kind", "saver_kind"),
                                      ("saver_wait", "saver_minutes"), ("lock_wait", "saver_lock_minutes")])
def test_saver_reverts_and_retries_once(ui, name, key):
    control = getattr(ui, name)
    before = ui.values[key]
    if name == "saver_box":
        read, change, after = control.isChecked, control.click, not before
    else:
        read, change, after = control.currentData, lambda: control.setCurrentIndex(0), control.itemData(0)
    assert read() == before and before != after
    change()
    ui.win.set_saver.assert_called_once_with(key, after)
    assert read() == before
    ui.win.set_saver.side_effect = ui.values.__setitem__
    change()
    ui.refresh_saver()
    assert ui.win.set_saver.call_count == 2 and read() == after


def test_same_font_retry_after_failed_change_from_app_default(ui):
    box = ui.font_box
    assert box.currentIndex() == -1 and ui.font_own.isChecked()
    family = box.itemText(0)
    box.setCurrentIndex(0)
    ui.win.set_font_family.assert_called_once_with(family)
    assert box.currentIndex() == -1 and ui.font_own.isChecked()
    ui.win.set_font_family.side_effect = lambda value: ui.values.update(font=value)
    box.setCurrentIndex(0)
    assert ui.win.set_font_family.call_count == 2
    assert box.currentText() == family and not ui.font_own.isChecked()
    ui.win.set_font_family.side_effect = None
    ui.font_own.click()
    assert box.currentText() == family and not ui.font_own.isChecked()
    assert ui.win.set_font_family.call_count == 3


def test_font_refresh_preserves_edit_and_does_not_write(ui):
    box = ui.font_box
    ui.values["font"] = box.itemText(0)
    ui.refresh_font()
    box.lineEdit().selectAll()
    ui.refresh_font()
    assert box.lineEdit().selectedText() == ui.values["font"]
    ui.win.set_font_family.assert_not_called()


def test_rejected_explicit_family_returns_to_previous_font(ui):
    box = ui.font_box
    if box.count() < 2:
        pytest.skip("Two font families required")
    ui.values["font"] = box.itemText(0)
    ui.refresh_font()
    for _ in range(2):
        box.setCurrentIndex(1)
        assert box.currentIndex() == 0 and box.currentFont().family() == ui.values["font"]
    assert ui.win.set_font_family.call_count == 2
