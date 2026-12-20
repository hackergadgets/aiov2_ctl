"""Screen changes during right-drag must not reorder the main strip or trigger Back."""

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import QObject, QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtTest import QTest

from ops_gui.foldertabs import FolderTabBar


@pytest.fixture
def bar(monkeypatch):
    class Screens(QObject):
        screenAdded = pyqtSignal(object)
        screenRemoved = pyqtSignal(object)

    screens = Screens()
    monkeypatch.setattr(QGuiApplication, "instance", lambda: screens)
    widget = FolderTabBar()
    for title in ("Home", "Files", "Settings"):
        widget.addTab(title)
    widget.enable_reorder()
    widget.resize(420, 46)
    widget.show()
    yield widget
    widget.close()
    widget.deleteLater()


def drag(bar, delta):
    start = bar.tabRect(0).center()
    QTest.mousePress(bar, Qt.MouseButton.RightButton, pos=start)
    end = start + delta
    QTest.mouseMove(bar, end)
    QTest.mouseRelease(bar, Qt.MouseButton.RightButton, pos=end)
    return bar.mapToGlobal(end)


def test_unplug_during_drag(bar):
    drag(bar, QPoint(350, 0))
    QGuiApplication.instance().screenRemoved.emit(bar.screen())
    assert bar.end_right_drag()
    assert bar.tabText(0) == "Home"
    assert bar.currentIndex() == 0


def test_reconnecting_screen_invalidates_old_drop_but_allows_a_fresh_drag(bar):
    start = bar.tabRect(0).center()
    end = start + QPoint(350, 0)
    QTest.mousePress(bar, Qt.MouseButton.RightButton, pos=start)
    QTest.mouseMove(bar, end)
    # The desktop may reflow without the pointer leaving the original screen.
    QGuiApplication.instance().screenAdded.emit(object())
    QTest.mouseRelease(bar, Qt.MouseButton.RightButton, pos=end)
    assert bar.end_right_drag(bar.mapToGlobal(end))
    assert bar.tabText(0) == "Home"
    assert bar.end_right_drag(drag(bar, QPoint(350, 0)))
    assert bar.tabText(2) == "Home"


def test_cross_screen_release_cancels_reorder(bar, monkeypatch):
    end = drag(bar, QPoint(350, 0))
    monkeypatch.setattr(QGuiApplication, "screenAt", lambda point: object())
    assert bar.end_right_drag(end)
    assert bar.tabText(0) == "Home"


def test_vertical_drag_consumed_and_click_still_available(bar):
    end = drag(bar, QPoint(0, 80))
    assert bar.end_right_drag(end)
    assert bar.tabText(0) == "Home"
    assert not bar.end_right_drag(drag(bar, QPoint(1, 1)))


def test_local_reorder_still_commits_once(bar):
    end = drag(bar, QPoint(350, 0))
    assert bar.end_right_drag(end)
    assert bar.tabText(2) == "Home"
    assert not bar.end_right_drag(end)


def menu(bar, index):
    from ops_gui.clicks import context_menu_items
    spec = bar.menu_target_at(bar.tab_area(index).center())
    return context_menu_items(*spec) if spec else []


def test_context_click_does_not_select_a_tab_until_chosen(bar, monkeypatch):
    monkeypatch.setattr(QGuiApplication, "screenAt", lambda point: None)
    assert not bar.end_right_drag(drag(bar, QPoint(1, 1)))
    assert menu(bar, 0) == [("right", "Move right")]
    assert menu(bar, 1) == [("open", "Open tab"), ("left", "Move left"), ("right", "Move right")]
    assert bar.currentIndex() == 0
    bar.menu_do("open")
    assert bar.currentIndex() == 1


def test_move_uses_existing_reorder_signal_and_keeps_current_page(bar):
    changes = []
    bar.tabMoved.connect(lambda a, b: changes.append((a, b)))
    assert menu(bar, 2) == [("open", "Open tab"), ("left", "Move left")]
    bar.menu_do("left")
    bar.menu_do("left")
    assert changes == [(2, 1)]
    assert bar.tabText(1) == "Settings" and bar.currentIndex() == 0


def test_tab_menu_ignores_stale_targets_and_respects_kit_modes(bar):
    menu(bar, 1)
    bar.removeTab(1)
    bar.menu_do("open")
    assert bar.currentIndex() == 0
    menu(bar, 1)
    bar.kit_mode = "travel"
    bar.menu_do("left")
    assert bar.tabText(0) == "Home"
    assert menu(bar, 1) == [("open", "Open tab")]
    assert not menu(bar, 0)
    bar.setTabEnabled(1, False)
    assert not menu(bar, 1)


def test_menu_uses_painted_inset_and_avoids_arrows(bar, monkeypatch):
    monkeypatch.setattr(bar, "inset", lambda: 24)
    assert bar.menu_target_at(QPoint(10, 12)) is None
    point = QPoint(bar.tabRect(1).left() + 26, 12)
    assert bar.menu_target_at(point)[0] == "main_tab"
    bar.menu_do("open")
    assert bar.currentIndex() == 1
    bar.enable_reorder(False)
    assert bar.menu_target_at(point) is None


def test_fixed_layout_still_opens_a_tab_and_subtabs_offer_no_rename_or_move(bar):
    bar.enable_reorder(False)
    assert menu(bar, 1) == [("open", "Open tab")]
    bar.menu_do("left")
    assert bar.tabText(0) == "Home"
    menu(bar, 1)
    bar.menu_do("open")
    assert bar.currentIndex() == 1
    nested = FolderTabBar()
    nested.addTab("General")
    nested.addTab("Display")
    assert not menu(nested, 1)
    nested.deleteLater()
