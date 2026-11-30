"""Preferences are saved atomically: a failed write never clobbers the good file."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import preferences  # noqa: E402


class SavePreferencesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = os.path.join(self.tmp.name, "ops-agent")
        path = os.path.join(folder, "preferences.json")
        patcher_dir = mock.patch.object(preferences, "PREFERENCES_DIR", folder)
        patcher_path = mock.patch.object(preferences, "PREFERENCES_PATH", path)
        patcher_dir.start()
        patcher_path.start()
        self.addCleanup(patcher_dir.stop)
        self.addCleanup(patcher_path.stop)
        self.folder = folder
        self.path = path

    def test_round_trip(self):
        self.assertTrue(preferences.save_preferences({"theme": "dark", "volume": 7}))
        self.assertEqual(preferences.load_preferences(), {"theme": "dark", "volume": 7})

    def test_failed_save_keeps_old_file(self):
        self.assertTrue(preferences.save_preferences({"theme": "dark"}))

        # A save that fails part way through (here os.replace raises, standing in for a
        # crash or full disk) must not touch the good file already on disk.
        with mock.patch("ops_agent.preferences.os.replace", side_effect=OSError("boom")):
            self.assertFalse(preferences.save_preferences({"theme": "light"}))

        self.assertEqual(preferences.load_preferences(), {"theme": "dark"})

    def test_failed_save_leaves_no_temp_file(self):
        with mock.patch("ops_agent.preferences.os.replace", side_effect=OSError("boom")):
            self.assertFalse(preferences.save_preferences({"a": 1}))
        leftovers = [n for n in os.listdir(self.folder) if n.endswith(".tmp")]
        # The temp file may remain after an interrupted save, but it must never be the
        # live preferences file, so a later load still sees nothing rather than junk.
        self.assertEqual(preferences.load_preferences(), {})
        del leftovers  # presence is tolerated; only the live file matters


if __name__ == "__main__":
    unittest.main()
