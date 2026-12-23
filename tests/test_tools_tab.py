"""The Tools tab holds what used to be tools inside Settings, Settings is the last tab, and the Settings and
Tools inner tabs are the larger size with room for their words on the 1280x480 screen, flat and depth."""
import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import QApplication, QLabel, QListWidget, QPushButton, QTabBar

from ops_gui import app, data, style, tools_panel

TOOL_BUTTONS = ("Generate", "Run self-check", "Check local models", "Lap")


@pytest.fixture(scope="module", params=[False, True], ids=["flat", "depth"])
def win(offline_layout, request, tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("tools-tab")))
        data.save_settings({"theme": "dark", style.DEPTH_KEY: request.param, "guided_tour_seen": True})
        qt = QApplication.instance()
        w = app.build_window()
        w.resize(1280, 480)
        w.show()
        qt.processEvents()
        try:
            yield w
        finally:
            offline_layout(w)
            style.set_depth_controls(False)
            style.switch(qt, None, "dark", save=False)


def _show(win, name, index=0):
    qt = QApplication.instance()
    win.tabs.setCurrentIndex(list(win.names).index(name))
    win.pages[name].setCurrentIndex(index)
    for _ in range(5):
        qt.processEvents()
    win.resize(1280, 480)
    qt.processEvents()
    assert (win.width(), win.height()) == (1280, 480)
    return win.pages[name]


def test_settings_is_the_last_tab_and_tools_sits_before_everything(win):
    names = list(win.names)
    assert names[-1] == "Settings"
    assert names.index("Tools") + 1 == names.index("Everything")
    assert names.index("Everything") < names.index("Credits") < names.index("Help")


def test_the_tools_are_on_the_tools_tab_only(win):
    tools, settings = win.pages["Tools"], win.pages["Settings"]
    assert [tools.tabText(i) for i in range(tools.count())] == [tools_panel.UTILITIES, tools_panel.CHECKS,
                                                                    tools_panel.ROOM]
    for text in TOOL_BUTTONS:
        assert len([b for b in tools.findChildren(QPushButton) if b.text() == text]) == 1, text
        assert not [b for b in settings.findChildren(QPushButton) if b.text() == text], text
    assert "Utilities" not in [settings.tabText(i) for i in range(settings.count())]


@pytest.mark.parametrize("name", ["Settings", "Tools"])
def test_inner_tabs_are_the_larger_size_with_room_for_their_words(win, name):
    page = _show(win, name)
    bar = page.tabBar()
    plain = next(b for b in win.pages["Wi-Fi"].findChildren(QTabBar)
                 if b.parent().objectName() == "subtabs" and not b.parent().property("roomy"))
    assert bar.tabRect(0).height() >= plain.tabRect(0).height() + 8        # taller than an ordinary inner tab
    assert bar.height() <= win.tabs.tabBar().height()                      # and no taller than the main tabs
    metrics = QFontMetrics(style.pixel_font(24))                           # the size the style sheet gives them
    for i in range(bar.count()):
        if bar.isTabVisible(i):
            rect = bar.tabRect(i)
            assert metrics.horizontalAdvance(bar.tabText(i)) + 20 <= rect.width(), bar.tabText(i)
            assert metrics.height() <= rect.height() - 4, bar.tabText(i)


@pytest.mark.parametrize("index", [0, 1, 2])
def test_tools_text_and_controls_fit_the_short_screen(win, index):
    page = _show(win, "Tools", index)
    area = page.widget(index)
    assert area.horizontalScrollBar().maximum() == 0
    for label in area.findChildren(QLabel):
        if not label.isVisible() or not label.text():
            continue
        rect = label.contentsRect()
        metrics = label.fontMetrics()
        if label.wordWrap():
            need = metrics.boundingRect(QRect(0, 0, max(1, rect.width()), 10000), int(Qt.TextFlag.TextWordWrap),
                                        label.text()).height()
        else:
            need = metrics.height() * len(label.text().split("\n"))
            assert metrics.horizontalAdvance(label.text()) <= rect.width() + 2, label.text()
        assert need <= rect.height() + 2, (label.text(), need, rect.height())
    for button in area.findChildren(QPushButton):
        if button.isVisible() and button.text():
            assert button.fontMetrics().horizontalAdvance(button.text()) <= button.width(), button.text()


@pytest.mark.parametrize("key, group", [("tools-selfcheck", tools_panel.CHECKS), ("pack-utils", tools_panel.UTILITIES),
                                        ("tools-models", tools_panel.CHECKS), ("tools-room", tools_panel.ROOM)])
def test_go_in_the_tool_index_opens_the_tool_in_its_group(win, key, group):
    qt = QApplication.instance()
    panel = win.pages["Tool index"]
    panel.find_tool("")
    qt.processEvents()
    listing = next(w for w in panel.findChildren(QListWidget) if w.accessibleName() == "Tools by category")
    item = next(listing.item(i) for i in range(listing.count())
                if (listing.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("key") == key)
    listing.setCurrentItem(item)
    next(b for b in panel.findChildren(QPushButton) if b.text() == "Go").click()
    qt.processEvents()
    tools = win.pages["Tools"]
    assert win.current_name() == "Tools"
    assert tools.tabText(tools.currentIndex()) == group


def test_the_dpad_walks_the_room_check(win):
    from PyQt6.QtTest import QTest
    page = _show(win, "Tools", 2)
    win.resize(1280, 720)
    room = page.widget(2).widget().layout().itemAt(0).widget()
    room.pick("radio")
    QApplication.instance().processEvents()
    try:
        walked = {room.go, room.other, room.pass_by, room.against, room.show_b, room.save_b, room.again,
                  *room.steps.values()}
        assert walked <= set(win.nav_widgets())
        win.nav_to(room.steps["wifi"])
        reached = {room.steps["wifi"]}
        for direction in ("down",) * 5 + ("right",) * 2 + ("up", "right", "right", "up"):
            win.nav(direction)
            reached.add(QApplication.focusWidget())
        assert {room.go, room.show_b, room.save_b, room.again, room.against} & reached and len(reached) > 6
        room.show_b.click()
        for _ in range(100):                                    # a busy computer takes longer than one short wait
            if QApplication.focusWidget() is room.paper:
                break
            QTest.qWait(50)
        assert QApplication.focusWidget() is room.paper
        view = page.widget(2).viewport()
        assert room.paper.mapTo(view, room.paper.rect().bottomLeft()).y() <= view.height()
        room.show_b.click()
    finally:
        room.pick("wifi")


def test_the_tool_index_sends_each_moved_tool_to_the_tools_tab():
    from ops_gui import tool_index

    for key in ("pack-utils", "tools-selfcheck", "tools-models"):
        entry = next(e for e in tool_index.ENTRIES if e.key == key)
        assert (entry.group, entry.tab) == ("inside", "Tools")
        assert "Settings" not in entry.text
    assert tool_index.rows("self-check")[0]["key"] == "tools-selfcheck"
    assert next(e for e in tool_index.ENTRIES if e.key == "tools").group == "tab"

