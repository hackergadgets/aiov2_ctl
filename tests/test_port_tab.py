"""Exercise real hover delivery over a clickable page without attaching a device."""
import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from ops_gui import edge_glow


@pytest.mark.parametrize("height", (480, 720))
def test_all_edges_click_through_and_update(monkeypatch, height):
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.resize(1280, height)
    button = QPushButton(win)
    button.setGeometry(win.rect())
    button.setCheckable(True)
    win.show()
    states = {"m2": {1: (0, 0)}, "internal-usb-c": {}, "charge": {}}
    monkeypatch.setattr(edge_glow.port_activity, "sample", lambda *_: dict(states))
    monkeypatch.setattr(edge_glow.top_activity, "sample", lambda *_: {"gps": {}})
    settings = {"edge_glow_top": [["gps", 32], ["", 1248]], "edge_glow_left": ["sdr", 100],
                "edge_glow_labels": {"top:1": "Sky", "top:2": "Spare", "left": "Whip"}}
    glow = edge_glow.build(win)
    glow.refresh_ports(settings, None)
    app.processEvents()
    tab = glow._tab
    try:
        for x, y, name in [(1, round(height*100/480), "Whip"), (1279, round(height*282/480), "USB-C power"),
                            (32, 1, "Sky"), (1248, 1, "Spare"), (154, height-1, "Internal USB-C"),
                            (1126, height-1, "M.2 NVMe")]:
            QTest.mouseMove(button, QPoint(x, y))
            app.processEvents()
            assert tab.isVisible() and tab.content[0] == name
            assert win.rect().contains(tab.geometry())
            assert win.childAt(x, y) is button
            assert not tab.grab().isNull()
        assert tab.content[1] == "Connected"
        states["m2"] = {1: (4, 7)}
        glow.refresh_ports(settings, None)
        assert tab.content[1] == "Read + Write"
        QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=QPoint(1126, height-1))
        assert button.isChecked()
        QTest.mouseMove(button, QPoint(640, 200))
        app.processEvents()
        assert not tab.isVisible()
    finally:
        win.close()
        win.deleteLater()
