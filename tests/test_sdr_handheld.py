"""Exercise the real window's shortcut filters with a synthetic plot, never a receiver."""
from unittest.mock import Mock

from PyQt6.QtCore import QPoint, QRectF, Qt
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton

from ops_gui import app, data, sdr_panel as sp


def test_handheld_chart_shortcuts_and_help(tmp_path, monkeypatch, offline_layout):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark", "guided_tour_seen": True})
    qt = QApplication.instance()
    win = app.build_window()
    panel = win.pages["SDR"]
    win.sdr_on = lambda: None
    panel.sched_timer.stop()
    view = panel.view
    try:
        win.resize(1280, 720)
        win.show()
        qt.processEvents()
        monkeypatch.setattr(data, "tab_names", lambda *args, **kwargs: list(win.pages))
        win.rebuild_tabs()
        qt.processEvents()
        win.tabs.setCurrentIndex(list(win.names).index("SDR"))
        win.activateWindow()
        qt.processEvents()
        assert (win.width(), win.height()) == (1280, 720)
        assert panel.isVisible() and panel.sdr is None and not panel.starting
        for key in panel.findChildren(QPushButton):
            if key.parentWidget() is panel and key.isVisible():
                assert key.fontMetrics().horizontalAdvance(key.text()) <= key.width(), key.text()
        for width, height in ((view.width(), view.height()), (1232, 163)):
            font, bounds, labels = view.help_layout(width, height)
            metrics = QFontMetrics(font)
            assert QRectF(0, 0, width, height).contains(QRectF(*bounds))
            for text, _, box in labels:
                assert QRectF(*bounds).contains(box)
                assert metrics.horizontalAdvance(text) <= box.width(), text
                assert metrics.height() <= box.height()

        view.spectrum = [-55.0] * 128
        view.message = ""
        view.on_key_tune = Mock()
        view.on_named_tune = Mock(return_value=False)
        view.on_click = Mock()
        view.on_bw_change = Mock()
        view.setFocus()
        key, shift = Qt.Key, Qt.KeyboardModifier.ShiftModifier
        QTest.keyClick(view, key.Key_Right)
        view.on_key_tune.assert_called_once_with(1, False, False)
        assert view.hasFocus()
        QTest.keyClick(view, key.Key_Up, shift)
        view.on_named_tune.assert_called_once_with(1)
        QTest.keyClick(view, key.Key_Left, Qt.KeyboardModifier.ControlModifier)
        assert view.on_key_tune.call_count == 1

        pt = QPoint(view.width() // 3, view.height() * 3 // 5)
        assert sp.tune_hit(pt.x(), pt.y(), view.width(), view.height())
        left = Qt.MouseButton.LeftButton
        QTest.mousePress(view, left, pos=pt)
        QTest.keyClick(view, key.Key_H)
        QTest.mouseRelease(view, left, pos=pt)
        assert view.show_help and not view.grab().isNull()
        QTest.mouseClick(view, left, pos=pt)
        QTest.keyClick(view, key.Key_Down)
        view.on_click.assert_not_called()
        assert view.on_key_tune.call_count == 1
        QTest.keyClick(view, key.Key_Escape)
        assert not view.show_help and view.hasFocus()
        QTest.keyClick(view, key.Key_T)
        QTest.keyClick(view, key.Key_L)
        assert view.fixed_time and view.range_locked
        QTest.mousePress(view, left, pos=pt)
        QTest.mouseRelease(view, left, pos=pt + QPoint(sp.TUNE_MOVE_PX + 1, 0))
        view.on_click.assert_not_called()
        QTest.mouseClick(view, left, pos=pt)
        view.on_click.assert_called_once()
        QTest.keyClick(view, key.Key_Tab)
        assert not view.hasFocus()
    finally:
        view.spectrum = []
        offline_layout(win)
