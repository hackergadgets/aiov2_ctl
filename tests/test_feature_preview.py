import json
import unittest
from unittest.mock import Mock, patch

import aiov2_ctl as ctl
from ops_gui.settings_ui import parse_package_preview


class PreviewTests(unittest.TestCase):
    def preview(self, simulation):
        size = "Package: dep\nArchitecture: arm64\nVersion: 2\nSize: 1024\nInstalled-Size: 42\n"
        def run(argv, timeout):
            if argv[:2] == ["apt-cache", "show"]:
                return 0, size, ""
            self.assertIn("-s", argv)
            self.assertEqual(argv[-1], "requested")
            return 0, simulation, ""
        with patch.object(ctl, "install_readiness", return_value=([], [])):
            return ctl.package_preview([ctl.apt_install_argv(["requested"])], run=run)

    def test_preview_lists_extra_dependency_and_requires_specific_removal_approval(self):
        report = self.preview("Inst dep (2 Debian [arm64])\nRemv old [1]\n")
        self.assertEqual(report["errors"], [])
        self.assertIn("Install dep 2", report["notes"])
        self.assertFalse(ctl.approve_preview(report, None, False, None, lambda _: None))
        self.assertTrue(ctl.approve_preview(report, report["token"], False, None, lambda _: None))
        self.assertFalse(ctl.approve_preview(report, "0"*64, False, None, lambda _: None))

    def test_gui_reads_controller_preview_but_never_approves_readiness_errors(self):
        report = self.preview("Inst dep (2 Debian [arm64])\nRemv old [1]\n")
        review = parse_package_preview(json.dumps(report))
        self.assertEqual(review.token, report["token"])
        self.assertIn("Install dep 2", review.details)
        self.assertIn("Remove old", review.details)
        report["errors"].append("Not enough space")
        blocked = parse_package_preview(json.dumps(report))
        self.assertIsNone(blocked.token)
        self.assertIn("Not enough space", blocked.details)

    def test_gui_accepts_controller_preview_with_no_changes(self):
        with patch.object(ctl, "install_readiness", return_value=([], [])):
            report = ctl.package_preview([])
        self.assertEqual(parse_package_preview(json.dumps(report)).token, report["token"])

    def test_gui_refuses_damaged_or_mismatched_package_previews(self):
        report = self.preview("Inst dep (2 Debian [arm64])")
        for key, value in (("version", True), ("version", 1.0), ("token", 42), ("token", "0" * 64),
                           ("token", ["fake"]), ("notes", "string"), ("notes", []), ("notes", [" "]),
                           ("errors", {}), ("errors", [False]), ("unavailable", ["other"]),
                           ("risk", 0), ("transactions", [{}]), ("transactions", [])):
            with self.subTest(key=key, value=value):
                self.assertIsNone(parse_package_preview(json.dumps({**report, key: value})))
        for key in set(report) - {"downloads", "misfits"}:   # sizes, and which feature does not fit: neither authorises
            with self.subTest(missing=key):
                self.assertIsNone(parse_package_preview(json.dumps({k: v for k, v in report.items() if k != key})))
        duplicate = '{"errors":["blocked"],' + json.dumps(report)[1:]
        for text in (duplicate, "[]", "null", "{", "[" * 1500 + "]" * 1500):
            self.assertIsNone(parse_package_preview(text))

    def test_later_simulation_with_new_dependency_or_version_is_refused(self):
        argv = ctl.apt_install_argv(["x"])
        expected = ctl.parse_sim_upgrade("Inst x (2 Debian [arm64])")
        with self.assertRaises(ctl.InstallError):
            ctl.recheck_transaction(argv, expected, lambda *a, **k: (0, "Inst x (3 Debian [arm64])", ""))

    def test_earlier_step_can_already_have_installed_a_dependency(self):
        expected = ctl.parse_sim_upgrade("Inst x (2 Debian [arm64])")
        ctl.recheck_transaction(ctl.apt_install_argv(["x"]), expected, lambda *a, **k: (0, "", ""))

    def test_low_space_battery_and_interrupted_dpkg_block_the_operation(self):
        run = Mock(return_value=(0, "pending configuration", ""))
        with patch.object(ctl, "charger_on_battery", return_value=True), patch.object(
                ctl.shutil, "disk_usage", return_value=Mock(free=42)), patch.object(
                ctl.os, "statvfs", return_value=Mock(f_flag=0)):
            errors, _ = ctl.install_readiness(["/usr"], run)
        self.assertTrue(any("space" in e for e in errors))
        self.assertTrue(any("battery" in e for e in errors))
        self.assertTrue(any("dpkg --configure -a" in e for e in errors))

    def test_failed_refresh_does_not_classify_packages_as_missing(self):
        with patch.object(ctl, "package_installed", return_value=False), patch.object(
                ctl, "command_status", return_value=100), patch.object(ctl, "package_available") as available:
            status, detail = ctl._act_apt({"packages": ["x"]}, {})
        self.assertEqual(status, "failed")
        self.assertIn("refresh failed", detail)
        available.assert_not_called()
