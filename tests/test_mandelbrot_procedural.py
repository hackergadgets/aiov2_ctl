"""The endless procedural part of the Mandelbrot dive (ops_gui/screensaver.py): the precision-safe deep
coordinates, the seeded fractal field, the hand-off into it and the grow-from-one-pixel reveal. No screen.

    python3 -m unittest discover -s tests
"""
import math
import os
import sys
import unittest
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_gui import screensaver as ss  # noqa: E402


def _absolute_row(centre, span, n):
    """The OLD, broken way: build each point as an absolute coordinate by casting the deep centre to a float
    first, then adding the tiny per-point offset. This is the collapse the fix is measured against."""
    c = float(centre)
    step = span / n
    return [c - span / 2.0 + (i + 0.5) * step for i in range(n)]


class PrecisionTests(unittest.TestCase):
    """Part one: a pan far below the float floor must still move the sampled points. The centre is kept as a
    high-precision Decimal and the one subtraction that meets its magnitude is done before narrowing to a float
    (ss.deep_offset / ss.field_axis), instead of casting the centre to a float first and losing the pan."""

    def test_the_old_way_collapses_a_deep_pan_to_nothing(self):
        # At a span this small every per-point offset is far below the float floor of a centre near -0.74, so
        # the absolute coordinate rounds to one repeated value and a 32-point pan does not move it at all.
        span, n = 1.0e-20, 64
        centre = Decimal("-0.743643887037151")
        step = Decimal(span) / n
        before = _absolute_row(centre, span, n)
        after = _absolute_row(centre + 32 * step, span, n)
        self.assertEqual(len(set(before)), 1, "every point rounds to the same float: the picture would pixelate")
        self.assertEqual(before, after, "and a pan below the float floor is lost entirely")

    def test_anchor_relative_coordinates_keep_the_points_distinct_and_the_pan_real(self):
        span, n = 1.0e-20, 64
        centre = Decimal("-0.743643887037151")
        anchor = centre
        step = Decimal(span) / n
        row = ss.field_axis(centre, anchor, span, n)
        self.assertEqual(len(set(row)), n, "far past 1e-20 the points are still all distinct")
        self.assertEqual(row, sorted(row), "and run left to right across the view")
        panned = ss.field_axis(centre + 32 * step, anchor, span, n)
        moved = panned[0] - row[0]
        self.assertGreater(moved, 0.0, "a small pan at a deep span really does move the sampled points")
        self.assertAlmostEqual(moved, float(32 * step), places=24, msg="by exactly the pan, nothing rounded away")
        for a, b in zip(row, panned):
            self.assertAlmostEqual(b - a, moved, places=24, msg="the whole row shifts together, keeping its shape")

    def test_it_stays_stable_even_far_deeper(self):
        # well past the old attempt's failure point; the mechanism does not care how deep it is.
        span, n = 1.0e-40, 48
        centre = Decimal("-0.743643887037151")
        row = ss.field_axis(centre, centre, span, n)
        self.assertEqual(len(set(row)), n)
        panned = ss.field_axis(centre + 8 * (Decimal(span) / n), centre, span, n)
        self.assertNotEqual(row, panned, "panning still works at 1e-40")

    def test_deep_offset_does_the_subtraction_before_narrowing(self):
        centre = Decimal("-0.7436438870371510001")
        anchor = Decimal("-0.7436438870371510000")
        self.assertEqual(float(centre), float(anchor), "the two are equal the moment each is cast to a float")
        self.assertNotEqual(ss.deep_offset(centre, anchor), 0.0, "yet their high-precision difference survives")


class FieldSeedTests(unittest.TestCase):
    def test_the_seed_is_fixed_by_the_position_and_repeatable(self):
        a = ss.field_seed(-0.743643887, 0.131825904)
        b = ss.field_seed(-0.743643887, 0.131825904)
        self.assertEqual(a, b, "the same place always seeds the same field, so it is stable frame to frame")
        self.assertIsInstance(a, int)
        self.assertNotEqual(a, ss.field_seed(-0.743643887, 0.131825905), "a different place seeds a different field")
        self.assertTrue(0 <= a < 2 ** 32)


