from pathlib import Path
"""Durable saves (#326-#329): captures are bounded and keep a little disk in reserve; damaged records are
salvaged and a torn append tail is repaired; exported location evidence stays honest; and exports are staged in
full before they appear under their final name. These exercise the pure helpers, with a few small file-backed
checks of the writers that use them."""
import os
import stat
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiov2_ctl  # noqa: E402
from ops_gui import bt_memory, everything as ev, fieldlog as fl, gps_panel as gp, gps_track as gt, survey as sv  # noqa: E402

T0 = 1795000000.0


# ---- #326: bound stored captures and keep a bit of disk in reserve

class BudgetTests(unittest.TestCase):
    """within_budget / capture_room decide whether another write still fits, so saving can stop cleanly."""

    def test_room_while_under_the_cap_and_above_the_reserve(self):
        self.assertTrue(fl.within_budget(used=100, add=50, free=10_000, cap=1_000, reserve=1_000))
        self.assertTrue(aiov2_ctl.capture_room(written=100, add=50, free=10_000, cap=1_000, reserve=1_000))

    def test_the_byte_cap_stops_a_write_that_would_cross_it(self):
        self.assertFalse(fl.within_budget(used=960, add=50, free=10_000, cap=1_000, reserve=0))
        self.assertTrue(fl.within_budget(used=950, add=50, free=10_000, cap=1_000, reserve=0))   # exactly fits

    def test_the_free_space_reserve_stops_a_write_that_would_dip_below_it(self):
        self.assertFalse(fl.within_budget(used=0, add=200, free=1_000, cap=None, reserve=900))
        self.assertTrue(fl.within_budget(used=0, add=100, free=1_000, cap=None, reserve=900))

    def test_unknown_free_space_checks_only_the_cap(self):
        self.assertTrue(fl.within_budget(used=0, add=100, free=None, cap=1_000, reserve=10 ** 12))

    def test_no_cap_and_no_reserve_always_has_room(self):
        self.assertTrue(fl.within_budget(used=10 ** 9, add=10 ** 9, free=None, cap=None, reserve=0))
        self.assertTrue(aiov2_ctl.capture_room(written=0, add=10 ** 9, free=None, cap=None, reserve=0))


class RetentionTests(unittest.TestCase):
    """retention_plan clears ordinary logs past the window but never a bookmark, a recovery file or a kept one."""

    def names(self, now, keep_days, extra=(), kept=()):
        old = now - 40 * 86400
        recent = now - 1 * 86400
        made = lambda ts, suffix="": time.strftime("session-%Y%m%d-%H%M%S", time.localtime(ts)) + suffix + ".jsonl"
        paths = [made(old), made(recent),
                 made(old, "-bookmark"), made(old, "-recovery"),
                 time.strftime("field-%Y%m%d.jsonl", time.localtime(old)),
                 time.strftime("session-%Y%m%d-%H%M%S.csv", time.localtime(old)),
                 "something-else.txt"] + list(extra)
        return paths, ev.retention_plan(paths, keep_days, now, kept)

    def test_only_old_ordinary_logs_are_cleared(self):
        now = T0
        paths, plan = self.names(now, keep_days=30)
        self.assertIn(paths[0], plan)                       # an old session
        self.assertIn(paths[4], plan)                       # an old field log
        self.assertIn(paths[5], plan)                       # an old CSV exported from a session
        self.assertNotIn(paths[1], plan)                    # a recent session stays
        self.assertNotIn(paths[2], plan)                    # a bookmark is kept
        self.assertNotIn(paths[3], plan)                    # a recovery file is kept
        self.assertNotIn(paths[6], plan)                    # a name we do not know is left alone

    def test_a_file_the_user_kept_is_never_cleared(self):
        now = T0
        paths, plan = self.names(now, keep_days=30, kept=None)
        keep_this = paths[0]
        self.assertNotIn(keep_this, ev.retention_plan(paths, 30, now, kept=[keep_this]))

    def test_retention_ignores_unrelated_suffixes_and_kept_names(self):
        stem = time.strftime("session-%Y%m%d-%H%M%S", time.localtime(T0 - 40 * 86400))
        preserved = [stem + suffix for suffix in (".jsonl.bak", ".txt", "-notes.csv", ".jsonl\n", ".gpx")]
        ordinary = [stem + ".geojson", stem + ".csv"]
        paths = [os.path.join("logs", name) for name in preserved + ordinary]
        self.assertEqual(ev.retention_plan(paths, 30, T0, kept=[stem + ".gpx"]), paths[-2:])

    def test_retention_leaves_symbolic_links_alone(self):
        with tempfile.TemporaryDirectory() as d:
            old = time.localtime(T0 - 40 * 86400)
            target = os.path.join(d, "notes")
            open(target, "w").close()
            link = os.path.join(d, time.strftime("session-%Y%m%d-%H%M%S.jsonl", old))
            os.symlink(target, link)
            self.assertEqual(ev.apply_retention(directory=d, keep_days=30, now=T0), [])
            self.assertTrue(os.path.islink(link))

    def test_retention_off_keeps_everything(self):
        now = T0
        paths, _ = self.names(now, keep_days=30)
        self.assertEqual(ev.retention_plan(paths, 0, now), [])
        self.assertEqual(ev.retention_plan(paths, -5, now), [])
        self.assertEqual(ev.retention_plan(paths, "nonsense", now), [])

    def test_apply_retention_deletes_only_the_old_ordinary_logs(self):
        with tempfile.TemporaryDirectory() as d:
            old = T0 - 40 * 86400
            session = os.path.join(d, time.strftime("session-%Y%m%d-%H%M%S.jsonl", time.localtime(old)))
            book = os.path.join(d, time.strftime("session-%Y%m%d-%H%M%S-bookmark.jsonl", time.localtime(old)))
            for p in (session, book):
                open(p, "w").close()
            removed = ev.apply_retention(directory=d, keep_days=30, now=T0)
            self.assertEqual(removed, [session])
            self.assertFalse(os.path.exists(session))
            self.assertTrue(os.path.exists(book))           # a bookmark is kept whatever its age


