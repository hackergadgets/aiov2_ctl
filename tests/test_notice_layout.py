"""Interactive offers must remain reachable on the short panel."""
from types import SimpleNamespace

import pytest
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from ops_gui import notify


@pytest.mark.parametrize("motion", [False, True])
def test_stacked_actions_fit_and_reflow(motion):
    win = QWidget()
    win.resize(1280, 480)
    win.settings = {"reduce_motion": not motion}
    win.activity = SimpleNamespace(add=lambda text: None)
    win.show()
    centre = notify.build(win, win.settings)
    clicks = []
    try:
        for n in range(3):
            assert centre.offer("steamlink", "Steam Link", "Check your controller. " * 7,
                                (("Open rails", lambda n=n: clicks.append(n)), ("Dismiss", lambda: None)), key=n)
            toast = centre.stack[-1]
            toast.setFixedHeight(170)
        centre.reposition()
        QTest.qWait(220)
        for index, toast in enumerate(centre.stack):
            assert toast.isVisible() and win.rect().contains(toast.geometry())
            assert not any(toast.geometry().intersects(t.geometry()) for t in centre.stack[:index])
        win.resize(1280, 720)
        QApplication.processEvents()
        assert len({t.x() for t in centre.stack}) == 1
        assert all(win.rect().contains(t.geometry()) for t in centre.stack)
        win.resize(1280, 480)
        QApplication.processEvents()
        assert len({t.x() for t in centre.stack}) == 2
        centre.withdraw(0)
        assert len({t.x() for t in centre.stack}) == 1
        centre.stack[-1].findChildren(QPushButton)[0].click()
        assert clicks == [2] and len(centre.stack) == 1
    finally:
        win.close()
        win.deleteLater()
