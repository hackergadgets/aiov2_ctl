"""The three SDR-tab display and control fixes (issues #270, #271, #276). Pure helpers, no Qt, no dongle.

  * #270: the no-radio empty state gives the reported reason and the right next step for each case,
  * #271: the waterfall starts a fresh segment (a seam) only when the capture window actually moves,
  * #276: a rejected frequency is kept with an example and the limits, and a requested tune is flagged
    apart from a confirmed one.
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import sdr_panel as sp  # noqa: E402


class NoRadioStateTests(unittest.TestCase):
    def test_missing_dongle_points_at_the_rail(self):
        msg = sp.no_radio_message("No RTL-SDR device or tools")
        self.assertIn("No RTL-SDR device or tools", msg)
        self.assertIn("rail", msg.lower())
        self.assertIn("Retry", msg)

    def test_missing_tools_says_how_to_install(self):
        msg = sp.no_radio_message("rtl-sdr tools not installed (apt install rtl-sdr)")
        self.assertIn("apt install rtl-sdr", msg)

    def test_busy_radio_says_close_the_other_tool(self):
        msg = sp.no_radio_message("Busy: Wi-Fi")
        self.assertIn("Busy: Wi-Fi", msg)
        self.assertIn("Close it", msg)

    def test_engine_dependency_failure_is_its_own_case(self):
        msg = sp.no_radio_message("SDR engine unavailable: No module named numpy")
        self.assertIn("dependency", msg.lower())

    def test_blank_reason_falls_back_and_still_has_a_step(self):
        msg = sp.no_radio_message("")
        self.assertIn(sp.NO_DONGLE, msg)
        self.assertIn("Retry", msg)


class WaterfallSeamTests(unittest.TestCase):
    def test_first_push_is_not_a_seam(self):
        self.assertFalse(sp.waterfall_retuned(None, None, 98.0, 2_400_000))

    def test_same_window_keeps_history(self):
        self.assertFalse(sp.waterfall_retuned(98.0, 2_400_000, 98.0, 2_400_000))

    def test_new_centre_starts_a_segment(self):
        self.assertTrue(sp.waterfall_retuned(98.0, 2_400_000, 99.5, 2_400_000))

    def test_new_sample_rate_starts_a_segment(self):
        self.assertTrue(sp.waterfall_retuned(98.0, 2_400_000, 98.0, 1_800_000))

    def test_a_hair_of_float_noise_is_not_a_retune(self):
        self.assertFalse(sp.waterfall_retuned(98.0, 2_400_000, 98.0 + 1e-12, 2_400_000))


class RejectedFrequencyTests(unittest.TestCase):
    def test_message_keeps_what_was_typed(self):
        msg = sp.reject_freq_message("banana", (24.0, 1766.0))
        self.assertIn("banana", msg)

    def test_message_shows_example_and_limits(self):
        msg = sp.reject_freq_message("5", (24.0, 1766.0))
        self.assertIn("98.8", msg)
        self.assertIn("24", msg)
        self.assertIn("1766", msg)

    def test_long_rubbish_is_trimmed(self):
        msg = sp.reject_freq_message("x" * 80, (24.0, 1766.0))
        self.assertIn("~", msg)
        self.assertLess(len(msg), 120)

    def test_limits_follow_an_upconverter_offset(self):
        msg = sp.reject_freq_message("5", (0.01, 1641.0))
        self.assertIn("1641", msg)


class RequestedReadoutTests(unittest.TestCase):
    def test_confirmed_frequency_is_not_flagged(self):
        text, requested = sp.freq_readout(98.0, None)
        self.assertEqual(text, sp.format_freq(98.0))
        self.assertFalse(requested)

    def test_pending_frequency_shows_the_request_and_is_flagged(self):
        text, requested = sp.freq_readout(98.0, 145.5)
        self.assertEqual(text, sp.format_freq(145.5))
        self.assertTrue(requested)


if __name__ == "__main__":
    unittest.main()