class FieldTests(unittest.TestCase):
    """The seeded fractal field: deterministic, never flat, and never running out of detail however deep."""

    def setUp(self):
        self.np = ss.numpy_or_none()
        if self.np is None:
            self.skipTest("numpy is not installed")

    def _field(self, level, seed=12345, from_level=70):
        return ss.fractal_rows_np(self.np, 0, 36, 64, 36, 0.0, 0.0, ss.span_at(level),
                                  ss.deep_depth(level, from_level), seed)

    def test_it_is_deterministic_frame_to_frame(self):
        self.assertTrue(self.np.array_equal(self._field(71), self._field(71)), "same inputs, same field, always")

    def test_the_field_is_banded_like_the_set_not_flat(self):
        field = self._field(71)
        self.assertGreater(float(field.max()), 0.0, "there is lit detail")
        self.assertTrue(bool((field < 0).any()), "and dark 'inside' cores to fall into")
        self.assertGreater(float(self.np.nanstd(field)), 1.0, "it has real structure, not one flat colour")
        self.assertFalse(ss.picture_is_flat(int((field < 0).sum()), field.size,
                                            int(field[field >= 0].min()) if (field >= 0).any() else 0,
                                            int(field.max())), "a fresh field is never read as blank")

    def test_there_is_always_new_structure_however_deep_it_falls(self):
        # the sliding octave window means the field keeps its detail at any depth: no precision floor to hit.
        for level in (71, 150, 500, 2000):
            field = self._field(level)
            self.assertGreater(float(self.np.nanstd(field)), 1.0, "still full of detail at level %d" % level)
            self.assertTrue(self.np.isfinite(field).all(), "and never blows up to inf or nan")

    def test_a_different_seed_gives_a_different_field(self):
        self.assertFalse(self.np.array_equal(self._field(71, seed=1), self._field(71, seed=2)))

    def test_a_pan_of_the_deep_centre_moves_the_field(self):
        span, depth, seed = ss.span_at(80), ss.deep_depth(80, 70), 999
        still = ss.fractal_rows_np(self.np, 0, 36, 64, 36, 0.0, 0.0, span, depth, seed)
        panned = ss.fractal_rows_np(self.np, 0, 36, 64, 36, span * 0.3, 0.0, span, depth, seed)
        self.assertFalse(self.np.array_equal(still, panned), "moving the centre at depth really shifts the detail")

    def test_the_numpy_field_matches_the_point_at_a_time_one(self):
        # the no-numpy device path and the tests use fractal_count; it must give what the fast array path gives.
        span, depth, seed = ss.span_at(90), ss.deep_depth(90, 70), 54321
        cols = rows = 20
        fast = ss.fractal_rows_np(self.np, 0, rows, cols, rows, 0.0, 0.0, span, depth, seed)
        step = span / cols
        for y in range(0, rows, 5):
            fy = (0.0 + (y - rows / 2.0 + 0.5) * step) / span
            for x in range(0, cols, 5):
                fx = (0.0 + (x - cols / 2.0 + 0.5) * step) / span
                self.assertAlmostEqual(float(fast[y, x]), ss.fractal_count(fx, fy, depth, seed), places=4)


