"""Covered/minimised presentation pauses independently of acquisition, recording and safety monitoring."""
import ast
import io
from pathlib import Path
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest import mock

from ops_gui import notify, sense, statusbar

ROOT = Path(__file__).resolve().parents[1]


def method(path, owner, name, **namespace):
    tree = ast.parse((ROOT / path).read_text())
    cls = next(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == owner)
    node = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / path), "exec"), namespace)
    return namespace[name]


class Timer:
    def __init__(self, active=False):
        self.active, self.starts, self.stops = active, [], 0
    def start(self, *args):
        self.active = True
        self.starts.append(args)
    def stop(self):
        self.active = False
        self.stops += 1
    def isActive(self):
        return self.active


class CoordinationTests(unittest.TestCase):
    def window(self):
        return SimpleNamespace(isVisible=lambda: True, isMinimized=lambda: False, presentation_suspended=False,
                               home=mock.Mock(), wifi=SimpleNamespace(sense=mock.Mock()),
                               saver=SimpleNamespace(running=False, set_presentation_suspended=mock.Mock()),
                               mini_timer=Timer(True), stat_timer=Timer(True), timer=Timer(True),
                               update_stats=mock.Mock(), sync_mini_player=mock.Mock())

    def test_saver_cover_and_minimisation_are_independent_and_resume_once(self):
        sync = method("ops_gui/app.py", "Window", "sync_presentation")
        win = self.window()
        win.saver.running = True
        sync(win)
        self.assertTrue(win.presentation_suspended)
        win.home.set_presentation_suspended.assert_called_with(True)
        win.wifi.sense.set_presentation_suspended.assert_called_with(True)
        win.saver.set_presentation_suspended.assert_called_with(False)
        self.assertFalse(win.mini_timer.isActive())
        self.assertTrue(win.stat_timer.isActive())
        self.assertTrue(win.timer.isActive())
        win.isMinimized = lambda: True
        sync(win)
        win.saver.set_presentation_suspended.assert_called_with(True)
        win.isMinimized = lambda: False
        sync(win)
        self.assertTrue(win.presentation_suspended, "restoring must not resume the page behind an active saver")
        win.update_stats.assert_not_called()
        win.saver.running = False
        sync(win)
        sync(win)
        win.update_stats.assert_called_once()
        win.sync_mini_player.assert_called_once()
        self.assertEqual(win.mini_timer.starts, [])
        win.home.set_presentation_suspended.assert_called_with(False)

    def test_shutdown_never_resumes_presentation_when_saver_stops(self):
        win = self.window()
        win._closing = True
        sync = method("ops_gui/app.py", "Window", "sync_presentation")
        sync(win)
        self.assertTrue(win.presentation_suspended)
        win.update_stats.assert_not_called()
        self.assertFalse(win.mini_timer.isActive())

    def test_safety_warnings_keep_running_when_no_presentation_is_drawn(self):
        update = method("ops_gui/app.py", "Window", "update_stats", statusbar=statusbar,
                        style=SimpleNamespace(TOKENS={"dark": {"bg": "#000000"}}))
        win = SimpleNamespace(names=[], presentation_suspended=True, cpu_sample=None, snap={},
                              throttle_monitor=SimpleNamespace(request=mock.Mock(), snapshot=lambda: {"value": 5, "last_known": 5}),
                              theme="dark", dash={"status_hidden": []}, stats_label=mock.Mock(),
                              warn_watch=notify.WarningWatcher(), notify_user=mock.Mock())
        with mock.patch.object(statusbar, "read_stats", return_value={"sample": None, "temp": 82, "throttled": 5}):
            update(win)
        win.stats_label.setText.assert_not_called()
        self.assertEqual(win.notify_user.call_count, 2)
        self.assertIn("power", win.warn_watch.active)
        self.assertIn("heat", win.warn_watch.active)


class HomeTests(unittest.TestCase):
    def test_cover_pauses_all_cosmetic_timers_and_return_refreshes_once(self):
        page = SimpleNamespace(presentation_suspended=False, isVisible=lambda: True,
                               timer=Timer(True), slow_timer=Timer(True), anim=Timer(True),
                               hover_target="old", pressed="old", hover_level={"old": 3},
                               fetch_slow=mock.Mock(), refresh=mock.Mock())
        page.sync_presentation = MethodType(method("ops_gui/home_panel.py", "Home", "sync_presentation", SLOW_SECONDS=10), page)
        suspend = method("ops_gui/home_panel.py", "Home", "set_presentation_suspended")
        suspend(page, True)
        self.assertFalse(any(timer.isActive() for timer in (page.timer, page.slow_timer, page.anim)))
        self.assertEqual(page.hover_level, {})
        suspend(page, False)
        suspend(page, False)
        page.fetch_slow.assert_called_once()
        page.refresh.assert_called_once_with(True)
        self.assertEqual(page.timer.starts, [(500,)])
        self.assertEqual(page.slow_timer.starts, [(10000,)])

    def test_queued_cosmetic_callbacks_do_nothing_while_suspended(self):
        page = SimpleNamespace(presentation_suspended=True, isVisible=lambda: True)
        for name, args in (("tick", ()), ("fetch_slow", ()), ("refresh", (True,)), ("step_hover", ())):
            with self.subTest(callback=name):
                method("ops_gui/home_panel.py", "Home", name)(page, *args)


