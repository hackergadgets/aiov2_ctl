"""Durable saves (#323, #324): an Everything session is honest about what reached disk and offers the rest as
a recovery file; a wardrive walk leaves a recoverable checkpoint so a crash does not lose it."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

from ops_gui import everything as ev, survey as sv
from ops_gui.bt_panel import BtLog

T0 = 1795000000.0

SNAP = {
    "t": 100.0, "channel": 6,
    "aps": [{"bssid": "aa:bb:cc:00:11:22", "ssid": "HomeNet", "channel": 6, "security": "WPA2", "rssi": -48.2,
             "first": 90.0, "last": 99.0},
            {"bssid": "aa:bb:cc:00:11:33", "ssid": "Shop", "channel": 36, "security": "Open", "rssi": -70.0,
             "first": 95.0, "last": 99.0}],
}
FIX = {"mode": 3, "lat": 51.5, "lon": -0.12, "alt": 20.0, "epx": 4.0, "epy": 6.0}

BT_SNAP = {
    "t": 100.0, "adapter": "hci1",
    "devices": [{"addr": "11:22:33:44:55:66", "name": "Scale", "rssi": -48, "first": 90.0, "last": 99.0}],
}


def sample(at, **sources):
    rec = {"k": "sample", "t": ev.stamp(T0 + at), "ts": T0 + at}
    rec.update(sources)
    return rec


def event(at, text="something happened"):
    return ev.event(T0 + at, "source", text)


def live_session(samples=3, events=1):
    """A session as the tab holds it in memory: a start line, some readings, an event or two, no stop yet."""
    s = ev.Session("/nowhere/session-20270101-000000.jsonl")
    s.add({"k": "start", "t": ev.stamp(T0), "ts": T0, "v": 1, "every": 5.0, "sources": {}})
    for i in range(samples):
        s.add(sample(i * 5, wifi={"networks": i}))
    for i in range(events):
        s.add(event(i * 5 + 1))
    return s


# ---- #323: say what actually saved

class SaveReportTests(unittest.TestCase):
    """The tally of what reached the file against what the tab still holds in memory."""

    def test_everything_saved_is_ok_with_nothing_lost(self):
        r = ev.save_report(mem_samples=10, mem_events=3, kept_samples=10, kept_events=3)
        self.assertTrue(r["ok"])
        self.assertEqual(r["lost"], 0)

    def test_a_short_file_is_not_ok_and_counts_what_was_lost(self):
        r = ev.save_report(mem_samples=10, mem_events=3, kept_samples=7, kept_events=2)
        self.assertFalse(r["ok"])
        self.assertEqual(r["lost"], 4)           # three readings and one event never reached the file
        self.assertEqual(r["samples"], 7)
        self.assertEqual(r["mem_samples"], 10)

    def test_a_problem_alone_makes_it_not_ok(self):
        r = ev.save_report(5, 0, 5, 0, problem="A reading could not be written to the session file.")
        self.assertFalse(r["ok"])
        self.assertEqual(r["lost"], 0)
        self.assertIn("could not be written", r["problem"])

    def test_the_headline_is_plain_when_it_all_saved(self):
        r = ev.save_report(4, 1, 4, 1)
        line = ev.save_headline(r, "session-x.jsonl")
        self.assertIn("Saved 4 readings", line)
        self.assertNotIn(" of ", line)

    def test_the_headline_is_honest_when_the_file_is_short(self):
        r = ev.save_report(10, 2, 6, 0, problem="The session file reached its size limit.")
        line = ev.save_headline(r, "session-x.jsonl")
        self.assertIn("Saved 6 of 10 readings", line)
        self.assertIn("2 events were not written", line)
        self.assertIn("size limit", line)


class SessionRecordsTests(unittest.TestCase):
    def test_records_are_start_then_by_time_then_stop(self):
        s = ev.Session()
        s.add({"k": "start", "t": ev.stamp(T0), "ts": T0})
        s.add(sample(10))
        s.add(event(2))
        s.add(sample(5))
        s.add(ev.stop_record(T0 + 20, ev.summarise(s, T0 + 20)))
        recs = ev.session_records(s)
        self.assertEqual(recs[0]["k"], "start")
        self.assertEqual(recs[-1]["k"], "stop")
        middle = [r["ts"] for r in recs[1:-1]]
        self.assertEqual(middle, sorted(middle))

    def test_an_empty_session_has_no_records(self):
        self.assertEqual(ev.session_records(ev.Session()), [])


class SaveRecoveryTests(unittest.TestCase):
    """What is still in memory can be written to a new recovery file, loadable like any session."""

    def test_recovery_file_round_trips_everything_in_memory(self):
        s = live_session(samples=4, events=2)
        with tempfile.TemporaryDirectory() as d:
            path = ev.save_recovery(s, made=T0, directory=d)
            self.assertTrue(os.path.basename(path).startswith("session-"))
            self.assertTrue(path.endswith("-recovery.jsonl"))
            back = ev.load(path)
            self.assertEqual(len(back.samples), 4)
            self.assertEqual(len(back.events), 2)

    def test_the_recovery_file_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            path = ev.save_recovery(live_session(), made=T0, directory=d)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_a_recovery_file_shows_in_the_picker_list(self):
        with tempfile.TemporaryDirectory() as d:
            path = ev.save_recovery(live_session(), made=T0, directory=d)
            self.assertIn(path, ev.files(d))
            self.assertIn(path, ev.all_files(d))

    def test_a_recovery_file_can_be_deleted_like_a_session(self):
        with tempfile.TemporaryDirectory() as d:
            path = ev.save_recovery(live_session(), made=T0, directory=d)
            self.assertEqual(ev.delete(path), 1)
            self.assertFalse(os.path.exists(path))

    def test_nothing_in_memory_writes_no_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(ev.save_recovery(ev.Session(), made=T0, directory=d))
            self.assertEqual(os.listdir(d), [])

    def test_two_recoveries_in_one_second_get_their_own_files(self):
        with tempfile.TemporaryDirectory() as d:
            a = ev.save_recovery(live_session(), made=T0, directory=d)
            b = ev.save_recovery(live_session(), made=T0, directory=d)
            self.assertNotEqual(a, b)


class WriterTallyTests(unittest.TestCase):
    """The writer keeps an honest count of what really reached the disk, so a crash mid-session is not hidden."""

    def test_a_clean_run_keeps_every_line(self):
        with tempfile.TemporaryDirectory() as d:
            w = ev.Writer(now=T0, directory=d)
            w.write({"k": "start", "ts": T0})
            w.write(sample(0))
            w.write(sample(5))
            w.write(event(1))
            w.close()
            self.assertEqual(w.kept, {"sample": 2, "event": 1})
            self.assertEqual((w.dropped, w.failed), (0, 0))
            self.assertIsNone(w.problem)
            r = ev.save_report(2, 1, w.kept["sample"], w.kept["event"], w.problem)
            self.assertTrue(r["ok"])

    def test_the_size_cap_drops_later_readings_and_says_so_once(self):
        with tempfile.TemporaryDirectory() as d:
            w = ev.Writer(now=T0, directory=d, cap=200)
            kept_mem = 0
            for i in range(40):
                w.write(sample(i, wifi={"n": i, "pad": "x" * 20}))
                kept_mem += 1
            w.close()
            self.assertTrue(w.full)
            self.assertGreater(w.dropped, 0)
            self.assertIn("size limit", w.problem)
            r = ev.save_report(kept_mem, 0, w.kept["sample"], w.kept["event"], w.problem)
            self.assertFalse(r["ok"])
            self.assertEqual(r["lost"], w.dropped)
            # the full notice is written to the file, but not counted as one of the readings that saved
            self.assertLess(w.kept["sample"], kept_mem)

    def test_a_write_after_a_failure_is_counted_as_lost_not_saved(self):
        with tempfile.TemporaryDirectory() as d:
            w = ev.Writer(now=T0, directory=d)
            w.write(sample(0))
            w.close()                                # the file is gone now; later readings cannot be written
            self.assertFalse(w.write(sample(5)))
            self.assertFalse(w.write(event(6)))
            self.assertEqual(w.failed, 2)
            self.assertIsNotNone(w.problem)
            self.assertEqual(w.kept["sample"], 1)    # only the one written before the file closed


# ---- #324: checkpoint a wardrive walk

def logged_wifi(n=2):
    log = sv.WigleLog()
    aps = [{"bssid": f"aa:bb:cc:00:11:{i:02x}", "ssid": f"net{i}", "channel": 6, "security": "WPA2",
            "rssi": -40 - i, "first": 90.0, "last": 99.0} for i in range(n)]
    log.add({"t": 100.0, "aps": aps}, FIX, now=100.0)
    return log


def logged_bt(n=2):
    log = BtLog()
    devs = [{"addr": f"11:22:33:44:55:{i:02x}", "name": f"dev{i}", "rssi": -50 - i, "first": 90.0, "last": 99.0}
            for i in range(n)]
    log.add({"t": 100.0, "devices": devs}, FIX, now=100.0)
    return log


class LogStateTests(unittest.TestCase):
    def test_state_round_trips_the_networks(self):
        log = logged_wifi(3)
        back = sv.WigleLog.from_state(json.loads(json.dumps(log.state())))
        self.assertIsNotNone(back)
        self.assertEqual(back.nets, log.nets)
        self.assertEqual(back.csv_text(), log.csv_text())     # the recovered walk exports the same WiGLE CSV

    def test_a_bluetooth_log_keeps_its_type(self):
        log = logged_bt(2)
        back = BtLog.from_state(json.loads(json.dumps(log.state())))
        self.assertIsNotNone(back)
        self.assertEqual(back.nets, log.nets)
        self.assertTrue(all(v.get("type") == "BLE" for v in back.nets.values()))

    def test_each_kind_ignores_the_other_kinds_checkpoint(self):
        wifi_state = logged_wifi().state()
        self.assertIsNone(BtLog.from_state(wifi_state))       # a Wi-Fi checkpoint is not a Bluetooth one
        self.assertIsNone(sv.WigleLog.from_state(logged_bt().state()))

    def test_rubbish_or_empty_state_is_rejected(self):
        self.assertIsNone(sv.WigleLog.from_state(None))
        self.assertIsNone(sv.WigleLog.from_state({"kind": "wardrive", "nets": {}}))
        self.assertIsNone(sv.WigleLog.from_state({"kind": "wardrive", "nets": "nope"}))
        bad = {"kind": "wardrive", "nets": {"aa": {"ssid": "x"}}}   # missing the numbers csv_text needs
        self.assertIsNone(sv.WigleLog.from_state(bad))


class CheckpointTests(unittest.TestCase):
    """A crash mid-walk leaves a checkpoint the next launch can recover, without starting a scan again."""

    def test_a_walk_that_crashes_is_recoverable_from_its_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            walk = logged_wifi(3)
            path = walk.checkpoint(directory=d)                # the periodic checkpoint while logging
            self.assertTrue(os.path.exists(path))
            # ... the app dies here; a fresh launch reads the checkpoint back
            recovered = sv.WigleLog.recover(directory=d)
            self.assertIsNotNone(recovered)
            self.assertEqual(recovered.nets, walk.nets)

    def test_the_checkpoint_is_private_and_hidden(self):
        with tempfile.TemporaryDirectory() as d:
            path = logged_wifi().checkpoint(directory=d)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertTrue(os.path.basename(path).startswith("."))

    def test_checkpointing_overwrites_in_place_and_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as d:
            log = logged_wifi(1)
            log.checkpoint(directory=d)
            log.add({"t": 100.0, "aps": [{"bssid": "aa:bb:cc:00:11:ff", "ssid": "late", "channel": 1,
                                          "security": "Open", "rssi": -30, "first": 90.0, "last": 99.0}]}, FIX, 100.0)
            log.checkpoint(directory=d)
            names = os.listdir(d)
            self.assertEqual(len(names), 1)                    # one rolling file, not a pile; no .tmp left behind
            self.assertEqual(sv.WigleLog.recover(directory=d).nets, log.nets)

    def test_checkpoint_leaves_an_existing_temporary_file_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = sv.WigleLog.recovery_path(directory)
            other_writer = Path(checkpoint + ".tmp")
            other_writer.write_bytes(b"other writer")
            walk = logged_wifi()
            self.assertEqual(walk.checkpoint(directory=directory), checkpoint)
            self.assertEqual(other_writer.read_bytes(), b"other writer")
            self.assertEqual(sv.WigleLog.recover(directory=directory).nets, walk.nets)

    def test_an_empty_log_writes_no_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(sv.WigleLog().checkpoint(directory=d))
            self.assertEqual(os.listdir(d), [])

    def test_clearing_removes_the_checkpoint_once_the_walk_is_saved(self):
        with tempfile.TemporaryDirectory() as d:
            logged_wifi().checkpoint(directory=d)
            sv.WigleLog.clear_recovery(directory=d)
            self.assertIsNone(sv.WigleLog.recover(directory=d))
            sv.WigleLog.clear_recovery(directory=d)            # clearing again is quiet, not an error

    def test_recover_is_none_when_there_is_no_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(sv.WigleLog.recover(directory=d))

    def test_a_corrupt_checkpoint_is_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            with open(sv.WigleLog.recovery_path(directory=d), "w") as f:
                f.write("{ this is not json")
            self.assertIsNone(sv.WigleLog.recover(directory=d))

    def test_wifi_and_bluetooth_checkpoint_to_different_files(self):
        with tempfile.TemporaryDirectory() as d:
            logged_wifi().checkpoint(directory=d)
            logged_bt().checkpoint(directory=d)
            self.assertNotEqual(sv.WigleLog.recovery_path(directory=d), BtLog.recovery_path(directory=d))
            self.assertIsNotNone(sv.WigleLog.recover(directory=d))
            self.assertIsNotNone(BtLog.recover(directory=d))   # neither clobbers the other


if __name__ == "__main__":
    unittest.main()
