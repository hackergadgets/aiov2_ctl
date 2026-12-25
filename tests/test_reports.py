"""Tests for the opt in logs, crash reports and manual report."""
import os
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import reports  # noqa: E402
from ops_agent import selfcheck


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_redact(self):
        text = "/home/shane/x shane on uconsole-1 aa:bb:cc:dd:ee:ff at 192.168.0.83"
        out = reports.redact(text, home="/home/shane", user="shane", host="uconsole-1")
        for secret in ("shane", "uconsole-1", "aa:bb", "192.168"):
            self.assertNotIn(secret, out)
        self.assertIn("<mac>", out)
        self.assertIn("<ip>", out)

    def test_logging_is_off_unless_enabled(self):
        self.assertFalse(reports.write_log("hello", False))
        self.assertFalse(os.path.exists(reports.log_path()))
        self.assertTrue(reports.write_log("hello", True))
        self.assertIn("hello", reports.tail_log())
        self.assertEqual(os.stat(reports.log_path()).st_mode & 0o777, 0o600)

    def test_crash_hook_respects_the_opt_in_at_crash_time(self):
        state = {"on": False}
        seen = []
        original = sys.excepthook
        sys.excepthook = lambda *a: seen.append(a)
        try:
            reports.install_crash_hook(lambda: state["on"])
            try:
                raise ValueError("boom")
            except ValueError:
                info = sys.exc_info()
            sys.excepthook(*info)
            self.assertEqual(reports.pending_crashes(), [])
            state["on"] = True
            sys.excepthook(*info)
            self.assertEqual(len(reports.pending_crashes()), 1)
            self.assertEqual(len(seen), 2)
        finally:
            sys.excepthook = original

    def test_clear_all(self):
        reports.write_log("x", True)
        reports.save_crash(ValueError, ValueError("e"), None)
        self.assertEqual(reports.clear_all(), 2)
        self.assertEqual(reports.pending_crashes(), [])
        self.assertEqual(reports.tail_log(), "")

    CRASH = ('Traceback (most recent call last):\n'
             '  File "/home/shane/ops-agentic/ops_gui/app.py", line 512, in tick\n'
             '    self.refresh()\n'
             '  File "/home/shane/ops-agentic/ops_gui/wifi_ui.py", line 88, in refresh\n'
             '    row = rows["wlan0"]\n'
             "KeyError: 'wlan0'\n")

    def test_the_same_crash_gets_the_same_code_whatever_the_lines_folder_or_message(self):
        fp, summary = reports.crash_signature(self.CRASH)
        self.assertEqual(summary, "KeyError in wifi_ui.refresh")
        self.assertRegex(fp, "^[0-9a-f]{8}$")
        moved = (self.CRASH.replace("/home/shane/ops-agentic", "/home/someone/elsewhere")
                 .replace("line 512", "line 9").replace("line 88", "line 101").replace("'wlan0'", "'wlan1'"))
        self.assertEqual(reports.crash_signature(moved)[0], fp)

    def test_a_different_crash_gets_a_different_code(self):
        fp = reports.crash_signature(self.CRASH)[0]
        self.assertNotEqual(reports.crash_signature(self.CRASH.replace("KeyError", "TypeError"))[0], fp)
        self.assertNotEqual(reports.crash_signature(self.CRASH.replace("in refresh", "in redraw"))[0], fp)

    def test_text_that_is_no_crash_has_no_code(self):
        self.assertIsNone(reports.crash_signature(""))
        self.assertIsNone(reports.crash_signature("Traceback (most recent call last):\n"))
        self.assertEqual(reports.crash_title(""), "uConsole app crash")
        self.assertIsNone(reports.find_url(""))

    def test_the_title_and_the_search_carry_the_code_and_nothing_of_the_report(self):
        fp = reports.crash_signature(self.CRASH)[0]
        self.assertEqual(reports.crash_title(self.CRASH), f"Crash {fp}: KeyError in wifi_ui.refresh")
        url = reports.find_url(self.CRASH)
        self.assertTrue(url.startswith("https://github.com/hackergadgets/aiov2_ctl/issues?q="))
        self.assertIn(fp, url)
        for private in ("shane", "wlan0", "ops-agentic"):
            self.assertNotIn(private, url)
        new = reports.issue_url(reports.crash_title(self.CRASH), ("crash",))
        self.assertIn("labels=crash", new)
        self.assertNotIn("shane", new)

    def test_the_crash_notice_is_for_the_newest_crash_until_it_is_dismissed(self):
        self.assertIsNone(reports.crash_notice(None))
        n = reports.crash_notice(("crash-1.txt", self.CRASH))
        self.assertEqual(n["id"], "crash-1.txt")
        self.assertIn("KeyError in wifi_ui.refresh", n["body"])
        self.assertIn("Nothing has been sent", n["body"])
        self.assertIsNone(reports.crash_notice(("crash-1.txt", self.CRASH), "crash-1.txt"))
        self.assertIsNotNone(reports.crash_notice(("crash-2.txt", self.CRASH), "crash-1.txt"))

    def test_the_newest_crash_is_read_back(self):
        self.assertIsNone(reports.latest_crash())
        try:
            raise ValueError("e")
        except ValueError as e:
            reports.save_crash(ValueError, e, e.__traceback__)
        name, text = reports.latest_crash()
        self.assertTrue(name.startswith("crash-"))
        self.assertIn("ValueError in test_reports.test_the_newest_crash_is_read_back",
                      reports.crash_signature(text)[1])

    def test_issue_url_never_carries_the_report(self):
        url = reports.issue_url("Hi there")
        self.assertTrue(url.startswith("https://github.com/hackergadgets/aiov2_ctl/issues/new?"))
        self.assertIn("title=Hi+there", url)
        self.assertLess(len(url), 1000)

    def test_report_includes_selfcheck_and_saved_crash(self):
        items = [
            {"key": "morse", "label": "Morse", "status": "pass", "ok": True},
            {"key": "rds", "label": "RDS", "status": "fail", "ok": False},
            {"key": "vor", "label": "VOR", "status": "skipped", "ok": None},
        ]
        reports.save_crash(ValueError, ValueError("boom"), None)
        with mock.patch.object(reports, "_run", return_value="test output"), \
                mock.patch.object(selfcheck, "run_all", return_value=items) as run:
            text = reports.build_report(["Home"])
        run.assert_called_once_with()
        self.assertIn("## No-radio self-check", text)
        self.assertIn("1 passed / 1 failed / 1 skipped", text)
        self.assertIn("1 of 3 FAILED: RDS", text)
        self.assertIn("## Crash reports on disk", text)
        self.assertIn("ValueError: boom", text)


