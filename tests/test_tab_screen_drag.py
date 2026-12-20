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
