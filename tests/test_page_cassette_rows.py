"""Native tab buttons retain their labels and hit areas on the short handheld display."""
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QApplication, QCheckBox, QHBoxLayout, QPushButton, QWidget

from ops_gui import ace_controls, apps, gps_panel, media, style
from tests.test_apps import STEAMLINK, found


def check_rows(page, expected):
    rows = [row for row in page.findChildren(QHBoxLayout) if row.property("aceCassette")]
    labels = []
    for row in rows:
        buttons = [row.itemAt(i).widget() for i in range(row.count())]
        assert all(isinstance(b, QPushButton) for b in buttons)
        if not buttons[0].isVisible():
            continue
        labels.append(tuple(b.text() for b in buttons))
        if style.DEPTH_CONTROLS and hasattr(ace_controls, "cassette_group"):
            assert row.spacing() == 0
            assert buttons[0]._ace_shoulder == "first"
            assert buttons[-1]._ace_shoulder == "last"
            for left, right in zip(buttons, buttons[1:]):
                assert left.geometry().right() + 1 == right.x(), (left.text(), right.text())
        for b in buttons:
            assert b.isVisible()
            assert b.parentWidget().rect().contains(b.geometry()), b.text()
            assert b.width() >= b.fontMetrics().horizontalAdvance(b.text()), b.text()
            assert b.fontMetrics().height() <= b.height() <= 46, (b.text(), b.height())
    assert sorted(labels) == sorted(expected)


@pytest.mark.parametrize("depth", [False, True])
@pytest.mark.parametrize("height", [480, 720])
def test_page_rows(offline_layout, monkeypatch, depth, height):
    app = QApplication.instance()
    previous = style.DEPTH_CONTROLS
    installed = found({"/usr/share/applications/steamlink.desktop": STEAMLINK})
    monkeypatch.setattr(apps, "find_apps", lambda *args: list(installed))
    monkeypatch.setattr(apps, "store_results", lambda *args: ([], {}, ""))
    monkeypatch.setattr(media, "_load_qt", lambda: (Mock(), Mock(), QWidget))
    monkeypatch.setattr(media, "_buffer_output_cls", lambda: None)
    monkeypatch.setattr(media, "_sdr_recordings", lambda: [])
    monkeypatch.setattr(media, "load_visualiser", lambda *_: media.CASSETTE_KEY)
    win = QWidget()
    pages = []
    try:
        style.set_depth_controls(depth)
        sheet = style.stylesheet("dark")
        launcher = apps.build(win)
        launcher.store.loaded = True
        pages.append(launcher)
        gps, _, _ = gps_panel.build_panel(win, QCheckBox)
        pages.append(gps)
        player = media.build(win)
        pages.append(player)
        for page in pages:
            page.setStyleSheet(sheet)
            page.resize(1280, height)
            page.show()
        app.processEvents()
        launcher.subs.setCurrentIndex(launcher.titles().index("Store"))
        app.processEvents()
        check_rows(launcher, [("Search", "Suggested"), ("Open Steam Link", "Check controls")])
        launcher.subs.setCurrentIndex(next(i for i, name in enumerate(launcher.titles()) if name != "Store"))
        app.processEvents()
        check_rows(launcher, [("Open", "Look again")])
        assert gps.live.gpstime_apply_b.isHidden() and gps.live.serve_b.isHidden()
        win.flag = lambda key: key == "gpstime_apply"
        gps.live.sync_gpstime_gate()
        app.processEvents()
        check_rows(gps, [("Refresh", "Apply GPS time", "NTP adapter..."), ("Check clock", "Set clock from GPS"),
                         ("GPS + GLONASS", "GPS + BeiDou", "Leave alone"),
                         ("Copy coordinates", "Save waypoint", "Copy grid square")])
        assert not gps.live.copy_b.isEnabled() and not gps.live.save_b.isEnabled()
        gps.live.set_position_ready(True)
        assert gps.live.copy_b.isEnabled() and gps.live.save_b.isEnabled()
        recording = ("Delete recording", "Trim recording", "Auto trim", "Decode with rtl_433")
        for button in player.findChildren(QPushButton):
            if button.text() in recording:
                button.show()
        app.processEvents()
        check_rows(player, [("Refresh", media.repeat_label("off"), "Vis: Cassette", "Fullscreen"), recording])
        assert player.width() == 1280
        extra_rows = [row for row in win.findChildren(QHBoxLayout) if row.property("aceCassette")]
        assert sorted(tuple(row.itemAt(i).widget().text() for i in range(row.count()))
                      for row in extra_rows) == [("Return", "x"), ("Vis: Cassette", "Return")]
    finally:
        for page in pages + [win]:
            page.close()
            page.deleteLater()
        app.processEvents()
        style.set_depth_controls(previous)
