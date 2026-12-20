import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ops_gui import desktop_saver


class DesktopIdleTests(unittest.TestCase):
    def setUp(self):
        desktop_saver._which_cache.clear()
        self.addCleanup(desktop_saver._which_cache.clear)

    def test_no_wayland_skips_which(self):
        env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
        with patch.dict(os.environ, env, clear=True), patch.object(
                desktop_saver.shutil, "which", side_effect=AssertionError("probed")):
            self.assertIsNone(desktop_saver.idle_command("liquid", 2, 5))

    def test_which_is_cached_across_ticks(self):
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-test"}), patch.object(
                desktop_saver.shutil, "which", side_effect=lambda program: "/usr/bin/" + program) as probe:
            first = desktop_saver.idle_command("liquid", 2, 5)
            for _ in range(5):
                self.assertEqual(desktop_saver.idle_command("liquid", 2, 5), first)
        self.assertEqual(sorted(call.args[0] for call in probe.call_args_list), ["swayidle", "swaylock"])

    def test_which_cache_follows_path_and_missing_swayidle(self):
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-test", "PATH": "/a"}), patch.object(
                desktop_saver.shutil, "which", return_value=None) as probe:
            self.assertIsNone(desktop_saver.idle_command("liquid", 2, 5))
            self.assertIsNone(desktop_saver.idle_command("liquid", 2, 5))
            self.assertEqual(probe.call_count, 1)
            os.environ["PATH"] = "/b"
            desktop_saver.idle_command("liquid", 2, 5)
            self.assertEqual(probe.call_count, 2)

    def command(self, kind, saver, lock):
        with patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-test"}), patch.object(
                desktop_saver.shutil, "which", side_effect=lambda program: "/usr/bin/" + program):
            return desktop_saver.idle_command(kind, saver, lock)

    def test_saver_and_lock_use_total_idle_time(self):
        command = self.command("liquid", 2, 5)
        self.assertEqual(command[:3], ["/usr/bin/swayidle", "timeout", "120"])
        self.assertIn("ops_gui.desktop_saver liquid", command[3])
        self.assertIn("--wake", command[5])
        self.assertEqual(command[6:], ["timeout", "300", "/usr/bin/swaylock -f"])

    def test_earlier_or_equal_lock_takes_priority(self):
        for minutes in (1, 5):
            self.assertEqual(self.command("liquid", 5, minutes)[1:],
                             ["timeout", str(minutes * 60), "/usr/bin/swaylock -f"])

    def test_disabled_saver_and_signals_can_still_have_a_desktop_lock(self):
        self.assertIsNone(self.command("signals", 5, 0))
        self.assertIsNone(self.command(None, 5, 0))
        self.assertEqual(self.command("signals", 5, 10), self.command(None, 5, 10))

    def test_autostart_registration_is_idempotent(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"XDG_CONFIG_HOME": directory}):
            desktop_saver.install_session_launcher()
            path = Path(directory) / "autostart/aiov2-desktop-idle.desktop"
            text = path.read_text()
            self.assertIn(" -m ops_gui.desktop_saver --watch\n", text)
            before = path.stat().st_ino
            desktop_saver.install_session_launcher()
            self.assertEqual(path.stat().st_ino, before)
