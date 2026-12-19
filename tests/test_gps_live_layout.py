"""GPS > Live at the uConsole's short 1280x480 window: no label is squeezed below its text height.

The visual audit found the stat grid (Altitude..UTC time), the fix headline and the GPS time card crushed to
7-14px and drawn over each other, with the Refresh button clipped. The Live page now scrolls instead, so
every label keeps at least one line of its font, with depth controls off and on.
"""
import pytest
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea

from ops_gui import app, data


@pytest.mark.parametrize("depth", [False, True])
def test_gps_live_labels_not_crushed_at_480(offline_layout, monkeypatch, tmp_path, depth):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark"})
    qt = QApplication.instance()
    win = app.build_window()
    try:
        win.resize(1280, 480)
        win.show()
        if depth:
            win.set_depth_controls(True)
        allp = list(win.pages)
        monkeypatch.setattr(data, "tab_names", lambda *a, **k: allp)
        win.rebuild_tabs()
        win.tabs.setCurrentIndex(list(win.names).index("GPS"))
        for _ in range(5):
            qt.processEvents()
        win.resize(1280, 480)
        qt.processEvents()
        live = win.pages["GPS"].live
        assert isinstance(live.scroll, QScrollArea)
        labels = [w for w in live.findChildren(QLabel) if w.isVisible() and w.text().strip()]
        names = {w.text() for w in labels}
        assert {"Altitude", "Satellites", "UTC time", "GPS time"} <= names
        for w in labels:
            need = w.fontMetrics().height()
            assert w.contentsRect().height() >= need, (w.text(), w.contentsRect().height(), need)
            assert w.height() >= min(w.sizeHint().height(), w.minimumSizeHint().height()), w.text()
        buttons = [b for b in live.findChildren(QPushButton) if b.isVisible()]
        assert live.gpstime_refresh_b in buttons
        for b in buttons:
            par = b.parentWidget()
            assert par.rect().contains(b.geometry()), b.text()
            assert b.height() >= b.minimumSizeHint().height(), b.text()
    finally:
        if depth:
            win.set_depth_controls(False)
        win.close()
        win.deleteLater()
        qt.processEvents()
