import unittest

from ops_gui import clicks


class ClassifyClick(unittest.TestCase):
    def test_quick_press_is_left(self):
        self.assertEqual(clicks.classify_click(120, 500, True), "left")

    def test_long_press_is_right(self):
        self.assertEqual(clicks.classify_click(700, 500, True), "right")

    def test_disabled_is_always_left(self):
        self.assertEqual(clicks.classify_click(700, 500, False), "left")
        self.assertEqual(clicks.classify_click(120, 500, False), "left")
        self.assertEqual(clicks.classify_click(5000, 300, False), "left")

    def test_boundary_at_exactly_long_ms_is_right(self):
        self.assertEqual(clicks.classify_click(500, 500, True), "right")

    def test_just_below_boundary_is_left(self):
        self.assertEqual(clicks.classify_click(499, 500, True), "left")

    def test_none_duration_is_left(self):
        self.assertEqual(clicks.classify_click(None, 500, True), "left")

    def test_none_threshold_is_left(self):
        self.assertEqual(clicks.classify_click(700, None, True), "left")

    def test_negative_duration_is_left(self):
        self.assertEqual(clicks.classify_click(-10, 500, True), "left")

    def test_negative_threshold_is_left(self):
        self.assertEqual(clicks.classify_click(700, -1, True), "left")

    def test_non_numeric_is_left(self):
        self.assertEqual(clicks.classify_click("soon", 500, True), "left")

    def test_float_durations(self):
        self.assertEqual(clicks.classify_click(300.5, 300, True), "right")
        self.assertEqual(clicks.classify_click(299.9, 300, True), "left")


class DropIndex(unittest.TestCase):
    def test_empty_bar(self):
        self.assertEqual(clicks.drop_index([], 10), 0)

    def test_before_first(self):
        self.assertEqual(clicks.drop_index([50, 150, 250], 10), 0)

    def test_between_tabs(self):
        self.assertEqual(clicks.drop_index([50, 150, 250], 120), 1)

    def test_on_a_centre_drops_after_it(self):
        # px < centre is "before"; exactly on the centre is not before, so it lands after that tab
        self.assertEqual(clicks.drop_index([50, 150, 250], 150), 2)

    def test_past_last(self):
        self.assertEqual(clicks.drop_index([50, 150, 250], 999), 3)

    def test_bad_pointer_is_start(self):
        self.assertEqual(clicks.drop_index([50, 150], None), 0)


if __name__ == "__main__":
    unittest.main()
