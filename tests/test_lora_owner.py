"""
Tests for --lora-owner (#528): the board has one LoRa radio, and the tool no longer assumes it belongs to
meshtasticd. Everything here runs on plain values or fakes; nothing is started, stopped or transmitted.
"""
import inspect
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import aiov2_ctl as a


def stacks(running=(), installed=("meshtastic",)):
    return {name: {"installed": name in installed, "running": name in running}
            for name in ("meshtastic", "meshcore", "reticulum")}


def levels(results):
    return [level for level, _ in results]


class OwnerSettingTests(unittest.TestCase):
    def test_meshtastic_unless_a_valid_other_choice_was_saved(self):
        self.assertEqual(a.lora_owner({}), "meshtastic")
        for bad in ("MeshCore", "lorawan", 1, None, True, ["meshcore"]):
            self.assertEqual(a.lora_owner({"lora_owner": bad}), "meshtastic", bad)
        for good in a.LORA_OWNERS:
            self.assertEqual(a.lora_owner({"lora_owner": good}), good)

    def test_every_owner_has_a_title_without_a_long_dash(self):
        self.assertEqual(set(a.LORA_OWNER_TITLES), set(a.LORA_OWNERS))
        for title in a.LORA_OWNER_TITLES.values():
            self.assertNotRegex(title, "[\u2013\u2014]")


class SudoUserTests(unittest.TestCase):
    def read(self, text, euid=0, user="shane"):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            os.makedirs(os.path.join(home, ".config", "aiov2_ctl"))
            if text is not None:
                with open(os.path.join(home, ".config", "aiov2_ctl", "config.json"), "w") as f:
                    f.write(text)
            return a._sudo_user_config(environ={"SUDO_USER": user} if user else {}, euid=euid,
                                       home_of=lambda name: home)

    def test_root_under_sudo_reads_the_users_choice(self):
        self.assertEqual(self.read('{"lora_owner": "meshcore"}'), {"lora_owner": "meshcore"})

    def test_it_is_only_looked_at_by_root_under_sudo(self):
        self.assertEqual(self.read('{"lora_owner": "meshcore"}', euid=1000), {})
        self.assertEqual(self.read('{"lora_owner": "meshcore"}', user=None), {})
        self.assertEqual(self.read('{"lora_owner": "meshcore"}', user="root"), {})

    def test_a_missing_or_broken_file_is_no_choice(self):
        for text in (None, "{not json", '["meshcore"]'):
            self.assertEqual(self.read(text), {})

    def test_the_system_setting_wins_and_a_bad_user_value_is_ignored(self):
        with mock.patch.object(a, "load_config", return_value={"lora_owner": "none"}), \
                mock.patch.object(a, "_sudo_user_config", return_value={"lora_owner": "meshcore"}) as user:
            self.assertEqual(a.lora_owner(), "none")
            user.assert_not_called()
        with mock.patch.object(a, "load_config", return_value={}), \
                mock.patch.object(a, "_sudo_user_config", return_value={"lora_owner": "meshcore"}):
            self.assertEqual(a.lora_owner(), "meshcore")
        with mock.patch.object(a, "load_config", return_value={}), \
                mock.patch.object(a, "_sudo_user_config", return_value={"lora_owner": "; rm -rf"}):
            self.assertEqual(a.lora_owner(), "meshtastic")


