"""
Tests for --radio-silence (#470). rfkill, systemctl and the GPIO are all mocked,
so no radio is touched and no uConsole is needed.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402

RFKILL = "bluetooth unblocked\nwlan unblocked\nwlan blocked\n"


class Rig:
    """A fake unit: rfkill state, the mesh service and the LORA rail, driven through mocked subprocess."""

    def __init__(self, wifi=True, bt=True, lora=True, mesh=True, fail=()):
        self.state = {"wlan": wifi, "bluetooth": bt}
        self.lora, self.mesh, self.fail, self.calls = lora, mesh, set(fail), []

    def doctor_cmd(self, cmd, timeout=10):
        if cmd[0] == "rfkill":
            return "".join(f"{k} {'unblocked' if v else 'blocked'}\n" for k, v in self.state.items())
        if cmd[:2] == ["systemctl", "is-active"]:
            return "active\n" if self.mesh else "inactive\n"
        return ""

    def run(self, cmd, **kw):
        self.calls.append(cmd)
        ok = tuple(cmd) not in self.fail
        if ok and cmd[0] == "rfkill":
            self.state[cmd[2]] = cmd[1] == "unblock"
        if ok and cmd[0] == "systemctl":
            self.mesh = cmd[1] == "start"
        return mock.Mock(returncode=0 if ok else 1)

    def set_gpio(self, pin, on):
        self.lora = on

    def patches(self, path):
        return [mock.patch.object(a, "_doctor_cmd", self.doctor_cmd),
                mock.patch.object(a.subprocess, "run", self.run),
                mock.patch.object(a.GpioController, "set_gpio", self.set_gpio),
                mock.patch.object(a.GpioController, "get_gpio", lambda pin: self.lora),
                mock.patch.object(a, "RADIO_SILENCE_PATH", path),
                mock.patch.object(a, "mark_rails_changed", lambda *x, **k: None),
                mock.patch.object(a.time, "sleep", lambda s: None),
                mock.patch.object(a.os, "geteuid", lambda: 0)]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "radio-silence.json")

    def tearDown(self):
        self.dir.cleanup()

    def cmd(self, rig, *args):
        for p in rig.patches(self.path):
            p.start()
            self.addCleanup(p.stop)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = a.radio_silence_command(list(args))
        return code, buf.getvalue()


class Parse(unittest.TestCase):
    def test_any_unblocked_counts(self):
        self.assertEqual(a.parse_rfkill_soft(RFKILL), {"wifi": True, "bluetooth": True})

    def test_missing_type_left_out(self):
        self.assertEqual(a.parse_rfkill_soft("wlan blocked\n"), {"wifi": False})
        self.assertEqual(a.parse_rfkill_soft(None), {})


class Silence(Base):
    def test_on_then_off_round_trip(self):
        rig = Rig()
        code, _ = self.cmd(rig, "on")
        self.assertEqual(code, 0)
        self.assertEqual(rig.state, {"wlan": False, "bluetooth": False})
        self.assertFalse(rig.lora or rig.mesh)
        self.assertTrue(json.load(open(self.path))["before"]["wifi"])
        code, out = self.cmd(rig, "status", "--json")
        self.assertTrue(json.loads(out)["silent"])
        code, _ = self.cmd(rig, "off")
        self.assertEqual(code, 0)
        self.assertEqual(rig.state, {"wlan": True, "bluetooth": True})
        self.assertTrue(rig.lora and rig.mesh)
        self.assertFalse(os.path.exists(self.path))

    def test_off_only_restores_what_was_on(self):
        rig = Rig(bt=False, lora=False, mesh=False)
        self.cmd(rig, "on")
        self.cmd(rig, "off")
        self.assertEqual(rig.state, {"wlan": True, "bluetooth": False})
        self.assertFalse(rig.lora or rig.mesh)
        self.assertNotIn(["rfkill", "unblock", "bluetooth"], rig.calls)

    def test_second_on_keeps_original_state(self):
        rig = Rig()
        self.cmd(rig, "on")
        self.cmd(rig, "on")                       # everything is off now; must not overwrite the save
        self.assertTrue(json.load(open(self.path))["before"]["bluetooth"])
        self.cmd(rig, "off")
        self.assertEqual(rig.state, {"wlan": True, "bluetooth": True})

    def test_failed_restore_keeps_saved_state(self):
        rig = Rig()
        self.cmd(rig, "on")
        rig.fail.add(("systemctl", "start", "meshtasticd"))
        code, out = self.cmd(rig, "off", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["failed"], ["mesh"])
        self.assertTrue(os.path.exists(self.path))
        rig.fail.clear()
        code, _ = self.cmd(rig, "off")
        self.assertEqual(code, 0)
        self.assertTrue(rig.mesh)
        self.assertFalse(os.path.exists(self.path))

    def test_save_failure_changes_nothing(self):
        rig = Rig()
        with mock.patch.object(a, "_atomic_write_json", side_effect=OSError("read only")):
            code, _ = self.cmd(rig, "on")
        self.assertEqual(code, 1)
        self.assertEqual(rig.calls, [])
        self.assertTrue(rig.lora)

    def test_off_when_not_silent(self):
        rig = Rig()
        code, out = self.cmd(rig, "off")
        self.assertEqual(code, 0)
        self.assertIn("not on", out)
        self.assertEqual(rig.calls, [])

    def test_status_reports_leak(self):
        rig = Rig()
        self.cmd(rig, "on")
        rig.state["wlan"] = True                  # something unblocked Wi-Fi behind our back
        _, out = self.cmd(rig, "status", "--json")
        st = json.loads(out)
        self.assertFalse(st["silent"])
        self.assertTrue(st["engaged"])
        self.assertEqual(st["transmitting"], ["wifi"])

    def test_bad_state(self):
        code, _ = self.cmd(Rig(), "maybe")
        self.assertEqual(code, 1)


class GuiSideTests(unittest.TestCase):
    """The header badge, the cheap state reader and the Power tab's command and wording (#470)."""

    def test_reader_follows_the_saved_state_file(self):
        from ops_gui import radio_snapshot
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "radio-silence.json")
            self.assertFalse(radio_snapshot.radio_silent(path))
            with open(path, "w") as f:
                json.dump({"before": {"wifi": True}, "since": 1}, f)
            self.assertTrue(radio_snapshot.radio_silent(path))

    def test_reader_path_matches_the_controller(self):
        from ops_gui import radio_snapshot
        self.assertEqual(radio_snapshot.RADIO_SILENCE_PATH, a.RADIO_SILENCE_PATH)

    def test_kit_state_carries_silent(self):
        from ops_gui import radio_snapshot
        win = mock.Mock(snap={}, res_held={}, mesh_hub=None, pages={})
        with mock.patch.object(radio_snapshot, "radio_silent", lambda *x: True):
            self.assertTrue(radio_snapshot.kit_state(win, wifi_up=False)["silent"])
        with mock.patch.object(radio_snapshot, "radio_silent", lambda *x: False):
            self.assertFalse(radio_snapshot.kit_state(win, wifi_up=False)["silent"])

    def test_sudoers_allows_exactly_the_gui_commands(self):
        from ops_gui import power_tools as pt
        text = a.build_sudoers("shane")
        for on in (True, False):
            args = pt.silence_args(on)
            self.assertEqual(args[:3], ["sudo", "-n", "aiov2_ctl"])
            self.assertIn(a.INSTALLED_PATH + " " + " ".join(args[3:]), text)
        self.assertEqual(pt.silence_args(True)[-2:], ["on", "--json"])
        self.assertEqual(pt.silence_args(False)[-2:], ["off", "--json"])

    def test_status_wording(self):
        from ops_gui import power_tools as pt
        self.assertIn("Nothing is transmitting", pt.silence_status_text({"silent": True, "engaged": True}))
        self.assertIn("Wi-Fi", pt.silence_status_text({"silent": False, "engaged": True, "transmitting": ["wifi"]}))
        self.assertEqual(pt.silence_status_text({"engaged": False, "transmitting": ["wifi", "lora"]}),
                         "OFF. Live: Wi-Fi, LoRa rail.")
        self.assertIn(pt.NA, pt.silence_status_text(None))

    def test_result_wording(self):
        from ops_gui import power_tools as pt
        self.assertEqual(pt.silence_result_text(True, 0, json.dumps({"ok": True, "failed": []})), "Radio silence on.")
        self.assertIn("Bluetooth", pt.silence_result_text(True, 1, json.dumps({"ok": False, "failed": ["bluetooth"]})))
        self.assertIn("Put back: Wi-Fi",
                      pt.silence_result_text(False, 0, json.dumps({"restored": ["wifi"], "failed": []})))
        self.assertIn("Saved state kept",
                      pt.silence_result_text(False, 1, json.dumps({"restored": [], "failed": ["mesh"]})))
        self.assertIn("setup-sudoers", pt.silence_result_text(True, 1, "sudo: a password is required"))
        self.assertIn("aiov2_ctl --update", pt.silence_result_text(True, 1, "Unknown option. Use --help"))


class BadgeTests(unittest.TestCase):
    def test_badge_first_and_bad_when_silent(self):
        from ops_gui import statusbar
        chips = statusbar.kit_chips({"silent": True, "sdr": False})
        self.assertEqual(chips[0], ("silence", "RADIO SILENT", "bad"))
        self.assertNotIn("silence", [k for k, _, _ in statusbar.kit_chips({"silent": False, "sdr": False})])


if __name__ == "__main__":
    unittest.main()
