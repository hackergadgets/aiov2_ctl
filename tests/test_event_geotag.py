import csv
import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ops_gui import everything, position, sense


class EventGeotagTests(unittest.TestCase):
    def test_only_fresh_valid_fixes_can_stamp_an_event(self):
        win = SimpleNamespace(snap={"rails": {"GPS": "on"}})
        with patch.object(position, "current", return_value={"mode": 3, "lat": 52.1234567, "lon": -1}) as read:
            self.assertEqual(position.event_coordinates(win, 10, 11), {"lat": 52.123457, "lon": -1})
            self.assertEqual(position.event_coordinates(win, 10, 30), {})
            read.assert_called_once()
            for fix in (None, {"mode": 1, "lat": 52, "lon": -1}, {"mode": 3, "lat": 91, "lon": -1},
                        {"mode": 3, "lat": 52, "lon": float("nan")},
                        {"mode": 3, "lat": 52, "lon": -1, "time": "1970-01-01T00:01:00Z"}):
                read.return_value = fix
                self.assertEqual(position.event_coordinates(win, 10, 11), {})

    def test_rail_off_does_not_ask_gps(self):
        win = SimpleNamespace(snap={"rails": {"GPS": "off"}})
        with patch.object(position, "shared") as shared:
            self.assertEqual(position.event_coordinates(win, 10, 11), {})
            shared.assert_not_called()

    def test_recordings_and_csv_keep_blank_fields_without_coordinates(self):
        row = sense.sense_record_line(10, "steady", 0, {"one": -52}, ["movement_end"], {})
        self.assertTrue(row.endswith(",movement_end,,"))
        row = sense.sense_record_line(10, "steady", 0, {"one": -52}, ["movement_end"], {"lat": 52, "lon": -1})
        self.assertTrue(row.endswith(",movement_end,52,-1"))
        event = everything.event(10, "network", "New network")
        session = everything.Session()
        session.add({**event, "lat": 52, "lon": -1})
        session.add(event)
        rows = list(csv.reader(io.StringIO(everything.csv_text(session))))
        self.assertEqual([row[2:4] for row in rows[-2:]], [["52", "-1"], ["", ""]])
        self.assertNotIn("lat", everything.clean_record({**event, "lat": 91, "lon": -1}))
