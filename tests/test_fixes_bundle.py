"""
Tests for the common-fixes facility: aiov2_ctl --fixes and --fixes apply.

Every check is a pure function fed fixtures (config text, model string, apt
simulation, package set, file contents), and the apply path takes its reader,
writer, backup and apt runner as a parameter, so nothing here touches a real
/sys, /boot, apt or config file.

    python3 -m unittest discover -s tests
"""
import io
import os
import sys
import unittest
from contextlib import redirect_stdout

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402


def names(report):
    return [f.name for f in report]


def by_name(report):
    return {f.name: f for f in report}


class PiModelTests(unittest.TestCase):
    def test_compute_module_5(self):
        self.assertEqual(a.pi_model("", "Raspberry Pi Compute Module 5"), "CM5")

    def test_compute_module_4(self):
        self.assertEqual(a.pi_model("", "Raspberry Pi Compute Module 4 Rev 1.1"), "CM4")

    def test_pi5_board_reads_as_cm5(self):
        self.assertEqual(a.pi_model("", "Raspberry Pi 5 Model B Rev 1.1"), "CM5")

    def test_pi4_board_reads_as_cm4(self):
        self.assertEqual(a.pi_model("", "Raspberry Pi 4 Model B"), "CM4")

    def test_soc_name(self):
        self.assertEqual(a.pi_model("Hardware : BCM2712", ""), "CM5")
        self.assertEqual(a.pi_model("Hardware : BCM2711", ""), "CM4")

    def test_revision_code_processor_nibble(self):
        # e04171: processor nibble 4 -> BCM2712 (CM5 family).
        self.assertEqual(a.pi_model("Revision : e04171", ""), "CM5")
        # c03111: processor nibble 3 -> BCM2711 (CM4 family).
        self.assertEqual(a.pi_model("Revision : c03111", ""), "CM4")

    def test_unknown(self):
        self.assertIsNone(a.pi_model("", "Some other machine"))


class ManagedBlockTests(unittest.TestCase):
    def test_cm5_lines_with_rtc(self):
        lines = a.desired_config_lines("CM5", True)
        self.assertIn("dtoverlay=spi1-1cs", lines)
        self.assertIn("dtoverlay=i2c-rtc,pcf85063a,i2c_csi_dsi0", lines)
        self.assertIn("dtparam=uart0=on", lines)

    def test_cm4_lines_and_rtc_variant(self):
        lines = a.desired_config_lines("CM4", True)
        self.assertIn("enable_uart=1", lines)
        self.assertIn("dtoverlay=i2c-rtc,pcf85063a", lines)
        self.assertNotIn("dtoverlay=i2c-rtc,pcf85063a,i2c_csi_dsi0", lines)

    def test_rtc_line_only_when_chip_probes(self):
        self.assertFalse(any("i2c-rtc" in l for l in a.desired_config_lines("CM5", False)))

    def test_apply_is_idempotent(self):
        base = "[all]\ndtparam=audio=on\n"
        once = a.apply_managed_block(base, a.desired_config_lines("CM5", True))
        twice = a.apply_managed_block(once, a.desired_config_lines("CM5", True))
        self.assertEqual(once, twice)
        self.assertIn(a.FIXES_BLOCK_BEGIN, once)
        self.assertIn("dtparam=audio=on", once)

    def test_block_kept_at_end_when_rewritten(self):
        start = ("[all]\n" + a.FIXES_BLOCK_BEGIN + "\nold=1\n" + a.FIXES_BLOCK_END +
                 "\n[pi5]\ndtparam=something=on\n")
        out = a.apply_managed_block(start, a.desired_config_lines("CM5", False))
        self.assertTrue(out.rstrip().endswith(a.FIXES_BLOCK_END))
        self.assertNotIn("old=1", out)
        self.assertIn("dtparam=something=on", out)

    def test_strip_removes_block(self):
        text = "a\n" + a.FIXES_BLOCK_BEGIN + "\nx\n" + a.FIXES_BLOCK_END + "\nb\n"
        self.assertEqual(a.strip_managed_block(text), "a\nb")


class KernelGuardTests(unittest.TestCase):
    def test_warns_when_upgrade_would_remove_kernel(self):
        sim = "Remv akrex-kernel [1.0]\nInst something (2.0 Debian:stable [arm64])\n"
        f = a.fix_kernel_guard({"akrex-kernel"}, sim)
        self.assertEqual(f.state, "needed")
        self.assertIn("apt-mark hold", f.command)
        self.assertFalse(f.appliable)

    def test_ok_when_installed_and_no_removal(self):
        f = a.fix_kernel_guard({"akrex-kernel"}, "Inst foo (1 x [arm64])\n")
        self.assertEqual(f.state, "applied")

    def test_warns_when_no_kernel_package(self):
        f = a.fix_kernel_guard(set(), "Inst foo (1 x [arm64])\n")
        self.assertEqual(f.state, "needed")
        self.assertIn("apt install", f.command)