class SenseTests(unittest.TestCase):
    def test_sampling_history_recording_and_notification_continue_without_drawing(self):
        win = SimpleNamespace(activity=mock.Mock(), notify_user=mock.Mock(), bssid_registry=SimpleNamespace(label=str))
        namespace = dict(vars(sense), win=win, theme=lambda: "dark")
        render = method("ops_gui/sense.py", "Page", "render", **namespace)
        engine = sense.Engine()
        engine.add("dummy", 100.0, -50.0)
        engine.step(100.0)
        recording = io.StringIO()
        page = SimpleNamespace(engine=engine, source="dummy", recording=recording, _pending_log=[],
                               trace=sense.Trace(), links=sense.LinkHistory(), presenting=lambda: False,
                               present=mock.Mock(), timer=Timer(True), anim=Timer(), scope=mock.Mock(), isVisible=lambda: True,
                               presentation_suspended=True)
        render(page, 100.0, -50.0, ["movement_start"])
        self.assertTrue(recording.getvalue())
        self.assertEqual(len(page.trace.rows), 1)
        self.assertTrue(page.timer.isActive())
        page.present.assert_not_called()
        win.notify_user.assert_called_once()
        win.activity.add.assert_called_once()
        before = recording.getvalue()
        page.presenting = lambda: not page.presentation_suspended
        page.sync_animation = MethodType(method("ops_gui/sense.py", "Page", "sync_animation", **namespace), page)
        page.resume_presentation = MethodType(method("ops_gui/sense.py", "Page", "resume_presentation"), page)
        suspend = method("ops_gui/sense.py", "Page", "set_presentation_suspended")
        suspend(page, False)
        suspend(page, False)
        page.present.assert_called_once_with(page._latest_display)
        self.assertEqual(page._latest_display["now"], 100.0)
        self.assertEqual(recording.getvalue(), before, "resume must not duplicate a recorded sample")
        self.assertEqual(len(page.trace.rows), 1)
        self.assertTrue(page.anim.isActive())
        self.assertTrue(page.scope.live)
        suspend(page, True)
        self.assertFalse(page.scope.live)
        page.timer.stop()
        page.sync_animation()
        page.scope.set_nodes.assert_called_once_with([], "stopped")

    def test_stopped_watch_is_not_resurrected_by_a_later_resume(self):
        win = SimpleNamespace(activity=mock.Mock())
        page = SimpleNamespace(timer=Timer(True), feed=None, watch_b=mock.Mock(), state=mock.Mock(),
                               beacons=mock.Mock(), ble_line=mock.Mock(), kit_timer=Timer(True),
                               line=mock.Mock(), pulse=mock.Mock(), recording=None, sync_animation=mock.Mock(),
                               _latest_display={"old": "reading"}, _pending_log=["last event"], log=mock.Mock(),
                               presenting=lambda: True, present=mock.Mock())
        stop = method("ops_gui/sense.py", "Page", "stop", win=win, style=sense.style, theme=lambda: "dark")
        stop(page)
        page.beacons.detach.assert_called_once_with()
        self.assertFalse(page.kit_timer.isActive())
        page.ble_line.setText.assert_called_once_with("")
        self.assertIsNone(page._latest_display)
        method("ops_gui/sense.py", "Page", "resume_presentation")(page)
        page.present.assert_not_called()
        page.state.setText.assert_called_once_with("Watch is off.")
        page.log.appendPlainText.assert_called_once_with("last event")


class SaverTests(unittest.TestCase):
    def test_minimisation_cancels_workers_and_restarts_once_on_return(self):
        flag = threading.Event()
        page = SimpleNamespace(running=True, presentation_suspended=False, kind="mandelbrot", state={"flags": [flag]},
                               timer=Timer(True), reset=mock.Mock(), tick=mock.Mock(), _needs_reset=False)
        page.give_up = MethodType(method("ops_gui/screensaver.py", "Saver", "give_up"), page)
        suspend = method("ops_gui/screensaver.py", "Saver", "set_presentation_suspended", time=SimpleNamespace(monotonic=lambda: 100),
                         TICK_MS={"mandelbrot": 33})
        suspend(page, True)
        self.assertTrue(flag.is_set())
        self.assertFalse(page.timer.isActive())
        suspend(page, False)
        suspend(page, False)
        page.reset.assert_called_once()
        page.tick.assert_called_once()
        self.assertEqual(page.timer.starts, [(33,)])

    def test_already_queued_saver_tick_cannot_restart_cosmetic_work(self):
        tick = method("ops_gui/screensaver.py", "Saver", "tick")
        tick(SimpleNamespace(running=True, presentation_suspended=True))
        tick(SimpleNamespace(running=False, presentation_suspended=False))


if __name__ == "__main__":
    unittest.main()
