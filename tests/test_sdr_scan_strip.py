"""The SDR tab's scan strip and preset browser helpers (#277, #278): the compact read of what the seeker is
doing, and the FM presets as searchable rows. No Qt, no dongle."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import numpy as np
    from ops_gui import sdr_panel as sp
except ImportError:                         # the panel's helpers need numpy, as the engine does
    np = sp = None

FM_BC = {"name": "FM BC", "range_low_mhz": 87.5, "range_high_mhz": 108.0}
AIR = {"name": "Airband", "range_low_mhz": 118.0, "range_high_mhz": 137.0}


@unittest.skipIf(sp is None, "numpy not installed")
class ScanStrip(unittest.TestCase):
    def test_idle_seeker_has_no_strip(self):
        self.assertIsNone(sp.scan_strip(False, False, 1, 88.0, 108.0, 98.0, None, 100.0))

    def test_a_seek_names_the_direction_band_and_frequency(self):
        strip = sp.scan_strip(True, False, 1, 88.0, 108.0, 98.1, None, 100.0)
        self.assertFalse(strip["scanning"])
        self.assertEqual(strip["heading"], "Seek up")
        self.assertIn("88.000-108.000 MHz", strip["line"])
        self.assertIn("at 98.100", strip["line"])
        self.assertEqual(strip["state"], "searching")
        self.assertIsNone(strip["hold_left"])

    def test_a_scan_counts_the_hold_down(self):
        strip = sp.scan_strip(True, True, -1, 88.0, 108.0, 100.6, 105.0, 100.0)
        self.assertTrue(strip["scanning"])
        self.assertEqual(strip["heading"], "Scan down")
        self.assertEqual(strip["hold_left"], 5)
        self.assertIn("holding 5s", strip["line"])

    def test_the_hold_is_rounded_up_and_never_negative(self):
        self.assertEqual(sp.scan_hold_left(104.2, 100.0), 5)      # 4.2 s left rounds up to 5
        self.assertEqual(sp.scan_hold_left(100.0, 100.5), 0)      # already past: clamped, never negative
        self.assertIsNone(sp.scan_hold_left(None, 100.0))

    def test_hold_left_is_dropped_on_a_seek(self):
        # a one-shot seek never holds, even if a stale dwell time is passed in
        strip = sp.scan_strip(True, False, 1, 88.0, 108.0, 98.0, 105.0, 100.0)
        self.assertIsNone(strip["hold_left"])
        self.assertNotIn("holding", strip["line"])

    def test_missing_band_or_frequency_is_left_out(self):
        strip = sp.scan_strip(True, True, 1, None, None, None, None, 100.0)
        self.assertEqual(strip["band"], "")
        self.assertEqual(strip["at"], "")
        self.assertEqual(strip["line"], "Scan up   searching")

    def test_stop_label(self):
        self.assertEqual(sp.scan_button_label(True), "STOP")
        self.assertEqual(sp.scan_button_label(False), "SCAN")


@unittest.skipIf(sp is None, "numpy not installed")
class PresetBrowser(unittest.TestCase):
    PRESETS = [("Radio 2", 88.1), ("Classic", 100.6), ("Talk", 105.3)]
    PROFILES = [FM_BC, AIR]

    def test_rows_keep_the_engine_order_and_carry_the_band(self):
        rows = sp.preset_rows(self.PRESETS, self.PROFILES)
        self.assertEqual([r["index"] for r in rows], [0, 1, 2])
        self.assertEqual(rows[0]["name"], "Radio 2")
        self.assertEqual(rows[0]["band"], "FM BC")
        self.assertEqual(rows[0]["modulation"], "WFM")

    def test_band_is_blank_when_nothing_covers_the_frequency(self):
        rows = sp.preset_rows([("Odd", 500.0)], self.PROFILES)
        self.assertEqual(rows[0]["band"], "")

    def test_filter_matches_name_frequency_and_band(self):
        rows = sp.preset_rows(self.PRESETS, self.PROFILES)
        self.assertEqual([r["name"] for r in sp.filter_preset_rows(rows, "classic")], ["Classic"])
        self.assertEqual([r["name"] for r in sp.filter_preset_rows(rows, "105")], ["Talk"])
        self.assertEqual(len(sp.filter_preset_rows(rows, "fm bc")), 3)

    def test_an_empty_query_returns_everything(self):
        rows = sp.preset_rows(self.PRESETS, self.PROFILES)
        self.assertEqual(len(sp.filter_preset_rows(rows, "")), 3)
        self.assertEqual(len(sp.filter_preset_rows(rows, "   ")), 3)

    def test_every_word_of_a_query_must_match(self):
        rows = sp.preset_rows(self.PRESETS, self.PROFILES)
        self.assertEqual(len(sp.filter_preset_rows(rows, "radio zzz")), 0)

    def test_row_label_reads_cleanly(self):
        rows = sp.preset_rows(self.PRESETS, self.PROFILES)
        self.assertEqual(sp.preset_row_label(rows[0]), "Radio 2   88.1 MHz   FM BC")

    def test_band_for_freq_edges_are_inclusive(self):
        self.assertEqual(sp.band_for_freq(87.5, self.PROFILES), "FM BC")
        self.assertEqual(sp.band_for_freq(108.0, self.PROFILES), "FM BC")
        self.assertEqual(sp.band_for_freq(None, self.PROFILES), "")


if __name__ == "__main__":
    unittest.main()