class FindingTests(unittest.TestCase):
    def test_owner_running_alone_is_fine(self):
        (level, msg), = a.lora_owner_findings("meshtastic", stacks(running=["meshtastic"]))
        self.assertEqual(level, "ok")
        self.assertIn("only mesh program running", msg)

    def test_nothing_running_is_only_a_note(self):
        self.assertEqual(levels(a.lora_owner_findings("meshcore", stacks(installed=["meshcore"]))), ["info"])

    def test_another_program_on_the_radio_is_a_warning_with_the_way_out(self):
        (level, msg), = a.lora_owner_findings("meshcore", stacks(running=["meshtastic"], installed=["meshtastic", "meshcore"]))
        self.assertEqual(level, "warn")
        self.assertIn("Meshtastic is running, but the radio is set to belong to MeshCore", msg)
        self.assertIn("aiov2_ctl --lora-owner meshtastic", msg)

    def test_two_at_once_is_called_out(self):
        results = a.lora_owner_findings("meshtastic", stacks(running=["meshtastic", "reticulum"]))
        self.assertEqual(levels(results), ["warn", "warn"])
        self.assertIn("one radio", results[0][1])

    def test_an_owner_that_is_not_installed_is_noted(self):
        results = a.lora_owner_findings("reticulum", stacks())
        self.assertIn(("info", "LoRa: the radio is set to belong to Reticulum, which does not look installed."), results)

    def test_none_as_owner_flags_anything_running(self):
        self.assertEqual(levels(a.lora_owner_findings("none", stacks(running=["meshtastic"]))), ["warn"])
        self.assertEqual(levels(a.lora_owner_findings("none", stacks())), ["info"])


class DetectionTests(unittest.TestCase):
    def test_detection_only_asks_and_never_changes(self):
        asked = []

        def ok(argv):
            asked.append(argv)
            return False
        result = a.lora_stacks(ok=ok, which=lambda name: None, exists=lambda path: False)
        self.assertEqual(result, stacks(installed=[]))
        for argv in asked:
            self.assertIn(argv[0], ("systemctl", "pgrep"))
            if argv[0] == "systemctl":
                self.assertIn(argv[1], ("cat", "is-active"))

    def test_each_stack_is_found_by_its_own_program(self):
        found = a.lora_stacks(ok=lambda argv: argv[:2] == ["pgrep", "-x"],
                              which=lambda name: "/usr/bin/x" if name in ("meshcore-console", "rnsd") else None,
                              exists=lambda path: False)
        self.assertEqual(found["meshcore"], {"installed": True, "running": False})
        self.assertEqual(found["reticulum"], {"installed": True, "running": True})
        self.assertEqual(found["meshtastic"], {"installed": False, "running": False})
        by_launcher = a.lora_stacks(ok=lambda argv: False, which=lambda name: None,
                                    exists=lambda path: path == a.MESHCORE_DESKTOP_PATH)
        self.assertTrue(by_launcher["meshcore"]["installed"])


class RailTests(unittest.TestCase):
    def switch_on(self, owner):
        out = io.StringIO()
        with mock.patch.object(a, "lora_owner", return_value=owner), \
                mock.patch.object(a.GpioController, "_run_service", return_value=0) as service, \
                mock.patch.object(a.time, "sleep"), redirect_stdout(out):
            a.GpioController.sync_lora_service(True)
        return service, out.getvalue()

    def test_rail_on_starts_meshtasticd_when_it_owns_the_radio(self):
        service, text = self.switch_on("meshtastic")
        service.assert_called_once_with("start", "meshtasticd.service")
        self.assertEqual(text, "")

    def test_rail_on_leaves_meshtasticd_alone_for_every_other_owner(self):
        for owner in ("meshcore", "reticulum", "none"):
            service, text = self.switch_on(owner)
            service.assert_not_called()
            self.assertIn("meshtasticd left stopped", text)
            self.assertIn(a.LORA_OWNER_TITLES[owner], text)

    def test_rail_off_still_stops_meshtasticd_whoever_owns_the_radio(self):
        with mock.patch.object(a, "lora_owner", return_value="meshcore"), \
                mock.patch.object(a.GpioController, "_run_service", return_value=0) as service, \
                mock.patch.object(a, "disable_mesh_autostart_if_default"):
            a.GpioController.sync_lora_service(False)
        service.assert_called_once_with("stop", "meshtasticd.service")