if __name__ == "__main__":
    unittest.main()


def test_session_build_marker_is_private_and_matches_the_crash(tmp_path, monkeypatch):
    from ops_gui import fieldlog
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    sha = "a7" * 32
    version = f"aiov2_ctl 0.1.0.dev0 (controller SHA-256 {sha})"
    commands = []

    def run(args, timeout=20):
        commands.append(args)
        return {"git": "da3db33f", "aiov2_ctl": version}.get(args[0], "")

    monkeypatch.setattr(reports, "_run", run)
    log = mock.Mock()
    log.enabled.return_value = False
    fieldlog.start_session(log)
    assert not commands and not reports.tail_log()
    log.event.assert_not_called()
    log.enabled.return_value = True
    with mock.patch.object(fieldlog.subprocess, "run", return_value=mock.Mock(stdout="private field value")):
        fieldlog.start_session(log)
    assert ["aiov2_ctl", "--version"] in commands
    assert log.event.call_args.kwargs["session"] == reports.SESSION_ID
    assert log.event.call_args.kwargs["controller_sha256"] == sha
    assert log.event.call_args.kwargs["kernel"] == "private field value"
    assert "private field value" not in reports.tail_log()
    assert reports.SESSION_ID in reports.tail_log()
    reports.save_crash(ValueError, ValueError("test"), None)
    _, crash = reports.latest_crash()
    assert reports.SESSION_ID in crash
    assert reports.crash_signature(crash) == reports.crash_signature("ValueError: test")
    with mock.patch.object(selfcheck, "run_all", return_value=[]):
        report = reports.build_report()
    assert "Controller SHA-256: " + sha in report
    assert "Controller version: 0.1.0.dev0" in report
    assert "ops_gui revision: da3db33f" in report


