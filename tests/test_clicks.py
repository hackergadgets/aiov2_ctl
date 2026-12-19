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


class IsTrackballDrag(unittest.TestCase):
    def test_still_is_a_click(self):
        self.assertFalse(clicks.is_trackball_drag(0, 0))

    def test_small_jitter_stays_a_click(self):
        self.assertFalse(clicks.is_trackball_drag(3, 4))        # 7 < 8

    def test_at_the_slop_is_a_drag(self):
        self.assertTrue(clicks.is_trackball_drag(5, 3))         # 8 >= 8

    def test_past_the_slop_is_a_drag(self):
        self.assertTrue(clicks.is_trackball_drag(20, 0))

    def test_uses_absolute_distance(self):
        self.assertTrue(clicks.is_trackball_drag(-9, 0))
        self.assertFalse(clicks.is_trackball_drag(-4, -3))      # 7 < 8

    def test_custom_slop(self):
        self.assertTrue(clicks.is_trackball_drag(2, 0, slop=2))
        self.assertFalse(clicks.is_trackball_drag(2, 0, slop=3))

    def test_none_is_not_a_drag(self):
        self.assertFalse(clicks.is_trackball_drag(None, 5))
        self.assertFalse(clicks.is_trackball_drag(5, None))

    def test_non_numeric_is_not_a_drag(self):
        self.assertFalse(clicks.is_trackball_drag("a", 5))

    def test_bad_slop_is_not_a_drag(self):
        self.assertFalse(clicks.is_trackball_drag(50, 50, slop=-1))
        self.assertFalse(clicks.is_trackball_drag(50, 50, slop="x"))

    def test_float_distances(self):
        self.assertTrue(clicks.is_trackball_drag(4.5, 3.5))     # 8.0 >= 8
        self.assertFalse(clicks.is_trackball_drag(4.4, 3.5))    # 7.9 < 8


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

    def test_finding_with_subject_offers_drill_show_copy(self):
        self.assertEqual(clicks.context_menu_items("finding", {"subject": "aa:bb:cc:dd:ee:ff"}),
                         [("drill", "Look closer"), ("show", "Show in Networks"),
                          ("copy_addr", "Copy address")])

    def test_finding_without_subject_is_empty(self):
        self.assertEqual(clicks.context_menu_items("finding", {"subject": ""}), [])
        self.assertEqual(clicks.context_menu_items("finding", {}), [])

    def test_ghost_tool_main_tile_only_stops(self):
        self.assertEqual(self.ids("ghost_tool", {"is_main": True}), ["stop"])

    def test_ghost_tool_mini_stops_and_makes_main(self):
        self.assertEqual(self.ids("ghost_tool", {"is_main": False}), ["stop", "main"])

    # ---- the tab kind is gone: tabs reorder by right-drag only, no menu
    def test_tab_kind_is_empty(self):
        self.assertEqual(clicks.context_menu_items("tab", {"can_left": True, "can_right": True}), [])

    # ---- Wi-Fi Networks table
    def test_wifi_net_full(self):
        self.assertEqual(clicks.context_menu_items(
            "wifi_net", {"can_sense": True, "can_filter": True, "addr": True, "name": True}),
            [("sense", "Sense this network"), ("filter", "Show only this network"),
             ("copy_addr", "Copy address"), ("copy_name", "Copy name")])

    def test_wifi_net_no_sense_when_not_offered(self):
        self.assertEqual(self.ids("wifi_net", {"can_sense": False, "can_filter": True, "addr": True, "name": True}),
                         ["filter", "copy_addr", "copy_name"])

    def test_wifi_net_hidden_has_no_copy_name(self):
        self.assertEqual(self.ids("wifi_net", {"can_sense": False, "can_filter": True, "addr": True, "name": False}),
                         ["filter", "copy_addr"])

    # ---- saved scans
    def test_wifi_saved_show_and_copy_path(self):
        self.assertEqual(clicks.context_menu_items("wifi_saved", {"path": True}),
                         [("show", "Show this scan"), ("copy_path", "Copy file path")])

    def test_wifi_saved_without_path_only_shows(self):
        self.assertEqual(self.ids("wifi_saved", {"path": False}), ["show"])

    # ---- Survey tables
    def test_survey_ap_full(self):
        self.assertEqual(clicks.context_menu_items("survey_ap", {"can_sense": True, "addr": True, "name": True}),
                         [("sense", "Sense this network"), ("copy_addr", "Copy address"),
                          ("copy_name", "Copy name")])

    def test_survey_ap_hidden_no_name(self):
        self.assertEqual(self.ids("survey_ap", {"can_sense": False, "addr": True, "name": False}), ["copy_addr"])

    def test_survey_dev(self):
        self.assertEqual(clicks.context_menu_items("survey_dev", {"addr": True, "net": True}),
                         [("copy_addr", "Copy address"), ("copy_net", "Copy network name")])
        self.assertEqual(self.ids("survey_dev", {"addr": True, "net": False}), ["copy_addr"])

    def test_survey_probe(self):
        self.assertEqual(clicks.context_menu_items("survey_probe", {"addr": True, "asked": True}),
                         [("copy_addr", "Copy address"), ("copy_asked", "Copy names it asked for")])
        self.assertEqual(self.ids("survey_probe", {"addr": True, "asked": False}), ["copy_addr"])

    # ---- Bluetooth device
    def test_bt_dev_mine_wording(self):
        self.assertEqual(clicks.context_menu_items("bt_dev", {"can_mine": True, "is_mine": False})[0],
                         ("mine", "Mark as mine"))
        self.assertEqual(clicks.context_menu_items("bt_dev", {"can_mine": True, "is_mine": True})[0],
                         ("mine", "Not mine"))

    def test_bt_dev_no_mine_when_not_rememberable(self):
        self.assertEqual(self.ids("bt_dev", {"can_mine": False, "addr": True, "name": True}),
                         ["copy_addr", "copy_name"])

    # ---- Network neighbour
    def test_net_host_full(self):
        self.assertEqual(clicks.context_menu_items(
            "net_host", {"can_probe": True, "addr": True, "mac": True, "name": True}),
            [("ports", "Check ports..."), ("copy_addr", "Copy address"),
             ("copy_mac", "Copy MAC"), ("copy_name", "Copy name")])

    def test_net_host_no_ports_when_not_offered(self):
        self.assertEqual(self.ids("net_host", {"can_probe": False, "addr": True, "mac": True, "name": False}),
                         ["copy_addr", "copy_mac"])

    # ---- LoRa node
    def test_lora_node_not_picked_shows_details(self):
        self.assertEqual(clicks.context_menu_items(
            "lora_node", {"picked": False, "can_radar": True, "id": True, "pos": True}),
            [("details", "Show details"), ("radar", "Show on radar"),
             ("copy_id", "Copy node ID"), ("copy_pos", "Copy position")])

    def test_lora_node_picked_goes_back(self):
        self.assertEqual(clicks.context_menu_items("lora_node", {"picked": True, "id": True})[0],
                         ("details", "Back to activity"))

    def test_lora_node_no_radar_without_position(self):
        self.assertEqual(self.ids("lora_node", {"picked": False, "can_radar": False, "id": True, "pos": False}),
                         ["details", "copy_id"])

    # ---- Home rows
    def test_home_wifi(self):
        self.assertEqual(clicks.context_menu_items("home_wifi", {"has_tab": True}),
                         [("scan", "Scan for networks"), ("open", "Open Wi-Fi tab")])
        self.assertEqual(self.ids("home_wifi", {"has_tab": False}), ["scan"])

    def test_home_app(self):
        self.assertEqual(clicks.context_menu_items("home_app", {}), [("open", "Open tab")])

    # ---- PR 2: Flipper, waypoints, apps, power findings
    def test_flipper_file_folder_opens_and_copies_path(self):
        self.assertEqual(clicks.context_menu_items("flipper_file", {"is_dir": True, "path": True}),
                         [("open", "Open folder"), ("copy_path", "Copy path")])

    def test_flipper_file_copies_to_uconsole_then_path(self):
        self.assertEqual(clicks.context_menu_items(
            "flipper_file", {"is_dir": False, "can_copy": True, "path": True}),
            [("copy", "Copy to uConsole"), ("copy_path", "Copy path")])

    def test_flipper_file_no_copy_when_copy_not_offered(self):
        self.assertEqual(self.ids("flipper_file", {"is_dir": False, "can_copy": False, "path": True}),
                         ["copy_path"])

    def test_flipper_file_folder_has_no_copy_to_uconsole(self):
        self.assertEqual(self.ids("flipper_file", {"is_dir": True, "can_copy": True, "path": True}),
                         ["open", "copy_path"])

    def test_flipper_app_opens_with_confirm_ellipsis_and_copies_name(self):
        self.assertEqual(clicks.context_menu_items("flipper_app", {"name": True}),
                         [("open", "Open on the Flipper..."), ("copy_name", "Copy name")])

    def test_flipper_app_without_name_only_opens(self):
        self.assertEqual(self.ids("flipper_app", {"name": False}), ["open"])

    def test_flipper_pin_reads(self):
        self.assertEqual(clicks.context_menu_items("flipper_pin", {}),
                         [("read", "Read this pin")])

    def test_waypoint_copies_position(self):
        self.assertEqual(clicks.context_menu_items("waypoint", {}),
                         [("copy", "Copy position")])

    def test_app_tile_opens(self):
        self.assertEqual(clicks.context_menu_items("app_tile", {}), [("open", "Open")])

    def test_power_finding_copies_finding_then_report(self):
        self.assertEqual(clicks.context_menu_items("power_finding", {"text": True}),
                         [("copy", "Copy finding"), ("copy_report", "Copy full report")])

    def test_power_finding_without_text_only_copies_report(self):
        self.assertEqual(self.ids("power_finding", {"text": False}), ["copy_report"])

    # ---- PR 3: painted surfaces and single-element cards
    def test_sdr_spectrum_tunes_then_copies_frequency(self):
        self.assertEqual(clicks.context_menu_items("sdr_spectrum", {}),
                         [("tune", "Tune here"), ("copy_freq", "Copy frequency"),
                          ("calibrate", "Calibrate now")])

    def test_everything_chart_bookmark_and_follow_when_scrubbed(self):
        self.assertEqual(clicks.context_menu_items(
            "everything_chart", {"can_bookmark": True, "scrubbed": True, "saved": False}),
            [("bookmark", "Bookmark here"), ("follow", "Follow newest")])

    def test_everything_chart_follow_only_while_scrubbed(self):
        self.assertEqual(self.ids("everything_chart", {"can_bookmark": True, "scrubbed": False, "saved": False}),
                         ["bookmark"])

    def test_everything_chart_saved_adds_map_and_exports(self):
        self.assertEqual(clicks.context_menu_items(
            "everything_chart", {"can_bookmark": True, "scrubbed": False, "saved": True, "mapping": False}),
            [("bookmark", "Bookmark here"), ("map", "Map"),
             ("csv", "Export CSV"), ("gpx", "Export GPX"), ("geojson", "Export GeoJSON")])

    def test_everything_chart_map_label_follows_mapping(self):
        self.assertEqual(clicks.context_menu_items(
            "everything_chart", {"saved": True, "mapping": True})[0], ("map", "Summary"))

    def test_everything_chart_empty_when_nothing_applies(self):
        self.assertEqual(clicks.context_menu_items(
            "everything_chart", {"can_bookmark": False, "scrubbed": False, "saved": False}), [])

    def test_walk_mark_single_copies_address_then_here(self):
        self.assertEqual(clicks.context_menu_items("walk_mark", {"count": 1}),
                         [("copy_addr", "Copy address"),
                          ("copy_here", "Copy where the uConsole was")])

    def test_walk_mark_many_says_how_many(self):
        self.assertEqual(clicks.context_menu_items("walk_mark", {"count": 3}),
                         [("list", "List all 3 marks..."),
                          ("copy_addr", "Copy these 3 addresses"),
                          ("copy_here", "Copy where the uConsole was")])

    def test_walk_mark_zero_is_empty(self):
        self.assertEqual(clicks.context_menu_items("walk_mark", {"count": 0}), [])

    def test_lora_radar_details_then_position(self):
        self.assertEqual(clicks.context_menu_items("lora_radar", {"id": True, "pos": True}),
                         [("details", "Show details"), ("copy_pos", "Copy position")])

    def test_lora_radar_no_position_only_details(self):
        self.assertEqual(self.ids("lora_radar", {"id": True, "pos": False}), ["details"])

    def test_lora_radar_without_id_is_empty(self):
        self.assertEqual(clicks.context_menu_items("lora_radar", {"id": False, "pos": True}), [])

    def test_lora_messages_reply_then_copy_when_selected(self):
        self.assertEqual(clicks.context_menu_items("lora_messages", {"has_selection": True}),
                         [("reply", "Reply on the Mesh tab"), ("copy_sel", "Copy selection")])

    def test_lora_messages_no_selection_only_reply(self):
        self.assertEqual(self.ids("lora_messages", {"has_selection": False}), ["reply"])

    def test_gps_card_save_then_copy_when_fixed(self):
        self.assertEqual(clicks.context_menu_items("gps_card", {"enabled": True}),
                         [("save", "Save waypoint"), ("copy", "Copy coordinates")])

    def test_gps_card_no_fix_is_empty(self):
        self.assertEqual(clicks.context_menu_items("gps_card", {"enabled": False}), [])

    def test_toast_dismiss_then_settings(self):
        self.assertEqual(clicks.context_menu_items("toast", {"sticky": False}),
                         [("dismiss", "Dismiss"), ("settings", "Notification settings")])

    def test_toast_sticky_has_no_dismiss(self):
        self.assertEqual(self.ids("toast", {"sticky": True}), ["settings"])

    def test_unknown_kind_is_empty(self):
        self.assertEqual(clicks.context_menu_items("mystery", {"on": True}), [])

    def test_bad_state_reads_as_all_off(self):
        self.assertEqual(self.ids("rail", None), ["toggle", "info"])       # no open (not on), toggle = Turn on
        self.assertEqual(clicks.context_menu_items("rail", None)[0], ("toggle", "Turn on"))
        self.assertEqual(clicks.context_menu_items("finding", None), [])
        self.assertEqual(clicks.context_menu_items("wifi_net", None), [])
        self.assertEqual(clicks.context_menu_items("everything_chart", None), [])
        self.assertEqual(clicks.context_menu_items("walk_mark", None), [])
        self.assertEqual(clicks.context_menu_items("lora_radar", None), [])
        self.assertEqual(clicks.context_menu_items("gps_card", None), [])
        self.assertEqual(self.ids("toast", None), ["dismiss", "settings"])  # a missing state reads sticky off
        self.assertEqual(self.ids("sdr_spectrum", None), ["tune", "copy_freq", "calibrate"])  # fixed items, no flags

    def test_items_are_id_label_pairs(self):
        for kind, state in (("rail", {"on": True, "has_tab": True}), ("finding", {"subject": "x"}),
                            ("ghost_tool", {"is_main": False}),
                            ("wifi_net", {"can_sense": True, "can_filter": True, "addr": True, "name": True}),
                            ("bt_dev", {"can_mine": True, "is_mine": True, "addr": True, "name": True}),
                            ("lora_node", {"picked": False, "can_radar": True, "id": True, "pos": True}),
                            ("flipper_file", {"is_dir": False, "can_copy": True, "path": True}),
                            ("flipper_app", {"name": True}), ("flipper_pin", {}),
                            ("waypoint", {}), ("app_tile", {}),
                            ("power_finding", {"text": True}),
                            ("sdr_spectrum", {}),
                            ("everything_chart", {"can_bookmark": True, "scrubbed": True, "saved": True}),
                            ("walk_mark", {"count": 2}), ("lora_radar", {"id": True, "pos": True}),
                            ("lora_messages", {"has_selection": True}), ("gps_card", {"enabled": True}),
                            ("toast", {"sticky": False})):
            for entry in clicks.context_menu_items(kind, state):
                self.assertEqual(len(entry), 2)
                self.assertIsInstance(entry[0], str)
                self.assertIsInstance(entry[1], str)


if __name__ == "__main__":
    unittest.main()
