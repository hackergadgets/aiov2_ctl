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
import inspect
import os
import subprocess
import sys
import unittest
from unittest import mock
from tempfile import TemporaryDirectory
from pathlib import Path

from PyQt6.QtWidgets import QApplication, QLabel

from ops_gui import ai_console, app, data, skin, spectral_style, style
from tests._settle import close_window, settle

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


def test_close_window_disposes_even_pages_never_put_into_tabs():
    from PyQt6.QtWidgets import QWidget

    win = QWidget()
    win.pages = {"active": QWidget(win), "unticked": QWidget()}
    destroyed = []
    for name, page in win.pages.items():
        page.destroyed.connect(lambda _obj, key=name: destroyed.append(key))
    close_window(win)
    assert sorted(destroyed) == ["active", "unticked"]


class WindowWiring(unittest.TestCase):
    """Behavioural checks against a freshly built main window."""

    @classmethod
    def setUpClass(cls):
        cls.win = app.build_window()

    @classmethod
    def tearDownClass(cls):
        close_window(cls.win)
        del cls.win

    def setUp(self):
        self.win = type(self).win

    # Finding 1 (runtime): the real optional_tabs predicates all run with no arguments.
    def test_satellite_follow_only_transfers_directly_to_sdr(self):
        for destination in ("Home", "SDR"):
            win = mock.Mock(names=["Satellites", "SDR", "Home"], pages={"Satellites": mock.Mock()},
                            _satpass_active=False, _satpass_monitor=False)
            sync = type(self.win).satpass_sync
            win.current_name.return_value = "Satellites"
            sync(win)
            win.satpass_on.assert_called_once()
            win.current_name.return_value = "SDR"
            sync(win)
            sync(win)
            win.pages["Satellites"].monitor_sdr.assert_called_once()
            win.satpass_off.assert_not_called()
            win.current_name.return_value = destination
            if destination == "SDR":
                win.names.remove("Satellites")
            sync(win)
            win.satpass_off.assert_called_once()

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

    def test_ai_console_is_there_with_or_without_an_assistant(self):
        want = next(w for flag, w, _, _ in self.win.optional_tabs if flag == "ai_console_on")
        for assistants in ({}, {"codex": "/bin/codex"}):
            with mock.patch.object(ai_console, "available_assistants", return_value=assistants):
                self.assertTrue(want())

    def test_apps_package_completion_rescans_decoders(self):
        with mock.patch.object(self.win.dec_widget, "rescan") as rescan:
            self.win.apps_package_done("search", None, "")
            self.win.apps_package_done("reload", None, "")
            rescan.assert_not_called()
            self.win.apps_package_done("install", None, "")
            rescan.assert_called_once()
        with mock.patch.object(self.win, "dec_widget", None):
            self.win.apps_package_done("install", None, "")

    def test_clear_measurements_on_the_real_window(self):
        from PyQt6.QtWidgets import QPushButton
        faults = []
        with TemporaryDirectory() as folder:
            path = os.path.join(folder, "rail-power.json")
            with mock.patch.object(data, "rail_cache_path", return_value=path), \
                 mock.patch.object(self.win, "ask", return_value=True), \
                 mock.patch.object(sys, "excepthook", lambda *fault: faults.append(fault)):
                data.save_rail_power("GPS", {"delta": 0.2, "source": "battery"}, "today")
                for button in self.win.pages["Settings"].findChildren(QPushButton):
                    if button.text() == "Clear" and "measurement" in \
                             " ".join(w.text() for w in button.parentWidget().findChildren(QLabel)):
                        button.click()
                self.assertFalse(os.path.exists(path))
        self.assertEqual(faults, [])
        self.assertEqual(self.win.rail_cache, {})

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


