"""Regressions for the app-wiring fixes in ops_gui/app.py.

These cover five faults found in the main window shell:

1. the Offline maps optional-tab predicate must be zero-argument, or read_optional_tabs (which calls
   want() with no arguments) raises TypeError on every window construction;
2. the Satellites tab reads win.gps, so sdr_sync must mirror the live GPS engine onto win.gps;
3. turning the Phone web access gate off must shut the running listener, not just its refresh timer;
4. toggling the radio/decoders/transmit/map tab gates through set_flag must reconcile the tab strip;
5. a tab-strip rebuild that drops the selected optional tab must drive every panel's lifecycle
   synchroniser, not only the SDR one, so a removed tab's timer/audio/download is stopped.

Nothing here needs a screen; the window is built once on the offscreen Qt platform.
"""
import ast
import os
import unittest
from unittest import mock

from PyQt6.QtWidgets import QApplication

from ops_gui import app, data

_QAPP = QApplication.instance() or QApplication([])

APP_SOURCE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ops_gui", "app.py")


class OptionalTabArityStatic(unittest.TestCase):
    """The offline_tiles predicate arity bug, caught straight from the source so no window is needed."""

    def test_every_optional_tabs_predicate_is_zero_argument(self):
        # read_optional_tabs calls each predicate as want() with no arguments, so a predicate that
        # requires a positional argument (the original `lambda s: ...`) raises TypeError at window build.
        tree = ast.parse(open(APP_SOURCE, encoding="utf-8").read())
        tuples = [node.value for node in ast.walk(tree)
                  if isinstance(node, ast.Assign)
                  and any(isinstance(t, ast.Attribute) and t.attr == "optional_tabs" for t in node.targets)]
        self.assertTrue(tuples, "could not find the self.optional_tabs assignment")
        lambdas = []
        for tup in tuples:
            self.assertIsInstance(tup, ast.Tuple)
            for entry in tup.elts:
                self.assertIsInstance(entry, ast.Tuple)
                predicate = entry.elts[1]          # (flag, want, tab, build)
                if isinstance(predicate, ast.Lambda):
                    lambdas.append(predicate)
        self.assertTrue(lambdas, "expected at least one lambda predicate (offline_tiles)")
        for lam in lambdas:
            a = lam.args
            required = len(a.args) - len(a.defaults)
            self.assertEqual(required, 0, "optional_tabs predicate must take no required arguments")
            self.assertEqual(a.posonlyargs, [], "optional_tabs predicate must take no positional-only arguments")

    def test_read_optional_tabs_calls_want_with_no_arguments(self):
        tree = ast.parse(open(APP_SOURCE, encoding="utf-8").read())
        func = next((n for n in ast.walk(tree)
                     if isinstance(n, ast.FunctionDef) and n.name == "read_optional_tabs"), None)
        self.assertIsNotNone(func)
        calls = [n for n in ast.walk(func)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "want"]
        self.assertTrue(calls, "read_optional_tabs should call want()")
        for call in calls:
            self.assertEqual(call.args, [])
            self.assertEqual(call.keywords, [])


