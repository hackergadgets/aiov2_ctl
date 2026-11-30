"""Pure helpers behind the SDR tab: readout, click mapping, waterfall colours, ranges."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import sdr_panel as sp  # noqa: E402


class SdrPanelTests(unittest.TestCase):
    def test_frequency_readout(self):
        self.assertEqual(sp.format_freq(98.0), "98.000 000")
        self.assertEqual(sp.format_freq(27.60125), "27.601 250")
        self.assertEqual(sp.format_freq(1090.0), "1090.000 000")
        self.assertIn("---", sp.format_freq(None))

    def test_click_mapping_round_trips(self):
        for mhz in (97.2, 98.0, 99.1):
            f = sp.mhz_to_x(mhz, 98.0, 2_400_000)
            self.assertAlmostEqual(sp.x_to_mhz(f, 98.0, 2_400_000), mhz, places=4)
        self.assertEqual(sp.x_to_mhz(0.5, 98.0, 2_400_000), 98.0)
        self.assertEqual(sp.x_to_mhz(-3, 98.0, 2_400_000), 96.8)
        self.assertEqual(sp.x_to_mhz(9, 98.0, 2_400_000), 99.2)

    def test_downsample_and_waterfall_shape(self):
        spec = [float(i % 50) for i in range(2048)]
        self.assertEqual(len(sp.downsample(spec, 600)), 600)
        self.assertEqual(len(sp.downsample(spec[:100], 600)), 100)
        row = sp.waterfall_row(spec, 600, 0.0, 50.0)
        self.assertEqual(row.shape, (600, 3))
        self.assertEqual(sp.downsample([], 10).size, 0)

    def test_colour_map_runs_from_dark_to_hot(self):
        self.assertLess(int(sp.LUT[0].sum()), int(sp.LUT[128].sum()))
        self.assertGreater(int(sp.LUT[255][0]), 200)

    def test_display_range_is_steady_and_sane(self):
        lo, hi = sp.display_range([10.0] * 90 + [40.0] * 10)
        self.assertGreaterEqual(hi - lo, 20)
        lo2, hi2 = sp.display_range([10.0] * 90 + [40.0] * 10, (lo, hi))
        self.assertAlmostEqual(lo, lo2, delta=1.0)
        self.assertEqual(sp.display_range([], (1, 2)), (1, 2))

    def test_snr_fraction(self):
        self.assertEqual(sp.snr_fraction(None), 0.0)
        self.assertEqual(sp.snr_fraction(80), 1.0)
        self.assertEqual(sp.snr_fraction(-5), 0.0)
        self.assertEqual(sp.snr_fraction(20), 0.5)


class KeyboardTuningTests(unittest.TestCase):
    LIMITS = (24.0, 1766.0)

    def test_fine_step_matches_the_nudge_keys(self):
        # Left/Right must step by the same amount as the engine's fine_tune_step_mhz (the < > keys),
        # so the chart arrows and the on-screen buttons agree.
        for mode, mhz in (("WFM", 0.1), ("FM", 0.1), ("NFM", 0.01), ("AM", 0.01),
                          ("DSB", 0.01), ("USB", 0.001), ("LSB", 0.001), ("CW", 0.0005)):
            self.assertEqual(sp.tuning_step_hz(mode), round(mhz * 1e6), mode)

    def test_coarse_is_a_bigger_jump_than_fine(self):
        for mode in ("WFM", "FM", "NFM", "AM", "DSB", "USB", "LSB", "CW"):
            self.assertGreater(sp.tuning_step_hz(mode, coarse=True), sp.tuning_step_hz(mode), mode)

    def test_unknown_mode_falls_back_to_broadcast(self):
        self.assertEqual(sp.tuning_step_hz("???"), sp.tuning_step_hz("WFM"))
        self.assertEqual(sp.tuning_step_hz("???", coarse=True), sp.tuning_step_hz("WFM", coarse=True))

    def test_step_up_and_down(self):
        self.assertEqual(sp.stepped_freq_mhz(98.0, "WFM", 1, self.LIMITS), 98.1)
        self.assertEqual(sp.stepped_freq_mhz(98.0, "WFM", -1, self.LIMITS), 97.9)
        self.assertEqual(sp.stepped_freq_mhz(98.0, "WFM", 1, self.LIMITS, coarse=True), 99.0)
        self.assertEqual(sp.stepped_freq_mhz(27.185, "NFM", 1, self.LIMITS), 27.195)

    def test_clamps_to_tuner_range(self):
        self.assertEqual(sp.stepped_freq_mhz(1766.0, "WFM", 1, self.LIMITS), 1766.0)
        self.assertEqual(sp.stepped_freq_mhz(24.0, "WFM", -1, self.LIMITS), 24.0)
        # with an upconverter the range shifts down, and clamping follows it
        self.assertEqual(sp.stepped_freq_mhz(7.1, "USB", -1, (0.01, 1641.0), coarse=True), 7.09)

    def test_no_drift_over_a_long_run(self):
        f = 145.0005
        for _ in range(500):
            f = sp.stepped_freq_mhz(f, "USB", 1, self.LIMITS)
        self.assertEqual(f, round(145.0005 + 500 * 0.001, 6))

    def test_format_step(self):
        self.assertEqual(sp.format_step(500), "500 Hz")
        self.assertEqual(sp.format_step(1_000), "1 kHz")
        self.assertEqual(sp.format_step(10_000), "10 kHz")
        self.assertEqual(sp.format_step(100_000), "100 kHz")
        self.assertEqual(sp.format_step(1_000_000), "1 MHz")

    def test_hint_names_both_steps_and_home(self):
        hint = sp.tuning_hint("WFM")
        self.assertIn("100 kHz", hint)
        self.assertIn("1 MHz", hint)
        self.assertIn("Home", hint)
        self.assertIn("1 kHz", sp.tuning_hint("USB"))


if __name__ == "__main__":
    unittest.main()