class StorageTotalsTests(unittest.TestCase):
    def test_totals_split_kept_from_ordinary(self):
        entries = [("session-20270101-000000.jsonl", 100), ("session-20270101-000000-bookmark.jsonl", 30),
                   ("field-20270101.jsonl", 70)]
        t = ev.storage_totals(entries)
        self.assertEqual((t["files"], t["bytes"]), (3, 200))
        self.assertEqual((t["kept_bytes"], t["ordinary_bytes"]), (30, 170))

    def test_a_kept_name_counts_as_kept(self):
        entries = [("a.jsonl", 10), ("b.jsonl", 20)]
        self.assertEqual(ev.storage_totals(entries, kept=["a.jsonl"])["kept_bytes"], 10)


class SessionBudgetTests(unittest.TestCase):
    """The session writer stops cleanly on the capture-area budget, keeping the lines already written."""

    def sample(self, at):
        return {"k": "sample", "t": ev.stamp(T0 + at), "ts": T0 + at, "wifi": {"n": at, "pad": "x" * 40}}

    def test_a_full_capture_area_stops_the_writer_and_keeps_what_was_written(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "already-here.bin"), "wb") as f:
                f.write(b"x" * 4000)                         # other captures already near the budget
            w = ev.Writer(now=T0, directory=d, dir_cap=4200, reserve=0)
            kept_mem = 0
            for i in range(60):
                w.write(self.sample(i))
                kept_mem += 1
            w.close()
            self.assertTrue(w.full)
            self.assertIn("low on storage", w.problem)
            self.assertGreater(w.kept["sample"], 0)         # the early readings reached the file
            self.assertLess(w.kept["sample"], kept_mem)      # and the later ones were turned away, not lost silently
            back = ev.load(w.path)                           # what did reach disk still reads back cleanly
            self.assertEqual(len(back.samples), w.kept["sample"])


class PcapCapTests(unittest.TestCase):
    def test_the_capture_stops_at_its_byte_cap_and_stays_valid(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "survey.pcap")
            # A minimal radiotap + 802.11 beacon frame the writer will keep.
            radiotap = bytes([0, 0, 8, 0, 0, 0, 0, 0])
            beacon = bytes([0x80, 0]) + bytes(32)
            frame = radiotap + beacon
            w = aiov2_ctl.PcapWriter(path, cap=len(aiov2_ctl.struct.pack("<IHHiIII", 0, 0, 0, 0, 0, 0, 0)) + 200,
                                     reserve=0)
            wrote = 0
            for _ in range(50):
                if w.write(frame, T0):
                    wrote += 1
            w.close()
            self.assertTrue(w.full)
            self.assertGreater(wrote, 0)
            self.assertLessEqual(os.path.getsize(path), 400)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)


# ---- #327: salvage damaged records and repair a torn append tail

