"""The remembered-stations store (#279): remember/merge, the cap that keeps favourites, filtering, sorting,
rename, note, favourite and the undoable removal, and the whole-or-nothing file round trip. No Qt, no
dongle; sweep batches are tested against the same store."""
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import sdr_stations as ss


class Remember(unittest.TestCase):
    def test_a_fresh_frequency_is_added(self):
        stations, entry = ss.remember([], 98.8, name="Radio 1", modulation="WFM", band="FM BC", when=10)
        self.assertEqual(len(stations), 1)
        self.assertEqual(entry["mhz"], 98.8)
        self.assertEqual(entry["name"], "Radio 1")
        self.assertEqual(entry["count"], 1)
        self.assertFalse(entry["favourite"])

    def test_a_near_frequency_folds_into_the_one_already_there(self):
        stations, _ = ss.remember([], 99.812, modulation="WFM", when=10)
        stations, entry = ss.remember(stations, 99.8123, modulation="WFM", when=11)
        self.assertEqual(len(stations), 1)
        self.assertEqual(entry["count"], 2)
        self.assertEqual(entry["mhz"], 99.8123)      # newest reading wins for the frequency
        self.assertEqual(entry["heard"], 11)

    def test_a_merge_keeps_the_name_the_user_set(self):
        stations, _ = ss.remember([], 90.0, name="My name", when=10)
        stations, entry = ss.remember(stations, 90.0, name="auto", when=11)
        self.assertEqual(entry["name"], "My name")

    def test_a_far_frequency_is_its_own_station(self):
        stations, _ = ss.remember([], 90.0, when=10)
        stations, _ = ss.remember(stations, 95.0, when=11)
        self.assertEqual(len(stations), 2)


class Organise(unittest.TestCase):
    def setUp(self):
        s, self.a = ss.remember([], 90.0, name="A", when=10)
        s, self.b = ss.remember(s, 95.0, name="B", when=20)
        self.stations = s

    def test_rename_trims_and_collapses_space(self):
        out = ss.rename(self.stations, self.a["id"], "  New   Name ")
        self.assertEqual(ss.find(out, self.a["id"])["name"], "New Name")

    def test_note_is_kept(self):
        out = ss.set_note(self.stations, self.a["id"], "heard at dusk")
        self.assertEqual(ss.find(out, self.a["id"])["note"], "heard at dusk")

    def test_favourite_toggles(self):
        out = ss.toggle_favourite(self.stations, self.a["id"])
        self.assertTrue(ss.find(out, self.a["id"])["favourite"])
        out = ss.toggle_favourite(out, self.a["id"])
        self.assertFalse(ss.find(out, self.a["id"])["favourite"])

    def test_remove_then_restore_puts_it_back_where_it_was(self):
        out, undo = ss.remove(self.stations, self.a["id"])
        self.assertEqual(len(out), 1)
        self.assertEqual(undo[0], 0)
        back = ss.restore(out, undo)
        self.assertEqual([e["id"] for e in back], [self.a["id"], self.b["id"]])

    def test_remove_an_unknown_id_changes_nothing(self):
        out, undo = ss.remove(self.stations, "nope")
        self.assertIsNone(undo)
        self.assertEqual(len(out), 2)

    def test_restore_is_a_no_op_when_already_present(self):
        again = ss.restore(self.stations, (0, self.a))
        self.assertEqual(len(again), 2)


class FilterSort(unittest.TestCase):
    def setUp(self):
        s, self.a = ss.remember([], 90.0, name="Jazz FM", band="FM BC", when=10)
        s, self.b = ss.remember(s, 95.0, name="Talk", band="FM BC", when=30)
        s, self.c = ss.remember(s, 145.5, name="Repeater", band="2m Ham", when=20)
        self.stations = ss.set_favourite(s, self.c["id"], True)

    def test_filter_matches_any_field(self):
        self.assertEqual([e["name"] for e in ss.filter_stations(self.stations, "jazz")], ["Jazz FM"])
        self.assertEqual(len(ss.filter_stations(self.stations, "fm bc")), 2)
        self.assertEqual([e["name"] for e in ss.filter_stations(self.stations, "145")], ["Repeater"])

    def test_favourites_only(self):
        self.assertEqual([e["name"] for e in ss.filter_stations(self.stations, "", True)], ["Repeater"])

    def test_sort_puts_favourites_first_then_by_frequency(self):
        order = [e["name"] for e in ss.sort_stations(self.stations)]
        self.assertEqual(order[0], "Repeater")                   # the favourite leads
        self.assertEqual(order[1:], ["Jazz FM", "Talk"])         # then ascending frequency

    def test_sort_by_heard_is_newest_first(self):
        order = [e["name"] for e in ss.sort_stations(self.stations, by="heard")]
        self.assertEqual(order[0], "Repeater")                   # favourite still first
        self.assertEqual(order[1:], ["Talk", "Jazz FM"])         # then newest heard


class Cap(unittest.TestCase):
    def test_trim_keeps_favourites_and_the_newest_rest(self):
        stations = []
        for i in range(10):
            stations, entry = ss.remember(stations, 90.0 + i, when=i)
        stations = ss.set_favourite(stations, stations[0]["id"], True)   # oldest, but a favourite
        kept = ss.trim(stations, cap=3)
        self.assertEqual(len(kept), 3)
        ids = {e["id"] for e in kept}
        self.assertIn(stations[0]["id"], ids)                    # favourite survives despite being oldest
        self.assertIn(stations[9]["id"], ids)                    # newest survives
        self.assertNotIn(stations[1]["id"], ids)                 # an old non-favourite is dropped

    def test_trim_keeps_all_favourites_even_past_the_cap(self):
        stations = []
        for i in range(5):
            stations, _ = ss.remember(stations, 90.0 + i, when=i)
        for e in stations:
            e["favourite"] = True
        self.assertEqual(len(ss.trim(stations, cap=2)), 5)

    def test_surviving_rows_keep_their_order(self):
        stations = []
        for i in range(5):
            stations, _ = ss.remember(stations, 90.0 + i, when=i)
        kept = ss.trim(stations, cap=3)
        self.assertEqual([e["mhz"] for e in kept], sorted(e["mhz"] for e in kept))