class WindowWiring(unittest.TestCase):
    """Behavioural checks against a freshly built main window."""

    @classmethod
    def setUpClass(cls):
        cls.win = app.build_window()

    def setUp(self):
        self.win = type(self).win

    # Finding 1 (runtime): the real optional_tabs predicates all run with no arguments.
    def test_read_optional_tabs_runs_over_the_real_predicates(self):
        self.win.read_optional_tabs()                       # must not raise TypeError
        for flag, _, _, _ in self.win.optional_tabs:
            self.assertIsInstance(getattr(self.win, flag), bool)

    def test_offline_tiles_predicate_tracks_settings(self):
        want = next(w for f, w, _, _ in self.win.optional_tabs if f == "offline_tiles")
        saved = dict(self.win.settings)
        try:
            self.win.settings["offline_tiles"] = True
            self.assertTrue(want())
            self.win.settings["offline_tiles"] = False
            self.assertFalse(want())
        finally:
            self.win.settings.clear()
            self.win.settings.update(saved)

    # Finding 2: sdr_sync mirrors the live GPS engine onto win.gps for the Satellites tab.
    def test_sdr_sync_mirrors_the_live_gps_engine_onto_win_gps(self):
        sentinel = object()
        self.win.snap = {"rails": {}}
        with mock.patch("ops_gui.resources.plan", return_value=app_plan()):
            self.win.gps_widget.live.gps = sentinel
            self.win.sdr_sync()
            self.assertIs(self.win.gps, sentinel)
            self.win.gps_widget.live.gps = None             # engine down: win.gps degrades to None
            self.win.sdr_sync()
            self.assertIsNone(self.win.gps)

    def test_explicit_sdr_rail_off_stops_background_audio_before_power_off(self):
        for holder in ("SDR", "Radio"):
            with self.subTest(holder=holder), \
                 mock.patch.object(self.win, "snap", {"rails": {"SDR": "on"}}), \
                 mock.patch.object(self.win, "res_held", {"sdr": holder}), \
                 mock.patch.object(self.win, "auto_rails", {"SDR"}), \
                 mock.patch.object(self.win, "rail_busy", False), \
                 mock.patch.object(self.win, "current_name", return_value="Home"), \
                 mock.patch.object(self.win, "ask", return_value=True) as ask, \
                 mock.patch.object(self.win, "sdr_on") as start, \
                 mock.patch.object(self.win, "sdr_off") as stop, \
                 mock.patch.object(self.win, "run_rail_job") as job:
                self.win.sdr_sync()  # Leaving the listening tab keeps the receiver alive.
                start.assert_called_once()
                stop.assert_not_called()
                ask.assert_not_called()
                ask.return_value = False
                self.win.toggle_rail("SDR")  # A declined confirmation keeps it alive too.
                stop.assert_not_called()
                job.assert_not_called()
                self.assertEqual(self.win.res_held, {"sdr": holder})

                def power_off(_message, _fn):
                    stop.assert_called_once()
                    self.assertNotIn("sdr", self.win.res_held)

                ask.return_value = True
                job.side_effect = power_off
                self.win.toggle_rail("SDR")
                job.assert_called_once()
                start.reset_mock()
                ask.reset_mock()
                self.win.sdr_sync()  # A refresh may still have the previous snapshot.
                self.win.snap = {"rails": {"SDR": "off"}}
                self.win.sdr_sync()
                start.assert_not_called()
                ask.assert_not_called()
                job.assert_called_once()
                self.assertNotIn("sdr", self.win.res_held)

    # Finding 3: turning the web access gate off shuts the running listener itself.
    def test_disabling_web_access_closes_the_listener(self):
        page = self.win.pages.get("Web access")
        self.assertIsNotNone(page)
        closed = {"n": 0}
        real_wa = page.wa

        class FakeWa:
            def close(self):
                closed["n"] += 1

        page.wa = FakeWa()
        try:
            with mock.patch("ops_gui.data.save_settings", return_value=True), \
                 mock.patch("ops_gui.data.load_settings", return_value=dict(self.win.settings)):
                self.win.set_flag("webaccess_enabled", False)
            self.assertEqual(closed["n"], 1, "the backend listener should be closed when the gate goes off")
        finally:
            page.wa = real_wa

    # Finding 4: toggling the tab-gate flags through set_flag reconciles the tab strip.
    def test_set_flag_reconciles_strip_for_each_tab_gate(self):
        for key in ("radio_tab", "decoders_tab", "transmit_tab", "map_tab"):
            with self.subTest(key=key):
                with mock.patch("ops_gui.data.save_settings", return_value=True), \
                     mock.patch("ops_gui.data.load_settings", return_value=dict(self.win.settings)), \
                     mock.patch.object(self.win, "rebuild_tabs") as rebuilt:
                    self.win.set_flag(key, True)
                    rebuilt.assert_called()

    # Finding 5: a rebuild drives every panel lifecycle synchroniser, not only the SDR one.
    def test_rebuild_tabs_runs_every_panel_synchroniser(self):
        syncs = ("sdr_sync", "radio_sync", "decoders_sync", "transmit_sync", "satpass_sync",
                 "favourites_sync", "files_sync", "webaccess_sync", "toolindex_sync", "tiles_sync")
        patchers = {name: mock.patch.object(self.win, name) for name in syncs}
        started = {name: p.start() for name, p in patchers.items()}
        self.addCleanup(lambda: [p.stop() for p in patchers.values()])
        self.win.names = ["__force_rebuild__"]               # force the full rebuild path, not the early return
        self.win.rebuild_tabs()
        for name, spy in started.items():
            self.assertTrue(spy.called, f"{name} should run on a tab-strip rebuild")


def app_plan():
    from ops_gui import resources
    return resources.Plan()


if __name__ == "__main__":
    unittest.main()
