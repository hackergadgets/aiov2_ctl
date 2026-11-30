"""
The music visualisers' pure helpers: the registry and picker, the saved choice, and the beat, energy and shaping
maths that drive the visuals. None of this needs a screen, Qt or numpy, so it runs on the test machines (and CI)
where none of them is present. Importing the module must also work there.

    python3 -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import visualisers as vis  # noqa: E402  (must import with no Qt and no numpy present)


class RegistryTests(unittest.TestCase):
    def test_keys_start_with_none_and_cover_every_renderer(self):
        keys = vis.keys()
        self.assertEqual(keys[0], vis.NONE_KEY)
        for cls in vis.RENDERERS:
            self.assertIn(cls.key, keys)
        self.assertEqual(len(keys), len(vis.RENDERERS) + 1)      # the renderers plus None
        self.assertEqual(len(set(keys)), len(keys))              # no repeats

    def test_labels_for_every_key(self):
        labels = vis.labels()
        for key in vis.keys():
            self.assertIn(key, labels)
            self.assertTrue(labels[key])
        self.assertEqual(labels[vis.NONE_KEY], vis.NONE_LABEL)

    def test_default_is_a_real_renderer(self):
        self.assertIn(vis.DEFAULT, [cls.key for cls in vis.RENDERERS])

    def test_every_renderer_has_a_draw(self):
        for cls in vis.RENDERERS:
            self.assertTrue(callable(getattr(cls, "draw", None)))

    def test_normalise_keeps_known_and_falls_back(self):
        self.assertEqual(vis.normalise("plasma"), "plasma")
        self.assertEqual(vis.normalise(vis.NONE_KEY), vis.NONE_KEY)
        self.assertEqual(vis.normalise("nonsense"), vis.DEFAULT)
        self.assertEqual(vis.normalise(None), vis.DEFAULT)
        self.assertEqual(vis.normalise("", default=vis.NONE_KEY), vis.NONE_KEY)

    def test_label_for_handles_unknown(self):
        self.assertEqual(vis.label_for("bogus"), vis.labels()[vis.DEFAULT])
        self.assertEqual(vis.label_for(vis.NONE_KEY), vis.NONE_LABEL)

    def test_next_and_prev_cycle_and_wrap(self):
        keys = vis.keys()
        self.assertEqual(vis.next_key(keys[0]), keys[1])
        self.assertEqual(vis.next_key(keys[-1]), keys[0])        # wraps round
        self.assertEqual(vis.prev_key(keys[0]), keys[-1])
        # Stepping on through every key returns to the start.
        here = keys[0]
        for _ in keys:
            here = vis.next_key(here)
        self.assertEqual(here, keys[0])

    def test_next_from_unknown_starts_at_default(self):
        self.assertEqual(vis.next_key("bogus"), vis.next_key(vis.DEFAULT))

    def test_renderer_for(self):
        self.assertIsNone(vis.renderer_for(vis.NONE_KEY))
        made = vis.renderer_for("starfield")
        self.assertIsInstance(made, vis.Starfield)
        self.assertIsInstance(vis.renderer_for("bogus"), vis._BY_KEY[vis.DEFAULT])  # unknown -> the default


class PersistenceTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            vis.save_visualiser("plasma", folder)
            self.assertEqual(vis.load_visualiser(folder), "plasma")

    def test_missing_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(vis.load_visualiser(folder), vis.DEFAULT)
            self.assertEqual(vis.load_visualiser(folder, default=vis.NONE_KEY), vis.NONE_KEY)

    def test_garbage_falls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(vis.visualiser_file(folder), "w") as fh:
                fh.write("not-a-visualiser")
            self.assertEqual(vis.load_visualiser(folder), vis.DEFAULT)

    def test_save_is_normalised(self):
        with tempfile.TemporaryDirectory() as folder:
            vis.save_visualiser("bogus", folder)                 # an unknown key is stored as the default
            self.assertEqual(vis.load_visualiser(folder), vis.DEFAULT)

    def test_save_to_missing_folder_is_quiet(self):
        vis.save_visualiser("plasma", "/no/such/folder/for/aiov2")  # must not raise


class EnergyTests(unittest.TestCase):
    def test_clamp01(self):
        self.assertEqual(vis.clamp01(-1.0), 0.0)
        self.assertEqual(vis.clamp01(2.0), 1.0)
        self.assertEqual(vis.clamp01(0.5), 0.5)
        self.assertEqual(vis.clamp01("x"), 0.0)

    def test_rms_energy_silence_and_full(self):
        self.assertEqual(vis.rms_energy([]), 0.0)
        self.assertEqual(vis.rms_energy(None), 0.0)
        self.assertEqual(vis.rms_energy([0.0, 0.0, 0.0]), 0.0)
        self.assertAlmostEqual(vis.rms_energy([1.0, -1.0, 1.0, -1.0]), 1.0)
        mid = vis.rms_energy([0.5, -0.5, 0.5, -0.5])
        self.assertTrue(0.0 < mid < 1.0)

    def test_rms_energy_is_clamped(self):
        self.assertEqual(vis.rms_energy([5.0, -5.0]), 1.0)

    def test_ease(self):
        self.assertAlmostEqual(vis.ease(0.0, 1.0, 0.5), 0.5)
        self.assertAlmostEqual(vis.ease(0.0, 1.0, 1.0), 1.0)
        self.assertAlmostEqual(vis.ease(1.0, 0.0, 0.5), 0.5)


class BeatTests(unittest.TestCase):
    def test_steady_settles_to_no_beat(self):
        bt = vis.BeatTracker()
        for _ in range(60):
            bt.push(0.3)
        # Once the average has caught up, a steady level is not a beat.
        beats = [bt.push(0.3) for _ in range(10)]
        self.assertEqual(max(beats), 0.0)

    def test_spike_after_quiet_is_a_beat(self):
        bt = vis.BeatTracker()
        for _ in range(60):
            bt.push(0.15)
        for _ in range(10):
            bt.push(0.15)                                        # clear any refractory
        strength = bt.push(0.9)
        self.assertGreater(strength, 0.0)
        self.assertLessEqual(strength, 1.0)

    def test_refractory_blocks_immediate_repeat(self):
        bt = vis.BeatTracker(refractory=3)
        bt.push(0.6)                                             # the first jump off a zero average is a beat
        self.assertEqual(bt.push(0.9), 0.0)                      # the very next frame is held off
        self.assertEqual(bt.push(0.9), 0.0)

    def test_deterministic(self):
        a, b = vis.BeatTracker(), vis.BeatTracker()
        seq = [0.1, 0.2, 0.8, 0.2, 0.1, 0.9, 0.3]
        self.assertEqual([a.push(x) for x in seq], [b.push(x) for x in seq])


class ShapingTests(unittest.TestCase):
    def test_peak_falloff_holds_then_sinks(self):
        peaks = vis.peak_falloff([], [0.5, 0.2])
        self.assertEqual(peaks, [0.5, 0.2])
        lower = vis.peak_falloff(peaks, [0.1, 0.1], fall=0.1)
        self.assertAlmostEqual(lower[0], 0.4)                    # held high then sank by fall
        self.assertAlmostEqual(lower[1], 0.1)                    # the new value when it is the higher
        higher = vis.peak_falloff([0.2], [0.9], fall=0.1)
        self.assertEqual(higher, [0.9])                          # a new high is taken at once

    def test_peak_falloff_grows_to_match_values(self):
        peaks = vis.peak_falloff([0.5], [0.1, 0.4, 0.2])
        self.assertEqual(len(peaks), 3)

    def test_synth_wave_shape_and_bounds(self):
        self.assertEqual(vis.synth_wave(0.8, 1.0, 0), [])
        wave = vis.synth_wave(0.8, 1.0, 32)
        self.assertEqual(len(wave), 32)
        self.assertTrue(all(-1.0 <= s <= 1.0 for s in wave))
        self.assertEqual(vis.synth_wave(0.0, 1.0, 8), [0.0] * 8)  # silence is flat
        self.assertEqual(vis.synth_wave(0.6, 2.0, 16), vis.synth_wave(0.6, 2.0, 16))  # deterministic

    def test_scope_curve_flat_on_silence(self):
        pts = vis.scope_curve(None, 10, 20)
        self.assertEqual(len(pts), 10)
        self.assertEqual({y for _x, y in pts}, {10})             # a flat line down the middle
        self.assertEqual(vis.scope_curve([0.1], 1, 20), [])      # too narrow to draw

    def test_scope_curve_tracks_the_wave(self):
        pts = vis.scope_curve([1.0, -1.0, 1.0, -1.0], 8, 20)
        self.assertEqual(len(pts), 8)
        self.assertTrue(all(0 <= y <= 20 for _x, y in pts))

    def test_mix(self):
        self.assertEqual(vis.mix((0, 0, 0), (10, 20, 30), 0.0), (0, 0, 0))
        self.assertEqual(vis.mix((0, 0, 0), (10, 20, 30), 1.0), (10, 20, 30))
        self.assertEqual(vis.mix((0, 0, 0), (10, 20, 30), 0.5), (5, 10, 15))


if __name__ == "__main__":
    unittest.main()