class CleanRecordTests(unittest.TestCase):
    def test_a_sample_needs_a_finite_time(self):
        self.assertIsNone(ev.clean_sample({"k": "sample", "ts": float("nan")}))
        self.assertIsNone(ev.clean_sample({"k": "sample", "ts": "later"}))
        self.assertIsNone(ev.clean_sample({"k": "sample", "ts": True}))
        self.assertIsNone(ev.clean_sample({"k": "event", "ts": T0}))         # not a sample
        self.assertIsNotNone(ev.clean_sample({"k": "sample", "ts": T0}))

    def test_a_bad_position_is_dropped_but_the_reading_is_kept(self):
        rec = ev.clean_sample({"k": "sample", "ts": T0, "lat": 99.0, "lon": 0.0, "wifi": {"n": 1}})
        self.assertNotIn("lat", rec)
        self.assertEqual(rec["wifi"], {"n": 1})
        good = ev.clean_sample({"k": "sample", "ts": T0, "lat": 51.5, "lon": -0.1})
        self.assertEqual((good["lat"], good["lon"]), (51.5, -0.1))

    def test_clean_record_dispatches_by_kind(self):
        self.assertIsNone(ev.clean_record({"k": "weird", "ts": T0}))
        self.assertIsNone(ev.clean_record("nonsense"))
        self.assertEqual(ev.clean_record({"k": "start", "ts": T0})["k"], "start")
        self.assertIsNone(ev.clean_record({"k": "stop", "ts": float("inf")}))


class LoadStatusTests(unittest.TestCase):
    def line(self, rec):
        import json
        return json.dumps(rec) + "\n"

    def test_skipped_records_are_counted_apart_from_an_empty_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "session-20270101-000000.jsonl")
            with open(path, "w") as f:
                f.write(self.line({"k": "start", "ts": T0}))
                f.write(self.line({"k": "sample", "ts": T0 + 5}))
                f.write("{ not json\n")                                      # a torn tail
                f.write(self.line({"k": "sample", "ts": "later"}))           # a bad time
            session, report = ev.load_status(path)
            self.assertEqual(len(session.samples), 1)
            self.assertEqual(report["skipped"], 2)
            self.assertEqual(report["kept"], 2)                              # the start and the one good sample
        with tempfile.TemporaryDirectory() as d:
            empty = os.path.join(d, "session-20270101-000000.jsonl")
            open(empty, "w").close()
            self.assertEqual(ev.load_status(empty)[1], {"skipped": 0, "kept": 0, "truncated": False})

    def test_the_read_is_bounded_and_says_when_it_was_truncated(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "session-20270101-000000.jsonl")
            with open(path, "w") as f:
                for i in range(50):
                    f.write(self.line({"k": "sample", "ts": T0 + i}))
            session, report = ev.load_status(path, cap=120)
            self.assertTrue(report["truncated"])
            self.assertLess(len(session.samples), 50)                        # only the first cap bytes were read


class AppendRepairTests(unittest.TestCase):
    def test_append_prefix_restores_a_record_boundary(self):
        self.assertEqual(gt.append_prefix(0, True, header="H\n"), "H\n")     # empty file gets the header
        self.assertEqual(gt.append_prefix(0, False), "")                     # still empty, no header wanted
        self.assertEqual(gt.append_prefix(100, False), "\n")                 # torn tail: start a fresh line
        self.assertEqual(gt.append_prefix(100, True), "")                    # a clean tail needs nothing

    def test_tail_state_reads_without_the_whole_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "w.csv")
            self.assertEqual(gt.tail_state(path), (0, True))                 # missing file
            with open(path, "w") as f:
                f.write("a,b,c\n")
            self.assertEqual(gt.tail_state(path), (6, True))
            with open(path, "a") as f:
                f.write("torn")
            self.assertEqual(gt.tail_state(path), (10, False))

    def test_waypoint_rows_are_newest_first_and_skip_the_damaged(self):
        lines = ["time,lat,lon,alt_m", "t1,51.1,0.1,5", "bad", "t2,52.2,0.2,"]
        rows = gt.waypoint_rows(lines)
        self.assertEqual([r["lat"] for r in rows], [52.2, 51.1])


class WaypointWriterTests(unittest.TestCase):
    def test_an_empty_file_gets_a_header_and_a_torn_tail_is_repaired(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "waypoints.csv")
            open(path, "w").close()                                          # the file exists but is empty
            gp.save_waypoint({"lat": 51.5, "lon": -0.1, "alt": 10.0}, path)
            with open(path) as f:
                text = f.read()
            self.assertTrue(text.startswith("time,lat,lon,alt_m\n"))         # the header was written
            with open(path, "a") as f:
                f.write("51.6,-0.2")                                         # a half-written line, no newline
            gp.save_waypoint({"lat": 51.7, "lon": -0.3}, path)
            rows = gt.read_waypoints(path)
            self.assertIn(51.7, [r["lat"] for r in rows])                    # the new row is whole, not joined
            self.assertEqual(Path(path).read_text().count("\n"), 3)
            copies = list(Path(d).glob("waypoints.csv-recovery-tail-*"))
            self.assertEqual(len(copies), 1)
            self.assertEqual(copies[0].read_bytes(), b"51.6,-0.2")
            self.assertEqual(copies[0].stat().st_mode & 0o777, 0o600)


