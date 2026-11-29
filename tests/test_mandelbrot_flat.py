import unittest
from ops_gui import screensaver as ss


class FlatPictureTests(unittest.TestCase):
    def test_all_inside_is_flat(self):
        self.assertTrue(ss.picture_is_flat(100, 100, 0, 0))

    def test_single_band_is_flat(self):
        self.assertTrue(ss.picture_is_flat(0, 100, 5, 5))

    def test_mostly_inside_is_flat(self):
        self.assertTrue(ss.picture_is_flat(90, 100, 0, 7))

    def test_detailed_edge_is_not_flat(self):
        self.assertFalse(ss.picture_is_flat(40, 100, 0, 7))

    def test_empty_is_not_flat(self):
        self.assertFalse(ss.picture_is_flat(0, 0, None, None))


if __name__ == "__main__":
    unittest.main()
