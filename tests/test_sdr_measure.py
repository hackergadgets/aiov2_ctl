"""Pure-logic tests for the SDR measurement, ppm calibration and tuning fixes in ops_agent.sdr.

No dongle and no PyQt: the shared channel-power measurement, the ppm maths and the channelised
fine-tune step all run on synthetic data or plain values. The audio/DSP path is not exercised here;
channel_snr_db keeps its own behaviour and is covered by the audio tests."""
import unittest

try:
    import numpy as np
except ImportError:
    np = None

from ops_agent import sdr as sdrmod

if np is not None:
    sdrmod.np = np

RATE = 2_400_000


@unittest.skipIf(np is None, "numpy not installed")
class SharedMeasurementTests(unittest.TestCase):
    def _noise_power(self, n=512, seed=0):
        rng = np.random.default_rng(seed)
        return rng.exponential(1.0, n)      # ~ |FFT of white noise| ** 2

    def test_noise_alone_reads_near_zero(self):
        power = self._noise_power()
        db = sdrmod.channel_above_noise_db(np, power, len(power) // 2, 2)
        self.assertLess(abs(db), 6.0)

    def test_in_channel_signal_reads_high(self):
        power = self._noise_power()
        c = len(power) // 2
        power[c - 1:c + 2] += 1000.0        # a strong carrier right in the channel
        db = sdrmod.channel_above_noise_db(np, power, c, 2)
        self.assertGreater(db, 20.0)

    def test_neighbour_signal_does_not_count(self):
        """A strong signal well outside the channel must not lift the channel reading."""
        power = self._noise_power()
        c = len(power) // 2
        power[c + 40:c + 44] += 1000.0      # strong, but 40 bins away
        db = sdrmod.channel_above_noise_db(np, power, c, 2)
        self.assertLess(db, 6.0)

    def test_local_noise_falls_back_when_no_room(self):
        """With no room for the side windows the floor is the whole-span mean, not a crash."""
        power = np.full(6, 3.0)
        floor = sdrmod.local_noise_power(np, power, 3, 10)
        self.assertAlmostEqual(floor, 3.0)


@unittest.skipIf(np is None, "numpy not installed")
class PpmTests(unittest.TestCase):
    def test_offset_measurement_sign(self):
        power = np.full(1024, 1.0)
        c = 512
        bin_hz = RATE / 1024
        power[c + 10] = 500.0               # carrier 10 bins above centre
        offset, snr = sdrmod.measure_carrier_offset_hz(np, power, RATE)
        self.assertAlmostEqual(offset, 10 * bin_hz, delta=bin_hz)
        self.assertGreater(snr, 20.0)

    def test_offset_measurement_below_centre(self):
        power = np.full(1024, 1.0)
        power[512 - 7] = 500.0
        offset, _snr = sdrmod.measure_carrier_offset_hz(np, power, RATE)
        self.assertLess(offset, 0.0)

    def test_propose_ppm_increases_for_high_carrier(self):
        """A carrier above centre (tuner running low) must raise the correction."""
        hw = 100e6
        self.assertGreater(sdrmod.propose_ppm(2000.0, hw, 0), 0)
        self.assertLess(sdrmod.propose_ppm(-2000.0, hw, 0), 0)

    def test_propose_ppm_zero_frequency_is_safe(self):
        self.assertEqual(sdrmod.propose_ppm(2000.0, 0.0, 5), 5)

    def test_propose_ppm_perturbation_converges(self):
        """A known offset at a known frequency yields a correction; the implied shift
        brings the residual to under the original offset, confirming the sign convention."""
        hw = 100e6
        offset = 2500.0                     # Hz observed too high
        new = sdrmod.propose_ppm(offset, hw, 0)
        self.assertAlmostEqual(new, round(offset / hw * 1e6), delta=1)
        residual = offset - (new / 1e6) * hw
        self.assertLess(abs(residual), abs(offset))

    def test_load_ppm_clamps(self):
        import os
        os.environ["RTLSDR_PPM"] = "99999"
        try:
            self.assertEqual(sdrmod.load_ppm(), sdrmod.MAX_PPM)
        finally:
            del os.environ["RTLSDR_PPM"]

    def test_load_ppm_env_override(self):
        import os
        os.environ["RTLSDR_PPM"] = "17"
        try:
            self.assertEqual(sdrmod.load_ppm(), 17)
        finally:
            del os.environ["RTLSDR_PPM"]


class TuningFixTests(unittest.TestCase):
    def test_uk_cb_channels_rounded(self):
        for ch in sdrmod.SDR.UK_CB_CHANNELS:
            self.assertEqual(ch["freq_mhz"], round(ch["freq_mhz"], 5))
        self.assertEqual(sdrmod.SDR.UK_CB_CHANNELS[18]["freq_mhz"], 27.78125)   # UK19

    def test_parse_cb_entry_explicit_plans(self):
        self.assertEqual(sdrmod.parse_cb_entry("uk19"), ("UK CB FM", 19))
        self.assertEqual(sdrmod.parse_cb_entry("cept19"), ("CEPT CB", 19))
        self.assertEqual(sdrmod.parse_cb_entry("ch19"), ("", 19))
        self.assertEqual(sdrmod.parse_cb_entry("cb 9"), ("", 9))
        self.assertEqual(sdrmod.parse_cb_entry("uk41"), (None, None))
        self.assertEqual(sdrmod.parse_cb_entry("98.5"), (None, None))


@unittest.skipIf(np is None, "numpy not installed")
class EngineTuningTests(unittest.TestCase):
    def _sdr(self):
        try:
            from .sdr_helpers import make_sdr
        except ImportError:
            from sdr_helpers import make_sdr
        return make_sdr()

    def test_fine_tune_step_honours_pmr_spacing(self):
        e = self._sdr()
        e.apply_band_profile(e._cb_profile("PMR446"))
        self.assertAlmostEqual(e.fine_tune_step_mhz(), 0.0125)

    def test_fine_tune_step_plain_nfm(self):
        e = self._sdr()
        e.band_profile_name = None
        e.set_modulation("NFM")
        self.assertAlmostEqual(e.fine_tune_step_mhz(), 0.01)

    def test_tune_cb_plan_forces_plan(self):
        e = self._sdr()
        picked = e.tune_cb_plan("UK CB FM", 19)
        self.assertIsNotNone(picked)
        self.assertAlmostEqual(picked["freq_mhz"], 27.78125)
        self.assertEqual(e.band_profile_name, "UK CB FM")

    def test_set_ppm_clamps(self):
        from unittest import mock
        e = self._sdr()
        # do not touch the real preferences file or per-dongle ppm store
        with mock.patch.object(sdrmod, "save_ppm"), \
                mock.patch.object(sdrmod.SDR, "_store_ppm"):
            self.assertTrue(e.set_ppm(300))
            self.assertEqual(e.freq_correction_ppm, sdrmod.MAX_PPM)
            self.assertTrue(e.set_ppm(-7))
            self.assertEqual(e.freq_correction_ppm, -7)


if __name__ == "__main__":
    unittest.main()