def test_missing_build_tools_never_copy_stderr_into_identifiers(monkeypatch):
    monkeypatch.setattr(reports, "_run", lambda *a: "fatal: private repository /tmp/private")
    assert set(reports.build_info().values()) == {"unknown"}


def test_labelled_json_secrets_and_coordinates_are_removed():
    import json
    values = {"password": 'secret "inside" here', "SSID": "private home", "access_code": "123456",
              "lat": -12.34567, "longitude": 1e-6, "token": "abc"}
    result = json.loads(reports.redact(json.dumps(dict(values, capacity=62))))
    assert result.pop("capacity") == 62
    assert result == {key: "<redacted>" for key in values}


def test_return_notice_dates_previous_errors_without_claiming_an_app_exit():
    for suffix in ("", "_0001"):
        name = f"crash-20261219-073509{suffix}.txt"
        notice = reports.crash_notice((name, "ValueError: private detail"))
        assert notice["title"] == "Previous app error"
        assert "2026-12-19 at 07:35:09" in notice["body"]
        assert "private detail" not in notice["body"]
        assert reports.crash_notice((name, "ValueError"), name) is None
    for name in ("crash-1.txt", "crash-20269900-999999.txt"):
        assert reports.crash_notice((name, "ValueError"))["body"].startswith("Report saved on this uConsole")


def test_burst_preserves_distinct_errors_and_still_forwards_every_traceback(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    clock = SimpleNamespace(strftime=lambda _: "20261219-073509", monotonic=lambda: now)
    monkeypatch.setattr(reports, "time", clock)
    previous = mock.Mock()
    monkeypatch.setattr(sys, "excepthook", previous)
    reports.install_crash_hook(lambda: True)
    now = 0
    try:
        raise ValueError("first")
    except ValueError:
        original = sys.exc_info()
    for _ in range(647):
        sys.excepthook(*original)
    assert len(reports.pending_crashes()) == 1
    assert previous.call_count == 647
    previous.assert_called_with(*original)
    sys.excepthook(ValueError, ValueError("second"), original[2])
    sys.excepthook(TypeError, TypeError("first"), original[2])
    assert len(reports.pending_crashes()) == 3
    assert "TypeError: first" in reports.latest_crash()[1]
    reports.install_crash_hook(lambda: True)
    now = reports.REPEAT_SECONDS - 1
    sys.excepthook(*original)
    assert len(reports.pending_crashes()) == 3
    now += 1
    sys.excepthook(*original)
    assert len(reports.pending_crashes()) == 4
    assert previous.call_count == 651
    saved = sorted((tmp_path / "ops_gui" / "crashes").iterdir())
    assert "ValueError: first" in saved[0].read_text()
    assert "ValueError: second" in saved[1].read_text()
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in saved)


def test_failed_save_does_not_suppress_the_next_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    previous = mock.Mock()
    monkeypatch.setattr(sys, "excepthook", previous)
    reports.install_crash_hook(lambda: True)
    info = (RuntimeError, RuntimeError("retry"), None)
    with mock.patch.object(reports, "_private_dir", side_effect=PermissionError):
        sys.excepthook(*info)
    sys.excepthook(*info)
    assert len(reports.pending_crashes()) == 1
    assert previous.call_count == 2
