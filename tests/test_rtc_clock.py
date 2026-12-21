"""
Tests for --rtc and --rtc-from-gps (#529): what the hardware clock holds, and setting it once from GPS after
asking. Everything takes plain values or fakes; no clock is read or written here.
"""
import inspect
import io
import json
import os
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

import aiov2_ctl as a

NOW = 1797878953.0            # 21 December 2026


def rtc(epoch, dev="rtc0", name="rtc-pcf85063 10-0051"):
    return {"dev": dev, "name": name, "epoch": epoch}


def tpv(**fields):
    return json.dumps({"class": "TPV", "mode": 3, "time": "2026-12-21T18:49:13.000Z", **fields})


class ReadTests(unittest.TestCase):
    def test_reads_each_clock_from_sysfs(self):
        with tempfile.TemporaryDirectory() as base:
            for dev, name, epoch in (("rtc0", "rtc-pcf85063 10-0051", "1797878953"), ("rtc1", "", "junk")):
                os.makedirs(os.path.join(base, dev))
                for leaf, text in (("name", name), ("since_epoch", epoch)):
                    with open(os.path.join(base, dev, leaf), "w") as f:
                        f.write(text + "\n")
            os.makedirs(os.path.join(base, "not-a-clock"))
            self.assertEqual(a.read_rtcs(base), [rtc(1797878953), {"dev": "rtc1", "name": "", "epoch": None}])

    def test_no_sysfs_is_no_clocks(self):
        self.assertEqual(a.read_rtcs("/nonexistent/rtc"), [])

    def test_reading_never_opens_anything_for_writing(self):
        src = inspect.getsource(a.read_rtcs) + inspect.getsource(a.rtc_status_command)
        for word in ('"w"', '"hwclock"', "subprocess", "settimeofday"):
            self.assertNotIn(word, src)


class FindingTests(unittest.TestCase):
    def one(self, epoch, synced=True):
        (level, msg), = a.rtc_findings([rtc(epoch)], NOW, synced)
        return level, msg

    def test_no_clock_is_a_warning(self):
        self.assertEqual([l for l, _ in a.rtc_findings([], NOW, True)], ["warn"])

    def test_a_clock_that_agrees_is_fine(self):
        for epoch in (NOW, NOW - 2, NOW + 2):
            self.assertEqual(self.one(epoch)[0], "ok")

    def test_a_small_drift_is_only_a_note(self):
        level, msg = self.one(NOW - 30)
        self.assertEqual(level, "info")
        self.assertIn("30 s behind system time", msg)

    def test_a_large_drift_blames_the_clock_only_when_system_time_is_known_good(self):
        level, msg = self.one(NOW + 3 * 3600, synced=True)
        self.assertEqual(level, "warn")
        self.assertIn("3 h ahead of system time", msg)
        self.assertIn("--sync-rtc", msg)
        for synced in (False, None):
            level, msg = self.one(NOW - 86400 * 5, synced=synced)
            self.assertEqual(level, "warn")
            self.assertIn("not known which is right", msg)
            self.assertIn("--rtc-from-gps", msg)
            self.assertNotIn("sudo aiov2_ctl --sync-rtc", msg)

    def test_a_clock_back_at_its_reset_date_points_at_the_battery(self):
        level, msg = self.one(946684800 + 3600)           # an hour into the year 2000
        self.assertEqual(level, "warn")
        self.assertIn("2000-01-01", msg)
        self.assertIn("CR1220", msg)

    def test_an_unreadable_clock_is_a_note(self):
        self.assertEqual(self.one(None)[0], "info")

    def test_no_words_use_a_long_dash(self):
        for epoch in (None, 946684800, NOW, NOW - 30, NOW + 9999):
            for synced in (True, False):
                self.assertNotRegex(self.one(epoch, synced)[1], "[\u2013\u2014]")

    def test_spans_use_the_largest_sensible_unit(self):
        self.assertEqual([a.span_text(s) for s in (3, -90, 600, 3 * 3600, 5 * 86400)],
                         ["3 s", "90 s", "10 min", "3 h", "5 days"])


