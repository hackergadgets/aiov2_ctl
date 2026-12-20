"""Exercise the four tuning pickers without starting a receiver."""
from types import SimpleNamespace

import pytest

from ops_gui import sdr_panel

widgets = pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtTest import QTest


@pytest.fixture
def panel(monkeypatch, tmp_path):
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    app = widgets.QApplication.instance() or widgets.QApplication([])
    page, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark"), widgets.QCheckBox)
    page.sched_timer.stop()
    page.resize(800, 480)
    page.show()
    page.activateWindow()
    app.processEvents()
    try:
        yield page
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.parametrize("picker", ["preset", "band", "cb", "upconv"])
@pytest.mark.parametrize("focused", [False, True])
def test_closed_picker_does_not_activate_on_wheel(panel, picker, focused):
    box = getattr(panel, picker)
    box.activated.disconnect()
    activations = []
    box.activated.connect(activations.append)
    box.setEnabled(True)
    box.clear()
    box.addItems(["First", "Second", "Third"])
    panel.entry.setEnabled(True)
    (box if focused else panel.entry).setFocus()
    assert box.hasFocus() == focused
    point = box.rect().center()
    event = QWheelEvent(QPointF(point), QPointF(box.mapToGlobal(point)), QPoint(), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    widgets.QApplication.sendEvent(box, event)
    assert activations == [] and box.currentIndex() == 0
    assert box.hasFocus() == focused
    box.setFocus()
    QTest.keyClick(box, Qt.Key.Key_Down)
    assert activations == [1] and box.currentIndex() == 1


@pytest.mark.parametrize("picker", ["preset", "band", "cb", "upconv"])
def test_popup_only_primary_click_commits(panel, picker):
    box = getattr(panel, picker)
    box.activated.disconnect()
    activations = []
    box.activated.connect(activations.append)
    box.setEnabled(True)
    box.clear()
    box.addItems(["First", "Second"])
    box.showPopup()
    widgets.QApplication.processEvents()
    view = box.view()
    point = view.visualRect(box.model().index(1, 0)).center()
    try:
        for button in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            QTest.mouseClick(view.viewport(), button, pos=point)
            assert activations == [] and box.currentIndex() == 0
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        assert activations == [1] and box.currentIndex() == 1
    finally:
        box.hidePopup()


def test_resize_drops_pending_chart_click(panel):
    view = panel.view
    tuned = []
    view.on_click = tuned.append
    view.on_bw_change = None
    view.push(SimpleNamespace(freq_mhz=98.0, sample_rate=2000000, spectrum=[-55.0] * 128))
    width = view.width()
    point = QPoint(width // 3, view.height() * 3 // 5)
    left = Qt.MouseButton.LeftButton
    QTest.mousePress(view, left, pos=point)
    assert view.pending_mhz is not None
    panel.resize(1280, 480)
    widgets.QApplication.processEvents()
    assert width != view.width()
    QTest.mouseRelease(view, left, pos=point)
    assert tuned == []
    QTest.mouseClick(view, left, pos=point)
    assert tuned == [sdr_panel.x_to_mhz(point.x() / view.width(), 98.0, 2000000)]


def test_preset_popup_allows_review_and_explicit_selection(panel):
    box = panel.preset
    box.activated.disconnect()
    activations = []
    box.activated.connect(activations.append)
    box.setEnabled(True)
    box.addItems(["One", "Two"])
    box.setFocus()
    box.showPopup()
    QTest.keyClick(box.view(), Qt.Key.Key_Home)
    QTest.keyClick(box.view(), Qt.Key.Key_Down)
    QTest.keyClick(box.view(), Qt.Key.Key_Escape)
    assert activations == [] and box.currentIndex() == 0
    box.showPopup()
    QTest.keyClick(box.view(), Qt.Key.Key_Home)
    QTest.keyClick(box.view(), Qt.Key.Key_Down)
    QTest.keyClick(box.view(), Qt.Key.Key_Return)
    assert activations == [1] and box.currentIndex() == 1


@pytest.mark.parametrize("change", ["centre", "rate", "clear", "same"])
def test_chart_click_belongs_to_the_pressed_axis(panel, change):
    view = panel.view
    tuned = []
    view.on_click = tuned.append
    view.on_bw_change = None
    frame = SimpleNamespace(freq_mhz=98.0, sample_rate=2000000, spectrum=[-55.0] * 128)
    view.push(frame)
    point = QPoint(view.width() // 3, view.height() * 3 // 5)
    left = Qt.MouseButton.LeftButton
    QTest.mousePress(view, left, pos=point)
    candidate = view.pending_mhz
    assert candidate is not None
    if change == "centre":
        frame.freq_mhz += 5
    elif change == "rate":
        frame.sample_rate //= 2
    elif change == "clear":
        view.clear()
    view.push(frame)
    QTest.mouseRelease(view, left, pos=point)
    assert tuned == ([candidate] if change == "same" else [])
    QTest.mouseClick(view, left, pos=point)
    assert tuned[-1] == sdr_panel.x_to_mhz(point.x() / view.width(), frame.freq_mhz, frame.sample_rate)


@pytest.mark.parametrize("picker", ["preset", "band", "cb", "upconv"])
def test_tuning_popup_uses_whole_rows_on_short_screen(panel, picker, monkeypatch):
    from PyQt6.QtCore import QRect

    box = getattr(panel, picker)
    box.setEnabled(True)
    box.clear()
    box.addItems([f"CEPT{i} - 27.185000 - FM" for i in range(40)])
    screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1280, height))
    monkeypatch.setattr(box, "screen", lambda: screen)
    for height, top in ((480, 286), (720, 490)):
        panel.resize(1280, height - 115)
        widgets.QApplication.processEvents()
        panel.move(panel.x(), panel.y() + top - box.mapToGlobal(QPoint()).y())
        widgets.QApplication.processEvents()
        box.showPopup()
        try:
            widgets.QApplication.processEvents()
            view = box.view()
            row = view.sizeHintForRow(0)
            available = max(top, height - top - box.height()) - 32
            expected = min(8, available // row)
            assert box.maxVisibleItems() == expected
            assert view.viewport().height() == expected * row
            assert view.viewport().width() >= view.sizeHintForColumn(0)
        finally:
            box.hidePopup()