class HandOffTests(unittest.TestCase):
    def test_it_falls_into_detail_at_the_floor_or_when_a_picture_goes_flat(self):
        self.assertFalse(ss.enter_deep(10, False), "shallow, with detail, the real set keeps going")
        self.assertFalse(ss.enter_deep(26, False), "and well past the old restart depth it still keeps going")
        self.assertTrue(ss.enter_deep(10, True), "but a flat picture (a bulb) hands off at once, floor or not")
        floor = next(n for n in range(200) if ss.at_precision_floor(n))
        self.assertTrue(ss.enter_deep(floor, False), "and the float floor hands off even with detail still there")

    def test_the_descent_depth_grows_from_the_hand_off_level(self):
        self.assertEqual(ss.deep_depth(70, 70), 0.0, "it starts counting from where it fell in")
        self.assertGreater(ss.deep_depth(80, 70), ss.deep_depth(75, 70), "and grows as the dive falls")
        self.assertAlmostEqual(ss.deep_depth(80, 70), 10 * ss.ZOOM_LOG2, msg="one window-slide of detail per level")
        self.assertEqual(ss.deep_depth(60, 70), 0.0, "never negative")


class GrowTests(unittest.TestCase):
    def test_the_reveal_opens_from_one_pixel_to_the_whole_screen(self):
        self.assertEqual(ss.grow_fraction(0.0, ss.GROW_SECONDS), 0.0, "it starts shut")
        self.assertEqual(ss.grow_fraction(ss.GROW_SECONDS, ss.GROW_SECONDS), 1.0, "and ends wide open")
        self.assertEqual(ss.grow_fraction(99.0, ss.GROW_SECONDS), 1.0, "never past full")
        quarter, half = ss.grow_fraction(ss.GROW_SECONDS / 4, ss.GROW_SECONDS), ss.grow_fraction(ss.GROW_SECONDS / 2, ss.GROW_SECONDS)
        self.assertLess(quarter, half, "it only opens, never shuts")
        self.assertEqual(ss.grow_fraction(1.0, 0.0), 1.0, "no duration means instant")

    def test_the_disc_grows_from_a_pixel_to_cover_the_corners(self):
        self.assertGreaterEqual(ss.grow_radius(0.0, 1280, 720), 1.0, "a single pixel at the start")
        full = ss.grow_radius(1.0, 1280, 720)
        self.assertGreaterEqual(full, math.hypot(1280, 720) / 2.0 - 1e-6, "reaches the far corner when done")
        self.assertLess(ss.grow_radius(0.5, 1280, 720), full, "and is smaller on the way there")


class SteerWiringTests(unittest.TestCase):
    """The real dive now follows the boundary: each level it pans its centre toward the edge (steer_target),
    capped (steer_cap) so the next picture still nests, and the view glides between them (blend_view) so no
    bare edge ever shows. These hold the pure invariants that wiring relies on."""

    def test_the_pan_cap_is_tighter_for_a_wide_frame_and_keeps_a_picture_nesting(self):
        self.assertAlmostEqual(ss.steer_cap(100, 100), 0.9 * 0.5 * (1.0 - 1.0 / ss.ZOOM), msg="square frame: the full bound")
        self.assertLess(ss.steer_cap(160, 90), ss.steer_cap(100, 100), "a wide frame has less vertical room to pan")
        self.assertGreater(ss.steer_cap(160, 90), 0.0)
        # the exact nesting bound for one level is half the width lost shrinking by ZOOM; the cap stays under it.
        self.assertLess(ss.steer_cap(100, 100), 0.5 * (1.0 - 1.0 / ss.ZOOM) + 1e-9)

    def test_blend_view_glides_from_one_view_to_the_next(self):
        a, b = (0.0, 0.0, 2.0), (2.0, 4.0, 1.0)
        self.assertEqual(ss.blend_view(a, b, 0.0), a, "at the start it is the picture being left")
        self.assertEqual(ss.blend_view(a, b, 1.0), b, "at the end it is the one being reached")
        self.assertEqual(ss.blend_view(a, b, 0.5), (1.0, 2.0, 1.5), "and a straight line between")

    def test_a_capped_pan_never_opens_a_bare_edge_through_the_whole_glide(self):
        for cols, rows in ((160, 90), (320, 180), (120, 120), (90, 160)):
            cap = ss.steer_cap(cols, rows)
            span = 1.0
            nxt_span = ss.span_at(1) / ss.span_at(0) * span      # the next picture is a factor ZOOM smaller
            for ang in (0.0, math.pi / 2, math.pi / 4, 2.0, 3.3):
                here = (0.0, 0.0, span)
                nxt = (cap * span * math.cos(ang), cap * span * math.sin(ang), nxt_span)
                for j in range(21):
                    look = ss.blend_view(here, nxt, j / 20.0)
                    x, y, w, h = ss.window_in(here, look, cols, rows)
                    self.assertGreaterEqual(x, -1e-6, (cols, rows, ang))
                    self.assertGreaterEqual(y, -1e-6, (cols, rows, ang))
                    self.assertLessEqual(x + w, cols + 1e-6, (cols, rows, ang))
                    self.assertLessEqual(y + h, rows + 1e-6, (cols, rows, ang))