class BluetoothMemoryTests(unittest.TestCase):
    def test_a_non_finite_timestamp_is_rejected(self):
        self.assertIsNone(bt_memory.clean_entry({"first": float("nan"), "name": "x"}))
        self.assertIsNone(bt_memory.clean_entry({"first": float("inf")}))
        self.assertIsNone(bt_memory.clean_entry({"first": True}))

    def test_a_non_finite_last_falls_back_to_first(self):
        entry = bt_memory.clean_entry({"first": 100.0, "last": float("inf")})
        self.assertEqual(entry["last"], 100.0)


# ---- #328: keep exported location evidence honest

class HonestExportTests(unittest.TestCase):
    def fix(self, **extra):
        return dict({"mode": 3, "lat": 51.5, "lon": -0.12}, **extra)

    def test_an_unknown_altitude_or_accuracy_is_not_invented(self):
        n = sv.net_fields("Net", "[ESS]", 6, -50, self.fix(), now=T0, first=T0)
        self.assertIsNone(n["alt"])                                          # no fake sea level
        self.assertIsNone(n["acc"])                                          # no fake 10 m
        known = sv.net_fields("Net", "[ESS]", 6, -50, self.fix(alt=20.0, epx=4.0, epy=6.0), now=T0, first=T0)
        self.assertEqual((known["alt"], known["acc"]), (20.0, 6.0))

    def test_the_strongest_time_is_stored_with_the_position_and_first_heard_is_kept(self):
        n = sv.net_fields("Net", "[ESS]", 6, -50, self.fix(), now=T0 + 20, first=T0)
        self.assertEqual(n["first"], T0)                                     # first heard kept as metadata
        self.assertEqual(n["best"], T0 + 20)                                 # the strongest observation's own time

    def test_the_wigle_row_uses_the_strongest_time_and_blanks_the_unknown(self):
        n = sv.net_fields("Net", "[ESS]", 6, -50, self.fix(), now=T0 + 20, first=T0)
        row = sv.wigle_row("aa:bb:cc:dd:ee:ff", n)
        self.assertEqual(row[3], time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(T0 + 20)))   # FirstSeen = strongest
        self.assertEqual((row[8], row[9]), ("", ""))                         # blank altitude and accuracy

    def test_a_walk_with_no_altitude_round_trips_through_the_log(self):
        log = sv.WigleLog()
        log.add({"t": T0, "aps": [{"bssid": "aa:bb:cc:00:11:22", "ssid": "Net", "security": "WPA2", "channel": 6,
                                   "rssi": -40}]}, self.fix(), now=T0)
        net = log.nets["aa:bb:cc:00:11:22"]
        self.assertIsNone(net["alt"])
        import json
        back = sv.WigleLog.from_state(json.loads(json.dumps(log.state())))
        self.assertIsNotNone(back)
        self.assertEqual(back.csv_text(), log.csv_text())


# ---- #329: stage exports fully before they appear under their final name

class StagedExportTests(unittest.TestCase):
    def test_publish_replace_is_atomic_and_private_and_leaves_no_temp(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "out.txt")
            gt.publish_replace(path, "first")
            self.assertEqual(open(path).read(), "first")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            gt.publish_replace(path, "second")                               # replaces in place
            self.assertEqual(open(path).read(), "second")
            self.assertEqual([n for n in os.listdir(d) if n.endswith(".tmp")], [])

    def test_publish_replace_refuses_a_symlink_and_leaves_the_target(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "real.txt")
            open(target, "w").close()
            link = os.path.join(d, "out.txt")
            os.symlink(target, link)
            with self.assertRaises(OSError):
                gt.publish_replace(link, "payload")
            self.assertEqual(open(target).read(), "")                        # nothing written through the link
            self.assertEqual([n for n in os.listdir(d) if n.endswith(".tmp")], [])

    def test_publish_new_takes_the_first_free_name_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            a = gt.publish_new([os.path.join(d, "log.csv"), os.path.join(d, "log-1.csv")], "A")
            b = gt.publish_new([os.path.join(d, "log.csv"), os.path.join(d, "log-1.csv")], "B")
            self.assertEqual(os.path.basename(a), "log.csv")
            self.assertEqual(os.path.basename(b), "log-1.csv")
            self.assertEqual(open(a).read(), "A")                            # the first file was not clobbered
            self.assertEqual(stat.S_IMODE(os.stat(b).st_mode), 0o600)
            self.assertEqual([n for n in os.listdir(d) if n.endswith(".tmp")], [])
            with self.assertRaises(FileExistsError):
                gt.publish_new([a, b], "C")                                  # every candidate is taken


if __name__ == "__main__":
    unittest.main()
