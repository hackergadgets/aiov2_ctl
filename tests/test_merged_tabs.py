"""Offline maps is part of the Map tab and the Tool index is part of Tools. Both old names still open them, saved
layouts carry over, and everything in both can be reached on the 1280x720 and 1280x480 screens."""
import json
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QListWidget, QPushButton, QScrollArea

from ops_agent import squelch_words
from ops_gui import app, data, helpview, kit_modes, rail_links, shortcuts_panel, squelch_control as sq, style, tour


# ---- saved layouts

def test_a_saved_order_keeps_one_place_the_earlier_one(tmp_path):
    path = tmp_path / "settings.json"

    def loaded(order):
        path.write_text(json.dumps({"tab_order": order}))
        return data.load_settings(path)["tab_order"]

    assert loaded(["Home", "Offline maps", "GPS", "Tool index"]) == ["Home", "Map", "GPS", "Tools"]
    assert loaded(["Offline maps", "Home", "Map", "Tools", "Tool index"]) == ["Map", "Home", "Tools"]
    assert loaded(["Map", "Home", "Offline maps", None, {}]) == ["Map", "Home", None, {}]
    names = ["Home", "Wi-Fi", "Map", "Tools", "Settings"]
    order = data.apply_order(names, loaded(["Settings", "Tool index", "Home", "Offline maps", "Wi-Fi"]))
    assert order == ["Settings", "Tools", "Home", "Map", "Wi-Fi"]


def test_shortcuts_keep_every_tile_even_with_both_names(tmp_path):
    path = tmp_path / "settings.json"
    slots = ["Map", "Offline maps", "Tools", "Tool index", "", "GPS", "Home", "", ""]
    path.write_text(json.dumps({"shortcut_slots": slots, "start_screen": "Offline maps"}))
    got = data.load_settings(path)
    assert shortcuts_panel.slots(got, ["Home", "Map", "Tools"]) == slots
    assert app.start_screen_index(["Home", "Map"], got["start_screen"]) == 1


