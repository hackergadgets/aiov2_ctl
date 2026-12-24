"""
Tests for the read only rail check (#527): a rail's pin being on is not the device behind it being there.
check_rail_devices takes plain values, so no hardware is needed.
"""
import inspect
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import aiov2_ctl as a

SDR = ("0bda", "2838")
CARD = ("0e8d", "7961")


def levels(results):
    return [level for level, _ in results]


class CheckRailDevicesTests(unittest.TestCase):
    def check(self, rails, ids=(), spi=True, mesh=None, gps=None):
        return a.check_rail_devices(rails, set(ids), spi, mesh, gps)

    def test_a_rail_that_is_off_is_not_looked_at(self):
        self.assertEqual(self.check({"SDR": "off", "USB": "off", "LORA": "off", "GPS": "off"}), [])
        self.assertEqual(self.check({"SDR": "unknown", "GPS": None}), [])

    def test_sdr_rail_on_with_the_receiver_on_usb_passes(self):
        for ids in ([SDR], [("0BDA", "2832")]):
            self.assertEqual(levels(self.check({"SDR": "on"}, ids)), ["ok"])

    def test_sdr_rail_on_with_no_receiver_is_a_warning_that_names_the_pin(self):
        (level, msg), = self.check({"SDR": "on"}, [CARD])
        self.assertEqual(level, "warn")
        self.assertIn("pin being on does not prove", msg)
        self.assertIn("faulty", msg)

    def test_usb_rail_without_the_card_is_only_a_note_as_nothing_may_be_fitted(self):
        (level, msg), = self.check({"USB": "on"})
        self.assertEqual(level, "info")
        self.assertIn("nothing fitted", msg)
        self.assertEqual(levels(self.check({"USB": "on"}, [CARD])), ["ok"])

    def test_lora_is_never_called_found_without_a_program_on_it(self):
        self.assertEqual(levels(self.check({"LORA": "on"}, spi=False)), ["warn"])
        self.assertEqual(levels(self.check({"LORA": "on"}, spi=True, mesh=False)), ["info"])
        (level, msg), = self.check({"LORA": "on"}, spi=True, mesh=True)
        self.assertEqual(level, "ok")
        self.assertIn("journalctl -u meshtasticd", msg)

    def test_gps_silent_is_a_warning_and_unreadable_is_a_note(self):
        self.assertEqual(levels(self.check({"GPS": "on"}, gps=True)), ["ok"])
        self.assertEqual(levels(self.check({"GPS": "on"}, gps=False)), ["warn"])
        self.assertEqual(levels(self.check({"GPS": "on"}, gps=None)), ["info"])

    def test_every_rail_on_reports_once_each(self):
        results = self.check({"SDR": "on", "USB": "on", "LORA": "on", "GPS": "on"}, [SDR, CARD], mesh=True, gps=True)
        self.assertEqual(levels(results), ["ok"] * 4)
        self.assertEqual([m.split(":")[0] for _, m in results], ["SDR", "USB", "LORA", "GPS"])

    def test_no_words_use_a_long_dash(self):
        for gps in (True, False, None):
            for ids in ([], [SDR, CARD]):
                for spi, mesh in ((False, None), (True, False), (True, True)):
                    for _, msg in self.check({"SDR": "on", "USB": "on", "LORA": "on", "GPS": "on"}, ids, spi, mesh, gps):
                        self.assertNotRegex(msg, "[\u2013\u2014]")


class GatherTests(unittest.TestCase):
    def test_only_rails_that_are_on_are_probed(self):
        with mock.patch.object(a, "gps_data_seen") as gps, mock.patch.object(a, "_doctor_cmd") as cmd, \
                mock.patch.object(a, "usb_ids_present", return_value=set()):
            self.assertEqual(a.gather_rail_devices({"GPS": "off", "LORA": "off", "SDR": "off", "USB": "off"}), [])
        gps.assert_not_called()
        cmd.assert_not_called()

    def test_gps_is_asked_for_on_the_boards_device(self):
        with mock.patch.object(a, "gps_data_seen", return_value=True) as gps, \
                mock.patch.object(a, "usb_ids_present", return_value=set()):
            self.assertEqual(levels(a.gather_rail_devices({"GPS": "on"})), ["ok"])
        self.assertEqual(gps.call_args.args[0], a.FEATURE_META["GPS"]["device"])

    def test_the_gps_gets_one_long_unbroken_listen(self):
        """gpsd needs about ten seconds to find the speed again, and reconnecting starts it over."""
        with mock.patch.object(a, "gps_data_seen", return_value=True) as gps, \
                mock.patch.object(a, "usb_ids_present", return_value=set()), \
                mock.patch.object(a, "read_rails", return_value={"GPS": "on"}), mock.patch("builtins.print"):
            self.assertEqual(a.rail_check_command(), 0)
        gps.assert_called_once()
        self.assertGreaterEqual(gps.call_args.args[1], 20)

    def test_the_whole_check_only_reads(self):
        for fn in (a.gather_rail_devices, a.check_rail_devices, a.rail_check_command, a.rail_on_followup,
                   a.gps_data_seen, a.rail_missing_note, a.rail_reads_off):
            src = inspect.getsource(fn)
            for word in ("set_feature", "set_gpio", "_run_service", "O_RDWR", "O_WRONLY", "tcsetattr",
                         "sudo"):
                self.assertNotIn(word, src, fn.__name__)
        self.assertIn("is-active", inspect.getsource(a.gather_rail_devices))

    def test_gps_data_seen_cannot_tell_when_nothing_opens(self):
        with mock.patch("socket.create_connection", side_effect=OSError), \
                mock.patch.object(a.os, "open", side_effect=OSError):
            self.assertIsNone(a.gps_data_seen("/dev/nonexistent", seconds=0.1))

    def test_gps_data_seen_reads_a_silent_and_a_talking_port(self):
        import os
        r, w = os.pipe()
        try:
            with mock.patch("socket.create_connection", side_effect=OSError), \
                    mock.patch.object(a.os, "open", side_effect=lambda *_: os.dup(r)):
                self.assertIs(a.gps_data_seen("x", seconds=0.05), False)
                os.write(w, b"$GNGGA,")
                self.assertIs(a.gps_data_seen("x", seconds=0.5), True)
        finally:
            os.close(r)
            os.close(w)


