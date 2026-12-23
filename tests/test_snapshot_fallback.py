"""The GUI fallback rechecks the same cache policy in the CLI, including races and rail invalidation.

The subprocess stand-in runs the real CLI cache decision against private temporary files. No hardware is read.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import aiov2_ctl as cli
from ops_gui import data


class SnapshotFallbackTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = str(Path(folder.name) / "board.status.json")
        self.mark = str(Path(folder.name) / "board.rails")
        self.now = 100.0
        self.old = {"rails": {"GPS": "off"}, "power": None, "companions": [], "reader": "tray",
                    "gauge_ignored": {"taken": 8, "ignored": 0}}
        self.new = dict(self.old, rails={"GPS": "on"}, reader="hardware")
        self.build = mock.Mock(return_value=self.new)
        self.before_child = None
        for patcher in (mock.patch.object(data, "status_cache_path", return_value=self.cache),
                        mock.patch.object(data.quick_ctl, "argv", side_effect=lambda *args: ["aiov2_ctl", *args]),
                        mock.patch.object(data, "rails_stamp_path", return_value=self.mark),
                        mock.patch("time.time", side_effect=lambda: self.now)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def child(self, args, **kwargs):
        self.assertEqual(args[:3], ["aiov2_ctl", "--status", "--json"])
        self.assertTrue(kwargs["text"])
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], data.TIMEOUT_SECONDS)
        if self.before_child:
            self.before_child()
        result = cli.shared_status(cli.status_max_age(args[2:]), self.build,
                                   self.now, self.cache, self.mark)
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(result))

    def publish(self):
        self.assertTrue(cli.write_shared_status(self.old, self.now, self.cache))

    def switch_rail(self):
        Path(self.mark).touch()
        os.utime(self.mark, (self.now + 0.1, self.now + 0.1))

    def test_another_reader_publishing_after_gui_miss_prevents_a_second_hardware_read(self):
        self.before_child = self.publish
        with mock.patch.object(data.subprocess, "run", side_effect=self.child) as process:
            result = data.fetch_snapshot().status
        self.assertEqual(result, self.old)
        self.build.assert_not_called()
        self.assertEqual(cli.status_max_age(process.call_args.args[0][2:]), data.STATUS_SHARE_SECONDS)
        self.assertEqual(result["gauge_ignored"], {"taken": 8, "ignored": 0})

    def test_a_rail_mark_between_gui_miss_and_child_rejects_a_recent_snapshot(self):
        def race():
            self.publish()
            self.switch_rail()
            self.now += 0.2
        self.before_child = race
        with mock.patch.object(data.subprocess, "run", side_effect=self.child):
            self.assertEqual(data.fetch_snapshot().status, self.new)
        self.build.assert_called_once_with()
        self.now += 0.1
        with mock.patch.object(data.subprocess, "run", side_effect=AssertionError("new valid cache should be reused")):
            self.assertEqual(data.fetch_snapshot().status, self.new)

    def test_forced_refresh_bypasses_fresh_cache_in_both_gui_and_child(self):
        self.publish()
        with mock.patch.object(data, "shared_snapshot", side_effect=AssertionError("forced refresh must bypass GUI cache")), \
             mock.patch.object(data.subprocess, "run", side_effect=self.child) as process:
            self.assertEqual(data.fetch_snapshot(max_age=0).status, self.new)
        self.build.assert_called_once_with()
        self.assertEqual(cli.status_max_age(process.call_args.args[0][2:]), 0)
        self.assertEqual(data.shared_snapshot(now=self.now, path=self.cache, mark=self.mark), self.new)
        self.assertEqual(cli.status_max_age(["--json"]), 0, "the plain CLI still forces a hardware reading")

    def test_custom_freshness_allowance_is_used_by_both_cache_layers(self):
        self.publish()
        self.now += data.STATUS_SHARE_SECONDS + 1
        with mock.patch.object(data.subprocess, "run", side_effect=AssertionError("GUI cache remains within chosen age")):
            self.assertEqual(data.fetch_snapshot(max_age=10).status, self.old)
        self.now += 11
        self.before_child = self.publish
        with mock.patch.object(data.subprocess, "run", side_effect=self.child) as process:
            self.assertEqual(data.fetch_snapshot(max_age=10).status, self.old)
        self.assertEqual(cli.status_max_age(process.call_args.args[0][2:]), 10)
        self.build.assert_not_called()

    def test_a_rail_switch_during_the_hardware_read_does_not_publish_the_uncertain_result(self):
        self.publish()
        self.now += data.STATUS_SHARE_SECONDS + 1
        def build_and_switch():
            self.switch_rail()
            return self.new
        self.build.side_effect = build_and_switch
        with mock.patch.object(data.subprocess, "run", side_effect=self.child):
            self.assertEqual(data.fetch_snapshot().status, self.new)
        self.build.assert_called_once_with()
        self.assertIsNone(data.shared_snapshot(now=self.now, path=self.cache, mark=self.mark))
        with open(self.cache) as stream:
            self.assertEqual(json.load(stream)["status"], self.old)


if __name__ == "__main__":
    unittest.main()