def test_kit_layouts_carry_over(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    kit_modes.save("aircraft", ["GPS"])                         # makes the folder
    for saved, now in ((["Offline maps", "GPS", "Map"], ("Map", "GPS")), (["Offline maps"], ("Map",))):
        kit_modes._path("aircraft").write_text(json.dumps({"tabs": saved, "setup": "off"}))
        assert kit_modes.priority("aircraft") == now
    assert "Offline maps" not in kit_modes.TABS and kit_modes.MODES["walk-survey"][1] == ("GPS", "Map")
    kit_modes._path("aircraft").write_text(json.dumps({"tabs": [["Map"], None]}))
    assert kit_modes.priority("aircraft") == kit_modes.MODES["aircraft"][1]


# ---- by name

def test_the_old_words_still_work():
    for said, name in (("open offline maps", "Offline maps"), ("show me the offline maps tab", "Offline maps"),
                       ("open the tool index", "Tool index")):
        assert squelch_words.parse(said) == ("open_tab", {"tab": name})
    for name, tab in data.MERGED_TABS.items():
        assert name not in sq.TABS and tab in sq.TABS
        assert name not in helpview.TAB_PURPOSE and name not in tour.SECTION_STEPS


def test_a_part_is_only_here_with_its_tab_and_its_switch():
    win = SimpleNamespace(names=["Home", "Tools"], settings={})
    assert not rail_links.section_here(win, "Offline maps") and not rail_links.section_here(win, "Tool index")
    win.names.append("Map")
    win.settings["tool_index_on"] = True
    assert rail_links.section_here(win, "Offline maps") and rail_links.section_here(win, "Tool index")
    assert not rail_links.section_here(win, "Map")


# ---- the real window

SLOTS = ["Offline maps", "Tool index", "Map", "Home", "", "", "", "", ""]


@pytest.fixture(scope="module", params=[False, True], ids=["flat", "depth"])
def win(offline_layout, request, tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        folder = tmp_path_factory.mktemp("merged-tabs")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(folder))
        data.save_settings({"theme": "dark", style.DEPTH_KEY: request.param, "guided_tour_seen": True,
                            "tool_index_on": True, "offline_tiles": True, "map_cache_dir": str(folder / "tiles"),
                            "map_tile_url": "http://127.0.0.1:9/{z}/{x}/{y}.png", "shortcut_slots": SLOTS,
                            "tab_order": ["Home", "Tool index", "Offline maps", "Wi-Fi"], "start_screen": "Offline maps"})
        qt = QApplication.instance()
        w = app.build_window()
        w.resize(1280, 720)
        w.show()
        qt.processEvents()
        w.at_start = w.current_name(), w.pages["Map"].currentIndex()
        try:
            yield w
        finally:
            w.pages["Map"].stop_all()
            w.pages["Map"].canvas.shutdown()
            offline_layout(w)
            style.set_depth_controls(False)
            style.switch(qt, None, "dark", save=False)


def home(win):
    win.goto(win.names.index("Home"))
    QApplication.instance().processEvents()


def showing(win):
    """The merged part on the screen, by its old name, or ""."""
    QApplication.instance().processEvents()
    if win.current_name() == "Map" and win.pages["Map"].currentIndex() == 1:
        assert win.pages["Map"].offline.isVisible() and win.pages["Map"].offline.timer.isActive()
        return "Offline maps"
    if win.current_name() == "Tools" and win.tools_page.currentWidget() is win.pages["Tool index"]:
        assert win.pages["Tool index"].isVisible() and win._toolindex_active
        return "Tool index"
    return ""


def test_the_old_tabs_are_gone_and_the_order_carried_over(win):
    assert win.at_start == ("Map", 1)                           # the start screen was Offline maps
    bar = [win.tabs.tabText(i) for i in range(win.tabs.count())]
    assert not set(data.MERGED_TABS) & set(bar) and bar == win.names
    assert [name for name in bar if name in ("Home", "Tools", "Map", "Wi-Fi")] == ["Home", "Tools", "Map", "Wi-Fi"]
    assert not set(data.MERGED_TABS) & set(sq.run(win, "list_tabs", {})["text"].strip("Tabs: .").split(", "))


@pytest.mark.parametrize("name", list(data.MERGED_TABS))
def test_the_old_name_opens_the_part_with_the_focus_in_it(win, name):
    home(win)
    then = []
    assert win.open_tab(name, lambda: then.append(showing(win))) and then == [name]
    page = win.pages["Map"].offline if name == "Offline maps" else win.pages["Tool index"]
    first = page.estimate_btn if name == "Offline maps" else page.search
    assert win.focusWidget() is first
    home(win)
    got = sq.run(win, "open_tab", {"tab": name.upper()})
    assert got["ok"] and showing(win) == name and data.MERGED_TABS[name] in got["text"] and got["card"]["title"] == name
    home(win)
    win.goto(win.names.index("Shortcuts"))
    tiles = win.pages["Shortcuts"]
    QApplication.instance().processEvents()
    assert tiles.tiles[SLOTS.index(name)].accessibleName().endswith(name)
    tiles.tiles[SLOTS.index(name)].click()
    assert showing(win) == name
    home(win)
    win.pending_tab = name                                      # --tab from the command line
    win.show_snapshot(data.SnapshotResult({}, None, "Offline layout"))
    assert showing(win) == name
    home(win)


def test_the_map_by_name_is_the_map(win):
    assert win.open_tab("Offline maps") and showing(win) == "Offline maps"
    assert win.open_tab("Map") and win.pages["Map"].currentIndex() == 0
    panel = win.pages["Map"].offline
    assert not panel.timer.isActive() and win.focusWidget() is win.pages["Map"].offline_btn
    win.pages["Map"].offline_btn.click()
    assert showing(win) == "Offline maps"
    home(win)                                                   # leaving stops a download, and the next visit is the map
    assert not panel.timer.isActive() and panel._stop.is_set()
    win.goto(win.names.index("Map"))
    assert showing(win) == ""


def test_the_shortcut_picker_offers_tabs_only(win, monkeypatch):
    win.goto(win.names.index("Shortcuts"))
    seen = []

    def look(box):
        picker = box.findChild(QComboBox)
        seen.extend(picker.itemText(i) for i in range(picker.count()))
        return 0
    monkeypatch.setattr(QDialog, "exec", look)
    win.pages["Shortcuts"].choose(0)
    assert "Map" in seen and not set(data.MERGED_TABS) & set(seen)
    home(win)


@pytest.mark.parametrize("height", [720, 480])
def test_every_control_is_reached_and_fits(win, height):
    qt = QApplication.instance()
    win.resize(1280, height)
    for name in data.MERGED_TABS:
        assert win.open_tab(name) and showing(win) == name
        for _ in range(5):
            qt.processEvents()
        assert (win.width(), win.height()) == (1280, height)
        page = win.pages["Map"]
        if name == "Offline maps":
            panel = page.offline
            wanted = {page.back_btn, panel.estimate_btn, panel.download_btn, panel.radius, panel.z0, panel.z1}
            area = page.currentWidget().findChild(QScrollArea)
            assert area.horizontalScrollBar().maximum() == 0
        else:
            index = win.pages["Tool index"]
            index.find_tool("quick open")                       # Shortcuts, a tab that is here, so Go can be pressed
            wanted = {index.search, index.tools, index.go}
        assert wanted <= set(win.nav_widgets())
        for button in wanted:
            if isinstance(button, QPushButton):
                assert button.fontMetrics().horizontalAdvance(button.text()) <= button.width(), button.text()
        win.nav_to(page.back_btn if name == "Offline maps" else index.search)
        reached = {QApplication.focusWidget() or win.focusWidget()}
        for direction in ("down",) * 6 + ("right",) * 3:
            win.nav(direction)
            reached.add(QApplication.focusWidget() or win.focusWidget())
        assert len(reached & wanted) >= 2
    win.pages["Tool index"].find_tool("")
    home(win)
    win.resize(1280, 720)


def test_go_on_the_index_rows_opens_the_parts(win):
    index = win.pages["Tool index"]
    assert win.open_tab("Tool index")
    index.find_tool("offline maps")
    rows = [index.tools.item(i) for i in range(index.tools.count())]
    from PyQt6.QtCore import Qt
    row = next(r for r in rows if (r.data(Qt.ItemDataRole.UserRole) or {}).get("key") == "offline-maps")
    index.tools.setCurrentItem(row)
    assert index.go.isEnabled()
    index.go.click()
    assert showing(win) == "Offline maps"
    index.find_tool("")
    home(win)


def test_the_switches(win):
    tools = win.tools_page
    try:
        win.set_flag("tool_index_on", False)
        assert tools.indexOf(win.pages["Tool index"]) < 0 and not win.open_tab("Tool index")
        assert "switched off in Settings" in sq.run(win, "open_tab", {"tab": "Tool index"})["text"]
        win.refresh_help()
        button = next(b for b in win.pages["Help"].findChildren(QPushButton) if b.text() == "Tool index")
        assert button.isHidden()
        win.set_flag("tool_index_on", True)
        assert [tools.tabText(i) for i in range(4)] == ["Utilities", "Checks", "Room check", "Tool index"]
        win.refresh_help()
        assert not button.isHidden()
        win.set_flag("offline_tiles", False)                    # nobody chose about the Map, so it goes too
        assert "Map" not in win.names and not win.open_tab("Offline maps")
        win.set_flag("map_tab", True)                           # the key is on the Map whatever the old switch says
        assert win.open_tab("Offline maps") and showing(win) == "Offline maps"
        win.set_flag("offline_tiles", True)
        win.set_flag("map_tab", False)
        assert "Map" not in win.names and not win.pages["Map"].offline.timer.isActive()
    finally:
        for key in ("tool_index_on", "offline_tiles", "map_tab"):
            win.set_flag(key, True)
    home(win)


def test_the_index_is_told_when_it_shows_and_hides(win):
    assert win.open_tab("Tool index") and win._toolindex_active
    win.tools_page.setCurrentIndex(0)
    assert not win._toolindex_active
    win.tools_page.setCurrentIndex(3)
    assert win._toolindex_active
    assert win.pages["Tool index"].findChild(QLineEdit) and win.pages["Tool index"].findChild(QListWidget).count()
    home(win)
    assert not win._toolindex_active
