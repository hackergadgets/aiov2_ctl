"""Pure-logic tests for the SDR antenna aid upgrades: peak-hold, noise-rise, the DC-spike-only
smoother, the signature-reset AntennaMeter, the explicit CB picker labels and the ppm command parser.
No Qt and no dongle."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import numpy as np
    from ops_gui import sdr_panel as sp
except ImportError:
    np = None
    sp = None

try:
    from .sdr_helpers import make_sdr
except ImportError:
    try:
        from sdr_helpers import make_sdr
    except ImportError:
        make_sdr = None


@unittest.skipIf(sp is None, "numpy / panel not importable")
class PeakHoldTests(unittest.TestCase):
    def test_holds_brief_peak_then_ages_out(self):
        ph = sp.PeakHold(window=10.0)
        ph.push(0.0, 5.0)
        ph.push(1.0, 18.0)          # a brief strong reading
        ph.push(2.0, 6.0)
        self.assertEqual(ph.value(), 18.0)
        ph.push(12.5, 7.0)          # the 18 at t=1 is now outside the 10 s window
        self.assertEqual(ph.value(), 7.0)

    def test_ignores_none_and_resets(self):
        ph = sp.PeakHold()
        ph.push(0.0, None)
        self.assertIsNone(ph.value())
        ph.push(0.0, 3.0)
        ph.reset()
        self.assertIsNone(ph.value())


@unittest.skipIf(sp is None, "numpy / panel not importable")
class NoiseRiseTests(unittest.TestCase):
    def test_rise_over_reference(self):
        self.assertAlmostEqual(sp.noise_rise_db(-40.0, -46.0), 6.0)
        self.assertIsNone(sp.noise_rise_db(None, -46.0))

    def test_tracker_uses_quietest_as_reference(self):
        nr = sp.NoiseRise()
        sig = ("a",)
        self.assertEqual(nr.push(sig, -46.0, True), 0.0)       # first floor is the reference
        self.assertEqual(nr.push(sig, -40.0, True), 6.0)       # antenna raises it 6 dB
        self.assertEqual(nr.push(sig, -48.0, True), 0.0)       # a new quietest resets the reference

    def test_not_meaningful_under_agc(self):
        nr = sp.NoiseRise()
        self.assertIsNone(nr.push(("a",), -40.0, False))

    def test_signature_change_resets(self):
        nr = sp.NoiseRise()
        nr.push(("a",), -46.0, True)
        nr.push(("a",), -40.0, True)
        self.assertEqual(nr.push(("b",), -42.0, True), 0.0)    # fresh reference after a settings change


@unittest.skipIf(sp is None, "numpy / panel not importable")
class SmoothDcSpikeTests(unittest.TestCase):
    def _flat(self, n=256, level=-60.0):
        return np.full(n, level)

    def test_narrow_dc_spike_is_bridged(self):
        spec = self._flat()
        c = len(spec) // 2
        spec[c] = -20.0                      # a lone one-bin spike
        out = sp.smooth_db(spec)
        self.assertLess(out[c], -45.0)       # bridged down toward the floor

    def test_centred_wide_signal_is_kept(self):
        spec = self._flat()
        c = len(spec) // 2
        spec[c - 4:c + 5] = -20.0            # a genuine wide centred signal
        out = sp.smooth_db(spec)
        self.assertGreater(out[c], -35.0)    # left alone, still clearly a signal


@unittest.skipIf(sp is None, "numpy / panel not importable")
class SignalDbTests(unittest.TestCase):
    def test_channel_reads_over_local_noise(self):
        n = 512
        spec = np.full(n, -60.0)
        c = n // 2
        spec[c - 1:c + 2] = -20.0            # a carrier at the tuned frequency
        # centre 98 MHz, 2.4 MS/s, tune the centre, a 10 kHz channel
        db = sp.signal_db(spec.tolist(), 98.0, 2_400_000, 98.0, 10.0)
        self.assertIsNotNone(db)
        self.assertGreater(db, 20.0)

    def test_none_outside_window(self):
        spec = np.full(512, -60.0)
        self.assertIsNone(sp.signal_db(spec.tolist(), 98.0, 2_400_000, 200.0, 10.0))


@unittest.skipIf(sp is None, "numpy / panel not importable")
class AntennaMeterFollowTests(unittest.TestCase):
    def test_resets_on_signature_change(self):
        m = sp.AntennaMeter()
        self.assertTrue(m.follow(27.78125, 10, signature=("g1",)))
        m.push(0.0, 12.0)
        self.assertFalse(m.follow(27.78125, 10, signature=("g1",)))   # same freq, same signature
        self.assertTrue(m.history)
        self.assertTrue(m.follow(27.78125, 10, signature=("g2",)))    # gain/ppm/etc changed -> reset
        self.assertEqual(m.history, [])

    def test_resets_on_move(self):
        m = sp.AntennaMeter()
        m.follow(27.78125, 10, signature=("g1",))
        self.assertTrue(m.follow(27.90000, 10, signature=("g1",)))    # moved more than a channel


@unittest.skipIf(sp is None, "numpy / panel not importable")
class SignalTextTests(unittest.TestCase):
    def test_peak_shown_when_present(self):
        self.assertEqual(sp.signal_text(12.0), "+12 dB over noise")
        self.assertIn("peak +18", sp.signal_text(12.0, 18.0))


@unittest.skipIf(sp is None or make_sdr is None, "numpy / panel / engine not importable")
class CbLabelTests(unittest.TestCase):
    def test_uk_labels_are_explicit(self):
        e = make_sdr()
        rows = sp.cb_plan_items(e, "UK CB FM")
        self.assertEqual(len(rows), 40)
        label, plan, number, freq = rows[18]        # channel 19
        self.assertEqual(plan, "UK CB FM")
        self.assertEqual(number, 19)
        self.assertEqual(label, "UK19 - 27.781250 - FM")

    def test_cept_labels_distinct(self):
        e = make_sdr()
        rows = sp.cb_plan_items(e, "CEPT CB")
        self.assertEqual(rows[18][0], "CEPT19 - 27.185000 - FM")

    def test_active_plan_defaults_to_uk(self):
        e = make_sdr()
        e.band_profile_name = None
        self.assertEqual(sp.active_cb_plan_name(e), "UK CB FM")


class PpmCommandTests(unittest.TestCase):
    @unittest.skipIf(sp is None, "panel not importable")
    def test_parse_ppm_command(self):
        self.assertEqual(sp.parse_ppm_command("ppm 12"), ("set", 12))
        self.assertEqual(sp.parse_ppm_command("ppm -8"), ("set", -8))
        self.assertEqual(sp.parse_ppm_command("ppm 0"), ("set", 0))
        self.assertEqual(sp.parse_ppm_command("ppm"), ("show", None))
        self.assertEqual(sp.parse_ppm_command("cal"), ("cal", None))
        self.assertEqual(sp.parse_ppm_command("ppm cal"), ("cal", None))
        self.assertEqual(sp.parse_ppm_command("ppm nope"), ("bad", None))
        self.assertIsNone(sp.parse_ppm_command("98.5"))
        self.assertIsNone(sp.parse_ppm_command("ant 70"))


if __name__ == "__main__":
    unittest.main()
