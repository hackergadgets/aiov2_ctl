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

