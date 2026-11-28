"""Settings > Features package notes and Settings > Updates: the decisions the pages make."""
import json
import unittest

from ops_gui import updates as u


def row(**changes):
    base = {"key": "gps", "title": "GPS", "installed": True, "packages_missing": 0, "packages_upgradable": 0}
    base.update(changes)
    return base


def system(**changes):
    base = {"version": 1, "available": True, "count": 2, "on_battery": False, "reboot_required": False,
            "lists": {"present": True, "age": 3600},
            "packages": [{"name": "zip", "from": "1", "to": "2", "restart": False},
                         {"name": "raspi-firmware", "from": "1", "to": "2", "restart": True}],
            "restart": ["raspi-firmware"],
            "full": {"kept_back": ["linux-image-rpi"], "install": [], "remove": ["old-thing"],
                     "restart": ["linux-image-rpi"]}}
    base.update(changes)
    return u.parse_system(json.dumps(base))


class FeatureNoteTests(unittest.TestCase):
    def test_notes(self):
        self.assertEqual(u.package_note(row()), "")
        self.assertEqual(u.package_note(row(packages_upgradable=2)), "2 updates")
        self.assertEqual(u.package_note(row(packages_upgradable=1)), "1 update")
        self.assertEqual(u.package_note(row(packages_missing=1)), "1 missing")
        self.assertEqual(u.package_note(row(packages_missing=1, packages_upgradable=2)), "2 updates, 1 missing")

    def test_no_note_when_not_installed_or_not_counted(self):
        self.assertEqual(u.package_note(row(installed=False, packages_missing=3)), "")
        self.assertEqual(u.package_note(row(packages_missing=None, packages_upgradable=None)), "")
        self.assertEqual(u.package_note({"installed": True}), "", "an older aiov2_ctl")
        self.assertEqual(u.package_note(row(packages_upgradable=True)), "")
        self.assertFalse(u.can_update(row()))
        self.assertTrue(u.can_update(row(packages_upgradable=1)))

    def test_commands(self):
        self.assertEqual(u.feature_update_argv("sudo", "gps"),
                         ["sudo", "-n", u.PROGRAM, "--features", "update", "gps", "--yes"])
        self.assertEqual(u.feature_update_argv("pkexec", "gps")[0], "pkexec")
        self.assertIsNone(u.feature_update_argv(None, "gps"))
        self.assertEqual(u.refresh_argv("sudo")[-3:], ["--features", "refresh", "--yes"])
        self.assertIsNone(u.refresh_argv(None))
        self.assertIn("package servers", u.REFRESH_CONFIRM)
        self.assertIn("package servers", u.feature_update_confirm(row(packages_upgradable=1)))

    def test_results(self):
        self.assertEqual(u.feature_update_result("GPS", 0), "GPS: packages updated.")
        self.assertIn("not allowed", u.feature_update_result("GPS", 126))
        self.assertIn("exit 100", u.feature_update_result("GPS", 100))
        self.assertIn("could not be started", u.refresh_result(None))
        self.assertEqual(u.refresh_result(0), "Package lists refreshed.")


class SystemTests(unittest.TestCase):
    def test_report_is_read(self):
        rep = system()
        self.assertEqual(rep["count"], 2)
        self.assertEqual(rep["restart"], ["raspi-firmware"])
        self.assertEqual(rep["lists_age"], 3600)
        for text in ("", None, "Usage: aiov2_ctl", "[]", json.dumps({"packages": []}),
                     json.dumps({"available": True, "packages": [7]})):
            self.assertIsNone(u.parse_system(text), text)

    def test_wording(self):
        rep = system()
        self.assertEqual(u.summary_text(rep), "2 system updates waiting.")
        self.assertIn("raspi-firmware  1 -> 2  (needs a restart)", u.list_text(rep))
        self.assertIn("Needs a restart", u.restart_warning(rep))
        self.assertIn("old-thing", u.held_back_text(rep))
        self.assertIn("--full", u.held_back_text(rep))
        self.assertEqual(u.lists_text(rep), "Package lists: 1 hour old.")
        self.assertEqual(u.summary_text(None), u.SYSTEM_OLD)
        self.assertEqual(u.summary_text(system(count=0, packages=[])), "No system updates waiting.")
        self.assertIn("1 more", u.list_text(rep, limit=1))
        self.assertIn("Refresh", u.lists_text(system(lists={"present": True, "age": 8 * 86400})))
        self.assertIn("never", u.lists_text(system(lists={"present": False, "age": None})))

    def test_not_available(self):
        rep = system(available=False, packages=[], full=None)
        self.assertEqual(u.summary_text(rep), u.NOT_AVAILABLE)
        self.assertEqual((u.list_text(rep), u.restart_warning(rep), u.held_back_text(rep)), ("", "", ""))
        self.assertFalse(u.can_install(rep))

    def test_battery_refuses(self):
        rep = system(on_battery=True)
        self.assertFalse(u.can_install(rep))
        self.assertEqual(u.battery_note(rep), u.ON_BATTERY)
        self.assertTrue(u.can_install(system()))
        self.assertTrue(u.can_install(system(on_battery=None)), "an unreadable charger does not block")
        self.assertFalse(u.can_install(system(), busy=True))
        self.assertFalse(u.can_install(system(count=0, packages=[])))

    def test_install_command_is_plain_upgrade(self):
        argv = u.install_argv("sudo")
        self.assertEqual(argv, ["sudo", "-n", u.PROGRAM, "--system-updates", "apply", "--yes"])
        self.assertNotIn("--full", argv)
        self.assertNotIn("--on-battery", argv)
        self.assertIsNone(u.install_argv(None))
        self.assertIn("Needs a restart", u.install_confirm(system()))

    def test_result_line(self):
        self.assertTrue(u.restart_after("x\nRestart needed: yes (raspi-firmware)."))
        self.assertFalse(u.restart_after("Restart needed: no."))
        self.assertIsNone(u.restart_after("nothing"))
        self.assertIn("Restart the uConsole", u.install_result(0, "Restart needed: yes (x)."))
        self.assertIn("No restart needed", u.install_result(0, "Restart needed: no."))
        self.assertIn("not allowed", u.install_result(127))
        self.assertEqual(u.install_result(1, "Refused: this uConsole is on battery. Plug"), u.ON_BATTERY)
        self.assertIn("exit 100", u.install_result(100, ""))


if __name__ == "__main__":
    unittest.main()

