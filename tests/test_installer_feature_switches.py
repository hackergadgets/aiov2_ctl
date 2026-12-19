"""Regression coverage for the shared installer marker writers."""
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import aiov2_ctl as controller


class InstallerFeatureSwitchTests(unittest.TestCase):
    def test_each_feature_creates_its_marker_with_the_existing_mode_and_message(self):
        with TemporaryDirectory() as folder:
            for action, title, private in (
                (controller._act_wiki_on, "Wiki", False),
                (controller._act_ghost_on, "Ghost hunt", True),
                (controller._act_media_on, "Media", False),
                (controller._act_terminal_on, "Terminal", False),
                (controller._act_wifi_active_on, "Wi-Fi+", True),
            ):
                with self.subTest(title=title):
                    path = Path(folder, title + " & literal")
                    path.mkdir(mode=0o750)
                    path.chmod(0o750)

                    def run(argv, *, cwd, timeout):
                        self.assertEqual((cwd, timeout), ("/", 30))
                        self.assertEqual(argv[:2], ["/usr/bin/python3", "-I"])
                        self.assertEqual(argv[-1], str(path))
                        process = subprocess.run(argv, cwd=cwd, timeout=timeout, capture_output=True, text=True)
                        return process.returncode, process.stdout, process.stderr

                    with patch.object(controller, "as_user", side_effect=lambda _user, argv: argv) as as_user:
                        result = action({"path": str(path)}, {"user": "operator"}, run)
                    as_user.assert_called_once()
                    self.assertEqual(as_user.call_args.args[0], "operator")
                    self.assertEqual(result, ("done", f"restart the ops app to see the {title} tab"))
                    self.assertEqual((path / "enabled").read_bytes(), b"")
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if private else 0o750)
                    unused = Mock()
                    self.assertEqual(action({"path": str(path)}, {"user": "operator"}, unused), ("already", ""))
                    unused.assert_not_called()

    def test_missing_user_and_write_failures_keep_the_existing_result(self):
        with TemporaryDirectory() as folder:
            step = {"path": os.path.join(folder, "marker")}
            unused = Mock()
            self.assertEqual(controller._act_wiki_on(step, {}, unused), ("failed", controller.NO_USER_MESSAGE))
            unused.assert_not_called()
            with patch.object(controller, "as_user", side_effect=lambda _user, argv: argv):
                for error, expected in (("first line\npermission denied\n", "permission denied"),
                                        ("", "the switch could not be written")):
                    self.assertEqual(controller._act_ghost_on(step, {"user": "operator"},
                                                              lambda *_args, **_kwargs: (1, "", error)),
                                     ("failed", expected))
            self.assertFalse(Path(step["path"]).exists())