class CheckerTests(unittest.TestCase):
    def test_config_txt_needed_then_applied(self):
        needed = a.fix_config_txt("[all]\n", "CM5", True)
        self.assertEqual(needed.state, "needed")
        self.assertTrue(needed.appliable)
        done_text = a.apply_managed_block("[all]\n", a.desired_config_lines("CM5", True))
        self.assertEqual(a.fix_config_txt(done_text, "CM5", True).state, "applied")

    def test_config_txt_na_without_model(self):
        self.assertEqual(a.fix_config_txt("", None, False).state, "n/a")

    def test_cm5_backlight_na_on_cm4(self):
        self.assertEqual(a.fix_cm5_backlight("CM4", [], False).state, "n/a")

    def test_cm5_backlight_needed_when_missing(self):
        f = a.fix_cm5_backlight("CM5", ["dtparam=spi=on"], False)
        self.assertEqual(f.state, "needed")
        self.assertIn("clockworkpi-backlight", f.command)
        self.assertIn("spi1-1cs", f.detail)

    def test_wifi_powersave(self):
        self.assertEqual(a.fix_wifi_powersave(None).state, "needed")
        self.assertEqual(a.fix_wifi_powersave("[connection]\nwifi.powersave=2\n").state, "applied")

    def test_qt6_wayland_na_without_desktop(self):
        self.assertEqual(a.fix_qt6_wayland(False, False).state, "n/a")

    def test_qt6_wayland_needed(self):
        self.assertEqual(a.fix_qt6_wayland(False, True).state, "needed")

    def test_eeprom_consent(self):
        f = a.fix_eeprom_poweroff("BOOT_UART=1\n")
        self.assertEqual((f.cls, f.state), ("consent", "needed"))
        self.assertEqual(a.fix_eeprom_poweroff("POWER_OFF_ON_HALT=1\n").state, "applied")

    def test_ant2_consent(self):
        self.assertEqual(a.fix_ant2([]).state, "needed")
        self.assertEqual(a.fix_ant2(["dtparam=ant2"]).state, "applied")

    def test_documents_never_applied(self):
        f = a.fix_fuel_gauge()
        self.assertEqual(f.cls, "consent")
        for name in ("charge-current", "keyboard-firmware", "console-rotation"):
            doc = [x for x in a.evaluate_fixes({"model": "CM5"}) if x.name == name][0]
            self.assertEqual(doc.cls, "document")
            self.assertFalse(doc.appliable)