class SteeredDiveTests(unittest.TestCase):
    """A pure walk-through of the steered real dive (no screen): it follows the boundary far deeper than the old
    all-inside heuristic allowed, and every step nests so magnifying never shows an edge."""

    def setUp(self):
        self.np = ss.numpy_or_none()
        if self.np is None:
            self.skipTest("numpy is not installed")

    def _dive(self, target, cols=96, rows=54):
        np = self.np
        cx, cy = ss.view(0.0, target)[:2]
        cap = ss.steer_cap(cols, rows)
        views, end = [], None
        for level in range(0, 90):
            span = ss.span_at(level)
            here = (cx, cy, span)
            counts = ss.smooth_rows_np(np, 0, rows, cols, rows, cx, cy, span, ss.limit_for(level))
            views.append(here)
            idx = np.where(counts < 0, 0, 1 + (counts * ss.DENSITY).astype(np.int64) % ss.PALETTE)
            single = int(idx.min()) == int(idx.max())
            new_c, found = ss.steer_target(np, counts, here, cols, rows, (cx, cy), max_pan_frac=cap)
            if ss.enter_deep(level, (not found) or single):
                end = level
                break
            cx, cy = new_c
        return views, end

    def test_it_follows_the_boundary_far_past_the_old_hand_off(self):
        reached = [self._dive(t)[1] or 89 for t in ss.TARGETS]
        self.assertGreater(max(reached), 30, "at least one target follows the edge deep into the dive")
        self.assertTrue(all(r >= 9 for r in reached), "and every one lasts well past the old flat hand-off at ~5")

    def test_every_step_of_the_steered_dive_nests_so_no_edge_ever_shows(self):
        cols, rows = 96, 54
        for target in ss.TARGETS:
            views, _ = self._dive(target, cols, rows)
            for here, nxt in zip(views, views[1:]):
                for j in range(11):
                    look = ss.blend_view(here, nxt, j / 10.0)
                    x, y, w, h = ss.window_in(here, look, cols, rows)
                    self.assertGreaterEqual(x, -1e-6, (target, j))
                    self.assertGreaterEqual(y, -1e-6, (target, j))
                    self.assertLessEqual(x + w, cols + 1e-6, (target, j))
                    self.assertLessEqual(y + h, rows + 1e-6, (target, j))


class ZoomTextTests(unittest.TestCase):
    def test_a_plain_number_while_legible_then_powers_of_ten(self):
        self.assertEqual(ss.zoom_text(0.0), "x1", "the whole set is x1")
        self.assertRegex(ss.zoom_text(5.0), r"^x[0-9,]+$", "a small depth reads as a plain number")
        self.assertTrue(ss.zoom_text(200.0).startswith("x10^"), "a deep dive reads as a power of ten")
        self.assertEqual(ss.zoom_text(5000.0), "x10^%.1f" % (5000.0 * math.log10(ss.ZOOM)),
                         "and an endless dive never overflows to 'inf'")
        self.assertNotIn("inf", ss.zoom_text(100000.0))


if __name__ == "__main__":
    unittest.main()
