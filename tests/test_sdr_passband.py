"""Pure band maths for the SDR passband: the per-mode default/limit table, the passband edges, the
edge hit-test and the bandwidth a drag works out. No screen or dongle needed."""
import unittest

from ops_gui import sdr_panel as sp


class BandLimits(unittest.TestCase):
    def test_every_mode_has_a_sane_default_within_its_own_limits(self):
        for mode in sp.MODES:
            default, lo, hi = sp.bw_limits(mode)
            self.assertLess(lo, hi, mode)
            self.assertLessEqual(lo, default, mode)
            self.assertLessEqual(default, hi, mode)
            self.assertEqual(sp.bw_default(mode), default)

    def test_an_unknown_mode_falls_back_to_a_usable_range(self):
        self.assertEqual(sp.bw_limits("???"), sp._BW_FALLBACK)

    def test_clamp_holds_a_width_inside_the_mode_range(self):
        self.assertEqual(sp.clamp_bw("WFM", 1000), 250.0)   # above max
        self.assertEqual(sp.clamp_bw("WFM", 1), 80.0)       # below min
        self.assertEqual(sp.clamp_bw("USB", 2.7), 2.7)      # already inside
        self.assertEqual(sp.clamp_bw("CW", 0.05), 0.1)      # sub-kHz floor kept

    def test_clamp_copes_with_nonsense(self):
        self.assertEqual(sp.clamp_bw("AM", None), sp.clamp_bw("AM", sp.bw_default("AM")))
        self.assertEqual(sp.clamp_bw("AM", "x"), sp.clamp_bw("AM", sp.bw_default("AM")))


class Readout(unittest.TestCase):
    def test_a_whole_number_has_no_trailing_decimal(self):
        self.assertEqual(sp.format_if_bw(200), "200")
        self.assertEqual(sp.format_if_bw(12.0), "12")

    def test_a_fraction_is_shown_tidily(self):
        self.assertEqual(sp.format_if_bw(12.5), "12.5")
        self.assertEqual(sp.format_if_bw(2.7), "2.7")
        self.assertEqual(sp.format_if_bw(0.5), "0.5")

    def test_the_status_line_uses_the_tidy_width(self):
        self.assertEqual(sp.status_line("WFM", 200), "WFM | IF 200 kHz | Muted | Sq off")
        self.assertIn("IF 2.7 kHz", sp.status_line("USB", 2.7))


class Passband(unittest.TestCase):
    def test_symmetric_modes_sit_centred_on_the_carrier(self):
        lo, hi = sp.passband_mhz("AM", 100.0, 10.0)         # 10 kHz -> +/-5 kHz
        self.assertAlmostEqual(lo, 99.995)
        self.assertAlmostEqual(hi, 100.005)
        self.assertEqual(sp.draggable_edges("AM"), ("lo", "hi"))

    def test_usb_is_above_the_carrier_only(self):
        lo, hi = sp.passband_mhz("USB", 14.2, 2.7)
        self.assertAlmostEqual(lo, 14.2)
        self.assertAlmostEqual(hi, 14.2027)
        self.assertEqual(sp.draggable_edges("USB"), ("hi",))

    def test_lsb_is_below_the_carrier_only(self):
        lo, hi = sp.passband_mhz("LSB", 7.1, 3.0)
        self.assertAlmostEqual(lo, 7.097)
        self.assertAlmostEqual(hi, 7.1)
        self.assertEqual(sp.draggable_edges("LSB"), ("lo",))

    def test_cw_is_a_narrow_band_above_the_carrier(self):
        lo, hi = sp.passband_mhz("CW", 7.03, 0.5)
        self.assertAlmostEqual(lo, 7.03)
        self.assertAlmostEqual(hi, 7.0305)
        self.assertEqual(sp.draggable_edges("CW"), ("hi",))


class EdgePixels(unittest.TestCase):
    def test_passband_px_maps_the_edges_across_the_width(self):
        # a 2.4 MHz window centred on 100 MHz, 1000 px wide: 10 kHz band is a thin slice at the centre
        lo_px, hi_px = sp.passband_px("AM", 100.0, 10.0, 100.0, 2_400_000, 1000)
        self.assertLess(lo_px, 500)
        self.assertGreater(hi_px, 500)
        self.assertAlmostEqual((lo_px + hi_px) / 2.0, 500.0, places=3)

    def test_pick_edge_grabs_the_nearer_handle_within_tolerance(self):
        self.assertEqual(sp.pick_edge(201, 200, 400, "AM", tol_px=9), "lo")
        self.assertEqual(sp.pick_edge(396, 200, 400, "AM", tol_px=9), "hi")
        self.assertIsNone(sp.pick_edge(300, 200, 400, "AM", tol_px=9))

    def test_pick_edge_ignores_the_pinned_inner_edge_of_a_one_sided_mode(self):
        # USB: the lo edge is the carrier and is not draggable, so a press there grabs nothing
        self.assertIsNone(sp.pick_edge(200, 200, 400, "USB", tol_px=9))
        self.assertEqual(sp.pick_edge(400, 200, 400, "USB", tol_px=9), "hi")


class DragMaths(unittest.TestCase):
    def test_symmetric_drag_measures_twice_the_distance_from_the_carrier(self):
        # drag the hi edge of an AM band out to 100.01 MHz -> half-width 10 kHz -> 20 kHz wide
        self.assertAlmostEqual(sp.bw_from_edge("AM", 100.0, "hi", 100.01), 20.0)
        self.assertAlmostEqual(sp.bw_from_edge("AM", 100.0, "lo", 99.99), 20.0)

    def test_one_sided_drag_measures_the_carrier_to_the_pointer(self):
        self.assertAlmostEqual(sp.bw_from_edge("USB", 14.2, "hi", 14.203), 3.0)
        self.assertAlmostEqual(sp.bw_from_edge("LSB", 7.1, "lo", 7.0965), 3.5)
        self.assertAlmostEqual(sp.bw_from_edge("CW", 7.03, "hi", 7.0308), 0.8)

    def test_a_drag_never_goes_negative(self):
        self.assertEqual(sp.bw_from_edge("USB", 14.2, "hi", 14.1), 0.0)

    def test_drawing_then_dragging_the_same_edge_recovers_the_width(self):
        for mode, tuned, khz in (("NFM", 145.5, 12.0), ("USB", 14.2, 2.7), ("LSB", 7.1, 3.0)):
            lo, hi = sp.passband_mhz(mode, tuned, khz)
            edge = sp.draggable_edges(mode)[-1]
            pointer = hi if edge == "hi" else lo
            self.assertAlmostEqual(sp.bw_from_edge(mode, tuned, edge, pointer), khz, places=6)


if __name__ == "__main__":
    unittest.main()
