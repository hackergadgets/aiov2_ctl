"""Home's dirty-region helper: which blocks a repaint touches given the real update region.

The paint code tests each block against the rectangles Qt actually invalidated, not their bounding box, so a
block sitting in the gap between two separate changes is skipped. The decision is pure geometry, so none of
this needs Qt or a screen.

    python3 -m unittest discover -s tests
"""
import unittest

from ops_gui.home_panel import _rects_meet, dirty_blocks

# A row of three blocks with gaps between them.
LEFT = ("left", (0, 0, 100, 100))
MIDDLE = ("middle", (200, 0, 100, 100))
RIGHT = ("right", (400, 0, 100, 100))
BLOCKS = [LEFT, MIDDLE, RIGHT]


def keys(region_rects):
    return dirty_blocks(region_rects, BLOCKS)


class RectsMeetTests(unittest.TestCase):
    def test_overlapping_rectangles_meet(self):
        self.assertTrue(_rects_meet((0, 0, 10, 10), (5, 5, 10, 10)))

    def test_touching_edges_do_not_meet(self):
        self.assertFalse(_rects_meet((0, 0, 10, 10), (10, 0, 10, 10)))

    def test_separated_rectangles_do_not_meet(self):
        self.assertFalse(_rects_meet((0, 0, 10, 10), (20, 0, 10, 10)))

    def test_an_empty_rectangle_meets_nothing(self):
        self.assertFalse(_rects_meet((0, 0, 0, 0), (0, 0, 10, 10)))
        self.assertFalse(_rects_meet((0, 0, 10, 10), (5, 5, 0, 5)))


class DirtyBlocksTests(unittest.TestCase):
    def test_a_single_dirty_rectangle_picks_the_block_it_covers(self):
        self.assertEqual(keys([(0, 0, 100, 100)]), ["left"])

    def test_the_gap_between_two_changes_is_left_be(self):
        # The old bounding-box test would have swept in "middle" between the two edge blocks.
        self.assertEqual(keys([(0, 0, 100, 100), (400, 0, 100, 100)]), ["left", "right"])

    def test_the_bounding_box_would_have_caught_the_middle_block(self):
        bbox = (0, 0, 500, 100)
        self.assertEqual(keys([bbox]), ["left", "middle", "right"])

    def test_results_follow_block_order_not_region_order(self):
        self.assertEqual(keys([(400, 0, 100, 100), (0, 0, 100, 100)]), ["left", "right"])

    def test_no_dirty_region_means_no_blocks(self):
        self.assertEqual(keys([]), [])

    def test_a_block_touched_by_any_rectangle_is_included(self):
        self.assertEqual(keys([(250, 0, 10, 10)]), ["middle"])


if __name__ == "__main__":
    unittest.main()
