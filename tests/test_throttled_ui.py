"""The real status-bar/Home polling seams share background firmware state without a Qt dependency."""
import ast
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest import mock

from ops_gui import notify, statusbar

ROOT = Path(__file__).resolve().parents[1]


def method(path, owner_name, method_name, **namespace):
    tree = ast.parse((ROOT / path).read_text())
    owner = next(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == owner_name)
    body = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == method_name)
    exec(compile(ast.Module(body=[body], type_ignores=[]), str(ROOT / path), "exec"), namespace)
    return namespace[method_name]


class ThrottledUiTests(unittest.TestCase):
    def window(self, monitor):
        return SimpleNamespace(throttle_monitor=monitor, names=[], cpu_sample=None, snap={}, display_snapshot=dict,
                               dash={"status_hidden": ["power"]}, theme="dark", stats_label=mock.Mock(),
                               warn_watch=notify.WarningWatcher(), notify_user=mock.Mock(),
                               dec_widget=SimpleNamespace(same_alerts=lambda: []))

    def update(self):
        return method("ops_gui/app.py", "Window", "update_stats", statusbar=statusbar,
                      style=SimpleNamespace(TOKENS={"dark": {"bg": "#000000"}}), notify=notify)

    def stats(self, sample=None, throttled=None):
        return {"sample": None, "temp": None, "throttled": throttled}

    def finish(self, monitor):
        with monitor._lock:
            worker = monitor._worker
        if worker is not None:
            worker.join(1)
            self.assertFalse(worker.is_alive())

    def test_gui_poll_returns_while_command_is_blocked_and_home_shares_its_result(self):
        entered, release = threading.Event(), threading.Event()
        def command(*args, **kwargs):
            entered.set()
            release.wait(2)
            return SimpleNamespace(returncode=0, stdout="throttled=0x5")
        monitor = statusbar.ThrottledMonitor(clock=lambda: 100.0)
        win = self.window(monitor)
        update = self.update()
        # A global subprocess.run mock also counts unrelated Qt worker probes.
        process = mock.Mock(side_effect=command)
        firmware = SimpleNamespace(run=process, SubprocessError=statusbar.subprocess.SubprocessError)
        with mock.patch.object(statusbar, "subprocess", firmware), \
             mock.patch.object(statusbar, "read_stats", side_effect=self.stats):
            try:
                update(win)                        # this must return before the blocked subprocess finishes
                self.assertTrue(entered.wait(1))
                win.stats_label.setText.assert_called_once()
                for _ in range(10):
                    update(win)
                self.assertEqual(process.call_count, 1)
                self.assertIsNone(win.throttled)
            finally:
                release.set()
                self.finish(monitor)
            update(win)
            self.assertEqual(win.throttled, 5)
            home = SimpleNamespace(cpu_sample=None, presentation_suspended=False, isVisible=lambda: True)
            refresh = method("ops_gui/home_panel.py", "Home", "refresh", win=win, statusbar=statusbar)
            class ReadFinished(Exception):
                pass
            # Stop after the real Home method has consumed the shared state, before its drawing code.
            with mock.patch.object(statusbar, "read_stats", side_effect=ReadFinished):
                with self.assertRaises(ReadFinished):
                    refresh(home, True)
            self.assertEqual(home.throttled, win.throttled)
            self.assertEqual(home.throttle_warning, "under voltage, throttled")
            self.assertEqual(process.call_count, 1)
        monitor.close()

    def test_stats_poll_routes_ethernet_loss_to_warning_notifications(self):
        monitor = statusbar.ThrottledMonitor(reader=lambda: 0)
        now = [100.0]
        win = self.window(monitor)
        win.ethernet_watch = notify.EthernetWatcher(clock=lambda: now[0])
        update = self.update()
        with mock.patch.object(notify, "ethernet_carriers", side_effect=[
                {"eth0": True}, {"eth0": False}, {"eth0": False}, {"eth0": False}]), \
                mock.patch.object(statusbar, "read_stats", side_effect=self.stats):
            for _ in range(4):
                update(win)
                now[0] += 2
        win.notify_user.assert_called_once_with("warnings", "Ethernet link lost",
                                               "eth0: a cable or antenna may have come loose. Try switching to Wi-Fi.",
                                               "warn")
        monitor.close()

    def test_hidden_power_chip_still_warns_and_failed_check_does_not_clear_warning(self):
        now = [100.0]
        monitor = statusbar.ThrottledMonitor(reader=mock.Mock(side_effect=[5, None, 0]), clock=lambda: now[0])
        win = self.window(monitor)
        update = self.update()
        for value, expected_active in ((5, True), (None, True), (0, False)):
            monitor.request()
            self.finish(monitor)
            with mock.patch.object(statusbar, "read_stats", side_effect=self.stats):
                update(win)
            self.assertEqual(win.throttled, value)
            self.assertEqual("power" in win.warn_watch.active, expected_active)
            self.assertNotIn("power:", win.stats_label.setText.call_args.args[0])
            now[0] += 10
        win.notify_user.assert_called_once_with("warnings", "Power warning", "under voltage, throttled", "hot")
        monitor.close()


if __name__ == "__main__":
    unittest.main()
