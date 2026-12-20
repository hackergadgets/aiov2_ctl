"""The two replay actions in Settings share one row across live skin changes."""
from unittest.mock import Mock

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFontMetrics, QImage, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton

from ops_gui import ace_controls, app, data, style


def caption(button, depth):
    if not depth:
        return button.font(), button.text()

    class Recorder(QPainter):
        def drawText(self, rect, flags, text):
            self.caption = self.font(), text
            super().drawText(rect, flags, text)

    image = QImage(button.size(), QImage.Format.Format_ARGB32)
    painter = Recorder(image)
    try:
        ace_controls.paint_depth_face(painter, button.rect(), text=button.text(), font=button.font(),
                                      shoulder=button._ace_shoulder)
    finally:
        painter.end()
    return painter.caption


def test_tour_settings_keys(offline_layout, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    monkeypatch.setattr("ops_gui.top_activity.sample", lambda *args: {})
    data.save_settings({"theme": "dark", "guided_tour_seen": True, style.DEPTH_KEY: False})
    qt = QApplication.instance()
    win = app.build_window()
    try:
        win.resize(1280, 480)
        win.show()
        win.goto(win.names.index("Settings"))
        settings = win.pages["Settings"]
        general = settings.widget(0)
        controls = {b.text(): b for b in general.findChildren(QPushButton)}
        first, last = controls["General tour"], controls["Tour this section"]
        assert first.parentWidget() is last.parentWidget()
        assert "Home" in first.accessibleDescription() and "?" in last.accessibleDescription()
        win.start_guided_tour = Mock()
        win.start_section_tour = Mock()

        for depth, skin in ((False, None), (True, None), (True, "orbiter"), (False, None)):
            if depth != style.DEPTH_CONTROLS:
                win.set_depth_controls(depth)
            if skin != style.SPECTRAL:
                win.set_spectral_look(skin)
            win.settings_refresh()
            qt.processEvents()
            general.ensureWidgetVisible(first)
            qt.processEvents()
            assert first.isVisible() and last.isVisible()
            assert general.horizontalScrollBar().maximum() == 0
            assert first.y() == last.y() and first.height() == last.height()
            for key in (first, last):
                assert key.parentWidget().rect().contains(key.geometry())
            assert first.font() == last.font()
            assert last.width() > first.width()
            for key in (first, last):
                font, text = caption(key, depth)
                metrics = QFontMetrics(font)
                width = max(metrics.horizontalAdvance(text), metrics.boundingRect(text).width())
                assert text == key.text()
                assert abs(key.width() - width - 32) <= 2
                assert font.pixelSize() == 16
            gap = last.x() - first.geometry().right() - 1
            assert gap == (0 if depth else 4)
            if depth:
                assert first._ace_shoulder == "first" and last._ace_shoulder == "last"
        QTest.mouseClick(first, Qt.MouseButton.LeftButton)
        win.start_guided_tour.assert_called_once_with()
        win.start_section_tour.assert_not_called()
        QTest.mouseClick(last, Qt.MouseButton.LeftButton)
        win.start_section_tour.assert_called_once_with()
    finally:
        offline_layout(win)
        style.set_depth_controls(False)
        style.switch(qt, None, save=False)