class ThemeAndTabWiring(unittest.TestCase):
    def test_startup_and_overflow_in_both_skins(self):
        for look in (None, "orbiter"):
            with self.subTest(look=look):
                # A separate Qt process for each startup, just as when the app is relaunched.
                result = subprocess.run([sys.executable, "-c",
                                         "from tests.test_app_wiring_fixes import ThemeAndTabWiring; "
                                         f"ThemeAndTabWiring().check_startup_and_overflow({look!r})"],
                                        cwd=Path(APP_SOURCE).parents[1], capture_output=True, text=True,
                                        timeout=240)               # generous: a saturated -n 16 run is slow
                self.assertEqual(result.returncode, 0, result.stderr[-4000:])

    @mock.patch("ops_gui.port_activity.sample", new=lambda *args: {})
    def check_startup_and_overflow(self, look):
        with TemporaryDirectory() as directory, \
             mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "XDG_CACHE_HOME": directory}):
            data.save_settings({"theme": "dark", style.SPECTRAL_KEY: look or "", "font": "DejaVu Serif"})
            win = app.build_window()
            try:
                win.resize(1280, 480)
                win.show()
                QApplication.processEvents()
                self.assertEqual(spectral_style.current_look(), look)
                self.assertTrue(win.skin_unchanged(look))
                before = QApplication.instance().font()
                self.assertEqual(before.families()[0], "DejaVu Serif")
                with mock.patch.object(spectral_style, "apply") as apply:
                    win.set_spectral_look(look)
                apply.assert_not_called()
                self.assertEqual(QApplication.instance().font(), before)
                from PyQt6.QtCore import Qt
                from PyQt6.QtGui import QColor
                from ops_gui.edge_glow import UCONSOLE_PORT_MAP
                corner = win.tabs.cornerWidget(Qt.Corner.TopRightCorner)
                self.assertLess(corner.width(), 224)
                self.assertEqual(corner.layout().spacing(), 12)
                self.assertLessEqual(corner.layout().contentsMargins().left(), 2)
                win.read_optional_tabs()
                win.terminal_on = True
                win.rebuild_tabs()
                self.assertEqual(win.names.index(ai_console.TAB), win.names.index("Terminal") + 1)
                self.assertNotIn(ai_console.TAB, win.pages)
                with mock.patch.object(ai_console.assistants, "state", return_value="missing"):
                    win.tabs.setCurrentIndex(win.names.index(ai_console.TAB))
                    QApplication.processEvents()
                self.assertIn(ai_console.TAB, win.pages)
                win.set_flag("edge_glow", True)
                glow = win.edge_overlay
                self.assertEqual(glow.geometry(), win.rect())
                self.assertTrue(glow.isVisible())
                self.assertTrue(glow.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
                glow.refresh_ports(win.settings, {"source": "AC"})
                self.assertEqual(win.grab().toImage().pixelColor(1279, 292),
                                 QColor(style.TOKENS[style.theme()]["toast_good"]))
                win.sync_edge_glow()
                self.assertIs(win.edge_overlay, glow)
                win.set_flag("edge_glow_theme", False)
                self.assertIsNot(win.edge_overlay, glow)
                win.edge_overlay.refresh_ports(win.settings, {"source": "AC"})
                self.assertEqual(win.grab().toImage().pixelColor(1279, 292),
                                 QColor(UCONSOLE_PORT_MAP[2]["colour"]))
                win.set_flag("edge_glow", False)
                self.assertIsNone(win.edge_overlay)
                win.tabs.setCurrentIndex(0)
                names = list(win.pages)
                # Keep every page's tab for the whole check, not just this rebuild: the startup refresh's worker
                # thread queues bridge.comps/got back, and on a loaded machine they land later and call
                # rebuild_tabs() again; with the real tab list that drops the tabs and the bar stops overflowing.
                tab_names = mock.patch.object(data, "tab_names", return_value=names)
                tab_names.start()
                win.rebuild_tabs()
                settle(win, win=win)
                bar = win.tabs.tabBar()
                self.assertEqual(win.size().width(), 1280)
                self.assertEqual(win.size().height(), 480)
                drawer = win.nowplaying
                win.settings["reduce_motion"] = True
                drawer.tab.click()
                QApplication.processEvents()
                self.assertTrue(drawer.panel.isVisible())
                self.assertTrue(win.rect().contains(drawer.geometry()))
                self.assertFalse(drawer.grab().isNull())
                drawer.tab.click()
                self.assertFalse(drawer.panel.isVisible())
                # Overflow depends on the bar reaching its final laid-out width once the startup refresh is done.
                self.assertTrue(settle(win, until=bar.overflowing, win=win))
                initial = bar.tabRect(0).x()
                left, right = bar.scrollers()
                self.assertTrue(right.isEnabled())
                right.click()
                self.assertLess(bar.tabRect(0).x(), initial)
                left.click()
                self.assertEqual(bar.tabRect(0).x(), initial)
                win.tabs.setCurrentIndex(names.index("Settings"))
                QApplication.processEvents()
                tab = bar.tabRect(bar.currentIndex()).translated(bar.inset(), 0)
                lo, hi = bar.zone()
                self.assertGreaterEqual(tab.left(), lo)
                self.assertLessEqual(tab.right(), hi + 1)  # Qt shares the final border pixel
                win.set_depth_controls(True)
                QApplication.processEvents()
                self.assertEqual(corner.layout().spacing(), 6)
                self.assertLess(corner.width(), 154)
                self.assertEqual(win.size().width(), 1280)
                self.assertEqual(win.size().height(), 480)
                win.set_depth_controls(False)
                QApplication.processEvents()
                self.assertEqual(corner.layout().spacing(), 12)
                tab_names.stop()                                 # the Apps tab comes from the real tab list, not the forced overflow set
                win.settings["apps_tab"] = True
                win.rebuild_tabs()
                settle(win, win=win)
                win.tabs.setCurrentIndex(win.names.index("Apps"))
                store = win.pages["Apps"].store
                with mock.patch.object(store, "run"), mock.patch.object(win.dec_widget, "rescan") as rescan:
                    store.signals.result.emit("install", None, "")
                    rescan.assert_called_once()
            finally:
                win.close()
                QApplication.processEvents()

    def test_skin_cache_is_bounded_and_reuses_recent_paths(self):
        from ops_gui import pixel

        # apply_feature edits shared dictionaries in place. Restore each one even
        # when the cache assertion fails, before another test draws its colours.
        for table in (style.BASE_TOKENS, style.TOKENS, pixel.PALETTES, pixel.CONTRAST_PALETTES):
            for palette in table.values():
                self.enterContext(mock.patch.dict(palette))
        with TemporaryDirectory() as directory, \
             mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "XDG_CACHE_HOME": directory}):
            data.save_settings({"theme": "dark"})
            win = app.build_window()
            try:
                pixel_skin = inspect.getclosurevars(win.skin_for_theme).nonlocals["pixel_skin"]
                cache = inspect.getclosurevars(pixel_skin).nonlocals["skin_paths"]
                image = Path(directory) / "image.png"
                image.touch()
                with mock.patch.object(skin, "build", return_value={"tab": str(image)}) as build:
                    for number in range(12):
                        win.apply_feature(f"#{number + 0x123456:06x}")
                        win.skin_for_theme("dark")
                    self.assertLessEqual(len(cache), 8)
                    calls = build.call_count
                    win.skin_for_theme("dark")
                    self.assertEqual(build.call_count, calls)
                    win.apply_feature("#123456")
                    win.skin_for_theme("dark")
                    self.assertEqual(build.call_count, calls + 1)
            finally:
                close_window(win)


def app_plan():
    from ops_gui import resources
    return resources.Plan()


if __name__ == "__main__":
    unittest.main()
