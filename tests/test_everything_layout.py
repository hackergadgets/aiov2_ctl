"""Offscreen session guide and playback layout, using local synthetic readings only."""
from types import SimpleNamespace

import pytest

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
from ops_gui import everything, style


@pytest.mark.parametrize("depth", [False, True])
@pytest.mark.parametrize("height", [480, 720])
def test_session_guide_and_actions_fit(monkeypatch, depth, height):
    app = QApplication.instance() or QApplication([])
    old = style.DEPTH_CONTROLS
    style.set_depth_controls(depth)
    theme = "dark" if depth else "light"
    monkeypatch.setattr(everything, "files", lambda: [])
    monkeypatch.setattr(everything, "storage_line", lambda: "No sessions")
    page = everything.build_page(SimpleNamespace(theme=theme, settings={}))
    page.fetch_procs = lambda *_: None
    page.load_walk = lambda: None
    page.setStyleSheet(style.stylesheet(theme))
    # Reserve room for window tabs, the status strip and screen margins.
    page.setFixedSize(1240, height - 128)

    def check_actions():
        for _ in range(4):
            app.processEvents()
        assert page.scroll.horizontalScrollBar().maximum() == 0
        boxes = []
        for b in page.findChildren(QPushButton):
            if not b.isVisible():
                continue
            box = QRect(b.mapTo(page, QPoint()), b.size())
            assert page.rect().contains(box), b.text()
            assert not any(box.intersects(other) for other in boxes), b.text()
            assert b.width() >= b.fontMetrics().horizontalAdvance(b.text()) + 8, b.text()
            assert b.height() >= b.fontMetrics().height() + 4
            boxes.append(box)

    try:
        page.show()
        page.idle.stop()
        page.show_sources(({key: (False, "off") for key, _ in everything.SOURCES}, {}))
        check_actions()
        guide = " ".join(label.text() for label in page.intro.findChildren(QLabel))
        for text in ("five seconds", "GPS fix", "location", "separate scan logs", "saved session"):
            assert text in guide
        assert page.intro.isVisible() and not page.chart.isVisible()
        assert page.scroll.verticalScrollBar().maximum() == 0
        assert page.go.isVisible() and page.pick.isVisible() and page.bundle.isVisible()
        page.session = everything.Session("test.jsonl")
        page.recording = True
        page.sync_buttons()
        check_actions()
        assert page.go.text() == "Stop" and page.mark.isVisible() and page.chart.isVisible()
        assert not page.intro.isVisible() and page.export.isHidden()
        page.recording = False
        page.show_review("Saved session " + "long note " * 45)
        page.remove.setText("Really delete?")
        check_actions()
        assert all(b.isVisible() for b in (page.export, page.map_b, page.gpx, page.geojson, page.remove))
        page.mapping = True
        page.sync_buttons()
        check_actions()
        assert page.map_b.text() == "Summary" and page.map.isVisible()
    finally:
        page.close()
        page.deleteLater()
        style.set_depth_controls(old)