class CommandTests(unittest.TestCase):
    def run_command(self, state, running=(), saved=True, stop=0, enabled=False):
        out, err, config = io.StringIO(), io.StringIO(), {"mesh_on_boot": False}
        with mock.patch.object(a, "load_config", return_value=config), \
                mock.patch.object(a, "save_config", return_value=saved) as save, \
                mock.patch.object(a, "lora_stacks", return_value=stacks(running=running)), \
                mock.patch.object(a.GpioController, "_run_service", return_value=stop) as service, \
                mock.patch.object(a.GpioController, "_service_enabled", return_value=enabled), \
                redirect_stdout(out), redirect_stderr(err):
            code = a.lora_owner_command(state)
        return code, out.getvalue() + err.getvalue(), save, service, config

    def test_status_changes_nothing(self):
        code, text, save, service, _ = self.run_command("status", running=["meshtastic"])
        self.assertEqual(code, 0)
        save.assert_not_called()
        service.assert_not_called()
        self.assertIn("LoRa radio belongs to: Meshtastic (meshtastic)", text)
        self.assertIn("running", text)

    def test_handing_the_radio_away_stops_meshtasticd_and_starts_nothing(self):
        code, text, save, service, config = self.run_command("meshcore", running=["meshtastic"], enabled=True)
        self.assertEqual(code, 0)
        self.assertEqual(config["lora_owner"], "meshcore")
        save.assert_called_once()
        service.assert_called_once_with("stop", "meshtasticd.service")
        self.assertIn("Stopped meshtasticd", text)
        self.assertIn("--mesh-on-boot off", text)
        self.assertIn("does not start MeshCore for you", text)

    def test_nothing_is_stopped_when_meshtasticd_was_not_running(self):
        code, text, _, service, config = self.run_command("none")
        self.assertEqual((code, config["lora_owner"]), (0, "none"))
        service.assert_not_called()
        self.assertNotIn("does not start", text)

    def test_a_stop_that_failed_is_an_error_with_the_manual_way(self):
        code, text, _, _, _ = self.run_command("reticulum", running=["meshtastic"], stop=1)
        self.assertEqual(code, 1)
        self.assertIn("sudo systemctl stop meshtasticd", text)

    def test_giving_it_back_to_meshtastic_starts_nothing_and_warns_of_the_other(self):
        code, text, _, service, config = self.run_command("meshtastic", running=["meshcore"])
        self.assertEqual((code, config["lora_owner"]), (0, "meshtastic"))
        service.assert_not_called()
        self.assertIn("MeshCore still running", text)
        self.assertIn("Nothing was started now", text)

    def test_a_setting_that_could_not_be_saved_changes_nothing(self):
        code, text, _, service, _ = self.run_command("meshcore", running=["meshtastic"], saved=False)
        self.assertEqual(code, 1)
        service.assert_not_called()
        self.assertIn("Could not save", text)

    def test_the_command_never_starts_or_enables_anything(self):
        src = inspect.getsource(a.lora_owner_command) + inspect.getsource(a.lora_stacks)
        for word in ('"start"', '"enable"', '"restart"', "Popen", "set_feature", "set_gpio"):
            self.assertNotIn(word, src)

    def test_it_parses_with_status_as_the_default(self):
        for argv, expected in ((["--lora-owner"], "status"), (["--lora-owner", "MeshCore"], "meshcore")):
            with mock.patch.object(a, "lora_owner_command", return_value=0) as command, self.assertRaises(SystemExit):
                a.main(argv)
            command.assert_called_once_with(expected)
        with self.assertRaises(SystemExit) as stop, redirect_stderr(io.StringIO()):
            a.main(["--lora-owner", "lorawan"])
        self.assertNotEqual(stop.exception.code, 0)


class DoctorTests(unittest.TestCase):
    def test_meshtastic_advice_is_dropped_when_the_radio_belongs_to_something_else(self):
        self.assertEqual(a.check_mesh(True, False, "on", True, "meshcore"), [])
        self.assertTrue(a.check_mesh(True, False, "on", True))
        self.assertTrue(a.check_mesh(True, False, "on", True, "meshtastic"))


