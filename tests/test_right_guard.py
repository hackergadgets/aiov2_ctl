"""Right clicks must not perform the primary action of a painted control."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtTest import QTest

from ops_gui import clicks, colourpicker, home_panel

LEFT = Qt.MouseButton.LeftButton
RIGHT = Qt.MouseButton.RightButton


@pytest.fixture
def panel(monkeypatch):
    monkeypatch.setattr(home_panel, "safe_shutdown_state", lambda: False)
    monkeypatch.setattr(home_panel, "toggle_safe_shutdown", Mock())
    win = SimpleNamespace(presentation_suspended=True, names=["Home", "Files"], goto=Mock(), settings={})
    home = home_panel.build_panel(win)
    home.resize(1256, 560)
    yield home, win
    home.deleteLater()


@pytest.mark.parametrize("kind", ["power", "key", "view"])
def test_home_primary_actions_need_left_button(panel, kind):
    home, _ = panel
    home.activate = Mock()
    pos = QRect(*dict(home.nav_targets())[kind, 0]).center()
    QTest.mousePress(home, RIGHT, pos=pos)
    assert home.pressed is None
    QTest.mouseRelease(home, RIGHT, pos=pos)
    home.activate.assert_not_called()
    QTest.mouseClick(home, LEFT, pos=pos)
    home.activate.assert_called_once_with((kind, 0))


def test_home_tile_only_opens_after_menu_choice(panel):
    home, win = panel
    home.tiles_view = True
    home.tiles = (("Files",),)
    pos = QRect(*dict(home.nav_targets())["tile", 0]).center()
    home._menu_rail = "previous"
    QTest.mouseClick(home, RIGHT, pos=pos)
    win.goto.assert_not_called()
    assert clicks.context_menu_items(*home.menu_target_at(pos)) == [("open", "Open tab")]
    win.goto.assert_not_called()
    home.menu_do("open")
    win.goto.assert_called_once_with(1)


def test_interface_menu_rechecks_tab_availability(panel):
    home, win = panel
    win.names.append("Network")
    home.content["link", 0] = {"state": "LINK"}
    pos = QRect(*dict(home.nav_targets())["interface", 0]).center()
    QTest.mouseClick(home, RIGHT, pos=pos)
    assert home.menu_target_at(pos) == ("home_app", {})
    win.names.pop()
    home.menu_do("open")
    win.goto.assert_not_called()


def test_picker_right_drag_never_changes_or_commits_colour():
    picker = colourpicker.SquareAndStrip()
    changes = []
    picker.moved.connect(lambda *args: changes.append(args))
    try:
        a, b = QPoint(35, 44), QPoint(62, 58)
        QTest.mousePress(picker, RIGHT, pos=a)
        QTest.mouseMove(picker, b)
        QTest.mouseRelease(picker, RIGHT, pos=b)
        assert not changes
        QTest.mousePress(picker, LEFT, pos=a)
        QTest.mouseMove(picker, b)
        QTest.mouseRelease(picker, RIGHT, pos=a)
        assert not any(change[-1] for change in changes)
        QTest.mouseRelease(picker, LEFT, pos=b)
        assert [change[-1] for change in changes] == [False, False, True]
    finally:
        picker.deleteLater()
