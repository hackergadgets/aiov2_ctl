"""
The SPIRIT BOX sweep: the pure, screenless decision logic that drives a real software radio you started across
the FM broadcast band, holds briefly on a landed frequency that carries a live station (a real signal, not dead
air), and sweeps on. No DSP here and no Qt: the ghost tab issues the engine's own public methods from what these
return. The parent tunes the thresholds live on the real device.

    python3 -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_gui import ghost_draw as gd, ghost_tools as gt  # noqa: E402

CH = [98.0, 98.1, 98.2, 98.3]


class ChannelTests(unittest.TestCase):
    def test_fm_channels_cover_the_band_on_the_raster(self):
        ch = gt.fm_channels()
        self.assertEqual(ch[0], 87.5)
        self.assertEqual(ch[-1], 108.0)
        self.assertEqual(len(ch), 206)
        self.assertTrue(all(b > a for a, b in zip(ch, ch[1:])))
        self.assertNotIn(108.1, ch)

    def test_sweep_window_is_the_audio_offset_span_around_centre(self):
        low, high = gt.sweep_window(98.0)
        self.assertAlmostEqual(low, 96.92, places=2)
        self.assertAlmostEqual(high, 99.08, places=2)

    def test_next_hop_is_cheap_inside_the_window_and_a_retune_outside_it(self):
        window = gt.sweep_window(98.0)
        self.assertEqual(gt.next_hop(98.0, CH, window), (98.1, False))
        self.assertEqual(gt.next_hop(98.3, CH, window), (98.0, False), "wraps to the start of the list")
        # a channel outside the current window needs a hardware retune (recenter)
        self.assertEqual(gt.next_hop(98.1, CH, (97.9, 98.15)), (98.2, True))

    def test_vu_level_maps_snr_to_zero_to_one(self):
        self.assertEqual(gt.vu_level(40.0), 1.0)
        self.assertEqual(gt.vu_level(20.0), 0.5)
        self.assertEqual(gt.vu_level(100.0), 1.0)
        self.assertEqual(gt.vu_level(-5.0), 0.0)
        self.assertEqual(gt.vu_level(None), 0.0)


class VoiceHeldTests(unittest.TestCase):
    def test_a_weak_frequency_never_holds(self):
        self.assertEqual(gt.voice_held(5.0, None, True, 0), (False, 0))
        self.assertEqual(gt.voice_held(float("nan"), None, True, 3), (False, 0))

    def test_a_strong_frequency_holds_after_n_reads(self):
        held, streak = gt.voice_held(15.0, None, True, 0)
        self.assertEqual((held, streak), (False, 1))
        self.assertEqual(gt.voice_held(15.0, None, True, 1), (True, 2))

    def test_a_shut_squelch_blocks_the_hold(self):
        self.assertEqual(gt.voice_held(15.0, None, False, 1), (False, 0))

    def test_once_audio_is_on_the_channel_snr_must_clear_too(self):
        self.assertEqual(gt.voice_held(15.0, 8.0, True, 1), (False, 0), "channel too weak")
        self.assertEqual(gt.voice_held(15.0, 12.0, True, 1), (True, 2))


class SweepStepTests(unittest.TestCase):
    def hop_state(self, **kw):
        s = gt.new_sweep(98.0, 98.0)
        s.update(kw)
        return s

    def test_a_quiet_sweep_paces_through_the_channels(self):
        s = self.hop_state()
        s, cmd = gt.sweep_step(s, 0.0, None, True, 100.0, channels=CH, hop_s=0.3)
        self.assertEqual(cmd, {"tune": 98.1, "recenter": False})
        self.assertEqual(s["freq"], 98.1)
        # too soon for the next hop
        s, cmd = gt.sweep_step(s, 0.0, None, True, 100.1, channels=CH, hop_s=0.3)
        self.assertIsNone(cmd)
        # the gap has passed: hop on
        s, cmd = gt.sweep_step(s, 0.0, None, True, 100.5, channels=CH, hop_s=0.3)
        self.assertEqual(cmd["tune"], 98.2)

    def test_a_live_station_makes_it_hold_then_sweep_on(self):
        s = self.hop_state(last_hop=0.0)
        # two strong reads in a row -> hold (keep_audio default: no audio command)
        s, cmd = gt.sweep_step(s, 20.0, 15.0, True, 1.0, channels=CH, hop_s=999)
        self.assertIsNone(cmd)
        self.assertEqual(s["phase"], "hop")
        s, cmd = gt.sweep_step(s, 20.0, 15.0, True, 2.0, channels=CH, hop_s=999)
        self.assertEqual(s["phase"], "hold")
        self.assertIn(98.0, s["recent"])
        self.assertIsNone(cmd)
        # still a live station, inside the hold window: keep holding
        s, cmd = gt.sweep_step(s, 20.0, 15.0, True, 3.0, channels=CH, hop_s=999, hold_s=3.0)
        self.assertEqual((s["phase"], cmd), ("hold", None))
        # the hold times out: sweep on
        s, cmd = gt.sweep_step(s, 20.0, 15.0, True, 6.0, channels=CH, hop_s=999, hold_s=3.0)
        self.assertEqual(s["phase"], "hop")
        self.assertIn("tune", cmd)

    def test_the_station_dropping_releases_the_hold(self):
        s = self.hop_state(phase="hold", held_since=10.0, streak=2)
        s, cmd = gt.sweep_step(s, 0.0, None, True, 10.2, channels=CH, hold_s=3.0)
        self.assertEqual(s["phase"], "hop")
        self.assertIn("tune", cmd)

    def test_the_per_hop_audio_path_toggles_audio(self):
        # the de-risk switch flipped off: audio starts on hold and stops on release
        s = self.hop_state(last_hop=0.0)
        s, cmd = gt.sweep_step(s, 20.0, None, True, 1.0, channels=CH, hop_s=999, keep_audio=False)
        self.assertIsNone(cmd)
        s, cmd = gt.sweep_step(s, 20.0, None, True, 2.0, channels=CH, hop_s=999, keep_audio=False)
        self.assertEqual((s["phase"], cmd), ("hold", {"audio": True}))
        self.assertTrue(s["audio"])
        s, cmd = gt.sweep_step(s, 0.0, None, True, 3.0, channels=CH, hop_s=999, keep_audio=False)
        self.assertEqual(cmd, {"audio": False})
        self.assertFalse(s["audio"])

    def test_the_level_is_updated_every_tick(self):
        s = self.hop_state(last_hop=1000.0)
        s, _ = gt.sweep_step(s, 20.0, None, True, 1000.1, channels=CH, hop_s=0.3)
        self.assertEqual(s["vu"], 0.5)


class VuBarTests(unittest.TestCase):
    def test_the_vu_bar_lights_the_segments_the_reading_reaches(self):
        segs = gd.vu_bar(0.5, 0, 0, 100, 10, 10)
        self.assertEqual(len(segs), 10)
        self.assertEqual(sum(1 for *_x, lit in segs if lit), 5)
        self.assertTrue(all(b[0] > a[0] for a, b in zip(segs, segs[1:])))
        self.assertFalse(any(lit for *_x, lit in gd.vu_bar(0.0, 0, 0, 100, 10, 10)))
        self.assertTrue(all(lit for *_x, lit in gd.vu_bar(1.0, 0, 0, 100, 10, 10)))


if __name__ == "__main__":
    unittest.main()
