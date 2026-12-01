"""Pure-logic tests for the SDR tuning polish: finer SSB/CW steps (#242), channel-raster snapping for
the arrow keys (#241) and the trackball click guard (#274). None of this touches the audio path, and all
of it is worked out without a screen or a dongle."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import sdr_panel as sp  # noqa: E402

LIMITS = (24.0, 1766.0)


class FinerStepTests(unittest.TestCase):
    def test_ssb_and_cw_have_a_finer_step_below_the_fine_one(self):
        for mode in ("USB", "LSB", "CW", "DSB"):
            self.assertTrue(sp.has_finer_step(mode), mode)
            self.assertLess(sp.tuning_step_hz(mode, finer=True), sp.tuning_step_hz(mode), mode)
        self.assertEqual(sp.tuning_step_hz("USB", finer=True), 100)
        self.assertEqual(sp.tuning_step_hz("CW", finer=True), 10)

    def test_fm_and_am_keep_one_step_whether_or_not_finer_is_asked(self):
        for mode in ("WFM", "FM", "NFM", "AM"):
            self.assertFalse(sp.has_finer_step(mode), mode)
            self.assertEqual(sp.tuning_step_hz(mode, finer=True), sp.tuning_step_hz(mode), mode)

    def test_the_main_fine_step_is_unchanged_so_arrows_and_buttons_still_agree(self):
        # the < > buttons use the engine's 1 kHz / 0.5 kHz; the plain arrows must still match
        self.assertEqual(sp.tuning_step_hz("USB"), 1_000)
        self.assertEqual(sp.tuning_step_hz("CW"), 500)

    def test_coarse_wins_over_finer(self):
        self.assertEqual(sp.tuning_step_hz("USB", coarse=True, finer=True),
                         sp.tuning_step_hz("USB", coarse=True))

    def test_stepped_freq_takes_the_finer_step(self):
        hf = (0.01, 1766.0)   # HF is in range with an upconverter
        self.assertEqual(sp.stepped_freq_mhz(14.200, "USB", 1, hf, finer=True), 14.2001)
        self.assertEqual(sp.stepped_freq_mhz(14.200, "USB", -1, hf, finer=True), 14.1999)
        self.assertEqual(sp.stepped_freq_mhz(7.030, "CW", 1, hf, finer=True), 7.03001)

    def test_hint_names_the_finer_step_only_where_there_is_one(self):
        self.assertIn("shift", sp.tuning_hint("USB").lower())
        self.assertIn("100 Hz", sp.tuning_hint("USB"))
        self.assertIn("10 Hz", sp.tuning_hint("CW"))
        self.assertNotIn("shift", sp.tuning_hint("WFM").lower())


class BandRasterTests(unittest.TestCase):
    def test_known_grids(self):
        self.assertEqual(sp.band_raster_hz({"channel_plan": "UK"}, "NFM"), 10_000)
        self.assertEqual(sp.band_raster_hz({"channel_plan": "CEPT"}, "NFM"), 10_000)
        self.assertEqual(sp.band_raster_hz({"channel_plan": "PMR446"}, "NFM"), 12_500)
        self.assertEqual(sp.band_raster_hz({"name": "FM BC"}, "WFM"), 100_000)

    def test_ssb_cw_and_dsb_never_snap(self):
        for mode in ("USB", "LSB", "CW", "DSB"):
            self.assertIsNone(sp.band_raster_hz({"channel_plan": "UK"}, mode), mode)

    def test_a_plain_band_with_no_grid_is_none(self):
        self.assertIsNone(sp.band_raster_hz({"name": "2m Ham"}, "NFM"))
        self.assertIsNone(sp.band_raster_hz(None, "NFM"))

    def test_grid_is_anchored_on_the_first_channel(self):
        chans = [{"freq_mhz": 446.00625}, {"freq_mhz": 446.01875}]
        grid = sp.raster_grid({"channel_plan": "PMR446"}, "NFM", chans)
        self.assertEqual(grid, (446_006_250 // 1, 12_500))
        # broadcast FM has no channel list, so the grid sits on zero (…97.9, 98.0, 98.1…)
        self.assertEqual(sp.raster_grid({"name": "FM BC"}, "WFM"), (0, 100_000))
        self.assertIsNone(sp.raster_grid({"name": "2m Ham"}, "NFM"))


class SnapToRasterTests(unittest.TestCase):
    def test_on_grid_moves_one_whole_cell(self):
        self.assertEqual(sp.snap_to_raster_hz(98_000_000, 0, 100_000, 1), 98_100_000)
        self.assertEqual(sp.snap_to_raster_hz(98_000_000, 0, 100_000, -1), 97_900_000)

    def test_off_grid_lands_on_the_next_grid_point_that_way(self):
        # 98.05 is between 98.0 and 98.1: up lands on 98.1, down on 98.0
        self.assertEqual(sp.snap_to_raster_hz(98_050_000, 0, 100_000, 1), 98_100_000)
        self.assertEqual(sp.snap_to_raster_hz(98_050_000, 0, 100_000, -1), 98_000_000)

    def test_a_pmr446_grid_lands_on_real_channel_spacing(self):
        origin = 446_006_250
        self.assertEqual(sp.snap_to_raster_hz(origin, origin, 12_500, 1), origin + 12_500)
        # starting 5 kHz above channel 1, stepping up reaches channel 2, not 5 kHz past it
        self.assertEqual(sp.snap_to_raster_hz(origin + 5_000, origin, 12_500, 1), origin + 12_500)
        self.assertEqual(sp.snap_to_raster_hz(origin + 5_000, origin, 12_500, -1), origin)


class SteppedWithGridTests(unittest.TestCase):
    def test_fine_step_snaps_to_the_grid(self):
        grid = (0, 100_000)
        self.assertEqual(sp.stepped_freq_mhz(98.05, "WFM", 1, LIMITS, grid=grid), 98.1)
        self.assertEqual(sp.stepped_freq_mhz(98.05, "WFM", -1, LIMITS, grid=grid), 98.0)
        self.assertEqual(sp.stepped_freq_mhz(98.0, "WFM", 1, LIMITS, grid=grid), 98.1)

    def test_coarse_keeps_its_plain_jump_even_with_a_grid(self):
        grid = (0, 100_000)
        self.assertEqual(sp.stepped_freq_mhz(98.05, "WFM", 1, LIMITS, coarse=True, grid=grid),
                         sp.stepped_freq_mhz(98.05, "WFM", 1, LIMITS, coarse=True))

    def test_no_grid_is_the_plain_fixed_step(self):
        self.assertEqual(sp.stepped_freq_mhz(98.05, "WFM", 1, LIMITS, grid=None),
                         sp.stepped_freq_mhz(98.05, "WFM", 1, LIMITS))

    def test_snapping_still_clamps_to_the_tuner_range(self):
        grid = (0, 100_000)
        self.assertEqual(sp.stepped_freq_mhz(1765.95, "WFM", 1, LIMITS, grid=grid), 1766.0)


class TrackballGuardTests(unittest.TestCase):
    W, H = 864, 400

    def test_a_press_in_the_trace_or_waterfall_tunes(self):
        self.assertTrue(sp.tune_hit(400, 120, self.W, self.H))   # trace
        self.assertTrue(sp.tune_hit(400, 320, self.W, self.H))   # waterfall

    def test_a_press_on_the_readouts_axis_or_outside_does_not_tune(self):
        self.assertFalse(sp.tune_hit(100, 30, self.W, self.H))    # over the readout strip
        self.assertFalse(sp.tune_hit(700, 20, self.W, self.H))    # over the signal meter
        lay = sp.view_layout(self.W, self.H)
        ay = lay["axis"][1]
        self.assertFalse(sp.tune_hit(400, ay + 2, self.W, self.H))  # the frequency axis
        self.assertFalse(sp.tune_hit(-5, 120, self.W, self.H))      # left of the widget
        self.assertFalse(sp.tune_hit(400, 500, self.W, self.H))     # below the widget

    def test_edge_drag_only_starts_in_the_trace(self):
        plot_h = sp.view_layout(self.W, self.H)["plot_h"]
        self.assertTrue(sp.edge_hit_zone(plot_h - 5, self.W, self.H))
        self.assertFalse(sp.edge_hit_zone(plot_h + 40, self.W, self.H))

    def test_a_small_movement_is_a_click_a_big_one_is_a_drag(self):
        self.assertTrue(sp.is_tune_click((100, 100), (102, 101)))
        self.assertTrue(sp.is_tune_click((100, 100), (100, 100)))
        self.assertFalse(sp.is_tune_click((100, 100), (100, 120)))
        self.assertFalse(sp.is_tune_click((100, 100), (140, 100)))
        self.assertFalse(sp.is_tune_click(None, (100, 100)))

    def test_release_on_axis_does_not_commit_the_held_candidate(self):
        tree = ast.parse(Path(sp.__file__).read_text())
        handler = next(node for node in ast.walk(tree)
                       if isinstance(node, ast.FunctionDef) and node.name == "mouseReleaseEvent")
        qt = SimpleNamespace(MouseButton=SimpleNamespace(LeftButton=1))
        namespace = dict(vars(sp), Qt=qt)
        exec(compile(ast.Module(body=[handler], type_ignores=[]), sp.__file__, "exec"), namespace)
        axis = sp.view_layout(self.W, self.H)["axis"][1]
        for release, expected in ((axis, []), (axis - 2, [101.2])):
            with self.subTest(release=release):
                tuned = []
                view = SimpleNamespace(_press=(400, axis - 1), _bw_drag=None, pending_mhz=101.2,
                                       on_click=tuned.append, width=lambda: self.W, height=lambda: self.H,
                                       update=lambda: None)
                event = SimpleNamespace(button=lambda: 1,
                                        position=lambda: SimpleNamespace(x=lambda: 400, y=lambda: release))
                namespace["mouseReleaseEvent"](view, event)
                self.assertEqual(tuned, expected)
                self.assertIsNone(view.pending_mhz)
                self.assertIsNone(view._press)


class NamedTuningTests(unittest.TestCase):
    def test_only_an_explicitly_selected_fm_profile_enables_presets(self):
        radio = SimpleNamespace(active_band_profile=lambda: {"name": "FM BC"},
                                band_profile_name=None, modulation="WFM",
                                FM_PRESETS=[("First", 92.4), ("Second", 101.2)])
        self.assertEqual(sp.named_tuning_choices(radio), [])
        radio.band_profile_name = "FM BC"
        choices = sp.named_tuning_choices(radio)
        self.assertEqual(sp.next_named_tuning(choices, 92.4, 1), ("Second", 101.2, 1))
        self.assertEqual(sp.next_named_tuning(choices, 92.4, -1), ("Second", 101.2, 1))

    def test_cb_stepping_follows_channel_numbers_in_the_selected_plan(self):
        profile = {"name": "CEPT CB", "channel_plan": "CEPT", "modulation": "NFM"}
        radio = SimpleNamespace(active_band_profile=lambda: profile, band_profile_name="CEPT CB",
                                _cb_profile=lambda _: profile, channel_plan=lambda _: [
                                    {"channel": 23, "freq_mhz": 27.255},
                                    {"channel": 24, "freq_mhz": 27.235}])
        choice = sp.next_named_tuning(sp.named_tuning_choices(radio), 27.255, 1)
        self.assertEqual(choice, ("CEPT24", 27.235, ("CEPT CB", 24)))


if __name__ == "__main__":
    unittest.main()
