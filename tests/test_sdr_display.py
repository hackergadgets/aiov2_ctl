"""The SDR tab's display-only helpers from #275, #280 and #281: the always-on band summary, the locked
display range and honest level legend, the age ticks and fixed-time view, and the cheaper-redraw helpers
(circular waterfall order, the hover region, the shared chamfer geometry). No Qt, no dongle."""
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


FM_BC = {"name": "FM BC", "modulation": "WFM", "range_low_mhz": 87.5, "range_high_mhz": 108.0}
UK_CB = {"name": "UK CB FM", "modulation": "NFM", "range_low_mhz": 27.60125, "range_high_mhz": 27.99125,
         "channel_plan": "UK"}


@unittest.skipIf(sp is None, "numpy not installed")
class BandSummary(unittest.TestCase):
    def test_a_plain_band_names_itself_and_its_limits(self):
        self.assertEqual(sp.band_summary(FM_BC, 98.0), "FM BC · 87.5 to 108 MHz")

    def test_a_cb_band_shows_the_channel_where_there_is_one(self):
        text = sp.band_summary(UK_CB, 27.78125, channel={"channel": 19})
        self.assertIn("UK CB FM", text)
        self.assertIn("ch 19", text)

    def test_out_of_any_band_it_says_free_tune(self):
        self.assertEqual(sp.band_summary(None, 50.0), "Free tune (no band)")
        self.assertEqual(sp.band_summary(FM_BC, 50.0, in_band=False), "Free tune (no band)")

    def test_the_detail_carries_the_mode_plan_and_step(self):
        detail = sp.band_detail(UK_CB, 10_000, channel={"channel": 19})
        self.assertIn("UK CB FM", detail)
        self.assertIn("NFM", detail)
        self.assertIn("ch 19", detail)
        self.assertIn("step 10 kHz", detail)

    def test_the_detail_names_the_plan_when_no_channel_is_passed(self):
        self.assertIn("UK plan", sp.band_detail(UK_CB, 10_000))

    def test_the_summary_leads_the_status_line_without_changing_the_old_output(self):
        # old callers (no band) get exactly what they always got
        self.assertEqual(sp.status_line("WFM", 200), "WFM | IF 200 kHz | Muted | Sq off")
        # with a band it leads the line
        line = sp.status_line("WFM", 200, band="FM BC · 87.5 to 108 MHz")
        self.assertTrue(line.startswith("FM BC · 87.5 to 108 MHz | WFM | IF 200 kHz"))

    def test_a_problem_still_replaces_the_whole_line_even_with_a_band(self):
        self.assertEqual(sp.status_line("AM", 10, problem="Dongle dropped out", band="x"), "Dongle dropped out")


@unittest.skipIf(sp is None, "numpy not installed")
class LockedRange(unittest.TestCase):
    def test_auto_range_still_tracks_and_empty_keeps_the_previous(self):
        self.assertEqual(sp.display_range([], (1.0, 2.0)), (1.0, 2.0))
        lo, hi = sp.display_range([10.0] * 90 + [40.0] * 10)
        self.assertLess(lo, 10.0)
        self.assertGreater(hi, 40.0)

    def test_locked_keeps_the_previous_range_whatever_arrives(self):
        prev = (5.0, 65.0)
        self.assertEqual(sp.display_range([10.0] * 90 + [90.0] * 10, prev, locked=True), prev)

    def test_locked_with_no_previous_still_measures_a_first_range(self):
        lo, hi = sp.display_range([10.0] * 90 + [40.0] * 10, None, locked=True)
        self.assertLess(lo, hi)


@unittest.skipIf(sp is None, "numpy not installed")
class LevelLegend(unittest.TestCase):
    def test_the_legend_is_marked_relative_and_uncalibrated(self):
        legend = sp.level_legend(0.0, 60.0)
        self.assertIn("relative", legend["note"])
        self.assertIn("uncalibrated", legend["note"])
        self.assertIn("dB", legend["caption"])

    def test_the_ticks_run_low_to_high_across_the_range(self):
        legend = sp.level_legend(0.0, 60.0, segments=3)
        fracs = [f for f, _ in legend["ticks"]]
        self.assertEqual(fracs, sorted(fracs))
        self.assertEqual(legend["ticks"][0][0], 0.0)
        self.assertEqual(legend["ticks"][-1][0], 1.0)
        self.assertEqual(legend["ticks"][0][1], "+0")
        self.assertEqual(legend["ticks"][-1][1], "+60")

    def test_a_calibrated_legend_says_so(self):
        legend = sp.level_legend(-100.0, -20.0, calibrated=True)
        self.assertEqual(legend["note"], "calibrated")


