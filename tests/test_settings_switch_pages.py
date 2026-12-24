"""The optional switches that shared one Settings page: each is on exactly one page now, and every pointer names it."""
import os
import re
from pathlib import Path

import pytest
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QAbstractButton, QApplication, QScrollArea, QSpinBox, QWidget

from ops_gui import app, data, settings_sections, style, tool_index, watchlist

ROOT = Path(__file__).resolve().parent.parent
# What the old page held, written out so that nothing can drop off the lists unnoticed.
OLD_PAGE = {
    "meshcore_engine", "meshcore_send", "webaccess_enabled", "iphone_charge_control", "tether_keeper", "gpstime_apply",
    "offline_tiles", "mqtt_bridge", "satpass_on", "occupancy_on", "favourites_on", "files_notes_on", "comms_plan_on",
    "library_on", "open_windows_on", "alert_tones", "quiet_mode", "ui_sounds", "tool_index_on", "security_tools",
    "traffic_monitor", "steamlink_hint", "steamlink_gamepad", "steamlink_prefer_uconsole"}
OTHER_CONTROLS = {
    "Alert volume": "Sounds", "Folders of books": "Tabs", "Added folders": "Tabs", "Host": "Network", "Port": "Network",
    "Base topic": "Network", "Username": "Network", "Password": "Network", "Publish battery": "Network",
    "Publish rails": "Network", "Publish GPS fix": "Network", "Share my GPS position": "Network",
    "Publish 433 MHz sensors": "Network", "Publish mesh readings": "Network", "Save": "Network", "Publish": "Network"}
TITLES = {key: title for key, title, _hint in settings_sections.PLATFORM_TOGGLES}


@pytest.fixture
def win(offline_layout, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(watchlist, "WATCHLIST_PATH", str(tmp_path / "watchlist.json"))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    data.save_settings({"theme": "dark", "guided_tour_seen": True, "reduce_motion": True, "tool_index_on": True})
    window = app.build_window()
    try:
        yield window
    finally:
        offline_layout(window)
        style.set_depth_controls(False)
        style.switch(QApplication.instance(), None, save=False)


def pages_of(window):
    sub = window.pages["Settings"]
    return {sub.tabText(i): sub.widget(i) for i in range(sub.count())}


def named(page, title):
    return [w for w in page.findChildren(QWidget) if w.accessibleName() == title]


def test_every_old_switch_is_on_exactly_one_page():
    listed = [key for _name, keys in settings_sections.SWITCH_PAGES for key in keys]
    assert len(listed) == len(set(listed)) and set(listed) == OLD_PAGE == set(TITLES)


def test_the_real_pages_hold_them_and_keep_their_keys(win, monkeypatch):
    offered = []
    monkeypatch.setattr("ops_gui.power_tools.offer_phone_service", lambda _win, key: offered.append(key))
    pages = pages_of(win)
    switch_pages = [name for name, _keys in settings_sections.SWITCH_PAGES]
    assert "Platform" not in pages and set(switch_pages) <= set(pages)
    for title, home in OTHER_CONTROLS.items():
        assert [name for name in switch_pages if named(pages[name], title)] == [home], title
    for key, home in settings_sections.PAGE_OF_SWITCH.items():
        found = [(name, box) for name in switch_pages for box in named(pages[name], TITLES[key])]
        assert [name for name, _box in found] == [home], key
        box = found[0][1]
        assert box.isChecked() is bool(win.flag(key))
        was = box.isChecked()
        saved = []
        with monkeypatch.context() as patch:
            patch.setattr(win, "set_flag", lambda k, on, saved=saved: saved.append((k, on)))
            box.click()
        assert saved == [(key, not was)], key
        win.settings[key] = not was                 # changed somewhere else: the page follows
        win.settings_refresh()
        assert box.isChecked() is (not was), key
        win.settings[key] = was
        win.settings_refresh()
        assert box.isChecked() is was, key
    assert offered == ["iphone_charge_control", "tether_keeper"]


@pytest.mark.parametrize("height", [720, 480])
def test_each_page_fits_the_screen_and_scrolls_to_everything(win, height):
    qt = QApplication.instance()
    win.resize(1280, height)
    win.show()
    for name, _keys in settings_sections.SWITCH_PAGES:
        win.goto_settings(name)
        qt.processEvents()
        page = pages_of(win)[name]
        assert win.pages["Settings"].currentWidget() is page and (win.width(), win.height()) == (1280, height)
        assert isinstance(page, QScrollArea) and page.horizontalScrollBar().maximum() == 0, name
        inner = page.widget()
        controls = [w for kind in (QAbstractButton, QSpinBox) for w in inner.findChildren(kind) if w.isVisible()]
        assert controls, name
        for control in controls:
            at = control.mapTo(inner, QPoint(0, 0))
            assert at.x() >= 0 and at.x() + control.width() <= page.viewport().width(), (name, control.accessibleName())
            assert at.y() + control.height() <= inner.height(), (name, control.accessibleName())
            page.ensureWidgetVisible(control)
            top = control.mapTo(page.viewport(), QPoint(0, 0)).y()
            assert top >= 0 and top + control.height() <= page.viewport().height(), (name, control.accessibleName())


def test_the_tool_index_names_and_opens_the_right_page(win):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QListWidget, QPushButton
    entries = {entry.key: entry for entry in tool_index.ENTRIES}
    pages = pages_of(win)
    for key, title in TITLES.items():
        where = "Settings > %s." % settings_sections.PAGE_OF_SWITCH[key]
        entry = entries.get("platform:" + key) or next(e for e in tool_index.ENTRIES if e.name == title)
        assert where in entry.text, key
    index = win.pages["Tool index"]
    tools = next(w for w in index.findChildren(QListWidget) if w.accessibleName() == "Tools by category")
    go = next(b for b in index.findChildren(QPushButton) if b.text() == "Go")
    win.open_tab("Tool index")                                 # it lives inside the Tools tab now
    QApplication.processEvents()
    opened = 0
    for row in range(tools.count()):
        entry = tools.item(row).data(Qt.ItemDataRole.UserRole)
        if entry and entry["key"].startswith("platform:"):
            tools.setCurrentRow(row)
            go.clicked.emit()
            name = settings_sections.PAGE_OF_SWITCH[entry["key"].removeprefix("platform:")]
            assert win.pages["Settings"].currentWidget() is pages[name]
            opened += 1
    assert opened


def test_text_and_guides_point_at_pages_that_exist(win):
    known = set(pages_of(win)) | {"IGA"}
    # Phones have a Settings app too, and one guide names its pages.
    phone = {"Personal Hotspot", "Network and internet"}
    files = [p for folder in ("ops_gui", "ops_agent", "aio_controller") for p in sorted((ROOT / folder).glob("*.py"))]
    files += sorted((ROOT / "docs" / "wiki").glob("*.md")) + [ROOT / "README.md"]
    wrong, seen = [], 0
    for path in files:
        text = re.sub(r'"\s*\n\s*"', "", path.read_text(encoding="utf-8"))      # join split strings
        for match in re.finditer(r"Settings > ([A-Z][^\n]{0,40})", text):
            seen += 1
            if not any(match[1].startswith(name) for name in known | phone):
                wrong.append(f"{os.path.relpath(path, ROOT)}: {match[0]}")
        assert "Settings, Platform" not in text and "Settings > Platform" not in text, path
    assert seen > 50 and not wrong, "\n".join(wrong)
