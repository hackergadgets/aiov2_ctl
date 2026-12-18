"""Tests for the pure grouped_rows helper behind the tool index tab (#482). No Qt: the helper is data in,
data out, so it runs on a dev box with no screen."""
from ops_gui import tool_index, tool_index_page


def _flat(groups):
    return [row for _key, _title, rows in groups for row in rows]


def test_empty_query_returns_every_entry_grouped_in_table_order():
    groups = tool_index_page.grouped_rows()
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
