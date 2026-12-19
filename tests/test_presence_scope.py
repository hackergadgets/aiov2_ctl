"""Tests for the Radar presence scope geometry: the log distance scale, the fixed bearing hash, mark placement,
the rings, the ticks and the motion rings. Pure maths, no screen."""

import math
import unittest

from ops_gui import presence_scope as ps


class RadiusTests(unittest.TestCase):
    def test_centre_and_rim(self):
        self.assertEqual(ps.radius(0), 0.0)
        self.assertEqual(ps.radius(-5), 0.0)
        self.assertAlmostEqual(ps.radius(60), 1.0, places=9)      # log10(61) / log10(61)
        self.assertEqual(ps.radius(1000), 1.0)                    # clamped on the rim

    def test_log_scale_monotonic_and_front_loaded(self):
        vals = [ps.radius(m) for m in (1, 3, 10, 30, 60)]
        self.assertEqual(vals, sorted(vals))
        # The near metre takes more of the dial than the step from thirty to sixty.
        self.assertGreater(ps.radius(1), ps.radius(60) - ps.radius(30))

    def test_bad_input_is_centre(self):
        self.assertEqual(ps.radius(float("nan")), 0.0)
        self.assertEqual(ps.radius(None), 0.0)
        self.assertEqual(ps.radius("x"), 0.0)


class AngleTests(unittest.TestCase):
    def test_range_and_determinism(self):
        for ident in ("router", "aa:bb:cc:dd:ee:ff", "tag-7", ""):
            a = ps.angle_of(ident)
            self.assertTrue(0.0 <= a < ps.TAU)
            self.assertEqual(a, ps.angle_of(ident))

    def test_matches_spectral_hash(self):
        # Reproduce scope.cpp angleOf exactly for a known string.
        h = 0
        for ch in "router":
            h = (h * 31 + ord(ch)) & 0xFFFFFFFF
        self.assertAlmostEqual(ps.angle_of("router"), (h % 3600) / 3600.0 * ps.TAU, places=12)

    def test_distinct_ids_usually_differ(self):
        self.assertNotEqual(ps.angle_of("alpha"), ps.angle_of("beta"))


class PlaceTests(unittest.TestCase):
    def test_distance_from_centre_is_log_radius(self):
        R, cx, cy = 300.0, 400.0, 250.0
        x, y = ps.place("tag-7", 10, R, cx, cy)
        d = math.hypot(x - cx, y - cy)
        self.assertAlmostEqual(d, ps.radius(10) * R, places=6)

    def test_angle_matches(self):
        R = 300.0
        x, y = ps.place("tag-7", 30, R)
        self.assertAlmostEqual(math.atan2(y, x) % ps.TAU, ps.angle_of("tag-7"), places=6)

    def test_centre_when_touching(self):
        x, y = ps.place("anything", 0, 300.0, 10.0, 20.0)
        self.assertAlmostEqual(x, 10.0)
        self.assertAlmostEqual(y, 20.0)


class DialTests(unittest.TestCase):
    def test_layout(self):
        lay = ps.layout(800, 740)
        self.assertEqual(lay["W"], 740.0)
        self.assertAlmostEqual(lay["k"], 1.0)
        self.assertAlmostEqual(lay["R"], 740 / 2 - 14)
        self.assertAlmostEqual(lay["RB"], lay["R"] + 10)
        self.assertEqual((lay["cx"], lay["cy"]), (400.0, 370.0))

    def test_ring_radii_increasing(self):
        rings = ps.ring_radii(300.0)
        self.assertEqual([m for m, _ in rings], list(ps.RING_METRES))
        px = [p for _, p in rings]
        self.assertEqual(px, sorted(px))
        self.assertLessEqual(px[-1], 300.0)

    def test_bearing_ticks(self):
        ticks = ps.bearing_ticks(360.0, 1.0)
        self.assertEqual(len(ticks), 24)                          # every fifteen degrees
        majors = [t for t in ticks if t["major"]]
        self.assertEqual(len(majors), 4)                          # the quarters
        # The quarter ticks reach further in than the others.
        self.assertLess(majors[0]["r0"], ticks[1]["r0"])

    def test_crosshair(self):
        lines = ps.crosshair(100.0, 0.0, 0.0)
        self.assertEqual(lines[0], ((-100.0, 0.0), (100.0, 0.0)))
        self.assertEqual(lines[1], ((0.0, -100.0), (0.0, 100.0)))

    def test_dot_radius(self):
        self.assertEqual(ps.dot_radius("find-my", 2.0), 26.0)
        self.assertEqual(ps.dot_radius("wifi-dev", 1.0), 7.0)
        self.assertEqual(ps.dot_radius("unknown", 1.0), ps.DEFAULT_DOT_K)


class MotionTests(unittest.TestCase):
    def test_rings_spread_and_fade(self):
        rings = ps.motion_rings(0.0, 200.0, count=3)
        self.assertEqual(len(rings), 3)
        # First ring at phase 0: no radius yet, full brightness.
        self.assertAlmostEqual(rings[0][0], 0.0)
        self.assertAlmostEqual(rings[0][1], 1.0)
        # Later rings are further out and fainter.
        self.assertGreater(rings[2][0], rings[1][0])
        self.assertLess(rings[2][1], rings[1][1])

    def test_phase_wraps(self):
        rings = ps.motion_rings(0.9, 200.0, count=3)
        for r_px, fade in rings:
            self.assertGreaterEqual(fade, 0.0)
            self.assertLessEqual(r_px, 200.0 * 0.85)


if __name__ == "__main__":
    unittest.main()
