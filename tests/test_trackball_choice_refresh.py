"""The pressed delay always reflects the effective value, even before a page refresh."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QApplication, QCheckBox, QPushButton, QVBoxLayout, QWidget

from ops_gui.settings_sections import build_accessibility


@pytest.mark.parametrize("confirmed", [True, False])
def test_trackball_choice_settles_immediately(confirmed):
    app = QApplication.instance() or QApplication([])
    root = QWidget()
    layout = QVBoxLayout(root)
    settings = {}
    buttons = {}

    def change(ms):
        if confirmed:
            settings["trackball_longpress_ms"] = ms
        return confirmed

    def choices(options, chosen):
        holder = QWidget()
        for value, label in options:
            key = QPushButton(label, holder)
            key.setCheckable(True)
            key.clicked.connect(lambda _checked, ms=value: chosen(ms))
            buttons[value] = key
        return holder, buttons

    win = SimpleNamespace(flag=settings.get, trackball_left_click=True, set_trackball_ms=Mock(side_effect=change))
    try:
        _, _, _, refresh = build_accessibility(
            win, root, [], lambda: (root, layout), lambda lay: (lay, lay), lambda title, col: col,
            lambda callback: QCheckBox(), lambda col, title, note, widget: col.addWidget(widget), choices)
        refresh()
        assert buttons[500].isChecked()
        buttons[800].click()
        expected = 800 if confirmed else 500
        assert [ms for ms, key in buttons.items() if key.isChecked()] == [expected]
        win.set_trackball_ms.assert_called_once_with(800)
        buttons[expected].click()
        assert [ms for ms, key in buttons.items() if key.isChecked()] == [expected]
        assert win.set_trackball_ms.call_count == 2
    finally:
        root.close()
        root.deleteLater()
        app.processEvents()
