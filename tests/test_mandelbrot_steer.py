import math
import unittest
from ops_gui import screensaver as ss
try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, "steering needs numpy")
class SteerTargetTests(unittest.TestCase):
    def test_pans_toward_the_detail_mass(self):
        rows, cols = 40, 40
        counts = np.full((rows, cols), 1.0)
        counts[:, :16] = -1.0                      # inside block on the left: edge mass left of centre
        new, found = ss.steer_target(np, counts, (0.0, 0.0, 2.0), cols, rows, (0.0, 0.0))
        self.assertTrue(found)
        self.assertLess(new[0], 0.0)               # panned left, towards the detail

    def test_no_central_boundary_reports_not_found(self):
        rows, cols = 40, 40
        counts = np.full((rows, cols), 1.0)        # all outside, no edge anywhere
        new, found = ss.steer_target(np, counts, (0.0, 0.0, 2.0), cols, rows, (0.5, -0.3))
        self.assertFalse(found)
        self.assertEqual(new, (0.5, -0.3))

    def test_edge_only_in_a_corner_reports_not_found(self):
        rows, cols = 40, 40
        counts = np.full((rows, cols), 1.0)
        counts[:4, :4] = -1.0                       # a speck of inside in the corner, none in the middle
        new, found = ss.steer_target(np, counts, (0.0, 0.0, 2.0), cols, rows, (0.0, 0.0))
        self.assertFalse(found)

    def test_pan_is_capped(self):
        rows, cols = 40, 40
        counts = np.full((rows, cols), 1.0)
        counts[:, :12] = -1.0
        new, found = ss.steer_target(np, counts, (0.0, 0.0, 2.0), cols, rows, (0.0, 0.0))
        self.assertTrue(found)
        self.assertLessEqual(math.hypot(new[0], new[1]), 0.15 * 2.0 + 1e-9)


if __name__ == "__main__":
    unittest.main()
