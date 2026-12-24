"""Tests for the pure grouped_rows helper behind the tool index tab (#482). No Qt: the helper is data in,
data out, so it runs on a dev box with no screen."""
from ops_gui import tool_index, tool_index_page


def _flat(groups):
    return [row for _key, _title, rows in groups for row in rows]


def test_empty_query_returns_every_entry_grouped_in_table_order():
    groups = tool_index_page.grouped_rows(tabs=("Flipper", "Marauder"))
    # Every entry is present exactly once.
    assert len(_flat(groups)) == len(tool_index.ENTRIES)
    # Groups come in GROUPS order, and only groups that actually have entries appear.
    keys = [key for key, _title, _rows in groups]
    assert keys == [k for k in tool_index.GROUP_KEYS if any(e.group == k for e in tool_index.ENTRIES)]


def test_group_titles_match_tool_index_groups():
    want = {k: t for k, t, _ in tool_index.GROUPS}
    for key, title, _rows in tool_index_page.grouped_rows():
        assert title == want[key]


def test_every_row_sits_in_its_own_group():
    for key, _title, rows in tool_index_page.grouped_rows():
        assert all(row["group"] == key for row in rows)


def test_search_narrows_to_matching_entries():
    groups = tool_index_page.grouped_rows("waterfall")
    flat = _flat(groups)
    assert flat, "expected at least one match for a known alias"
    assert any(row["key"] == "sdr" for row in flat)
    # A query that matches nothing yields no groups at all.
    assert tool_index_page.grouped_rows("zzxqnothingmatches") == []


def test_rows_carry_status_fields():
    row = _flat(tool_index_page.grouped_rows())[0]
    assert "status" in row and "status_text" in row


def test_report_marks_an_available_feature_as_installed():
    report = {"features": [{"key": "gps", "installed": True}]}
    gps = next(r for r in _flat(tool_index_page.grouped_rows(report=report)) if r["key"] == "gps")
    assert gps["status"] == "installed"
    # Without a report the same entry reads as part of the app, not installed/available.
    gps_nofeat = next(r for r in _flat(tool_index_page.grouped_rows()) if r["key"] == "gps")
    assert gps_nofeat["status"] == "builtin"


def test_filtered_groups_have_matching_counts_and_rank_order():
    query = "radio receiver"
    groups = tool_index_page.grouped_rows(query)
    expected = tool_index.rows(query)
    assert expected
    assert sum(len(rows) for _, _, rows in groups) == len(expected)
    for key, _, rows in groups:
        assert rows == [row for row in expected if row["group"] == key]


def test_selection_preserves_key_through_filter_and_status_refresh():
    groups = tool_index_page.grouped_rows("gps", report={"features": [{"key": "gps", "installed": True}]})
    row = tool_index_page.selected_row(groups, "gps")
    assert row["key"] == "gps"
    assert row["status"] == "installed"


def test_selection_falls_back_to_first_visible_tool_or_none():
    groups = tool_index_page.grouped_rows("waterfall")
    first = _flat(groups)[0]
    assert tool_index_page.selected_row(groups) == first
    assert tool_index_page.selected_row(groups, "no-jammer") == first
    assert tool_index_page.selected_row([], "sdr") is None


def test_tab_index_uses_current_tab_order_and_handles_missing_targets():
    groups = tool_index_page.grouped_rows()
    row = tool_index_page.selected_row(groups, "sdr")
    assert tool_index_page.tab_index(row, ["Home", "SDR"]) == 1
    assert tool_index_page.tab_index(row, ["SDR", "Home"]) == 0
    assert tool_index_page.tab_index(row, ["Home"]) is None
    assert tool_index_page.tab_index(row, None) is None
    assert tool_index_page.tab_index(None, ["SDR"]) is None
    assert tool_index_page.tab_index(tool_index_page.selected_row(groups, "no-jammer"), ["SDR"]) is None


def test_help_search_and_installer_refresh_reach_real_index(tmp_path, monkeypatch):
    import json
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QLineEdit, QListWidget, QPushButton
    from ops_gui import app, data

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark", "guided_tour_seen": True, "tool_index_on": True})
    qt = QApplication.instance()
    win = app.build_window()
    try:
        requests = []
        win.refresh_tool_index = lambda: requests.append(True)
        win.show()
        win.rebuild_tabs()
        qt.processEvents()
        win.goto(win.names.index("Help"))
        win.refresh_help()
        help_page = win.pages["Help"]
        help_page.findChild(QLineEdit).setText("Barometer")
        button = next(b for b in help_page.findChildren(QPushButton) if b.text() == "Tool index")
        assert button.isVisible()
        button.click()
        qt.processEvents()
        panel = win.pages["Tool index"]
        assert requests and win.current_name() == "Tools" and win.tools_page.currentWidget() is panel
        assert panel.findChild(QLineEdit).text() == "Barometer"
        row = dict(key="weather", title="Barometer", summary="Pressure", required=False, installed=True,
                   missing=[], adds=[], removes=[], hardware="", hardware_found=None)
        win.bridge.text.emit("tool_index_features", json.dumps({"features": [row]}))
        qt.processEvents()
        item = panel.findChild(QListWidget).currentItem()
        assert item.data(Qt.ItemDataRole.UserRole)["status"] == "installed"
        next(b for b in panel.findChildren(QPushButton) if b.text() == "Go").click()
        assert win.current_name() == "Settings"
        settings = win.pages["Settings"]
        assert settings.tabText(settings.currentIndex()) == "Features"
    finally:
        win.close()
        win.deleteLater()
        qt.processEvents()

def test_companion_rows_follow_attached_tabs():
    assert not tool_index_page.grouped_rows("flipper")
    assert tool_index_page.grouped_rows("flipper", tabs=("Flipper",))

    def found(**given):
        return {row["key"] for _, _, rows in tool_index_page.grouped_rows("remote id", **given) for row in rows}
    assert "drones" in found() and "remoteid" not in found()             # the internal card hears them without a Marauder
    assert "remoteid" in found(tabs=("Marauder",))


def test_optional_companion_disappears_on_index_refresh():
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication, QListWidget

    qt = QApplication.instance() or QApplication([])
    win = SimpleNamespace(names=["Home", "Flipper"])
    panel, activate, _ = tool_index_page.build_panel(win)
    try:
        panel.find_tool("flipper")
        tools = panel.findChild(QListWidget)
        assert tools.count() > 0
        win.names = ["Home"]
        activate()
        assert tools.count() == 0
    finally:
        panel.deleteLater()
        qt.processEvents()


def test_decoder_targets_follow_available_cards_even_with_tab_hidden():
    from types import SimpleNamespace as NS
    cards = [NS(spec=NS(key="wxsat")), NS(spec=NS(key="ais"))]
    panel = NS(cards=cards, focus_decoder=lambda key: True)
    win = NS(names=["Tools"], pages={"Decoders": panel})
    rows = {r["key"]: r for r in _flat(tool_index_page.grouped_rows())}
    assert tool_index_page.decoder_target(win, rows["sat"]) == "wxsat"
    assert "pictures and pass times in Satellites" in rows["sat"]["text"]
    assert tool_index_page.decoder_target(win, rows["ais"]) == "ais"
    assert tool_index_page.decoder_target(win, rows["decoders"]) is None
    cards.clear()
    assert tool_index_page.decoder_target(win, rows["sat"]) is None
