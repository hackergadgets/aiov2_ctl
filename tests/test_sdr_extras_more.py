"""The VOR, fox hunt, auto trim and rtl_433 replay wording in ops_gui.sdr_extras."""
from ops_gui import sdr_extras as x


def test_vor_line():
    assert x.vor_line(None) == ""
    assert x.vor_line({"radial": None, "err": "widen the filter"}) == "VOR: widen the filter"
    line = x.vor_line({"radial": 92.4, "mean": 91.0, "spread": 2.2, "true": 90.0, "ident": "DAL"})
    assert line == "VOR: radial 091 (090 true), spread 2 deg, ident DAL"


def test_fox_lines():
    assert x.fox_lines(None)[0] == "No level yet"
    big, detail = x.fox_lines({"level_db": 20.0, "peak_db": 25.0, "below_peak_db": 5.0, "trend": "warmer",
                               "heading": 45.0, "saturating": True})
    assert big == "20.0 dB  WARMER"
    assert "heading 045" in detail and "add attenuation" in detail


def test_trim_and_replay_words():
    assert x.trim_activity_words({"all_quiet": True}) is None
    words = x.trim_activity_words({"all_quiet": False, "bars": "_#_", "start_s": 1.0, "end_s": 2.5, "peak": 30,
                                   "floor": 10, "keep_bytes": 1000, "saves_bytes": 9000})
    assert "1.0 s to 2.5 s" in words and words.startswith("_#_")
    text = x.replay_words({"summary": "2 packages", "named": [{"model": "Acurite", "count": 3}, {"model": "Oregon"}]})
    assert text.splitlines() == ["2 packages", "Acurite (heard 3 times)", "Oregon"]
    assert x.replay_words({}) == "rtl_433 found nothing."



def test_sweep_bands_clips_and_orders_supported_ranges():
    profiles = [
        {"name": "high", "range_low_mhz": 100, "range_high_mhz": 120},
        {"name": "low", "range_low_mhz": 20, "range_high_mhz": 35},
        {"name": "outside", "range_low_mhz": 1, "range_high_mhz": 10},
    ]
    bands = x.sweep_bands(profiles, (24, 110))
    assert [(b["name"], b["range_low_mhz"], b["range_high_mhz"]) for b in bands] == [
        ("low", 24, 35), ("high", 100, 110)]
    assert profiles[1]["range_low_mhz"] == 20


def test_threshold_watch_rearms_after_quiet_window():
    assert x.threshold_crossed(False, 19.9, 20) == (False, False)
    assert x.threshold_crossed(False, 20, 20) == (True, True)
    assert x.threshold_crossed(True, 25, 20) == (True, False)
    assert x.threshold_crossed(True, None, 20) == (False, False)
    assert x.threshold_crossed(False, 21, 20) == (True, True)
    assert x.hunt_threshold("bad") == 20
    assert x.hunt_threshold(1) == 10
    assert x.hunt_threshold(200) == 80


def test_hunt_counts_use_active_snapshot_and_unique_addresses():
    snapshot = {
        "wifi": {"state": "active", "data": {
            "survey_aps": [{"bssid": "aa", "signal": "-50 dBm"}],
            "networks": [{"bssid": "AA", "signal_dbm": -40}]}},
        "bt": {"state": "active", "data": {"devices": [{"addr": "one"}, {"addr": "one"}]}},
        "mesh": {"state": "idle", "data": {"node_info": {"one": {}}}},
    }
    assert x.hunt_counts(snapshot) == (1, 1, None)
    snapshot["mesh"]["state"] = "active"
    assert x.hunt_counts(snapshot) == (1, 1, 1)
