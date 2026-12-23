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
        if e.group in ("no", "pack"):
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
    assert by["ft8"] == by["sstv"] == "builtin"        # this report does not say
    assert "wifi-active" not in ti.feature_map(report)
    assert {r["status"] for r in ti.rows()} <= set(ti.STATUS_TEXT)


def test_catalogue_tracks_real_registries_and_filters_discreet_features():
    from aiov2_ctl import FEATURES
    from ops_gui import decoders_panel, settings_sections, features
    rows = ti.rows(report={"features": FEATURES}, tabs=["AI Console"])
    assert set(TAB_PURPOSE) | {"AI Console"} <= {row["tab"] for row in rows if row["group"] == "tab"}
    assert {f["key"] for f in features.visible(FEATURES)} <= {row["feature"] for row in rows}
    assert not any(row["feature"] in features.QUIET_KEYS for row in rows)
    for spec in decoders_panel.DECODERS + decoders_panel.EXTRAS:
        assert any(row["tab"] == "Decoders" for row in ti.rows(spec.title))
    for _, title, _ in settings_sections.PLATFORM_TOGGLES:
        assert ti.rows(title), title
    assert len(rows) == len({row["key"] for row in rows})


def test_dynamic_features_are_searchable_and_honest_about_partial_installs():
    report = {"features": [
        {"key": "weather", "title": "Barometer", "summary": "Pressure history", "installed": False},
        {"key": "browser", "title": "IGA browser", "installed": True, "usable": False},
        {"key": "hidden", "title": "Private module", "hidden": True},
    ]}
    row = ti.rows("pressure barometer", report=report)[0]
    assert row["tab"] == "Settings" and row["status"] == "available"
    assert ti.rows("IGA browser", report=report)[0]["status"] == "incomplete"
    assert not ti.rows("private module", report=report)
    assert not ti.rows("barometer", report=None)