class GpsTimeTests(unittest.TestCase):
    def test_a_fix_gives_utc_seconds(self):
        self.assertEqual(a.parse_gpsd_time(tpv()), 1797878953.0)
        self.assertEqual(a.parse_gpsd_time(tpv(mode=2, time="2026-12-21T18:49:13Z")), 1797878953.0)

    def test_no_fix_is_never_believed(self):
        for mode in (0, 1, None, "3", True):
            self.assertIsNone(a.parse_gpsd_time(tpv(mode=mode)), mode)

    def test_only_position_reports_with_a_sane_date_count(self):
        self.assertIsNone(a.parse_gpsd_time(json.dumps({"class": "SKY", "mode": 3, "time": "2026-12-21T18:49:13Z"})))
        for bad in ("", None, "yesterday", "2007-04-08T00:00:00Z", "2126-01-01T00:00:00Z", "2026-13-41T00:00:00Z"):
            self.assertIsNone(a.parse_gpsd_time(tpv(time=bad)), bad)
        for junk in ("", "{", "[1]", "null"):
            self.assertIsNone(a.parse_gpsd_time(junk))

    def test_no_gpsd_says_why(self):
        with mock.patch("socket.create_connection", side_effect=OSError):
            epoch, why = a.gps_fix_time(seconds=0.1)
        self.assertIsNone(epoch)
        self.assertIn("gpsd is not answering", why)

    def test_reads_the_first_report_with_a_fix(self):
        chunks = [b'{"class":"VERSION"}\n' + tpv(mode=1).encode() + b"\n" + tpv().encode()[:20],
                  tpv().encode()[20:] + b"\n"]

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def settimeout(self, t):
                pass

            def sendall(self, data):
                self.sent = data

            def recv(self, n):
                return chunks.pop(0) if chunks else b""
        with mock.patch("socket.create_connection", return_value=Conn()):
            self.assertEqual(a.gps_fix_time(seconds=2), (1797878953.0, ""))

    def test_a_gps_without_a_fix_says_so(self):
        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def settimeout(self, t):
                pass

            def sendall(self, data):
                pass

            def recv(self, n):
                return b""
        with mock.patch("socket.create_connection", return_value=Conn()):
            epoch, why = a.gps_fix_time(seconds=0.2)
        self.assertIsNone(epoch)
        self.assertIn("no fix yet", why)


class StatusCommandTests(unittest.TestCase):
    def run_status(self, rtcs, synced=True):
        out = io.StringIO()
        with mock.patch.object(a, "read_rtcs", return_value=rtcs), \
                mock.patch.object(a, "system_time_synced", return_value=synced), \
                mock.patch.object(a.time, "time", return_value=NOW), redirect_stdout(out):
            code = a.rtc_status_command()
        return code, out.getvalue()

    def test_a_good_clock_passes(self):
        code, text = self.run_status([rtc(NOW)])
        self.assertEqual(code, 0)
        self.assertIn("read only", text)
        self.assertIn("System time: 2026-12-21 18:49:13 UTC (synchronised)", text)
        self.assertIn("OK    RTC rtc0 (rtc-pcf85063 10-0051)", text)

    def test_a_reset_clock_fails(self):
        code, text = self.run_status([rtc(946684800)], synced=False)
        self.assertEqual(code, 1)
        self.assertIn("WARN", text)
        self.assertIn("not synchronised", text)


