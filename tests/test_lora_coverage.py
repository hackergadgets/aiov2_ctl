"""Pure logic inside ops_agent/lora.py that the GUI would otherwise hide (#298, #299).

No radio and no Meshtastic library: a plain LoRa() is built and its state is seeded by hand. The persist callback
is left None, so nothing is written to disk.

Covers:
  - cycle_active_channel(): empty activity, wraparound, follow/lock transitions, and a selected channel that has
    dropped out of the active set (the .index() exception risk called out in #298).
  - format_checkin_message() / _parse_checkin_text() round trips and the awkward inputs.
  - _handle_packet() with absent, null or odd decoded data, and a good packet right after a bad one.
  - update_proximity(): first sighting suppressed, entering and leaving the ring, the exact radius boundary.
  - stale_nodes(): seconds vs milliseconds, fallback timestamps, future readings and ordering.
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import lora  # noqa: E402


def _active(engine, *channels, now=None):
    """Seed channel_activity so the given channels are 'active', most recent first in the order listed."""
    now = time.time() if now is None else now
    engine.channel_activity = {}
    for position, channel in enumerate(channels):
        engine.channel_activity[channel] = {
            "count": len(channels) - position,          # earlier in the list => higher count, so order is stable
            "rx_count": len(channels) - position,
            "tx_count": 0,
            "last_seen": now - position,                # earlier in the list => more recent
        }


class CycleActiveChannel(unittest.TestCase):
    def test_no_activity_returns_none_and_changes_nothing(self):
        engine = lora.LoRa()
        engine.selected_channel = 3
        self.assertIsNone(engine.cycle_active_channel(1))
        self.assertEqual(engine.selected_channel, 3)

    def test_a_step_moves_to_the_next_active_channel(self):
        engine = lora.LoRa()
        _active(engine, 0, 1, 2)
        engine.selected_channel = 0
        self.assertEqual([i["channel"] for i in engine._active_channels_locked()], [0, 1, 2])
        self.assertEqual(engine.cycle_active_channel(1), 1)
        self.assertEqual(engine.cycle_active_channel(1), 2)

    def test_stepping_past_the_end_wraps_around(self):
        engine = lora.LoRa()
        _active(engine, 0, 1, 2)
        engine.selected_channel = 2
        self.assertEqual(engine.cycle_active_channel(1), 0)       # 2 -> wrap -> 0
        engine.selected_channel = 0
        self.assertEqual(engine.cycle_active_channel(-1), 2)      # 0 -> wrap back -> 2

    def test_cycling_takes_follow_off_by_locking_the_channel(self):
        engine = lora.LoRa()
        _active(engine, 0, 1, 2)
        engine.auto_follow_channel = True
        engine.channel_locked = False
        engine.cycle_active_channel(1)
        # a deliberate press stops Follow swapping the channel out from under the person
        self.assertTrue(engine.channel_locked)

    def test_a_selected_channel_outside_the_active_set_does_not_raise(self):
        # #298: cycle_active_channel used to call channels.index(current) on a channel that is deliberately
        # allowed to be outside the active set, raising ValueError. A press must step into the set instead.
        engine = lora.LoRa()
        _active(engine, 0, 1)
        engine.selected_channel = 5                               # chosen once, now off the air
        engine.auto_follow_channel = False
        engine.channel_locked = False
        selected = engine.cycle_active_channel(1)
        self.assertIn(selected, (0, 1))
        self.assertEqual(engine.selected_channel, selected)
        engine.selected_channel = 5
        self.assertIn(engine.cycle_active_channel(-1), (0, 1))


class CheckinRoundTrip(unittest.TestCase):
    def setUp(self):
        self.engine = lora.LoRa()

    def test_a_formatted_check_in_parses_back_to_the_same_fix(self):
        text = self.engine.format_checkin_message({"lat": 51.50123, "lon": -0.12077, "alt": 42.4}, note="all good")
        self.assertEqual(text, "CHECKIN lat=51.50123 lon=-0.12077 alt=42 note=all_good")
        parsed = self.engine._parse_checkin_text(text)
        self.assertAlmostEqual(parsed["lat"], 51.50123)
        self.assertAlmostEqual(parsed["lon"], -0.12077)
        self.assertAlmostEqual(parsed["alt"], 42.0)
        self.assertEqual(parsed["note"], "all good")

    def test_coordinates_are_rounded_to_five_places(self):
        text = self.engine.format_checkin_message({"lat": 51.123456789, "lon": -0.987654321})
        self.assertEqual(text, "CHECKIN lat=51.12346 lon=-0.98765")

    def test_altitude_is_optional(self):
        text = self.engine.format_checkin_message({"lat": 1.0, "lon": 2.0})
        self.assertNotIn("alt=", text)
        self.assertNotIn("note=", text)

    def test_a_blank_note_is_left_out(self):
        text = self.engine.format_checkin_message({"lat": 1.0, "lon": 2.0}, note="   ")
        self.assertEqual(text, "CHECKIN lat=1.00000 lon=2.00000")

    def test_no_coordinates_means_no_message(self):
        self.assertIsNone(self.engine.format_checkin_message({"lon": 2.0}))
        self.assertIsNone(self.engine.format_checkin_message({"lat": 1.0}))
        self.assertIsNone(self.engine.format_checkin_message({"lat": None, "lon": 2.0}))
        self.assertIsNone(self.engine.format_checkin_message("not a dict"))

    def test_parsing_needs_the_prefix_and_both_coordinates(self):
        self.assertIsNone(self.engine._parse_checkin_text("hello there"))
        self.assertIsNone(self.engine._parse_checkin_text("CHECKIN lat=1"))     # no lon
        self.assertIsNone(self.engine._parse_checkin_text("CHECKIN note=hi"))
        self.assertIsNone(self.engine._parse_checkin_text(None))
        self.assertIsNone(self.engine._parse_checkin_text(42))

    def test_surrounding_whitespace_is_ignored(self):
        parsed = self.engine._parse_checkin_text("   CHECKIN lat=1.0 lon=2.0   ")
        self.assertEqual((parsed["lat"], parsed["lon"]), (1.0, 2.0))

    def test_a_bad_numeric_coordinate_drops_the_whole_check_in(self):
        self.assertIsNone(self.engine._parse_checkin_text("CHECKIN lat=abc lon=2.0"))
        self.assertIsNone(self.engine._parse_checkin_text("CHECKIN lat=1.0 lon=xyz"))

    def test_a_bad_altitude_is_kept_as_written_not_dropped(self):
        parsed = self.engine._parse_checkin_text("CHECKIN lat=1.0 lon=2.0 alt=high")
        self.assertEqual(parsed["alt"], "high")       # kept raw so nothing is silently lost

    def test_loose_words_become_the_note(self):
        parsed = self.engine._parse_checkin_text("CHECKIN lat=1.0 lon=2.0 at the gate")
        self.assertEqual(parsed["note"], "at the gate")


class HandlePacket(unittest.TestCase):
    def setUp(self):
        self.engine = lora.LoRa()

    def test_a_packet_with_no_decoded_section_is_handled_quietly(self):
        before = len(self.engine.activities)
        self.engine._handle_packet({"fromId": "!0000beef", "channel": 0})
        self.assertEqual(len(self.engine.activities), before + 1)       # recorded as a plain event, no crash

    def test_null_or_non_dict_decoded_is_swallowed_not_raised(self):
        # A null or wrongly-typed `decoded` is caught by _handle_packet's guard: the reader thread survives and
        # the packet is simply dropped rather than taking anything down.
        for bad in (None, "text-not-a-dict", 7):
            self.engine._handle_packet({"fromId": "!0000beef", "channel": 0, "decoded": bad})
        self.assertEqual(self.engine.activities, [])
        self.assertIsNone(self.engine.last_rx_time)

    def test_a_packet_that_is_not_a_dict_is_swallowed(self):
        # _handle_packet guards everything in a try/except; a non-dict must not take the reader thread down.
        for bad in (None, "nonsense", 7, ["not", "a", "packet"]):
            self.engine._handle_packet(bad)
        self.assertEqual(self.engine.activities, [])

    def test_odd_field_types_do_not_raise(self):
        self.engine._handle_packet({"fromId": 1234, "channel": "not-a-number",
                                    "decoded": {"portnum": None, "text": 99}})
        # channel coerces to 0, the numeric "text" is ignored as a message body
        self.assertTrue(self.engine.activities)
        self.assertEqual(self.engine.activities[-1]["channel"], 0)

    def test_a_good_text_packet_right_after_a_bad_one_is_still_recorded(self):
        self.engine._handle_packet(None)                                 # bad: nothing recorded
        self.engine._handle_packet({"fromId": "!0000beef", "channel": 0,
                                    "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "hello"}})
        self.assertEqual([m["text"] for m in self.engine.messages], ["hello"])
        self.assertEqual(self.engine.activities[-1]["kind"], "text")


class Proximity(unittest.TestCase):
    def setUp(self):
        self.engine = lora.LoRa()
        self.engine.proximity_radius_km = 1.0
        self.here = {"lat": 51.5, "lon": -0.1}
        self.engine.node_info = {"!a": {"position": {"latitude": 51.5, "longitude": -0.1}}}

    def _distance(self, km):
        return lambda *a: km

    def test_the_first_sighting_is_recorded_but_raises_no_alert(self):
        self.engine.update_proximity(self.here, self._distance(0.2))      # inside, but first time seen
        self.assertEqual(self.engine.recent_alerts, [])
        self.assertEqual(self.engine.proximity_state, {"!a": True})

    def test_entering_the_ring_raises_one_alert(self):
        self.engine.update_proximity(self.here, self._distance(2.0))      # first sighting: outside
        self.engine.update_proximity(self.here, self._distance(0.5))      # now inside
        self.assertEqual(len(self.engine.recent_alerts), 1)
        self.assertIn("entered", self.engine.recent_alerts[-1]["message"])

    def test_leaving_the_ring_raises_one_alert(self):
        self.engine.update_proximity(self.here, self._distance(0.5))      # first sighting: inside
        self.engine.update_proximity(self.here, self._distance(2.0))      # now outside
        self.assertEqual(len(self.engine.recent_alerts), 1)
        self.assertIn("left", self.engine.recent_alerts[-1]["message"])

    def test_staying_put_raises_nothing_more(self):
        for km in (2.0, 0.5, 0.4, 0.3):           # one crossing in, then no further change
            self.engine.update_proximity(self.here, self._distance(km))
        self.assertEqual(len(self.engine.recent_alerts), 1)

    def test_the_radius_boundary_counts_as_inside(self):
        self.engine.update_proximity(self.here, self._distance(5.0))      # first sighting: outside
        self.engine.update_proximity(self.here, self._distance(1.0))      # exactly on the ring
        self.assertEqual(len(self.engine.recent_alerts), 1)
        self.assertIn("entered", self.engine.recent_alerts[-1]["message"])


class StaleNodes(unittest.TestCase):
    def setUp(self):
        self.engine = lora.LoRa()
        self.now = time.time()

    def test_seconds_and_millisecond_timestamps_are_both_understood(self):
        self.engine.node_info = {
            "!sec": {"lastHeard": self.now - 3600},                        # an hour ago, in seconds
            "!ms": {"lastHeard": (self.now - 3600) * 1000},                # the same, in milliseconds
            "!fresh": {"lastHeard": self.now - 10},                        # just heard
        }
        stale = dict(self.engine.stale_nodes(stale_after_seconds=900))
        self.assertIn("!sec", stale)
        self.assertIn("!ms", stale)
        self.assertNotIn("!fresh", stale)
        self.assertAlmostEqual(stale["!sec"], stale["!ms"], delta=2.0)     # read the same age either way

    def test_the_position_time_is_the_fallback_when_lastheard_is_missing(self):
        self.engine.node_info = {"!p": {"position": {"time": self.now - 2000}}}
        self.assertEqual([n for n, _ in self.engine.stale_nodes()], ["!p"])

    def test_a_node_with_no_timestamp_at_all_is_skipped(self):
        self.engine.node_info = {"!q": {"user": {"longName": "Quiet"}}, "!bad": "not a dict",
                                 "!nan": {"lastHeard": "soon"}}
        self.assertEqual(self.engine.stale_nodes(), [])

    def test_a_future_reading_is_not_stale(self):
        self.engine.node_info = {"!future": {"lastHeard": self.now + 500}}
        self.assertEqual(self.engine.stale_nodes(stale_after_seconds=1), [])

    def test_the_stalest_node_comes_first(self):
        self.engine.node_info = {
            "!old": {"lastHeard": self.now - 5000},
            "!older": {"lastHeard": self.now - 9000},
            "!recent-stale": {"lastHeard": self.now - 1000},
        }
        order = [n for n, _ in self.engine.stale_nodes(stale_after_seconds=900)]
        self.assertEqual(order, ["!older", "!old", "!recent-stale"])


if __name__ == "__main__":
    unittest.main()