class EvaluateTests(unittest.TestCase):
    def sample_env(self, **over):
        env = {"model": "CM5", "config_text": "[all]\n", "rtc_probed": True, "installed": {"akrex-kernel"},
               "backlight_installed": False, "qt6_wayland_installed": False, "sim_full": "Inst x (1 y [arm64])\n",
               "wifi_powersave_conf": None, "eeprom_config_text": "BOOT_UART=1\n", "desktop": True,
               "mesh_known": True, "rails_unit_present": True, "on_battery": False}
        env.update(over)
        return env

    def test_full_registry_present(self):
        report = a.evaluate_fixes(self.sample_env())
        self.assertEqual(names(report),
                         ["kernel-guard", "config-txt", "cm5-backlight", "wifi-powersave", "meshtastic-restart",
                          "qt6-wayland", "rail-defaults", "eeprom-poweroff", "battery-capacity", "fuel-gauge",
                          "ant2", "charge-current", "keyboard-firmware", "console-rotation"])

    def test_counts(self):
        report = a.evaluate_fixes(self.sample_env())
        self.assertGreaterEqual(a.fixes_needed_count(report, "safe"), 1)
        self.assertEqual([f.cls for f in report].count("document"), 3)

    def test_json_command(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = a.fixes_command(["--json"], env=self.sample_env())
        self.assertEqual(rc, 0)
        self.assertIn('"safe_needed"', buf.getvalue())

    def test_count_command_prints_offer(self):
        buf = io.StringIO()
        a.fixes_command(["--count"], env=self.sample_env(), say=lambda *a_, **k: buf.write(" ".join(map(str, a_)) + "\n"))
        self.assertIn("fix(es) available", buf.getvalue())


class ChooseTests(unittest.TestCase):
    def report(self, **over):
        return a.evaluate_fixes(EvaluateTests().sample_env(**over))

    def test_default_picks_only_needed_safe(self):
        names_, errors = a.choose_fixes_to_apply(self.report(), [])
        self.assertEqual(errors, [])
        self.assertTrue(set(names_) <= set(a.FIXES_SAFE_APPLIABLE))

    def test_consent_only_when_named(self):
        self.assertNotIn("ant2", a.choose_fixes_to_apply(self.report(), [])[0])
        named, errors = a.choose_fixes_to_apply(self.report(), ["ant2"])
        self.assertEqual((named, errors), (["ant2"], []))

    def test_report_only_fix_refused(self):
        _, errors = a.choose_fixes_to_apply(self.report(), ["kernel-guard"])
        self.assertTrue(errors)

    def test_unknown_name(self):
        _, errors = a.choose_fixes_to_apply(self.report(), ["nope"])
        self.assertTrue(errors)


class FakeIO:
    def __init__(self, files=None):
        self.files = dict(files or {})
        self.backed_up = []
        self.apt_calls = []

    def io(self):
        return {"read": self.files.get, "write": self._write, "backup": self._backup, "apt": self._apt}

    def _write(self, path, text):
        self.files[path] = text

    def _backup(self, path):
        self.backed_up.append(path)
        return path + ".pre-fix"

    def _apt(self, pkgs):
        self.apt_calls.append(list(pkgs))
        return 0


class ApplyTests(unittest.TestCase):
    def env(self, **over):
        return EvaluateTests().sample_env(**over)

    def test_config_txt_writes_once_and_backs_up(self):
        fake = FakeIO({a.DOCTOR_CONFIG_PATH: "[all]\n"})
        status, _ = a._apply_config_txt(self.env(), fake.io())
        self.assertEqual(status, "done")
        self.assertIn(a.DOCTOR_CONFIG_PATH, fake.backed_up)
        # second run is a no-op
        status2, _ = a._apply_config_txt(self.env(config_text=None), {**fake.io()})
        self.assertEqual(status2, "already")

    def test_wifi_powersave_apply(self):
        fake = FakeIO()
        status, _ = a._apply_wifi_powersave(self.env(), fake.io())
        self.assertEqual(status, "done")
        self.assertIn("wifi.powersave=2", fake.files[a.WIFI_POWERSAVE_CONF_PATH])

    def test_apt_fix_runs_installer(self):
        fake = FakeIO()
        status, _ = a._apply_qt6_wayland(self.env(qt6_wayland_installed=False), fake.io())
        self.assertEqual(status, "done")
        self.assertEqual(fake.apt_calls, [["qt6-wayland"]])

    def test_apt_fix_already_installed(self):
        fake = FakeIO()
        status, _ = a._apply_qt6_wayland(self.env(qt6_wayland_installed=True), fake.io())
        self.assertEqual(status, "already")
        self.assertEqual(fake.apt_calls, [])

    def test_ant2_apply(self):
        fake = FakeIO({a.DOCTOR_CONFIG_PATH: "[all]\n"})
        status, _ = a._apply_ant2(self.env(), fake.io())
        self.assertEqual(status, "done")
        self.assertIn("dtparam=ant2", fake.files[a.DOCTOR_CONFIG_PATH])


class ApplyCommandTests(unittest.TestCase):
    def env(self, **over):
        return EvaluateTests().sample_env(**over)

    def run_cmd(self, args, env, **kw):
        out = []
        rc = a.fixes_apply_command(args, env=env, io=kw.pop("io"), euid=0,
                                   say=lambda *a_: out.append(" ".join(map(str, a_))),
                                   isatty=False, **kw)
        return rc, "\n".join(out)

    def test_needs_root(self):
        out = []
        rc = a.fixes_apply_command([], env=self.env(), io=FakeIO().io(), euid=1000,
                                   say=lambda *a_: out.append(" ".join(map(str, a_))))
        self.assertEqual(rc, 1)
        self.assertIn("needs root", "\n".join(out))

    def test_apply_safe_with_yes(self):
        fake = FakeIO({a.DOCTOR_CONFIG_PATH: "[all]\n"})
        rc, out = self.run_cmd(["--yes"], self.env(), io=fake.io())
        self.assertEqual(rc, 0)
        self.assertIn("Done.", out)

    def test_refuses_apt_on_battery(self):
        fake = FakeIO()
        rc, out = self.run_cmd(["--yes", "--only", "qt6-wayland"], self.env(on_battery=True), io=fake.io())
        self.assertIn("on battery", out)
        self.assertEqual(fake.apt_calls, [])

    def test_on_battery_override_allows_apt(self):
        fake = FakeIO()
        rc, out = self.run_cmd(["--yes", "--on-battery", "--only", "qt6-wayland"],
                               self.env(on_battery=True), io=fake.io())
        self.assertEqual(fake.apt_calls, [["qt6-wayland"]])

    def test_consent_fix_applied_only_when_named(self):
        fake = FakeIO({a.DOCTOR_CONFIG_PATH: "[all]\n"})
        rc, out = self.run_cmd(["--yes", "--only", "ant2"], self.env(), io=fake.io())
        self.assertEqual(rc, 0)
        self.assertIn("dtparam=ant2", fake.files[a.DOCTOR_CONFIG_PATH])

    def test_report_only_fix_refused_by_command(self):
        rc, out = self.run_cmd(["--yes", "--only", "kernel-guard"], self.env(), io=FakeIO().io())
        self.assertEqual(rc, 2)
        self.assertIn("report only", out)


if __name__ == "__main__":
    unittest.main()