class FromGpsTests(unittest.TestCase):
    GPS = 1797878953.0

    def run_it(self, yes=True, euid=0, hwclock=True, rtcs=None, gps=None, tty=True, answer="y", rc=0, after=None):
        out, calls, asked = io.StringIO(), [], []
        rtcs = [rtc(946684800)] if rtcs is None else rtcs
        gps = [(self.GPS, "")] * 2 if gps is None else gps
        after = [rtc(int(self.GPS))] if after is None else after

        def run(argv, **kw):
            calls.append((argv, kw))
            return types.SimpleNamespace(returncode=rc)

        def ask(prompt):
            asked.append(prompt)
            return answer
        with mock.patch.object(a.os, "geteuid", return_value=euid), \
                mock.patch("shutil.which", return_value="/sbin/hwclock" if hwclock else None), \
                mock.patch.object(a, "read_rtcs", side_effect=[rtcs, after]), \
                mock.patch.object(a, "gps_fix_time", side_effect=list(gps)), \
                mock.patch.object(a.sys.stdin, "isatty", return_value=tty), \
                mock.patch.object(a.subprocess, "run", side_effect=run), \
                mock.patch.object(a.time, "time", return_value=NOW), redirect_stdout(out):
            code = a.rtc_from_gps_command(yes=yes, ask=ask)
        return code, out.getvalue(), calls, asked

    def test_writes_gps_time_as_utc_once_and_reads_it_back(self):
        code, text, calls, asked = self.run_it()
        self.assertEqual(code, 0)
        (argv, kw), = calls
        self.assertEqual(argv, ["hwclock", "--set", "--utc", "--date", "2026-12-21 18:49:13"])
        self.assertEqual(kw["env"]["TZ"], "UTC")
        self.assertEqual(asked, [])
        self.assertIn("The system clock was not changed", text)

    def test_refuses_without_root_hwclock_a_clock_or_a_fix(self):
        for kwargs, words in (({"euid": 1000}, "needs sudo"), ({"hwclock": False}, "hwclock was not found"),
                              ({"rtcs": []}, "No hardware clock"),
                              ({"gps": [(None, "The GPS has no fix yet.")]}, "no fix yet")):
            code, text, calls, _ = self.run_it(**kwargs)
            self.assertEqual((code, calls), (1, []), kwargs)
            self.assertIn(words, text)

    def test_asks_first_and_a_no_changes_nothing(self):
        for answer in ("", "n", "maybe"):
            code, text, calls, asked = self.run_it(yes=False, answer=answer)
            self.assertEqual((code, calls), (1, []))
            self.assertEqual(len(asked), 1)
            self.assertIn("Nothing was changed", text)

    def test_a_yes_reads_the_time_again_before_writing(self):
        later = self.GPS + 20
        code, _, calls, asked = self.run_it(yes=False, gps=[(self.GPS, ""), (later, "")], after=[rtc(int(later))])
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][0][-1], "2026-12-21 18:49:33")
        self.assertIn("system clock is left alone", asked[0])

    def test_a_fix_lost_while_asking_changes_nothing(self):
        code, text, calls, _ = self.run_it(yes=False, gps=[(self.GPS, ""), (None, "The GPS has no fix yet.")])
        self.assertEqual((code, calls), (1, []))

    def test_without_a_terminal_it_does_not_assume_yes(self):
        code, text, calls, asked = self.run_it(yes=False, tty=False)
        self.assertEqual((code, calls, asked), (1, [], []))
        self.assertIn("--yes", text)

    def test_a_failed_or_unconfirmed_write_is_an_error(self):
        code, text, _, _ = self.run_it(rc=1)
        self.assertEqual(code, 1)
        self.assertIn("was not set", text)
        code, text, _, _ = self.run_it(after=[rtc(946684900)])
        self.assertEqual(code, 1)
        self.assertIn("does not read back", text)

    def test_it_never_sets_the_system_clock(self):
        src = inspect.getsource(a.rtc_from_gps_command)
        for word in ("--hctosys", "-s\"", "settimeofday", "timedatectl", "date -s", "chrony"):
            self.assertNotIn(word, src)

    def test_the_commands_parse(self):
        for argv, expected in ((["--rtc-from-gps"], False), (["--rtc-from-gps", "--yes"], True)):
            with mock.patch.object(a, "rtc_from_gps_command", return_value=0) as command, self.assertRaises(SystemExit):
                a.main(argv)
            command.assert_called_once_with(yes=expected)
        with mock.patch.object(a, "rtc_status_command", return_value=0) as command:
            try:
                a.main(["--rtc"])
            except SystemExit:
                pass
        command.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