class CommandTests(unittest.TestCase):
    def run_check(self, rails, results):
        out = io.StringIO()
        with mock.patch.object(a, "read_rails", return_value=rails), \
                mock.patch.object(a, "gather_rail_devices", return_value=results), redirect_stdout(out):
            code = a.rail_check_command()
        return code, out.getvalue()

    def test_passes_when_every_rail_that_is_on_has_its_device(self):
        code, text = self.run_check({"GPS": "off", "LORA": "off", "SDR": "on", "USB": "off"}, [("ok", "SDR: fine.")])
        self.assertEqual(code, 0)
        self.assertIn("PASS  SDR: fine.", text)
        self.assertIn("SKIP  GPS: rail off", text)
        self.assertIn("read only", text)

    def test_fails_when_a_rail_is_on_without_its_device(self):
        code, text = self.run_check({"SDR": "on"}, [("warn", "SDR: missing."), ("info", "USB: note.")])
        self.assertEqual(code, 1)
        self.assertIn("FAIL  SDR: missing.", text)
        self.assertIn("INFO  USB: note.", text)
        self.assertIn("Nothing was switched or restarted", text)

    def test_says_so_when_no_rail_is_on(self):
        code, text = self.run_check({"GPS": "off", "LORA": "off", "SDR": "off", "USB": "off"}, [])
        self.assertEqual(code, 0)
        self.assertIn("No rail is on", text)
        self.assertNotIn("Every rail", text)

    def test_fails_plainly_when_the_rails_cannot_be_read(self):
        code, text = self.run_check(None, [])
        self.assertEqual(code, 1)
        self.assertIn("could not be read", text)

    def test_it_is_a_command_and_is_in_the_help(self):
        self.assertIn("--rail-check", inspect.getsource(a.main))
        self.assertIn("--rail-check", a.HELP_TEXT if hasattr(a, "HELP_TEXT") else inspect.getsource(a))