class FileRoundTrip(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="sdr-stations-")
        self.path = os.path.join(self.dir, "sdr_stations.json")

    def test_missing_file_reads_as_empty(self):
        self.assertEqual(ss.load(self.path), [])

    def test_damaged_file_reads_as_empty(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{ this is not json")
        self.assertEqual(ss.load(self.path), [])

    def test_save_then_load_keeps_the_fields(self):
        stations, entry = ss.remember([], 98.8, name="Radio 1", modulation="WFM", band="FM BC", when=10)
        stations = ss.set_note(stations, entry["id"], "clear")
        stations = ss.toggle_favourite(stations, entry["id"])
        self.assertTrue(ss.save(stations, self.path))
        loaded = ss.load(self.path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["name"], "Radio 1")
        self.assertEqual(loaded[0]["note"], "clear")
        self.assertTrue(loaded[0]["favourite"])
        self.assertEqual(loaded[0]["mhz"], 98.8)

    def test_save_is_private(self):
        ss.remember([], 98.8, when=10)
        ss.save([{"mhz": 98.8}], self.path)
        self.assertEqual(os.stat(self.path).st_mode & 0o077, 0)   # owner only

    def test_save_leaves_no_temp_file(self):
        ss.save([{"mhz": 98.8}], self.path)
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_load_tolerates_a_dict_wrapper_and_bad_rows(self):
        payload = {"version": 1, "stations": [{"mhz": 90.0}, {"mhz": "bad"}, {"no": "mhz"}, "junk"]}
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        loaded = ss.load(self.path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["mhz"], 90.0)

    def test_duplicate_ids_are_dropped_on_load(self):
        rows = [{"id": "x", "mhz": 90.0}, {"id": "x", "mhz": 91.0}]
        self.assertEqual(len(ss.coerce(rows)), 1)


class Labels(unittest.TestCase):
    def test_station_label_marks_a_favourite_and_names_the_unnamed(self):
        _, entry = ss.remember([], 90.0, when=10)
        self.assertIn("(unnamed)", ss.station_label(entry))
        entry["favourite"] = True
        self.assertTrue(ss.station_label(entry).startswith("★"))

    def test_age_text_buckets(self):
        self.assertEqual(ss.age_text(1000, 1000 + 30), "30s")
        self.assertEqual(ss.age_text(1000, 1000 + 120), "2m")
        self.assertEqual(ss.age_text(1000, 1000 + 7200), "2h")
        self.assertEqual(ss.age_text(1000, 1000 + 180000), "2d")
        self.assertEqual(ss.age_text(0), "")


class SweepImportTests(unittest.TestCase):
    def test_batched_hits_preserve_manual_metadata_and_update_newest_facts(self):
        stations, row = ss.remember([], 99.7, name="Local FM", modulation="AM", when=10)

        row.update(note="My note", favourite=True)
        merged = ss.remember_sweep(stations, {99.7: (20, 2), 101.5: (21, 1)})
        self.assertEqual(merged[0]["id"], row["id"])
        self.assertEqual((merged[0]["name"], merged[0]["note"], merged[0]["favourite"]), ("Local FM", "My note", True))
        self.assertEqual((merged[0]["modulation"], merged[0]["band"], merged[0]["heard"], merged[0]["count"]),
                         ("WFM", "FM BC", 20, 3))
        delayed = ss.remember_sweep(merged, {99.7: (15, 1)})
        self.assertEqual((delayed[0]["heard"], delayed[0]["count"]), (20, 4))
        self.assertEqual(delayed[1]["mhz"], 101.5)

    def test_batch_keeps_newest_stations_and_protected_favourites(self):
        stations, favourite = ss.remember([], 90, name="Keep", when=1)
        favourite["favourite"] = True
        hits = {round(87.5 + i / 10, 1): (i + 2, 1) for i in range(206)}
        result = ss.remember_sweep(stations, hits)
        self.assertEqual(len(result), ss.CAP)
        self.assertIn("Keep", [row["name"] for row in result])
        self.assertIn(108, [row["mhz"] for row in result])
        self.assertNotIn(87.5, [row["mhz"] for row in result])


class RangeScanTests(unittest.TestCase):
    def test_rejected_ranges_leave_existing_tuning_alone(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        from ops_gui.sdr_panel import Seeker

        engine = SimpleNamespace(tune_limits=lambda: (24, 1700), modulations=["AM"],
                                 request_tune=Mock())
        panel = SimpleNamespace(sdr=engine, bias_busy=False, seeker=Seeker(),
                                halt=Mock(), set_mode=Mock())
        group = {"kind": "range", "name": "Test", "start": 118000000,
                 "stop": 118050000, "step": 25000, "m": "am"}
        for rejected, message in ((dict(group, start=1000000), "tuning limits"),
                                  (dict(group, m="raw"), "does not support"),
                                  ({"kind": "list", "items": []}, "range group")):
            ok, reason = ss.start_range_scan(panel, rejected)
            self.assertFalse(ok)
            self.assertIn(message, reason)
        panel.bias_busy = True
        self.assertFalse(ss.start_range_scan(panel, group)[0])
        panel.halt.assert_not_called()
        panel.set_mode.assert_not_called()
        engine.request_tune.assert_not_called()
        self.assertFalse(panel.seeker.active)


if __name__ == "__main__":
    unittest.main()
