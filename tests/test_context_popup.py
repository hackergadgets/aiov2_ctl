"""Exercise the popup event loop, including the release over a highlighted action."""
import pytest
from PyQt6.QtCore import QPoint, QTimer, Qt
from PyQt6.QtTest import QTest

from ops_gui.context_popup import ContextMenu


@pytest.mark.parametrize("choice", ["left", "keyboard", "right", "middle", "right-then-left"])
def test_context_menu_exec(choice):
    menu = ContextMenu()
    menu.addAction("Play")
    target = menu.addAction("Exit fullscreen")
    triggered = []
    menu.triggered.connect(triggered.append)
    visible = []

    def choose():
        pos = menu.actionGeometry(target).center()
        # Traverse the first row before selecting the second, as a pointer would
        # after opening the menu. Qt ignores tiny movements near the popup origin.
        for y in range(2, pos.y(), 2):
            QTest.mouseMove(menu, QPoint(pos.x(), y))
        menu.setActiveAction(target)
        if choice == "keyboard":
            QTest.keyClick(menu, Qt.Key.Key_Return)
        else:
            if choice.startswith("right") or choice == "middle":
                button = Qt.MouseButton.MiddleButton if choice == "middle" else Qt.MouseButton.RightButton
                QTest.mouseClick(menu, button, pos=pos)
                visible.append(menu.isVisible())
            if choice in ("left", "right-then-left"):
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=pos)
        if menu.isVisible():
            QTest.keyClick(menu, Qt.Key.Key_Escape)

    QTimer.singleShot(0, choose)
    timeout = QTimer(menu)
    timeout.setSingleShot(True)
    timeout.timeout.connect(menu.close)
    timeout.start(2000)
    result = menu.exec(QPoint(60, 60))
    timeout.stop()
    menu.deleteLater()
    if choice in ("right", "middle", "right-then-left"):
        assert visible == [True]
    if choice in ("left", "keyboard", "right-then-left"):
        assert result is target
        assert triggered == [target]
    else:
        assert result is None
        assert triggered == []
