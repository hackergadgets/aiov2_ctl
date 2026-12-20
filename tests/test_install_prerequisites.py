"""Installer dependency decisions with injected actions only. No packages, services or radios are changed."""
import json
import unittest
from unittest import mock

import aiov2_ctl as controller
from ops_gui import features


FACTS = {"desktop": True, "aio_board": True, "flipper": False}
STATE = {"user": "test-owner", "home": "/test/home", "app_source": "/test/checkout", "old_checkout": False,
         "installed": set(), "unavailable": set(), "present": set(), "sudoers_listening": False}


class DependencyExecutionTests(unittest.TestCase):
    def run_plan(self, keys, fail=None, status="failed", state=None, ctx=None):
        plan = controller.install_plan(keys, FACTS, state or STATE)
        calls = []
        def action_for(step):
            def action(step, context):
                calls.append(step["id"])
                if step["id"] == fail:
                    return status, "injected prerequisite outcome"
                if step["kind"] == "note":
                    return controller._act_note(step, context)
                return "done", ""
            return action
        outcomes = controller.run_install(plan, ctx if ctx is not None else {}, say=lambda *_: None, action_for=action_for)
        return plan, calls, outcomes

    def test_failed_app_packages_block_its_launcher_and_browser_but_independent_features_finish(self):
        plan, calls, outcomes = self.run_plan(["browser", "tray", "flipper"], "app.apt")
        self.assertNotIn("app.launchers", calls)
        self.assertNotIn("browser.apt", calls)
        self.assertNotIn("browser.on", calls)
        self.assertIn("tray.desktop-entry", calls)
        self.assertIn("flipper.udev", calls)
        statuses = {step["id"]: status for step, status, _ in outcomes}
        self.assertEqual(statuses["app.launchers"], "blocked")
        self.assertEqual(statuses["browser.on"], "blocked")
        rows = controller.feature_results(controller.resolve_features(["browser", "tray", "flipper"]), outcomes)
        self.assertEqual({key: status for key, status, _ in rows},
                         {"core": "installed", "tray": "installed", "app": "failed", "browser": "blocked", "flipper": "installed"})
        self.assertIn("browser", controller.format_results(rows))
        self.assertIn("blocked:", controller.format_results(rows))

    def test_completion_and_obsolete_checkout_cleanup_do_not_gate_independent_runtime_setup(self):
        for failure in ("core.completion", "app.old-folder"):
            with self.subTest(failure=failure):
                _, calls, outcomes = self.run_plan(["browser", "flipper"], failure, state=dict(STATE, old_checkout=True))
                self.assertIn("app.launchers", calls)
                self.assertIn("browser.on", calls)
                self.assertIn("flipper.udev", calls)
                self.assertEqual({key: status for key, status, _ in controller.feature_results(["browser", "flipper"], outcomes)},
                                 {"browser": "installed", "flipper": "installed"})

    def test_package_only_feature_is_blocked_when_controller_runtime_install_failed(self):
        _, calls, outcomes = self.run_plan(["gps"], "core.copy")
        self.assertNotIn("gps.apt", calls)
        self.assertIn("gps.hold", calls, "safety cleanup is never dependency-gated")
        self.assertEqual(controller.feature_results(["gps"], outcomes)[0][1], "blocked")
        self.assertIn("core.meta", calls, "the failure can still leave a diagnostic journal")

    def test_each_launcher_follows_only_its_own_packages_and_runtime_parents(self):
        plan = controller.install_plan(["app", "console"], FACTS, STATE)
        done = set()
        for step in plan:
            self.assertTrue(set(step["requires"]) <= done, step)
            done.add(step["id"])
        for step in (current for current in plan if current["kind"] == "launchers"):
            key = step["feature"]
            self.assertIn(f"{key}.apt", step["requires"])
            self.assertNotIn(f"{'console' if key == 'app' else 'app'}.apt", step["requires"])
            self.assertNotIn("core.completion", step["requires"])

    def test_failed_app_or_console_packages_do_not_block_the_working_sibling(self):
        for failing, working in (("app", "console"), ("console", "app")):
            with self.subTest(failing=failing):
                _, calls, outcomes = self.run_plan(["app", "console", "browser"], f"{failing}.apt",
                                                  state=dict(STATE, old_checkout=True))
                self.assertIn(f"{working}.launchers", calls)
                self.assertNotIn(f"{failing}.launchers", calls)
                self.assertNotIn("app.old-folder", calls, "keep old checkout until both replacements are usable")
                rows = {key: status for key, status, _ in controller.feature_results(["app", "console", "browser"], outcomes)}
                self.assertEqual(rows[working], "installed")
                self.assertEqual(rows[failing], "failed")
                self.assertEqual("browser.on" in calls, working == "app")
                if working == "app":
                    self.assertEqual(rows["browser"], "installed")

    def test_optional_package_note_is_satisfied_and_expected_unavailable_is_nonfatal(self):
        _, calls, outcomes = self.run_plan(["app", "console"], "console.apt", status="note")
        self.assertIn("app.launchers", calls)
        self.assertNotIn("blocked", [status for _, status, _ in outcomes])
        _, calls, outcomes = self.run_plan(["browser", "tray"], "app.apt", status="skipped")
        self.assertNotIn("browser.on", calls)
        rows = controller.feature_results(["app", "browser", "tray"], outcomes)
        self.assertEqual({key: status for key, status, _ in rows},
                         {"app": "not installed", "browser": "not installed", "tray": "installed"})

    def test_partial_package_failure_still_runs_service_hold_cleanup(self):
        plan = controller.install_plan(["gps"], FACTS, STATE)
        ctx, cleanup = {"added": set()}, []
        def action_for(step):
            def action(step, context):
                if step["id"] == "gps.apt":
                    context["added"].add("gpsd")
                    return "failed", "package partly installed"
                if step["kind"] == "service-off":
                    cleanup.append((step["id"], step["package"] in context["added"]))
                return "done", ""
            return action
        outcomes = controller.run_install(plan, ctx, say=lambda *_: None, action_for=action_for)
        self.assertEqual(cleanup, [("gps.hold", True)])
        self.assertEqual(controller.feature_results(["gps"], outcomes)[0][1], "failed")

    def test_retry_reevaluates_the_same_plan_and_can_complete_blocked_steps(self):
        plan, _, first = self.run_plan(["browser", "tray"], "app.apt")
        second_calls = []
        def action_for(step):
            def action(step, ctx):
                second_calls.append(step["id"])
                return "already", ""
            return action
        second = controller.run_install(plan, {}, say=lambda *_: None, action_for=action_for)
        self.assertIn("browser.on", second_calls)
        self.assertNotIn("blocked", [status for _, status, _ in second])
        self.assertIn("blocked", [status for _, status, _ in first])
        self.assertEqual(controller.feature_results(["browser"], second)[0][1], "already there")

    def test_exception_and_missing_prerequisite_block_without_resolving_or_running_action(self):
        step = {"id": "app.on", "feature": "app", "kind": "copy", "detail": "test", "root": False,
                "undo": "", "requires": ("absent.step",)}
        resolver = mock.Mock(side_effect=AssertionError("blocked actions must not be resolved"))
        outcomes = controller.run_install([step], {}, say=lambda *_: None, action_for=resolver)
        resolver.assert_not_called()
        self.assertEqual(outcomes[0][1], "blocked")
        self.assertIn("absent.step", outcomes[0][2])
        plan = controller.install_plan(["browser"], FACTS, STATE)
        def resolve(current):
            if current["id"] == "app.apt":
                raise OSError("resolver failed")
            return lambda s, c: ("done", "")
        outcomes = controller.run_install(plan, {}, say=lambda *_: None, action_for=resolve)
        self.assertEqual(next(status for step, status, _ in outcomes if step["id"] == "browser.on"), "blocked")

    def test_journal_includes_blocked_causes_and_retry_list(self):
        _, _, outcomes = self.run_plan(["browser"], "app.apt")
        journal = controller.build_install_journal("test-revision", ["browser"], outcomes, completed=False)
        self.assertEqual(json.loads(json.dumps(journal)), journal)
        browser = next(step for step in journal["steps"] if step["id"] == "browser.on")
        self.assertEqual(browser["status"], "blocked")
        self.assertIn("app.launchers", browser["blocked_by"])
        retry = controller.unfinished_steps({"journal": journal})
        self.assertIn("app.apt", retry)
        self.assertIn("browser.on", retry)

    def test_install_command_failure_exit_includes_blocked_features_but_unavailable_is_partial(self):
        for failure_status, expected in (("failed", 1), ("skipped", 0)):
            with self.subTest(status=failure_status):
                said = []
                def execute(plan, ctx, say):
                    def action_for(step):
                        return lambda s, c: (failure_status, "injected") if s["id"] == "app.apt" else ("done", "")
                    return controller.run_install(plan, ctx, say, action_for=action_for)
                code = controller.install_command(["--only", "browser,tray", "--yes"], facts=FACTS, state=STATE,
                                                  execute=execute, isatty=False, euid=0, say=said.append, known=[])
                self.assertEqual(code, expected)
                self.assertIn("blocked:", "\n".join(said))


