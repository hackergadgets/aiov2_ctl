"""The three confirmed SDR engine bug fixes, with no dongle:
  * capture restarts when the hardware config changes even if the frequency does not,
  * manual / weak RF tuner gain reaches rtl_sdr and is persisted,
  * the spectrum buffer stays bounded and the FFT uses the newest samples.
"""
import os
import tempfile
import time
import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:
    np = None

from ops_agent import preferences, sdr as sdrmod

if np is not None:
    sdrmod.np = np

try:
    from .sdr_helpers import make_sdr, FakeProc
except ImportError:
    from sdr_helpers import make_sdr, FakeProc


@unittest.skipIf(np is None, "numpy not installed")
class CaptureRestartOnConfigChange(unittest.TestCase):
    """Bug 2: apply_pending_tune only restarted capture when the target moved ~90% of the
    span, so set_upconverter / a gain change left the dongle on the old hardware config."""

    def _ready_engine(self):
        s = make_sdr()
        s.center_mhz = 98.0
        s.freq_mhz = 98.0
        s.rf_gain_mode = "auto"              # pin the starting config (make_sdr reads real prefs)
        s.panadapter_proc = FakeProc(rc=None)
        s._capture_signature = s._hw_signature()
        s.on_retune_started = lambda: None
        s.on_retune_complete = lambda: None
        s._remember_frequency = lambda f: None
        s._update_audio_offset = lambda: None
        self.restarts = []
        def fake_start_scan(freq, **kw):
            self.restarts.append(freq)
            s.center_mhz = freq
            s._capture_signature = s._hw_signature()
            return True
        s.start_scan = fake_start_scan
        return s

    def test_a_signature_change_restarts_even_without_movement(self):
        s = self._ready_engine()
        s.rf_gain_mode = "weak"                 # changes the hardware signature
        s.pending_freq = 98.0                   # same displayed frequency
        s.pending_recenter = False
        s.last_tune_request = time.time() - 1.0
        s.apply_pending_tune()
        self.assertEqual(self.restarts, [98.0])

    def test_no_restart_when_nothing_changed(self):
        s = self._ready_engine()
        s.pending_freq = 98.0
        s.pending_recenter = False
        s.last_tune_request = time.time() - 1.0
        s.apply_pending_tune()
        self.assertEqual(self.restarts, [])

    def test_upconverter_change_moves_the_signature(self):
        s = make_sdr()
        before = s._hw_signature()
        s.upconverter_mhz = 125.0
        self.assertNotEqual(before, s._hw_signature())


