"""Tests for the headless debug CLI's pure formatting and argument parsing (ops_gui.reports)."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import reports  # noqa: E402

DISCHARGING = {"capacity": 55, "capacity_source": "gauge", "direction": "discharging",
               "voltage": 3.9, "current": 1.2, "power": 4.6}
CHARGING = {"capacity": 70, "capacity_source": "gauge", "direction": "charging",
            "voltage": 4.1, "current": 0.8, "power": 3.3}
ESTIMATED = dict(DISCHARGING, capacity_source="voltage")


class ResolveCrashTests(unittest.TestCase):
    def test_empty(self):
        self.assertIsNone(reports.resolve_crash([], "latest"))
        self.assertIsNone(reports.resolve_crash([], None))

    def test_latest_is_newest_last(self):
        names = ["a.txt", "b.txt", "c.txt"]
        self.assertEqual(reports.resolve_crash(names, "latest"), "c.txt")
        self.assertEqual(reports.resolve_crash(names, None), "c.txt")

    def test_one_based_number(self):
        names = ["a.txt", "b.txt", "c.txt"]
        self.assertEqual(reports.resolve_crash(names, "1"), "a.txt")
        self.assertEqual(reports.resolve_crash(names, "3"), "c.txt")

    def test_out_of_range_and_junk(self):
        names = ["a.txt"]
        self.assertIsNone(reports.resolve_crash(names, "2"))
        self.assertIsNone(reports.resolve_crash(names, "0"))
        self.assertIsNone(reports.resolve_crash(names, "nope"))

    def test_by_file_name(self):
        names = ["a.txt", "b.txt"]
        self.assertEqual(reports.resolve_crash(names, "b.txt"), "b.txt")


class CrashTextTests(unittest.TestCase):
    def test_list_empty(self):
        self.assertEqual(reports.crash_list_text([]), "No crash reports saved.")

    def test_list_numbered(self):
        out = reports.crash_list_text(["a.txt", "b.txt"])
        self.assertIn("2 crash reports saved", out)
        self.assertIn("1. a.txt", out)
        self.assertIn("2. b.txt", out)

    def test_list_singular(self):
        self.assertIn("1 crash report saved", reports.crash_list_text(["a.txt"]))

    def test_show_has_title_and_body(self):
        tb = 'Traceback (most recent call last):\n  File "wifi_ui.py", line 3, in refresh\nKeyError: 1'
        out = reports.crash_show_text("crash-1.txt", tb)
        self.assertIn("=== crash-1.txt", out)
        self.assertIn("Crash ", out)       # the fingerprint title
        self.assertIn("KeyError", out)


class GpsWordsTests(unittest.TestCase):
    def test_off(self):
        self.assertEqual(reports.gps_words({"on": False}), "off")

    def test_no_gpsd(self):
        self.assertEqual(reports.gps_words({"on": True, "present": False}), "on, gpsd not reachable")

    def test_fix(self):
        self.assertEqual(reports.gps_words({"on": True, "present": True, "mode": 3, "sats": 7}),
                         "3D fix, 7 satellites used")
        self.assertEqual(reports.gps_words({"on": True, "present": True, "mode": 2, "sats": 0}), "2D fix")
        self.assertEqual(reports.gps_words({"on": True, "present": True, "mode": 1, "sats": None}), "no fix")


class BatteryTimeTests(unittest.TestCase):
    def test_discharging_with_size(self):
        label, words = reports.battery_time(DISCHARGING, 0.5)
        self.assertEqual(label, "time left")
        self.assertTrue(words)      # 55% * 0.5 Wh / 4.6 W ~ 6 h

    def test_discharging_without_size(self):
        label, words = reports.battery_time(DISCHARGING, None)
        self.assertEqual(label, "time left")
        self.assertIsNone(words)

    def test_charging_has_no_single_reading_estimate(self):
        label, words = reports.battery_time(CHARGING, 0.5)
        self.assertEqual(label, "time to full")
        self.assertIsNone(words)

    def test_no_power(self):
        self.assertEqual(reports.battery_time(None, 0.5), (None, None))


class BatteryFormatTests(unittest.TestCase):
    def test_no_reading(self):
        self.assertEqual(reports.battery_lines(None), ["Battery: no reading. Check the battery contacts."])
        self.assertEqual(reports.battery_dict(None), {"reading": False})

    def test_lines_discharging(self):
        out = "\n".join(reports.battery_lines(DISCHARGING, 0.5, {"GPS": 1.1, "USB": 0.4}))
        self.assertIn("55% (from the gauge)", out)
        self.assertIn("discharging", out)
        self.assertIn("3.9 V", out)
        self.assertIn("Time left :", out)
        self.assertIn("GPS: 1.1 W", out)
        self.assertIn("USB: 0.4 W", out)

    def test_lines_estimated(self):
        out = "\n".join(reports.battery_lines(ESTIMATED, 0.5))
        self.assertIn("~55%", out)
        self.assertIn("estimated from the cell voltage", out)

    def test_dict_shape(self):
        d = reports.battery_dict(DISCHARGING, 0.5, {"GPS": 1.1})
        self.assertTrue(d["reading"])
        self.assertEqual(d["percent"], 55)
        self.assertFalse(d["percent_estimated"])
        self.assertEqual(d["direction"], "discharging")
        self.assertEqual(d["time_label"], "time left")
        self.assertEqual(d["rail_draws"], {"GPS": 1.1})

    def test_rail_draw_lines_sorted(self):
        self.assertEqual(reports.rail_draw_lines({"USB": 0.4, "GPS": 1.1}),
                         ["GPS: 1.1 W", "USB: 0.4 W"])
        self.assertEqual(reports.rail_draw_lines({}), [])


class HomeFormatTests(unittest.TestCase):
    def facts(self, **over):
        base = {"rails": {"GPS": "on", "LORA": "off", "SDR": "off", "USB": "on"},
                "power": DISCHARGING, "wh_per_pct": 0.5, "draws": {"GPS": 1.1},
                "cpu": 12.0, "temp": 46.0, "load": 0.8,
                "wifi": {"connected": True, "ssid": "home", "signal": 72},
                "gps": {"on": True, "present": True, "mode": 3, "sats": 7},
                "services": {"sdr_mhz": None, "mesh": True, "running": []}}
        base.update(over)
        return base

    def test_lines_cover_every_tile(self):
        out = "\n".join(reports.home_lines(self.facts()))
        self.assertIn("Rails     : GPS:ON", out)
        self.assertIn("Battery   : 55%", out)
        self.assertIn("4.6 W discharging", out)
        self.assertIn("CPU/temp  : 12%", out)
        self.assertIn("46 C", out)
        self.assertIn("Wi-Fi     : home (72%)", out)
        self.assertIn("GPS       : 3D fix, 7 satellites used", out)
        self.assertIn("Services  : meshtasticd", out)

    def test_no_power_and_no_wifi(self):
        out = "\n".join(reports.home_lines(self.facts(power=None, wifi={"connected": False})))
        self.assertIn("Battery   : no reading", out)
        self.assertIn("Wi-Fi     : not connected", out)

    def test_services_sdr(self):
        out = "\n".join(reports.home_lines(self.facts(services={"sdr_mhz": 433.92, "mesh": False, "running": []})))
        self.assertIn("SDR 433.920 MHz", out)

    def test_services_none(self):
        out = "\n".join(reports.home_lines(self.facts(services={"sdr_mhz": None, "mesh": False, "running": []})))
        self.assertIn("Services  : none detected", out)

    def test_dict_shape(self):
        d = reports.home_dict(self.facts())
        self.assertEqual(d["rails"]["USB"], "on")
        self.assertEqual(d["cpu_percent"], 12.0)
        self.assertEqual(d["gps"], "3D fix, 7 satellites used")
        self.assertTrue(d["battery"]["reading"])


class AppStatusTests(unittest.TestCase):
    def test_not_running(self):
        self.assertEqual(reports.app_status_lines([]),
                         ["App: not running (no ops_gui or tray process found)."])

    def test_running_with_display(self):
        out = reports.app_status_lines([{"pid": 9, "kind": "app", "display": ":0"}])
        self.assertIn("app running, pid 9 on :0", out[0])

    def test_running_without_display(self):
        out = reports.app_status_lines([{"pid": 9, "kind": "tray", "display": None}])
        self.assertIn("no display", out[0])


class ParseCrashTests(unittest.TestCase):
    def test_default_list(self):
        self.assertEqual(reports.parse_crash_args([]), ("list", None, False, False))

    def test_json_and_yes_stripped(self):
        self.assertEqual(reports.parse_crash_args(["clear", "--yes"]), ("clear", None, False, True))
        self.assertEqual(reports.parse_crash_args(["list", "--json"]), ("list", None, True, False))

    def test_show_number(self):
        self.assertEqual(reports.parse_crash_args(["show", "2"]), ("show", "2", False, False))

    def test_show_defaults_to_latest(self):
        self.assertEqual(reports.parse_crash_args(["show"]), ("show", "latest", False, False))

    def test_latest(self):
        self.assertEqual(reports.parse_crash_args(["latest", "--json"]), ("latest", "latest", True, False))


class ParseAppTests(unittest.TestCase):
    def test_default_status(self):
        self.assertEqual(reports.parse_app_args([]), ("status", 200, None))

    def test_restart(self):
        self.assertEqual(reports.parse_app_args(["restart"]), ("restart", 200, None))

    def test_log_default_count(self):
        self.assertEqual(reports.parse_app_args(["log"]), ("log", 200, None))

    def test_log_with_count(self):
        self.assertEqual(reports.parse_app_args(["log", "-n", "50"]), ("log", 50, None))

    def test_log_bad_count(self):
        sub, count, err = reports.parse_app_args(["log", "-n", "x"])
        self.assertIsNone(count)
        self.assertTrue(err)

    def test_unknown(self):
        sub, count, err = reports.parse_app_args(["wat"])
        self.assertTrue(err)


class ParseReportTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(reports.parse_report_args([]), (None, False, None))

    def test_save_and_issue(self):
        self.assertEqual(reports.parse_report_args(["--save", "/tmp/r.md", "--issue-url"]),
                         ("/tmp/r.md", True, None))

    def test_unknown(self):
        save, issue, err = reports.parse_report_args(["--nope"])
        self.assertTrue(err)

    def test_save_without_value(self):
        save, issue, err = reports.parse_report_args(["--save"])
        self.assertTrue(err)


if __name__ == "__main__":
    unittest.main()