class FollowupTests(unittest.TestCase):
    def test_waits_for_a_slow_device_then_says_it_is_there(self):
        answers = [[("warn", "SDR: missing.")], [("warn", "SDR: missing.")], [("ok", "SDR: there.")]]
        out, err, naps = io.StringIO(), io.StringIO(), []
        with mock.patch.object(a, "gather_rail_devices", side_effect=answers) as gather, \
                mock.patch.object(a, "rail_reads_off", return_value=False), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertTrue(a.rail_on_followup("SDR", wait=30, sleep=naps.append))
        self.assertEqual(gather.call_count, 3)
        self.assertEqual(naps, [0.5, 0.5])
        self.assertEqual(gather.call_args.args[0], {"SDR": "on"})
        self.assertIn("SDR: there.", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_warns_on_stderr_when_the_device_never_appears(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(a, "gather_rail_devices", return_value=[("warn", "SDR: missing.")]), \
                mock.patch.object(a, "rail_reads_off", return_value=False), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertFalse(a.rail_on_followup("SDR", wait=0, sleep=lambda _s: None))
        self.assertIn("WARNING: SDR: missing.", out.getvalue())      # one stream, so the Ops app sees it

    def test_a_rail_something_switched_back_off_is_not_looked_for(self):
        with mock.patch.object(a, "rail_reads_off", return_value=True), \
                mock.patch.object(a, "gather_rail_devices") as gather:
            self.assertTrue(a.rail_on_followup("USB"))
            self.assertIsNone(a.rail_missing_note("USB"))
        gather.assert_not_called()

    def test_rail_reads_off_only_when_it_can_be_read_as_off(self):
        for state, expected in (("off", True), ("on", False), ("unknown", False)):
            with mock.patch.object(a.GpioController, "rail_state", return_value=state):
                self.assertIs(a.rail_reads_off("SDR"), expected)
        with mock.patch.object(a.GpioController, "rail_state", side_effect=RuntimeError):
            self.assertFalse(a.rail_reads_off("SDR"))
        self.assertFalse(a.rail_reads_off("NOPE"))

    def test_switching_a_rail_on_from_the_command_line_looks_for_its_device(self):
        with mock.patch.object(a.GpioController, "set_feature", return_value=0) as set_feature, \
                mock.patch.object(a, "rail_on_followup") as followup:
            a.main(["SDR", "on"])
            a.main(["SDR", "off"])
        self.assertEqual(set_feature.call_count, 2)
        followup.assert_called_once_with("SDR")

    def test_a_rail_that_failed_to_switch_is_not_followed_up(self):
        with mock.patch.object(a.GpioController, "set_feature", return_value=1), \
                mock.patch.object(a, "rail_on_followup") as followup, self.assertRaises(SystemExit):
            a.main(["SDR", "on"])
        followup.assert_not_called()


class TrayTests(unittest.TestCase):
    def switch(self, checked, status=0, note="SDR: missing."):
        notes, timers, switched = [], [], []
        result = a.tray_switch_rail("SDR", checked, notes.append, lambda ms, fn: timers.append((ms, fn)),
                                    switch=lambda f, on: switched.append((f, on)) or status,
                                    missing=lambda f: note)
        return result, notes, timers, switched

    def test_switching_on_looks_once_later_and_tells_the_user(self):
        result, notes, timers, switched = self.switch(True)
        self.assertEqual((result, switched, notes), (0, [("SDR", True)], []))
        (ms, look), = timers
        self.assertEqual(ms, a.TRAY_RAIL_LOOK_MS)
        look()
        self.assertEqual(notes, ["SDR: missing."])

    def test_a_device_that_turned_up_says_nothing(self):
        _, notes, timers, _ = self.switch(True, note=None)
        timers[0][1]()
        self.assertEqual(notes, [])

    def test_switching_off_or_failing_to_switch_looks_for_nothing(self):
        self.assertEqual(self.switch(False)[2], [])
        self.assertEqual(self.switch(True, status=1)[2], [])

    def test_usb_goes_on_through_its_brown_out_guard_and_nothing_else_does(self):
        said = []
        with mock.patch.object(a, "usb_rail_on_guarded", side_effect=lambda say: say("Browned out.") or 0) as guard, \
                mock.patch.object(a.GpioController, "set_feature", return_value=0) as plain:
            a.tray_switch_rail("USB", True, said.append, lambda ms, fn: None)
            self.assertEqual((said, plain.call_count), (["Browned out."], 0))
            a.tray_switch_rail("USB", False, said.append, lambda ms, fn: None)
            a.tray_switch_rail("SDR", True, said.append, lambda ms, fn: None)
        self.assertEqual(guard.call_count, 1)
        self.assertEqual([c.args for c in plain.call_args_list], [("USB", False), ("SDR", True)])

    def test_slow_tray_work_runs_off_the_trays_thread_and_answers_on_it(self):
        import threading
        ran, posted, got = [], [], []
        a.tray_work(lambda: ran.append(threading.current_thread()) or 7, got.append, posted.append).join(5)
        self.assertIsNot(ran[0], threading.current_thread())
        self.assertEqual(got, [], "nothing is shown from the other thread")
        posted[0]()
        with mock.patch("builtins.print"):
            a.tray_work(lambda: 1 / 0, got.append, posted.append).join(5)
        posted[1]()
        self.assertEqual(got, [7, None])

    def test_no_tray_menu_action_waits_for_a_command_itself(self):
        src = inspect.getsource(a.run_gui)
        self.assertEqual(src.count("call_command("), src.count("tray_work(lambda: call_command("))
        self.assertEqual(src.count("GpioController._run_service("), src.count("tray_work(lambda: GpioController._run_service("))

    def test_both_tray_switches_go_through_it(self):
        src = inspect.getsource(a.run_gui)
        self.assertEqual(src.count("lambda checked, f=f: switch_rail(f, checked)"), 2)
        self.assertEqual(src.count("tray_work(lambda: tray_switch_rail(f, checked,"), 1)
        self.assertNotIn("GpioController.set_feature(f, checked)", src)

    def test_the_tray_note_is_one_look_at_a_rail_that_is_on(self):
        with mock.patch.object(a, "rail_reads_off", return_value=False), \
                mock.patch.object(a, "gather_rail_devices", return_value=[("info", "x"), ("warn", "GPS: silent.")]):
            self.assertEqual(a.rail_missing_note("GPS"), "GPS: silent.")
        with mock.patch.object(a, "rail_reads_off", return_value=False), \
                mock.patch.object(a, "gather_rail_devices", return_value=[("ok", "fine")]):
            self.assertIsNone(a.rail_missing_note("GPS"))


if __name__ == "__main__":
    unittest.main()
