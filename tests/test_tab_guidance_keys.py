"""Exercise the Home guidance dialog without creating a live Ops window."""
import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog, QTabWidget, QWidget  # noqa: E402

from ops_gui import ace_controls, style, tour, tour_keys  # noqa: E402


@pytest.mark.parametrize("look,mode,depth", [
    (None, "dark", True), (None, "light", True), ("orbiter", "dark", True),
    (None, "dark", False), ("cyber", "dark", False),
])
def test_home_guidance_keys_fit_and_leave_only_by_choice(monkeypatch, look, mode, depth):
    qt = QApplication.instance()
    previous = style.SPECTRAL, style.theme(), style.DEPTH_CONTROLS
    win = QWidget()
    win.resize(1280, 480)
    win.names = ["Home"]
    win.tabs = QTabWidget(win)
    win.tabs.addTab(QWidget(), "Home")
    selected = None
    labels = {}
    elide = ace_controls._elided
    label_font = ace_controls._label_font
    sizes = {}

    def fitted(font, text, *args):
        result = label_font(font, text, *args)
        sizes[text] = result[0].pixelSize()
        return result

    def measure(metrics, key, text, width):
        result = elide(metrics, key, text, width)
        labels[text] = result
        return result

    def inspect(box):
        labels.clear()
        sizes.clear()
        box.show()
        qt.processEvents()
        buttons = box.findChildren(ace_controls.DepthButton)
        names = ["X", "General tour"]
        if win.tabs.isTabEnabled(0):
            names.insert(1, "Tour this section")
        assert [b.text() for b in buttons] == names
        assert box.width() <= win.width() and box.height() <= win.height()
        assert all(box.rect().contains(b.geometry()) and b.icon().isNull() for b in buttons)
        assert {b.font().pixelSize() for b in buttons} == {16}
        assert buttons[0].width() < buttons[-1].width()
        assert buttons[0].accessibleName() == "Close"
        assert buttons[0].geometry().bottom() < buttons[1].y()
        assert buttons[0].geometry().right() >= buttons[-1].geometry().right()
        if depth:
            if len(buttons) == 3:
                assert buttons[1]._ace_shoulder == "first" and buttons[-1]._ace_shoulder == "last"
                assert buttons[1].geometry().right() + 1 == buttons[2].x()
            assert all(labels[text] == text for text in names)
            assert {sizes[text] for text in names} == {16}
        else:
            assert all(a.geometry().right() < b.x() for a, b in zip(buttons[1:], buttons[2:]))
            assert all(b.width() >= b.fontMetrics().horizontalAdvance(b.text()) for b in buttons)
        if selected is None:
            if depth:
                QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
            else:
                QTest.keyClick(box, Qt.Key.Key_Escape)
        elif selected == "Home":
            QTest.keyClick(buttons[0], Qt.Key.Key_Tab)
            assert buttons[1].hasFocus()
            QTest.keyClick(buttons[1], Qt.Key.Key_Return)
        else:
            QTest.mouseClick(buttons[-1], Qt.MouseButton.LeftButton)
        assert not box.isVisible()
        return box.result()

    monkeypatch.setattr(ace_controls, "FACE_CACHE", False)
    monkeypatch.setattr(ace_controls, "_elided", measure)
    monkeypatch.setattr(ace_controls, "_label_font", fitted)
    monkeypatch.setattr(QDialog, "exec", inspect)
    try:
        style.set_depth_controls(depth)
        style.switch(qt, look, mode, save=False)
        for selected in (None, "Home", tour.GENERAL):
            win.tabs.setTabEnabled(0, selected != tour.GENERAL)
            assert tour_keys.guidance_choice(win, "Home", 0) == selected
    finally:
        win.close()
        win.deleteLater()
        qt.processEvents()
        style.set_depth_controls(previous[2])
        style.switch(qt, previous[0], previous[1], save=False)
