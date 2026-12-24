"""Power selectors at handheld sizes, with no controller or device access."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QApplication, QLabel, QScrollArea

from ops_gui import ace_controls, power_tools, style
from tests._settle import restyle


@pytest.mark.parametrize("width, height", [(1280, 480), (800, 480)])
@pytest.mark.parametrize("depth", [False, True], ids=["pixel", "depth"])
def test_power_rows(monkeypatch, width, height, depth):
    app = QApplication.instance()
    monkeypatch.setattr(power_tools, "read_tether", lambda: ("", "", False))
    old_depth, old_sheet = style.DEPTH_CONTROLS, app.styleSheet()
    style.set_depth_controls(depth)
    restyle(app, sheet=style.stylesheet("dark"))
    page = power_tools.build_panel(SimpleNamespace(settings={}, activity=Mock()))
    page.run = Mock()
    page.refresh = Mock()
    try:
        page.resize(width, height)
        page.show()
        app.processEvents()
        scroll = page.findChild(QScrollArea)
        assert scroll.horizontalScrollBar().maximum() == 0
        for button in (page.copy_b, page.bench_b):
            assert button.property("aceCompact")
            if depth:
                assert button.height() == ace_controls.COMPACT_HEIGHT
        groups = [list(page.profile_buttons.values())]
        for source in ("battery", "charging"):
            groups.append([page.rule_buttons[source, name] for name in power_tools.PROFILES])
        groups.append([page.below_down, page.below_up])
        for keys in groups:
            rows = [row for row in ace_controls.layouts(keys[0].parentWidget().layout())
                    if row.property("aceCassette") and row.indexOf(keys[0]) >= 0]
            assert len(rows) == 1
            assert [rows[0].itemAt(i).widget() for i in range(rows[0].count())] == keys
            if depth:
                assert [key._ace_shoulder for key in keys] == ["first"] + ["middle"] * (len(keys) - 2) + ["last"]
                assert all(key.height() == ace_controls.COMPACT_HEIGHT for key in keys)
            for left, right in zip(keys, keys[1:]):
                if depth:
                    assert left.geometry().right() + 1 == right.x()
                assert left.y() == right.y()
                assert left.geometry().right() < right.x()
        for name, key in page.profile_buttons.items():
            caption = next(label for label in key.parentWidget().findChildren(QLabel)
                           if label.text() == power_tools.PROFILE_LINES[name])
            assert caption.height() >= caption.heightForWidth(caption.width())
            assert caption.y() > key.geometry().bottom()
            assert caption.x() <= key.geometry().center().x() <= caption.geometry().right()
        page.set_rule = Mock()
        page.rule_buttons["charging", "balanced"].click()
        page.set_rule.assert_called_once_with("charging", "balanced")
    finally:
        page.close()
        page.deleteLater()
        style.set_depth_controls(old_depth)
        restyle(app, sheet=old_sheet)


@pytest.mark.parametrize("depth", [False, True], ids=["pixel", "depth"])
def test_power_settings(offline_layout, tmp_path, monkeypatch, depth):
    from PyQt6.QtWidgets import QPushButton
    from ops_gui import app, data

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    monkeypatch.setattr("ops_gui.battery_guard.controller", lambda: None)
    monkeypatch.setattr(data, "load_rail_power", lambda: {"GPS": {"delta": 0.12}})
    data.save_settings({"theme": "dark", style.DEPTH_KEY: depth, "guided_tour_seen": True})
    qt = QApplication.instance()
    old_depth, old_sheet = style.DEPTH_CONTROLS, qt.styleSheet()
    win = app.build_window()
    try:
        win.resize(1280, 480)
        win.tabs.setCurrentIndex(list(win.names).index("Settings"))
        settings = win.pages["Settings"]
        settings.setCurrentIndex(next(i for i in range(settings.count()) if settings.tabText(i) == "Power"))
        win.show()
        qt.processEvents()
        page = settings.currentWidget()
        clear = next(b for b in page.findChildren(QPushButton) if b.text() == "Clear")
        assert clear.isVisible()
        assert clear.property("aceCompact")
        assert page.horizontalScrollBar().maximum() == 0
        if depth:
            assert clear.height() == ace_controls.COMPACT_HEIGHT
    finally:
        offline_layout(win)
        style.set_depth_controls(old_depth)
        qt.setStyleSheet(old_sheet)