class ReadinessReportTests(unittest.TestCase):
    def report(self, state, wanted):
        report = controller.features_report(state, {"features": wanted}, FACTS)
        parsed = features.parse_report(json.dumps(report))
        return {row["key"]: row for row in parsed["features"]}

    def test_requested_partial_and_usable_are_distinct_without_completion_gating_runtime(self):
        complete = dict(STATE, installed={"git", "python3-pyqt6", "fonts-spleen", "python3-numpy", "qt6-wayland"},
                        present={"exe", "app-files", "gui-shortcut", "desktop-entry"})
        rows = self.report(complete, ["core", "app", "tray"])
        self.assertEqual(rows["core"]["installation"], "partly")
        self.assertTrue(rows["core"]["usable"])
        self.assertTrue(rows["app"]["usable"])
        self.assertEqual(rows["app"]["prerequisites_missing"], [])
        for missing in ("python3-numpy", "qt6-wayland"):
            partial = dict(complete, installed=complete["installed"] - {missing})
            app = self.report(partial, ["core", "app"])["app"]
            self.assertFalse(app["usable"])
            self.assertEqual(features.action(app), "add")
        partial = dict(complete, installed={"git"})
        app = self.report(partial, ["core", "app"])["app"]
        self.assertTrue(app["installed"], "legacy switch/installation semantics remain compatible")
        self.assertEqual(app["installation"], "partly")
        self.assertFalse(app["usable"])
        self.assertTrue(features.state_text(app).startswith("Partly installed"))
        self.assertEqual(features.action(app), "add", "a partial install can be retried")
        requested = self.report(STATE, ["core", "app"])["app"]
        self.assertEqual(requested["installation"], "no")
        self.assertTrue(features.state_text(requested).startswith("Requested, not installed"))

    def test_complete_feature_with_missing_parent_is_not_reported_usable(self):
        state = dict(STATE, installed={"python3-pyqt6.qtwebengine"}, present={"exe", "browser-on", "browser-launcher"})
        browser = self.report(state, ["core", "app", "browser"])["browser"]
        self.assertEqual(browser["installation"], "yes")
        self.assertFalse(browser["usable"])
        self.assertIn("Ops app", browser["prerequisites_missing"])
        self.assertIn("prerequisites incomplete", features.state_text(browser))

    def test_unrequested_available_components_do_not_claim_missing_prerequisites(self):
        row = self.report(dict(STATE, installed={"python3-pyqt6", "qt6-wayland"}, present={"desktop-entry"}), ["core"])["tray"]
        self.assertFalse(row["wanted"])
        self.assertEqual(row["installation"], "yes")
        self.assertNotIn("prerequisites incomplete", features.state_text(row))


if __name__ == "__main__":
    unittest.main()
