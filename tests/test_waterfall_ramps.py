"""Waterfall colour ramps (#5): classic stays the default and unchanged, the others come from Spectral."""
import os
import sys
import unittest

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import sdr_panel as sp  # noqa: E402


class WaterfallRampTests(unittest.TestCase):
    def tearDown(self):
        sp.set_waterfall_ramp(sp.DEFAULT_RAMP)

    def test_default_is_classic_and_matches_the_old_map(self):
        self.assertEqual(sp.DEFAULT_RAMP, "classic")
        self.assertEqual(sp.waterfall_ramp(), "classic")
        self.assertTrue(np.array_equal(sp._build_lut("classic"), sp.LUT))
        self.assertEqual(tuple(int(v) for v in sp.LUT[0]), (8, 10, 40))

    def test_every_named_ramp_exists_and_runs_quiet_to_loud(self):
        self.assertEqual({k for k, _ in sp.RAMP_NAMES}, set(sp.RAMPS))
        for name in sp.RAMPS:
            lut = sp._build_lut(name)
            self.assertEqual(lut.shape, (256, 3))
            self.assertLess(int(lut[0].sum()), int(lut[255].sum()), name)

    def test_spectral_endpoints_match_the_reference(self):
        lut = sp._build_lut("spectral")
        self.assertEqual(tuple(int(v) for v in lut[0]), (2, 5, 4))
        self.assertEqual(tuple(int(v) for v in lut[255]), (255, 242, 222))

    def test_unknown_names_fall_back_to_classic(self):
        self.assertEqual(sp.ramp_name(None), "classic")
        self.assertEqual(sp.ramp_name("rainbow"), "classic")
        self.assertEqual(sp.set_waterfall_ramp("rainbow"), "classic")

    def test_waterfall_row_uses_the_chosen_ramp(self):
        spectrum = np.linspace(-100, -20, 64)
        classic = sp.waterfall_row(spectrum, 16, -100, -20)
        self.assertEqual(sp.set_waterfall_ramp("grey"), "grey")
        grey = sp.waterfall_row(spectrum, 16, -100, -20)
        self.assertFalse(np.array_equal(classic, grey))
        self.assertTrue(all(r == g == b for r, g, b in grey.tolist()))


if __name__ == "__main__":
    unittest.main()
