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


class ContextMenuItems(unittest.TestCase):
    @staticmethod
    def ids(kind, state):
        return [i for i, _label in clicks.context_menu_items(kind, state)]

    def test_rail_off_offers_turn_on_and_info_no_open(self):
        self.assertEqual(clicks.context_menu_items("rail", {"on": False, "has_tab": True}),
                         [("toggle", "Turn on"), ("info", "Info")])

    def test_rail_on_with_tab_offers_turn_off_open_info(self):
        self.assertEqual(self.ids("rail", {"on": True, "has_tab": True}), ["toggle", "open", "info"])

    def test_rail_on_without_tab_has_no_open(self):
        self.assertEqual(self.ids("rail", {"on": True, "has_tab": False}), ["toggle", "info"])

    def test_rail_toggle_label_follows_state(self):
        self.assertEqual(clicks.context_menu_items("rail", {"on": True})[0], ("toggle", "Turn off"))
        self.assertEqual(clicks.context_menu_items("rail", {"on": False})[0], ("toggle", "Turn on"))

    def test_rail_offers_measure_only_when_it_can_work(self):
        # measuring draw sits between open and info, and only when the window says it is available (on battery)
        self.assertEqual(self.ids("rail", {"on": True, "has_tab": True, "can_measure": True}),
                         ["toggle", "open", "measure", "info"])
        self.assertEqual(self.ids("rail", {"on": False, "can_measure": True}), ["toggle", "measure", "info"])
        self.assertEqual(self.ids("rail", {"on": True, "has_tab": True, "can_measure": False}),
                         ["toggle", "open", "info"])

    def test_finding_with_subject_offers_drill(self):
        self.assertEqual(self.ids("finding", {"subject": "aa:bb:cc:dd:ee:ff"}), ["drill"])

    def test_finding_without_subject_is_empty(self):
        self.assertEqual(clicks.context_menu_items("finding", {"subject": ""}), [])
        self.assertEqual(clicks.context_menu_items("finding", {}), [])

    def test_ghost_tool_main_tile_only_stops(self):
        self.assertEqual(self.ids("ghost_tool", {"is_main": True}), ["stop"])

    def test_ghost_tool_mini_stops_and_makes_main(self):
        self.assertEqual(self.ids("ghost_tool", {"is_main": False}), ["stop", "main"])

    def test_tab_both_neighbours(self):
        self.assertEqual(self.ids("tab", {"can_left": True, "can_right": True}), ["left", "right"])

    def test_tab_first_only_right(self):
        self.assertEqual(self.ids("tab", {"can_left": False, "can_right": True}), ["right"])

    def test_tab_last_only_left(self):
        self.assertEqual(self.ids("tab", {"can_left": True, "can_right": False}), ["left"])

    def test_tab_lone_tab_is_empty(self):
        self.assertEqual(clicks.context_menu_items("tab", {"can_left": False, "can_right": False}), [])

    def test_unknown_kind_is_empty(self):
        self.assertEqual(clicks.context_menu_items("mystery", {"on": True}), [])

    def test_bad_state_reads_as_all_off(self):
        self.assertEqual(self.ids("rail", None), ["toggle", "info"])       # no open (not on), toggle = Turn on
        self.assertEqual(clicks.context_menu_items("rail", None)[0], ("toggle", "Turn on"))
        self.assertEqual(clicks.context_menu_items("finding", None), [])

    def test_items_are_id_label_pairs(self):
        for kind, state in (("rail", {"on": True, "has_tab": True}), ("finding", {"subject": "x"}),
                            ("ghost_tool", {"is_main": False}), ("tab", {"can_left": True, "can_right": True})):
            for entry in clicks.context_menu_items(kind, state):
                self.assertEqual(len(entry), 2)
                self.assertIsInstance(entry[0], str)
                self.assertIsInstance(entry[1], str)


if __name__ == "__main__":
    unittest.main()
