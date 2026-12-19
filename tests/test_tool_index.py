# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""The tool index, after Spectral's check_index.py: the table is consistent, and the filter finds what it says."""
import re

from ops_gui import tool_index as ti
from ops_gui.helpview import TAB_PURPOSE

DASHES = re.compile("[–—]")


def test_keys_unique_and_groups_used():
    keys = [e.key for e in ti.ENTRIES]
    assert len(keys) == len(set(keys))
    assert all(e.group in ti.GROUP_KEYS for e in ti.ENTRIES)
    assert all(n for _, _, n in ti.group_counts())


def test_tabs_are_real_and_text_clean():
    for e in ti.ENTRIES:
        assert e.tab == "" or e.tab in TAB_PURPOSE, e.key
        if e.group in ("later", "no", "pack"):
            assert e.tab == "" and e.feature == ""
        for field in (e.name, e.aliases, e.text):
            assert not DASHES.search(field), e.key


def test_no_transmit_tools_offered():
    for e in ti.ENTRIES:
        if e.group not in ("no",):
            assert "transmit" not in e.name.casefold()


def test_multi_word_filter_and_ranking():
    assert [e.key for e in ti.search("aircraft adsb")][0] == "adsb"
    assert ti.search("airtag following")[0].key == "trackers"
    assert ti.search("zzz nothing") == []
    names = ti.search("morse")
    assert names[0].key == "morse"
    assert ti.search("", group="pack") == [e for e in ti.ENTRIES if e.group == "pack"]


def test_status_from_features_report():
    report = {"features": [{"key": "sdr", "installed": True}, {"key": "adsb", "installed": False},
                           {"key": "wifi-active", "installed": True, "hidden": True}]}
    by = {r["key"]: r["status"] for r in ti.rows(report=report)}
    assert by["ais"] == "installed"
    assert by["adsb"] == "available"
    assert by["everything"] == "builtin"
    assert by["no-jammer"] == "no"
    assert by["later-hf"] == "later"
    assert "wifi-active" not in ti.feature_map(report)
    assert {r["status"] for r in ti.rows()} <= set(ti.STATUS_TEXT)
