"""Tests for the Power tab's pure helpers (ops_gui/power_tools.py). No Qt needed."""
import unittest

from ops_gui import data, power_tools as pt


def auto(name="balanced", rule=None, last=None, source="battery"):
    return {"rule": rule or {"enabled": False, "battery": "battery", "charging": "balanced"},
            "profile": {"name": name, "differs": []}, "last": last, "source": source}


class TabTests(unittest.TestCase):
    def test_power_comes_after_network(self):
        names = data.tab_names({}, False, home=True, network=True, power=True)
        self.assertEqual(names[names.index("Network") + 1], "Power")
        self.assertEqual(data.tab_names({}, False, power=True)[:2], ["Wi-Fi", "Power"])
        self.assertNotIn("Power", data.tab_names({}, False))

    def test_commands_are_the_controllers(self):
        self.assertEqual(pt.profile_args("battery"), ["sudo", "-n", "aiov2_ctl", "--power-profile", "battery"])
        self.assertEqual(pt.auto_set_args("charging", "performance"),
                         ["aiov2_ctl", "--power-auto", "set", "charging=performance"])
        self.assertEqual(pt.auto_switch_args(False), ["aiov2_ctl", "--power-auto", "off"])
        self.assertIn("--json", pt.REPORT_ARGS)


class WordingTests(unittest.TestCase):
    def test_readings_never_show_none(self):
        for report in ({}, None, {"battery": {"present": True}, "throttled": "0x0", "throttle_flags": []}):
            for label, value in pt.reading_rows(report):
                self.assertNotIn("None", value, label)
        rows = dict(pt.reading_rows({"throttled": "0x0", "throttle_flags": [{"text": "x", "set": False}]}))
        self.assertEqual(rows["Throttling"], "none")
        rows = dict(pt.reading_rows({"throttled": "0x1", "throttle_flags": [{"text": "Under-voltage", "set": True}]}))
        self.assertEqual(rows["Throttling"], "Under-voltage")

    def test_now_says_who_chose_the_mode(self):
        hand = {"profile": "performance", "by": "hand", "source": "battery"}
        on = {"enabled": True, "battery": "battery", "charging": "balanced"}
        self.assertEqual(pt.now_text(auto("performance", on, hand)),
                         "Performance, chosen by hand. The rule takes over again when you plug in or unplug.")
        self.assertEqual(pt.now_text(auto("performance", None, hand)), "Performance, chosen by hand.")
        self.assertEqual(pt.now_text(auto("battery", on, {"profile": "battery", "by": "rule", "source": "battery"})),
                         "Battery, set by the automatic rule (on battery).")
        self.assertEqual(pt.now_text(auto("balanced")), "Balanced.")
        self.assertIn("not available", pt.now_text(auto(None)))
        custom = auto("custom")
        custom["profile"]["differs"] = ["governor is userspace"]
        self.assertEqual(pt.now_text(custom), "Custom: governor is userspace.")

    def test_rule_text_says_it_is_not_a_service(self):
        self.assertIn("not by a system service", pt.rule_text(auto()))
        self.assertTrue(pt.rule_text(auto()).startswith("Off"))
        on = auto(rule={"enabled": True, "battery": "battery", "charging": "performance"})
        self.assertIn("performance on charge", pt.rule_text(on))

    def test_profile_lines(self):
        self.assertEqual(set(pt.PROFILE_LINES), set(pt.PROFILES))
        self.assertIn("lowest speed", pt.PROFILE_LINES["battery"])

    def test_result_text_uses_the_clis_words(self):
        self.assertIn("until the next reboot", pt.result_text("battery", True, ""))
        self.assertIn("no 'powersave'", pt.result_text("battery", False, "This unit has no 'powersave' CPU governor"))
        self.assertIn("--setup-sudoers", pt.result_text("battery", False, "sudo: a password is required"))

    def test_source_steady(self):
        s = pt.SourceSteady()
        self.assertFalse(s.feed("battery"))
        self.assertTrue(s.feed("battery"))
        self.assertFalse(s.feed("battery"))
        self.assertFalse(s.feed("charging"))
        self.assertFalse(s.feed("battery"))
        self.assertFalse(s.feed(None))
        self.assertFalse(s.feed(None))
        self.assertFalse(s.feed("charging"))
        self.assertTrue(s.feed("charging"))


class OldControllerTests(unittest.TestCase):
    def test_an_older_controller_is_recognised(self):
        self.assertTrue(pt.controller_too_old("Use --help"))
        self.assertTrue(pt.controller_too_old("AIO v2 Status\n...", expect_json=True))
        self.assertTrue(pt.controller_too_old("", expect_json=True))
        self.assertFalse(pt.controller_too_old('{"cpu": {}}', expect_json=True))
        self.assertFalse(pt.controller_too_old("Traceback (most recent call last):", expect_json=True))
        self.assertFalse(pt.controller_too_old("This unit has no 'powersave' CPU governor"))

    def test_a_profile_press_on_an_old_controller_says_update(self):
        self.assertEqual(pt.result_text("battery", False, "Use --help"), pt.TOO_OLD)
        self.assertIn("aiov2_ctl --update", pt.TOO_OLD)

    def test_the_switch_label_and_profile_lines_name_wifi_power_save(self):
        self.assertEqual(pt.SWITCH_LABEL, "Switch profile automatically")
        self.assertIn("Wi-Fi power save off", pt.PROFILE_LINES["balanced"])
        self.assertIn("Wi-Fi power save off", pt.PROFILE_LINES["performance"])

    def test_readings_show_current_as_a_magnitude(self):
        rows = dict(pt.reading_rows({"battery": {"present": True, "amps": 1.88, "direction": "out", "watts": 6.8}}))
        self.assertIn("1.88 A out", rows["Battery"])


class BenchTests(unittest.TestCase):
    def entry(self, single, profile="balanced", after=None):
        return {"profile": profile, "tests": {"cpu": {"single_score": single, "multi_score": None,
                                                      "before": {"temperature_c": 50.0},
                                                      "after": after or {"temperature_c": 60.0, "throttled": "0x0"}}}}

    def test_rows_compare_with_the_previous_run(self):
        rows = pt.bench_rows(self.entry(11.0), self.entry(10.0))
        self.assertEqual(rows[0], ("CPU, one core", "11.0 M steps/s", "10.0 M steps/s", "+10%"))
        self.assertEqual(rows[1][1], pt.NA)
        self.assertEqual(pt.bench_rows(self.entry(5))[0][2:], ("", ""))

    def test_notes_mention_throttling_and_draw(self):
        notes = pt.bench_notes(self.entry(1, after={"temperature_c": 81.0, "throttled": "0x4", "battery_watts": 6.5}))
        text = " ".join(notes)
        self.assertIn("throttled by the end", text)
        self.assertIn("6.50 W from the battery", text)
        self.assertEqual(pt.bench_notes(None), [])

    def test_parse_json(self):
        self.assertIsNone(pt.parse_json("nope"))
        self.assertEqual(pt.parse_json("[1]", list), [1])
        self.assertIsNone(pt.parse_json("[1]"))


if __name__ == "__main__":
    unittest.main()

