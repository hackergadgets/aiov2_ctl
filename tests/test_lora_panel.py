"""Pure helpers behind the LoRa tab."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import lora_panel as lp  # noqa: E402


class LoraPanelTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(lp.node_name({"user": {"longName": "Hill Top", "shortName": "HT"}}, "1"), "Hill Top")
        self.assertEqual(lp.node_name({"user": {"shortName": "HT"}}, "1"), "HT")
        self.assertEqual(lp.node_name({}, "!abc"), "!abc")

    def test_age(self):
        self.assertEqual(lp.age_text(None), "never")
        self.assertEqual(lp.age_text(1000, 1030), "now")
        self.assertEqual(lp.age_text(1000, 1000 + 300), "5m ago")
        self.assertEqual(lp.age_text(1000, 1000 + 7200), "2h ago")
        self.assertEqual(lp.age_text(1000, 1000 + 172800), "2d ago")

    def test_a_node_last_heard_months_ago_shows_the_date_not_a_count_of_days(self):
        heard, now = 1768887841, 1795614461                       # the real case: heard 20 Jan, asked 25 Nov
        self.assertEqual(lp.age_text(heard, now), "20 Jan 2026")
        self.assertEqual(lp.age_text(heard, now, dated=False), "309d ago")
        self.assertEqual(lp.age_text(now - 14 * 86400, now), "14d ago")
        self.assertNotIn("ago", lp.age_text(now - 15 * 86400 - 5, now))

    def test_signal(self):
        self.assertEqual(lp.signal_text(6.25, -91), "+6.2 dB  -91 dBm")
        self.assertEqual(lp.signal_text(None), "-")

    def test_rows_put_this_node_first_then_newest(self):
        info = {"1": {"user": {"longName": "Old"}, "lastHeard": 100},
                "2": {"user": {"longName": "New"}, "lastHeard": 900, "deviceMetrics": {"batteryLevel": 80},
                      "hopsAway": 1},
                "3": {"user": {"longName": "Me"}, "lastHeard": 50, "deviceMetrics": {"batteryLevel": 101}}}
        rows = lp.node_rows(info, "3", now=1000)
        self.assertEqual([r["name"] for r in rows], ["Me", "New", "Old"])
        self.assertEqual(rows[0]["battery"], "plugged in")
        self.assertEqual(rows[1]["battery"], "80%")
        self.assertEqual(rows[1]["hops"], "1")
        self.assertTrue(rows[0]["self"])

    def test_activity_line(self):
        line = lp.activity_line({"time": "09:00:01", "channel": 0, "from": "Hill", "summary": "hello",
                                 "rx_snr": 5.5, "sent": False})
        self.assertEqual(line, "09:00:01  ch0  < Hill: hello  (+5.5 dB)")
        self.assertIn(">", lp.activity_line({"from": "Me", "summary": "x", "sent": True}))

    def test_hint_order(self):
        self.assertIn("library", lp.hint(False, False, "on"))
        self.assertIn("rail is off", lp.hint(True, False, "off"))
        self.assertIn("meshtasticd is stopped", lp.hint(True, False, "on"))
        self.assertEqual(lp.hint(True, True, "on"), "")

    def test_sending_needs_everything(self):
        self.assertTrue(lp.can_send(True, True, "hi"))
        self.assertFalse(lp.can_send(False, True, "hi"))
        self.assertFalse(lp.can_send(True, False, "hi"))
        self.assertFalse(lp.can_send(True, True, "   "))

    def test_the_panel_never_sends_on_its_own(self):
        import inspect
        src = inspect.getsource(lp.build_panel)
        # sending now goes through the off-thread worker (issue #254), so the one guarded path is submit_send()
        self.assertEqual(src.count("submit_send("), 1)
        self.assertEqual(src.count("send_message("), 0)


if __name__ == "__main__":
    unittest.main()


class RadarTests(unittest.TestCase):
    NODES = {
        "1": {"user": {"longName": "Me"}, "position": {"latitude": 51.0, "longitude": 0.0}},
        "2": {"user": {"longName": "North"}, "position": {"latitude": 51.01, "longitude": 0.0, "time": 1000},
              "lastHeard": 1000},
        "3": {"user": {"longName": "East"}, "position": {"latitudeI": 510000000, "longitudeI": 100000},
              "positionReceived": 99999, "lastHeard": 99999},
        "4": {"user": {"longName": "NoPos"}},
        "5": {"user": {"longName": "Null"}, "position": {"latitude": 0, "longitude": 0}},
    }

    def test_distance_and_bearing(self):
        self.assertAlmostEqual(lp.haversine_km(51, 0, 51.01, 0), 1.112, places=2)
        self.assertAlmostEqual(lp.bearing_deg(51, 0, 51.01, 0), 0, places=1)
        self.assertAlmostEqual(lp.bearing_deg(51, 0, 51, 0.01), 90, delta=0.2)

    def test_positions(self):
        self.assertEqual(lp.node_latlon(self.NODES["3"]), (51.0, 0.01))
        for bad in ("4", "5"):
            self.assertIsNone(lp.node_latlon(self.NODES[bad]))
        self.assertIsNone(lp.node_latlon(None))
        self.assertEqual(lp.own_position(self.NODES, "1"), (51.0, 0.0))
        self.assertIsNone(lp.own_position(self.NODES, None))
        self.assertIsNone(lp.own_position({}, "1"))
        # the engine may report self_id as an int while node_info keys its entries as strings (or the other way
        # round); own_position must find the match either way, not only when the types already agree
        self.assertEqual(lp.own_position(self.NODES, 1), (51.0, 0.0))
        self.assertEqual(lp.own_position({1: self.NODES["1"]}, "1"), (51.0, 0.0))

    def test_distance_text(self):
        self.assertEqual(lp.distance_text(None), "-")
        self.assertEqual(lp.distance_text(0.25), "250 m")
        self.assertEqual(lp.distance_text(3.14), "3.1 km")

    def test_radar_points(self):
        pts, span = lp.radar_points(self.NODES, "1", (51.0, 0.0), 1.0, now=100000)
        self.assertEqual([p["name"] for p in pts], ["East", "North"])          # nearest first
        north = next(p for p in pts if p["name"] == "North")
        self.assertGreater(north["y"], 0)
        self.assertAlmostEqual(north["x"], 0, places=3)
        self.assertFalse(north["inside"])                  # 1.11 km is outside a 1 km ring
        self.assertTrue(north["stale"])
        east = next(p for p in pts if p["name"] == "East")
        self.assertTrue(east["inside"] is True and not east["stale"])
        self.assertGreater(east["x"], 0)
        self.assertGreaterEqual(span, 2.0)                 # at least twice the ring
        self.assertTrue(all(abs(p["x"]) <= 1 and abs(p["y"]) <= 1 for p in pts))

    def test_a_node_heard_a_minute_ago_with_a_two_hour_old_position_is_stale(self):
        now = 1_000_000
        nodes = {"1": {"position": {"latitude": 51.0, "longitude": 0.0}},
                 "2": {"user": {"longName": "Hill"}, "lastHeard": now - 60,
                       "position": {"latitude": 51.001, "longitude": 0.0, "time": now - 7200}}}
        (hill,), _ = lp.radar_points(nodes, "1", (51.0, 0.0), 1.0, now=now)
        self.assertTrue(hill["stale"], "heard lately, but the position is two hours old")
        self.assertEqual(hill["position_age"], "position 2h ago")
        self.assertIn("Hill: 111 m, position 2h ago", lp.radar_tooltip([hill]))

    def test_the_time_the_app_received_it_counts_when_the_position_has_none(self):
        now = 1_000_000
        nodes = {"2": {"lastHeard": now - 60, "positionReceived": now - 7200,
                       "position": {"latitude": 51.001, "longitude": 0.0}},
                 "3": {"lastHeard": now - 7200, "positionReceived": now - 30,
                       "position": {"latitude": 51.002, "longitude": 0.0}},
                 "4": {"lastHeard": now - 10, "position": {"latitude": 51.003, "longitude": 0.0}}}
        pts = {p["id"]: p for p in lp.radar_points(nodes, None, (51.0, 0.0), 1.0, now=now)[0]}
        self.assertTrue(pts["2"]["stale"])
        self.assertFalse(pts["3"]["stale"], "a fresh position from a node otherwise quiet is fresh")
        self.assertTrue(pts["4"]["stale"], "a position of unknown age is not drawn as fresh")
        self.assertEqual(pts["4"]["position_age"], "position of unknown age")
        self.assertEqual(lp.position_time({"position": {"time": 1_700_000_000_000}}), 1_700_000_000.0)
        self.assertIsNone(lp.position_time(None))
        self.assertEqual(lp.radar_tooltip([]), "No other node has a position.")

    def test_the_engine_records_when_it_received_a_position(self):
        from ops_agent import lora
        e = lora.LoRa()
        e.node_info["!0000beef"] = {"lastHeard": 5, "position": {"latitude": 51.0, "longitude": 0.0, "time": 5}}
        e._handle_packet({"fromId": "!0000beef", "id": 9, "rxTime": 123456,
                          "decoded": {"portnum": "POSITION_APP",
                                      "position": {"latitude": 51.1, "longitude": 0.1}}})
        info = e.snapshot()["node_info"]["!0000beef"]
        self.assertEqual(info["positionReceived"], 123456)
        self.assertNotIn("time", info["position"], "the old position's time must not stand for the new one")
        self.assertEqual(lp.position_time(info), 123456)

    def test_radar_without_own_position(self):
        self.assertEqual(lp.radar_points(self.NODES, "1", None, 1.0)[0], [])

    def test_rows_get_a_distance(self):
        rows = lp.node_rows(self.NODES, "1", own=(51.0, 0.0))
        by = {r["name"]: r["distance"] for r in rows}
        self.assertEqual(by["Me"], "-")
        self.assertEqual(by["North"], "1.1 km")
        self.assertEqual(by["NoPos"], "-")
        self.assertEqual(lp.node_rows(self.NODES, "1")[0]["distance"], "-")

    def test_channels(self):
        snap = {"active_channels": [{"channel": 2, "count": 5}, {"channel": 0, "count": 1}], "selected_channel": 3}
        self.assertEqual([c for c, _ in lp.channel_choices(snap)], [0, 2, 3])
        self.assertEqual(lp.channel_choices({}), [(0, "Channel 0")])

    def test_alerts(self):
        lines = lp.alert_lines([{"time": "10:00:00", "message": "A entered"}, {"time": "10:01:00", "message": "B left"}],
                               [("!abc", 3600)])
        self.assertEqual(lines[0], "10:01:00  B left")
        self.assertIn("!abc", lines[2])
        named = lp.alert_lines(None, [("7", 7200)], {"7": {"user": {"longName": "Hilltop"}}})
        self.assertEqual(named, ["Not heard for 2h: Hilltop"])
        self.assertEqual(lp.alert_lines(None, None), [])

    def test_still_never_sends_without_the_switch(self):
        import inspect
        src = inspect.getsource(lp)
        # the panel hands sends to the worker and never calls the engine's send_message() itself (issue #254)
        self.assertEqual(src.count("submit_send("), 1)
        self.assertEqual(src.count("send_message("), 0)


class MessageTests(unittest.TestCase):
    ACTS = [
        {"time": "10:00:00", "from": "Ann", "kind": "text", "summary": "hello", "channel": 0, "sent": False, "rx_snr": 5.0},
        {"time": "10:01:00", "from": "Me", "kind": "text", "summary": "hi back", "channel": 0, "sent": True},
        {"time": "10:02:00", "from": "Bob", "kind": "checkin", "summary": "Check-in 51.5,-0.1", "channel": 1, "sent": False},
        {"time": "10:03:00", "from": "Bob", "kind": "telemetry", "summary": "Telemetry 90%", "channel": 1, "sent": False},
        "junk",
    ]

    def test_only_messages_and_checkins(self):
        rows = lp.message_rows(self.ACTS)
        self.assertEqual([r["text"] for r in rows], ["hello", "hi back", "Check-in 51.5,-0.1"])
        self.assertEqual([r["who"] for r in rows], ["Ann", "Me", "Bob"])
        self.assertTrue(rows[1]["sent"] and rows[2]["checkin"])

    def test_channel_filter_and_limit(self):
        self.assertEqual([r["who"] for r in lp.message_rows(self.ACTS, channel=1)], ["Bob"])
        self.assertEqual(len(lp.message_rows(self.ACTS, limit=2)), 2)
        self.assertEqual(lp.message_rows(None), [])
        self.assertEqual(lp.message_channels(self.ACTS), [0, 1])

    def test_unread_ignores_what_we_sent(self):
        rows = lp.message_rows(self.ACTS)
        self.assertEqual(lp.unread_count(rows, None), 2)                                 # nothing read yet
        self.assertEqual(lp.unread_count(rows, lp.row_signature(rows[0])), 1)            # read up to the first
        self.assertEqual(lp.unread_count(rows, lp.row_signature(rows[-1])), 0)           # read up to the last
        self.assertEqual(lp.unread_count([], None), 0)

    def test_unread_does_not_get_stuck_once_the_row_window_fills_up(self):
        # message_rows keeps only the newest `limit` rows, so once that cap is reached the *count* of incoming
        # messages in the window stays the same even as genuinely new ones arrive and old ones fall off the front.
        # Counting by identity instead must still see the new arrival as unread.
        acts = [{"kind": "text", "time": f"t{i}", "from": "Ann", "summary": f"m{i}"} for i in range(5)]
        rows = lp.message_rows(acts, limit=3)                 # the newest 3: m2, m3, m4
        mark = lp.row_signature(rows[-1])                     # read up to m4 (the end of the old window)
        self.assertEqual(lp.unread_count(rows, mark), 0)
        acts.append({"kind": "text", "time": "t5", "from": "Ann", "summary": "m5"})
        rows2 = lp.message_rows(acts, limit=3)                 # the newest 3: m3, m4, m5 (m2 fell off the front)
        self.assertEqual(len(rows2), len(rows))                # the count alone could not tell these apart...
        self.assertEqual(lp.unread_count(rows2, mark), 1)      # ...but the new message (m5) is still found unread

    def test_unread_falls_back_to_treating_everything_as_unread_once_the_mark_itself_scrolls_out(self):
        acts = [{"kind": "text", "time": f"t{i}", "from": "Ann", "summary": f"m{i}"} for i in range(5)]
        mark = lp.row_signature(lp.message_rows(acts, limit=5)[0])          # read up to the very first message
        rows = lp.message_rows(acts, limit=3)                               # a window that no longer contains it
        self.assertEqual(lp.unread_count(rows, mark), len(rows))            # safer than getting stuck at 0


class ColumnWidthTests(unittest.TestCase):
    NEEDS = [0, 90, 70, 80, 80, 50]                   # name, signal, distance, heard, battery, hops

    def test_the_name_gets_the_spare_width(self):
        widths = lp.column_widths(800, self.NEEDS)
        self.assertEqual(widths[1:], self.NEEDS[1:])
        self.assertEqual(widths[0], 800 - sum(self.NEEDS[1:]))
        self.assertEqual(sum(widths), 800)

    def test_a_narrow_table_keeps_the_name_readable(self):
        widths = lp.column_widths(400, self.NEEDS)
        self.assertGreaterEqual(widths[0], lp.NAME_MIN_PX)
        self.assertEqual(sum(widths), 400)
        self.assertTrue(all(w < n for w, n in zip(widths[1:], self.NEEDS[1:])))

    def test_odd_input(self):
        self.assertEqual(lp.column_widths(500, []), [])
        self.assertEqual(lp.column_widths(-5, [0, 10]), [0, 0])
        self.assertEqual(lp.column_widths(100, [0, 0]), [100, 0])


class RowIdentityTests(unittest.TestCase):
    def test_two_messages_that_differ_only_by_channel_differ(self):
        acts = [{"kind": "text", "time": "09:00:00", "from": "Ann", "from_id": "!a", "summary": "hi", "channel": c}
                for c in (0, 1)]
        rows = lp.message_rows(acts)
        self.assertNotEqual(lp.row_signature(rows[0]), lp.row_signature(rows[1]))
        self.assertEqual(lp.unread_count(rows, lp.row_signature(rows[0])), 1)

    def test_packet_id_and_exact_time_are_used(self):
        base = {"kind": "text", "time": "09:00:00", "from": "Ann", "from_id": "!a", "summary": "hi", "channel": 0}
        rows = lp.message_rows([dict(base, packet_id=1, stamp=10.1), dict(base, packet_id=2, stamp=10.1),
                                dict(base, stamp=10.2), dict(base, stamp=10.3)])
        self.assertEqual(len({lp.row_signature(r) for r in rows}), 4)
        self.assertEqual(lp.row_signature(rows[0]), lp.row_signature(lp.message_rows([dict(base, packet_id=1, stamp=10.1)])[0]))
        self.assertIsNone(lp.row_signature(None))

    def test_the_engine_records_the_packet_id(self):
        from ops_agent import lora
        engine = lora.LoRa()
        engine._handle_packet({"fromId": "!0000abcd", "id": 4242, "channel": 2,
                               "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "hello"}})
        act = engine.snapshot()["activities"][-1]
        self.assertEqual(act["packet_id"], 4242)
        self.assertIsInstance(act["stamp"], float)


class SignalFigureTests(unittest.TestCase):
    def test_link_metrics_come_first_with_their_time(self):
        info = {"snr": 1.0, "lastHeard": 500, "linkMetrics": {"rxSnr": 6.25, "rxRssi": -91, "time": 880}}
        self.assertEqual(lp.link_reading(info), (6.25, -91.0, 880))
        self.assertEqual(lp.signal_cell(*lp.link_reading(info), now=1000), "+6.2 dB  -91 dBm")
        self.assertEqual(lp.signal_tooltip(*lp.link_reading(info), now=1000), "SNR +6.2 dB  RSSI -91 dBm  2m ago")

    def test_only_the_service_snr(self):
        info = {"snr": -3.5, "lastHeard": 990}
        self.assertEqual(lp.link_reading(info), (-3.5, None, 990))
        self.assertEqual(lp.signal_cell(*lp.link_reading(info), now=1000), "-3.5 dB  -")
        self.assertEqual(lp.signal_tooltip(*lp.link_reading(info), now=1000), "SNR -3.5 dB  now")

    def test_nothing_known(self):
        self.assertEqual(lp.link_reading({}), (None, None, None))
        self.assertEqual(lp.link_reading(None), (None, None, None))
        self.assertEqual(lp.signal_cell(None, None, 100), "-")
        self.assertEqual(lp.signal_cell(None, -97.0), "-  -97 dBm")
        self.assertEqual(lp.signal_tooltip(None, None), "No signal reading yet.")
        self.assertEqual(lp.link_reading({"snr": float("nan")}), (None, None, None))

    def test_the_table_row_shows_the_labelled_figures(self):
        info = {"1": {"user": {"longName": "Hill"}, "lastHeard": 900,
                      "linkMetrics": {"rxSnr": 2.0, "rxRssi": -100, "time": 940}}}
        row = lp.node_rows(info, now=1000)[0]
        self.assertEqual(row["signal"], "+2.0 dB  -100 dBm")
        self.assertNotIn("ago", row["signal"], "the Heard column already says how old it is")
        self.assertEqual(row["signal_tip"], "SNR +2.0 dB  RSSI -100 dBm  1m ago")
        self.assertNotIn("km", row["signal"])
        self.assertEqual(lp.SIGNAL_HEADER, "SNR / RSSI")

    def test_the_compact_cell_is_short_enough_for_its_column(self):
        # the widest likely reading, against the old labelled form that was cut off at the table's real width
        cell = lp.signal_cell(-12.25, -120.0)
        self.assertEqual(cell, "-12.2 dB  -120 dBm")
        self.assertLess(len(cell), len("SNR -12.2 dB  RSSI -120 dBm  59m ago") * 0.6)


class ScrollTests(unittest.TestCase):
    def test_stick_to_bottom(self):
        self.assertTrue(lp.stick_to_bottom(500, 500))            # at the bottom: follow new messages
        self.assertTrue(lp.stick_to_bottom(497, 500, slack=4))   # near enough
        self.assertFalse(lp.stick_to_bottom(200, 500))           # reading older messages: stay put
        self.assertTrue(lp.stick_to_bottom(0, 0))                # nothing to scroll yet
        self.assertTrue(lp.stick_to_bottom(None, 10))

    def test_the_first_fill_shows_the_newest_message(self):
        # 30 messages filled into a fresh view: the bar is still at the top (0) of a long page. It used to stay
        # there, showing messages 1 to 10 and not the newest.
        self.assertEqual(lp.scroll_after_fill(True, 0, 900), "bottom")
        self.assertEqual(lp.scroll_after_fill(True, 300, 900), "bottom", "after the filter changes, too")

    def test_after_the_first_fill_the_reader_keeps_their_place(self):
        self.assertEqual(lp.scroll_after_fill(False, 200, 900), "keep")
        self.assertEqual(lp.scroll_after_fill(False, 898, 900), "bottom")
        self.assertEqual(lp.scroll_after_fill(False, 0, 0), "bottom")

    def test_a_fill_behind_another_tab_or_of_nothing_is_not_the_first_fill(self):
        self.assertFalse(lp.first_fill_done(True, False))
        self.assertFalse(lp.first_fill_done(False, True))
        self.assertTrue(lp.first_fill_done(True, True))

    def test_the_view_uses_the_rule_and_resets_it_when_the_filter_changes(self):
        import inspect
        src = inspect.getsource(lp.build_panel)
        self.assertIn("scroll_after_fill(self.first_fill", src)
        self.assertIn("self.last_sig, self.first_fill = None, True", src)


class RowsSignatureTests(unittest.TestCase):
    INFO = {"1": {"user": {"longName": "Hill"}, "lastHeard": 900, "snr": 2.0},
            "2": {"user": {"longName": "Vale"}, "lastHeard": 800}}

    def test_same_rows_same_signature(self):
        a = lp.rows_signature(lp.node_rows(self.INFO, now=1000))
        b = lp.rows_signature(lp.node_rows(dict(self.INFO), now=1010))
        self.assertEqual(a, b)
        self.assertEqual(lp.rows_signature([]), lp.rows_signature(None))

    def test_a_change_that_is_shown_changes_it(self):
        a = lp.rows_signature(lp.node_rows(self.INFO, now=1000))
        changed = dict(self.INFO, **{"2": {"user": {"longName": "Vale"}, "lastHeard": 800,
                                           "deviceMetrics": {"batteryLevel": 40}}})
        self.assertNotEqual(a, lp.rows_signature(lp.node_rows(changed, now=1000)))
        self.assertNotEqual(a, lp.rows_signature(lp.node_rows(self.INFO, now=1200)))   # an age moved on
        self.assertNotEqual(a, lp.rows_signature(lp.node_rows(self.INFO, "1", now=1000)))


class PointAtTests(unittest.TestCase):
    """The radar's right-click hit-test: the dot nearest a click, using the paint maths
    (cx + x*r, cy - y*r). cx=cy=100, r=80 for a 200x200 plot."""

    PTS = [{"id": "aa", "x": 0.0, "y": 0.0}, {"id": "bb", "x": 0.5, "y": 0.0},
           {"id": "cc", "x": 0.0, "y": -0.5}]

    def test_centre_hits_the_origin_dot(self):
        self.assertEqual(lp.point_at(self.PTS, 100, 100, 100, 100, 80), "aa")

    def test_east_dot_is_to_the_right(self):
        # x=0.5 -> px = 100 + 0.5*80 = 140
        self.assertEqual(lp.point_at(self.PTS, 140, 100, 100, 100, 80), "bb")

    def test_y_axis_is_inverted(self):
        # y=-0.5 -> py = 100 - (-0.5)*80 = 140 (south on screen)
        self.assertEqual(lp.point_at(self.PTS, 100, 140, 100, 100, 80), "cc")

    def test_a_click_in_empty_space_hits_nothing(self):
        self.assertIsNone(lp.point_at(self.PTS, 10, 10, 100, 100, 80))

    def test_no_points_is_none(self):
        self.assertIsNone(lp.point_at([], 100, 100, 100, 100, 80))
        self.assertIsNone(lp.point_at(None, 100, 100, 100, 100, 80))

    def test_reach_is_the_limit(self):
        # the east dot sits at px=140; a click 9 px away is inside reach 10, 11 px away is outside
        self.assertEqual(lp.point_at(self.PTS, 131, 100, 100, 100, 80), "bb")
        self.assertIsNone(lp.point_at([self.PTS[1]], 128, 100, 100, 100, 80, reach=10))

    def test_malformed_point_is_skipped(self):
        self.assertEqual(lp.point_at([{"id": "x"}, {"id": "aa", "x": 0.0, "y": 0.0}],
                                     100, 100, 100, 100, 80), "aa")


class VisibleSubtabTests(unittest.TestCase):
    """Each mesh tick should present only the subtab on screen, not rebuild all three."""

    def test_only_the_subtab_on_screen_is_presented(self):
        for name in lp.SUBTABS:
            self.assertTrue(lp.present_subtab(name, name))
            for other in lp.SUBTABS:
                if other != name:
                    self.assertFalse(lp.present_subtab(other, name))

    def test_an_unknown_current_presents_nothing(self):
        self.assertFalse(lp.present_subtab("radar", "nothing"))

    def test_the_panel_gates_on_the_subtab_shown(self):
        import inspect
        src = inspect.getsource(lp.build_panel)
        # Mesh presents itself only while visible; the fan out presents only the subtab on screen
        self.assertIn("if self.isVisible():", src)
        self.assertIn("present_subtab(", src)
        # switching back to a subtab presents the latest snapshot that was held while it was hidden
        self.assertIn("self.last_fan", src)


class RadarSignatureTests(unittest.TestCase):
    """The radar should recompute its dots but repaint only when what it draws has changed."""

    PTS = [{"name": "Hill", "x": 0.1, "y": 0.2, "stale": False, "inside": True,
            "position_age": "position 2m ago", "position_time": 1000}]

    def test_same_view_same_signature(self):
        a = lp.radar_signature(list(self.PTS), 2.0, 1.0, False)
        b = lp.radar_signature([dict(self.PTS[0])], 2.0, 1.0, False)
        self.assertEqual(a, b)
        self.assertEqual(lp.radar_signature([], 1.0, 1.0, True), lp.radar_signature(None, 1.0, 1.0, True))

    def test_a_change_that_is_drawn_changes_it(self):
        a = lp.radar_signature(self.PTS, 2.0, 1.0, False)
        moved = [dict(self.PTS[0], x=0.4)]
        self.assertNotEqual(a, lp.radar_signature(moved, 2.0, 1.0, False))        # a dot moved
        self.assertNotEqual(a, lp.radar_signature(self.PTS, 3.0, 1.0, False))     # the plot edge changed
        self.assertNotEqual(a, lp.radar_signature(self.PTS, 2.0, 2.0, False))     # the ring changed
        self.assertNotEqual(a, lp.radar_signature(self.PTS, 2.0, 1.0, True))      # waiting for our position
        went_stale = [dict(self.PTS[0], stale=True)]
        self.assertNotEqual(a, lp.radar_signature(went_stale, 2.0, 1.0, False))


class FeedTextTests(unittest.TestCase):
    """The Activity feed is built once and compared, so it is replaced only when its text changes."""

    ACTS = [{"time": "10:00", "channel": 0, "from": "Hill", "summary": "hello"},
            {"time": "10:01", "channel": 0, "from": "Vale", "summary": "there", "sent": True}]

    def test_newest_first(self):
        text = lp.activity_feed_text(self.ACTS)
        lines = text.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("there", lines[0])
        self.assertIn("hello", lines[1])

    def test_same_activities_same_text(self):
        self.assertEqual(lp.activity_feed_text(self.ACTS), lp.activity_feed_text([dict(a) for a in self.ACTS]))
        self.assertEqual(lp.activity_feed_text([]), "")
        self.assertEqual(lp.activity_feed_text(None), "")

    def test_the_limit_keeps_the_newest(self):
        many = [{"time": f"10:{n:02d}", "channel": 0, "from": "x", "summary": str(n)} for n in range(60)]
        text = lp.activity_feed_text(many, limit=40)
        self.assertEqual(len(text.splitlines()), 40)
        self.assertIn("59", text.splitlines()[0])        # newest kept, at the top
        self.assertNotIn("summary", text)


if __name__ == "__main__":
    unittest.main()


class BubbleTests(unittest.TestCase):
    def test_bubble_layout_uses_live_tokens_and_opposite_alignment(self):
        from ops_gui import style
        for mode in ("dark", "light"):
            tokens = style.TOKENS[mode]
            incoming = lp.bubble_layout(False, tokens)
            outgoing = lp.bubble_layout(True, tokens)
            self.assertEqual(incoming, ("left", 76, tokens["row"], tokens["accent2"]))
            self.assertEqual(outgoing, ("right", 76, tokens["tab_hover"], tokens["toast_info"]))
            changed = dict(tokens, toast_info="#123456")
            self.assertEqual(lp.bubble_layout(True, changed)[3], "#123456")

    def test_bubble_contains_safe_text_metadata_and_delivery(self):
        from ops_gui import style
        row = lp.message_rows([{"kind": "checkin", "sent": True, "summary": "<hello>\n& goodbye",
                                "channel": 2, "time": "12:34", "to_id": "^all"}])[0]
        markup = lp.message_bubble_html(row, {}, style.TOKENS["dark"])
        for expected in ('align="right"', 'width="76%"', "Me", "12:34", "ch2", "checked in",
                         "to everyone on the channel", row["state"], "&lt;hello&gt;<br>&amp; goodbye"):
            self.assertIn(expected, markup)
        self.assertNotIn("<hello>", markup)

    def test_received_bubble_preserves_sender_and_direct_destination(self):
        from ops_gui import style
        row = lp.message_rows([{"kind": "text", "from": "Hill & Moor", "summary": "Hello",
                                "channel": "mc:public", "time": "10:20", "to_id": "!00000001"}])[0]
        markup = lp.message_bubble_html(row, {"self_id": "!00000001"}, style.TOKENS["light"])
        self.assertIn('align="left"', markup)
        self.assertIn("Hill &amp; Moor", markup)
        self.assertIn("direct to this radio", markup)
        self.assertIn("chmc:public", markup)
