import math
import unittest
from ops_gui import screensaver as ss
try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, "steering needs numpy")
class SteerTargetTests(unittest.TestCase):
    def test_pans_toward_an_off_centre_boundary(self):
        rows, cols = 40, 40
        counts = np.full((rows, cols), 1.0)       # all outside
        counts[:, :8] = -1.0                       # inside block on the left: boundary left of centre
        new = ss.steer_target(np, counts, (0.0, 0.0, 2.0), cols, rows, (0.0, 0.0))
        self.assertLess(new[0], 0.0)               # target panned left, towards the detail

    def test_no_boundary_leaves_the_target_alone(self):
        counts = np.full((20, 20), 1.0)            # all outside, no edge
        self.assertEqual(ss.steer_target(np, counts, (0.0, 0.0, 2.0), 20, 20, (0.5, -0.3)), (0.5, -0.3))

    def test_pan_is_capped_so_pictures_still_nest(self):
        rows, cols = 40, 40
        counts = np.full((rows, cols), 1.0)
        counts[:, :2] = -1.0                        # edge hard against the far left
        new = ss.steer_target(np, counts, (0.0, 0.0, 2.0), cols, rows, (0.0, 0.0))
        self.assertLessEqual(math.hypot(new[0], new[1]), 0.10 * 2.0 + 1e-9)


if __name__ == "__main__":
    unittest.main()
