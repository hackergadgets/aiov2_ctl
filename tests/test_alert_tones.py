"""Tests for the Radar alert tones synthesised as numpy: the exponential ramp, the raised cosine edges, and the
three sounds (beep, ping, flock). No sound device; just the sample shapes."""

import unittest

import numpy as np

from ops_agent import alert_tones as at


class RampTests(unittest.TestCase):
    def test_ends_and_monotonic(self):
        self.assertAlmostEqual(float(at.ramp(1500.0, 650.0, 0.0, 0.28)), 1500.0)
        self.assertAlmostEqual(float(at.ramp(1500.0, 650.0, 0.28, 0.28)), 650.0)
        self.assertAlmostEqual(float(at.ramp(1500.0, 650.0, 1.0, 0.28)), 650.0)   # held past T
        u = np.linspace(0, 0.28, 50)
        vals = at.ramp(1500.0, 650.0, u, 0.28)
        self.assertTrue(np.all(np.diff(vals) < 0))                                # falls throughout

    def test_array_shape(self):
        u = np.linspace(0, 0.32, 10)
        self.assertEqual(at.ramp(0.07, 0.001, u, 0.32).shape, u.shape)


class EdgeTests(unittest.TestCase):
    def test_fade_in_out(self):
        w = at.edge(1000, 50)
        self.assertAlmostEqual(w[0], 0.0, places=6)
        self.assertAlmostEqual(w[-1], 0.0, places=6)
        self.assertAlmostEqual(w[500], 1.0, places=6)                             # flat in the middle

    def test_no_fade(self):
        self.assertTrue(np.all(at.edge(100, 0) == 1.0))


class BeepTests(unittest.TestCase):
    def test_shape_and_bounds(self):
        s = at.beep()
        self.assertEqual(s.dtype, np.int16)
        self.assertEqual(len(s), int(0.05 * at.RATE))
        peak = int(np.max(np.abs(s)))
        self.assertGreater(peak, 0)
        self.assertLessEqual(peak, int(0.06 * at.FULL) + 2)                       # gain 0.06, plus rounding
        self.assertEqual(int(s[0]), 0)                                            # starts at the fade's zero


class PingTests(unittest.TestCase):
    def test_shape_and_falling_frequency(self):
        s = at.ping().astype(float)
        self.assertEqual(len(s), int(0.33 * at.RATE))
        self.assertGreater(np.max(np.abs(s)), 0)

        def crossings(seg):
            sign = np.sign(seg)
            sign[sign == 0] = 1
            return int(np.count_nonzero(np.diff(sign) != 0))

        win = int(0.05 * at.RATE)
        early = crossings(s[:win])
        late = crossings(s[int(0.22 * at.RATE):int(0.22 * at.RATE) + win])
        self.assertGreater(early, late)                                           # 1500 Hz start, 650 Hz later

    def test_decays(self):
        s = np.abs(at.ping().astype(float))
        head = s[: int(0.02 * at.RATE)].max()
        tail = s[int(0.31 * at.RATE):].max()
        self.assertGreater(head, tail)


class FlockTests(unittest.TestCase):
    def test_shape(self):
        s = at.flock()
        self.assertEqual(s.dtype, np.int16)
        self.assertEqual(len(s), int(0.69 * at.RATE))

    def test_four_bursts_with_gaps(self):
        s = np.abs(at.flock().astype(float))

        def energy(t0, t1):
            return float(s[int(t0 * at.RATE):int(t1 * at.RATE)].mean())

        # Energy during each tone, near silence in the gap between the second and third (0.31 s to 0.38 s).
        self.assertGreater(energy(0.0, 0.14), 10.0)
        self.assertGreater(energy(0.16, 0.30), 10.0)
        self.assertGreater(energy(0.38, 0.52), 10.0)
        self.assertGreater(energy(0.54, 0.68), 10.0)
        self.assertLess(energy(0.32, 0.37), 1.0)

    def test_within_full_scale(self):
        s = at.flock()
        self.assertLessEqual(int(np.max(np.abs(s))), at.FULL)


class WiringTests(unittest.TestCase):
    def test_tone_for(self):
        self.assertEqual(at.tone_for("flock", "hot"), "flock")      # a HIGH match gets the chord
        self.assertEqual(at.tone_for("flock", "warn"), "ping")      # any other Flock match, the ping
        self.assertEqual(at.tone_for("watch", "warn"), "beep")
        self.assertIsNone(at.tone_for("gps", "info"))               # unrelated sources stay silent
        self.assertIsNone(at.tone_for(None, None))

    def test_wav_bytes_round_trips(self):
        import io
        import wave
        data = at.wav_bytes(at.beep())
        self.assertEqual(data[:4], b"RIFF")
        with wave.open(io.BytesIO(data), "rb") as w:
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getsampwidth(), 2)
            self.assertEqual(w.getframerate(), at.RATE)
            self.assertEqual(w.getnframes(), len(at.beep()))

    def test_render_unknown_name(self):
        self.assertIsNone(at.render("nope"))
        self.assertIsNotNone(at.render("flock"))

    def test_play_hands_wav_to_aplay(self):
        calls = {}

        class FakeProc:
            def communicate(self, data=None):
                calls["data"] = data

        def fake_run(argv, stdin=None):
            calls["argv"] = argv
            return FakeProc()

        self.assertTrue(at.play("beep", run=fake_run))
        self.assertEqual(calls["argv"][0], "aplay")
        self.assertEqual(calls["data"][:4], b"RIFF")

    def test_play_scales_samples(self):
        import io
        import wave

        class FakeProc:
            def communicate(self, data):
                with wave.open(io.BytesIO(data), "rb") as wav:
                    samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
                np.testing.assert_array_equal(samples, np.round(at.beep().astype(float) * 0.35))

        self.assertTrue(at.play("beep", run=lambda *a, **kw: FakeProc(), volume=35))

    def test_zero_volume_does_not_start_player(self):
        def fail(*args, **kwargs):
            self.fail("Silent playback must not launch aplay")

        self.assertFalse(at.play("beep", run=fail, volume=0))

    def test_volume_bounds_and_default(self):
        for value, expected in ((None, 100), ("invalid", 100), (-5, 0), (150, 100), ("40", 40)):
            self.assertEqual(at.volume_percent(value), expected)
        self.assertEqual(at.render("beep"), at.render("beep", volume=100))

    def test_play_fail_silent(self):
        def boom(argv, stdin=None):
            raise OSError("no sound device")
        self.assertFalse(at.play("beep", run=boom))
        self.assertFalse(at.play("nope"))


if __name__ == "__main__":
    unittest.main()