class AppTests(unittest.TestCase):
    def owner_from(self, stdout, fail=False):
        import types
        from ops_gui import meshcore_link

        def run(argv, **kw):
            self.assertEqual(argv, ["aiov2_ctl", "--lora-owner", "status"])
            if fail:
                raise OSError("no controller")
            return types.SimpleNamespace(returncode=0, stdout=stdout)
        return meshcore_link.radio_owner(run)

    def test_the_app_reads_the_owner_from_the_controllers_first_line(self):
        for owner in a.LORA_OWNERS:
            out = io.StringIO()
            with mock.patch.object(a, "lora_owner", return_value=owner), \
                    mock.patch.object(a, "lora_stacks", return_value=stacks()), redirect_stdout(out):
                a.print_lora_owner_status()
            self.assertEqual(self.owner_from(out.getvalue()), owner)

    def test_an_older_controller_or_no_answer_reads_as_meshtastic(self):
        self.assertEqual(self.owner_from("Usage: aiov2_ctl [command | FEATURE on|off]"), "meshtastic")
        self.assertEqual(self.owner_from(""), "meshtastic")
        self.assertEqual(self.owner_from("", fail=True), "meshtastic")

    def test_the_lora_tab_says_whose_radio_it_is_and_how_to_take_it_back(self):
        from ops_gui import meshcore_link
        self.assertEqual(meshcore_link.outside_owner_hint("meshtastic"), "")
        for owner in ("meshcore", "reticulum", "none"):
            hint = meshcore_link.outside_owner_hint(owner)
            self.assertIn("Meshtastic is left off", hint)
            self.assertIn("aiov2_ctl --lora-owner meshtastic", hint)
            self.assertNotRegex(hint, "[\u2013\u2014]")

    def test_the_mesh_hub_does_not_offer_meshtasticd_on_someone_elses_radio(self):
        from ops_gui import mesh_hub
        with mock.patch.object(mesh_hub.meshcore_link, "radio_owner", return_value="reticulum"), \
                mock.patch.object(mesh_hub.subprocess, "run", side_effect=AssertionError("asked systemd")):
            result = mesh_hub.start_engine("on")
        self.assertIn("Reticulum", result["hint"])
        self.assertIsNone(result["lora"])
        self.assertIsNone(result.get("_engine"))

    def test_the_engine_switch_tells_the_controller_before_it_touches_the_rail(self):
        import types
        from ops_agent import meshcore_engine as mc
        calls = []

        class Lock:
            def take(self):
                return True

            def drop(self):
                pass

        class Engine:
            connection_status = "ok"

            def connect(self):
                return True

            def close(self):
                return True

        def run(argv, **kw):
            calls.append(list(argv))
            active = argv[:2] == ["systemctl", "is-active"]
            return types.SimpleNamespace(returncode=3 if active else 0, stdout="")
        sw = mc.MeshSwitch(Engine, run=run, lock=Lock(), sleep=lambda s: None)
        self.assertTrue(sw.switch("meshcore")[0])
        self.assertLess(calls.index(["aiov2_ctl", "--lora-owner", "meshcore"]), calls.index(["aiov2_ctl", "LORA", "on"]))
        calls.clear()
        sw.switch("meshtastic")
        self.assertLess(calls.index(["aiov2_ctl", "--lora-owner", "meshtastic"]), calls.index(["aiov2_ctl", "LORA", "on"]))
        calls.clear()
        sw.switch("off")
        self.assertFalse([c for c in calls if "--lora-owner" in c])

    def test_settings_asks_before_handing_the_radio_over(self):
        from ops_gui import settings_sections as ss
        self.assertEqual([k for k, _ in ss.LORA_OWNER_CHOICES], list(a.LORA_OWNERS))
        for owner, _ in ss.LORA_OWNER_CHOICES:
            question = ss.lora_owner_question(owner)
            self.assertTrue(question.endswith("."))
            self.assertIn("started", question)
            self.assertNotRegex(question, "[\u2013\u2014]")
        self.assertIn("Hand the LoRa radio to nothing?", ss.lora_owner_question("none"))
        self.assertIn("stopped now", ss.lora_owner_question("meshcore"))
        self.assertNotIn("stopped now", ss.lora_owner_question("meshtastic"))
        self.assertEqual(ss.lora_owner_shown("a\nChange it with: x\nb"), "a\nb")
        src = inspect.getsource(ss.build_lora)
        self.assertLess(src.index("win.ask(lora_owner_question(owner))"), src.index('"--lora-owner", owner'))


if __name__ == "__main__":
    unittest.main()