@unittest.skipIf(np is None, "numpy not installed")
class ManualTunerGain(unittest.TestCase):
    """Bug 3: start_panadapter always passed -g auto; a weak signal had no way to raise the
    tuner gain."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "preferences.json")
        self.patches = [mock.patch.object(preferences, "PREFERENCES_PATH", path),
                        mock.patch.object(preferences, "PREFERENCES_DIR", self.tmp.name),
                        mock.patch.object(sdrmod, "SDR_MEMORY_PATH", os.path.join(self.tmp.name, "mem.json"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_auto_is_an_explicit_zero(self):
        s = make_sdr()
        s.rf_gain_mode = "auto"
        self.assertEqual(s._rf_gain_arg(), "0")
        self.assertIsNone(s.effective_rf_gain_db())

    def test_weak_asks_for_the_maximum_supported_gain(self):
        s = make_sdr()
        s.set_rf_gain_mode("weak")
        self.assertEqual(s.effective_rf_gain_db(), sdrmod.RF_GAIN_MAX_DB)
        self.assertEqual(s._rf_gain_arg(), f"{sdrmod.RF_GAIN_MAX_DB:g}")

    def test_manual_gain_snaps_to_a_supported_step_and_persists(self):
        s = make_sdr()
        s.set_rf_gain_db(30.0)              # not a real R820T step; snaps to the nearest
        self.assertIn(s.rf_gain_db, sdrmod.R820T_GAINS_DB)
        self.assertEqual(s.rf_gain_mode, "manual")
        self.assertEqual(preferences.load_preferences()["sdr_rf_gain_mode"], "manual")
        mode, db = sdrmod.load_rf_gain()
        self.assertEqual(mode, "manual")
        self.assertEqual(sdrmod.snap_rf_gain_db(db), s.rf_gain_db)

    def test_bad_values_are_rejected_or_clamped(self):
        self.assertEqual(sdrmod.snap_rf_gain_db(999), sdrmod.RF_GAIN_MAX_DB)
        self.assertEqual(sdrmod.snap_rf_gain_db(-5), 0.0)
        self.assertEqual(sdrmod.snap_rf_gain_db("x"), sdrmod.RF_GAIN_MAX_DB)
        s = make_sdr()
        self.assertFalse(s.set_rf_gain_mode("sideways"))

    def test_start_panadapter_passes_the_numeric_gain(self):
        s = make_sdr()
        s.active = True
        s.set_rf_gain_mode("weak")
        captured = {}
        class P:
            def __init__(self, cmd, **kw):
                captured["cmd"] = cmd
                self.stdout = mock.Mock()
                self.stdout.fileno = lambda: 0
            def poll(self):
                return None
        with mock.patch.object(sdrmod.subprocess, "Popen", P), \
                mock.patch.object(sdrmod.os, "set_blocking", lambda *a, **k: None), \
                mock.patch.object(s, "_take_sdr_lock", lambda: True), \
                mock.patch.object(s, "_drop_sdr_lock", lambda: None):
            s.start_panadapter()
        cmd = captured["cmd"]
        self.assertIn("-g", cmd)
        self.assertEqual(cmd[cmd.index("-g") + 1], f"{sdrmod.RF_GAIN_MAX_DB:g}")
        self.assertNotIn("auto", cmd)

    def test_cb_profiles_ask_for_max_gain(self):
        s = make_sdr()
        cb = [p for p in s.BAND_PROFILES if p["name"] == "UK CB FM"][0]
        self.assertEqual(cb.get("gain"), "max")
        s.apply_band_profile(cb)
        self.assertEqual(s.rf_gain_mode, "weak")


@unittest.skipIf(np is None, "numpy not installed")
class BoundedSpectrumBuffer(unittest.TestCase):
    """Bug 4: read_panadapter appended every byte but each FFT used only the oldest window,
    so memory grew and the display drifted into stale samples."""

    def _engine_with_fd(self, reads):
        s = make_sdr()
        s.panadapter_proc = FakeProc(rc=None)
        s.initial_fft_done = False
        s.retune_watchdog_fired = True          # skip the once-only restart watchdog
        s.panadapter_start_time = time.time()   # recent, so the watchdog window is not open
        s.last_fft_success_time = 0
        s.audio_enabled = False
        s.demod_running = False
        q = list(reads)
        class FD:
            def read(self, n):
                return q.pop(0) if q else b""
            def fileno(self):
                return 0
        s.panadapter_fd = FD()
        return s

    def test_buffer_is_bounded_and_fft_runs(self):
        s = self._engine_with_fd([bytes(200000), b""])
        need = s.fft_size * 2 * 2
        s.read_panadapter()
        self.assertLessEqual(len(s._iq_buf), need * 4)
        # one window is need bytes -> need/2 complex samples -> an FFT of that length
        self.assertEqual(len(s.spectrum), need // 2)
        self.assertTrue(s.initial_fft_done)

    def test_fft_uses_the_newest_window(self):
        # old samples are flat (DC); the newest window carries a tone at +300 kHz, so the
        # FFT peak must sit off-centre, proving the newest samples were used.
        need = 8192
        n = need // 2                       # complex samples in one window
        t = np.arange(n)
        tone = 127.5 + 60 * np.cos(2 * np.pi * 300000.0 / 2_400_000 * t)
        q = 127.5 + 60 * np.sin(2 * np.pi * 300000.0 / 2_400_000 * t)
        newest = np.empty(need, dtype=np.uint8)
        newest[0::2] = np.clip(tone, 0, 255).astype(np.uint8)
        newest[1::2] = np.clip(q, 0, 255).astype(np.uint8)
        flat = bytes([127]) * (need * 3)
        s = self._engine_with_fd([flat + newest.tobytes(), b""])
        s.fft_size = need // 4              # keep the window = need bytes
        s.read_panadapter()
        spec = np.array(s.spectrum)
        peak = int(np.argmax(spec))
        centre = len(spec) // 2
        # +300 kHz of a 2.4 MHz span, over len(spec) bins, lands +300k/2.4M * len bins up
        expected = centre + int(round(300000.0 / 2_400_000 * len(spec)))
        self.assertLess(abs(peak - expected), 40, (peak, expected))


if __name__ == "__main__":
    unittest.main()