@unittest.skipIf(sp is None, "numpy not installed")
class AgeTicks(unittest.TestCase):
    def test_no_rows_or_no_clock_gives_nothing(self):
        self.assertEqual(sp.age_ticks([], 100.0), [])
        self.assertEqual(sp.age_ticks([1.0, 2.0], None), [])

    def test_the_newest_row_reads_about_now_and_older_rows_further_back(self):
        now = 100.0
        times = [now - i for i in range(40)]      # newest first, one second apart
        ticks = sp.age_ticks(times, now, count=4)
        self.assertEqual(ticks[0], (0.0, "0s"))
        self.assertEqual(ticks[-1][0], 1.0)
        self.assertEqual(ticks[-1][1], "39s")

    def test_missing_timestamps_are_skipped(self):
        self.assertEqual(sp.age_ticks([None, None], 10.0), [])

    def test_format_age_reads_in_seconds_minutes_and_hours(self):
        self.assertEqual(sp.format_age(0), "0s")
        self.assertEqual(sp.format_age(45), "45s")
        self.assertEqual(sp.format_age(90), "1m")
        self.assertEqual(sp.format_age(7200), "2h")


@unittest.skipIf(sp is None, "numpy not installed")
class FixedTime(unittest.TestCase):
    def test_each_row_keeps_a_fixed_height_and_blanks_below(self):
        n, row_px = sp.fixed_time_plan(5, 200, row_px=4)
        self.assertEqual(row_px, 4)
        self.assertEqual(n, 5)                     # only the five real rows, 20 px, rest blank
        self.assertLess(n * row_px, 200)

    def test_it_never_asks_for_more_rows_than_fit_or_than_exist(self):
        n, row_px = sp.fixed_time_plan(10_000, 100, row_px=4)
        self.assertLessEqual(n * row_px, 100)
        self.assertLessEqual(n, sp.waterfall_rows(100))


@unittest.skipIf(sp is None, "numpy not installed")
class CircularBuffer(unittest.TestCase):
    def test_newest_first_order_from_the_write_head(self):
        # head at 3 in a buffer of 6, three rows filled -> 3, 4, 5
        self.assertEqual(sp.wf_order(3, 3, 6), [3, 4, 5])

    def test_it_wraps_round_the_end(self):
        self.assertEqual(sp.wf_order(5, 3, 6), [5, 0, 1])

    def test_count_is_clamped_to_the_capacity(self):
        self.assertEqual(len(sp.wf_order(0, 999, 6)), 6)
        self.assertEqual(sp.wf_order(0, 0, 6), [])

    def test_the_order_matches_a_roll_based_buffer(self):
        # fill a circular buffer and a rolled buffer the same way; the drawn order must agree
        cap = 6
        circ = np.zeros(cap, dtype=int)
        rolled = np.zeros(cap, dtype=int)
        head = 0
        for value in range(1, 5):
            head = (head - 1) % cap
            circ[head] = value
            rolled = np.roll(rolled, 1)
            rolled[0] = value
        order = sp.wf_order(head, 4, cap)
        self.assertEqual([circ[i] for i in order], list(rolled[:4]))


@unittest.skipIf(sp is None, "numpy not installed")
class ChamferAndHover(unittest.TestCase):
    def test_the_chamfer_cuts_the_top_left_and_bottom_right(self):
        pts = sp.chamfer_points(0, 0, 100, 40, cut=6)
        self.assertEqual(len(pts), 6)
        self.assertIn((6, 0), pts)                 # top edge starts cut in
        self.assertIn((0, 6), pts)                 # left edge starts cut down
        self.assertIn((99, 40 - 1 - 6), pts)       # bottom-right cut

    def test_the_cut_never_folds_a_tiny_box(self):
        pts = sp.chamfer_points(0, 0, 4, 4, cut=10)
        xs = [x for x, _ in pts]
        ys = [y for _, y in pts]
        self.assertTrue(all(0 <= x <= 3 for x in xs))
        self.assertTrue(all(0 <= y <= 3 for y in ys))

    def test_the_hover_region_is_a_strip_inside_the_width(self):
        region = sp.hover_region(0.5, 400, 120, label_px=80)
        x, y, w, h = region
        self.assertEqual((y, h), (0, 120))
        self.assertGreaterEqual(x, 0)
        self.assertLessEqual(x + w, 400)

    def test_no_hover_means_no_region(self):
        self.assertIsNone(sp.hover_region(None, 400, 120))


@unittest.skipIf(sp is None, "numpy not installed")
class HelpSheet(unittest.TestCase):
    def test_the_help_lists_tune_seek_scan_and_the_toggles(self):
        joined = " ".join(k + " " + d for k, d in sp.help_lines()).lower()
        for word in ("tune", "seek", "lock", "fixed-time", "help"):
            self.assertIn(word, joined)


if __name__ == "__main__":
    unittest.main()
