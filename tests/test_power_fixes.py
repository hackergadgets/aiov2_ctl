"""
Tests for the fixes after the first run on a real uConsole: watts from volts and amps, the input limit with no
charger, Wi-Fi power save in every profile, the disk test on a folder in memory, one finding for all optional
services.

    python3 -m unittest discover -s tests
"""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

import aiov2_ctl as a  # noqa: E402
from test_power_tools import CPU, Runner, put, report, uconsole  # noqa: E402


class BatteryReadingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        uconsole(self.root)
        b = "sys/class/power_supply/axp20x-battery"
        put(self.root, f"{b}/power_now", 0)                  # as measured: the AXP228 leaves it at 0
        put(self.root, f"{b}/current_now", -1882000)
        put(self.root, f"{b}/voltage_now", 3622000)

    def tearDown(self):
        self.tmp.cleanup()

    def test_watts_come_from_volts_and_amps_when_power_now_is_zero(self):
        bat = a.read_battery(self.root)
        self.assertEqual(bat["watts"], round(3.622 * 1.882, 3))
        self.assertEqual((bat["amps"], bat["direction"]), (1.882, "out"))

    def test_current_is_a_magnitude_with_a_word(self):
        text = "\n".join(a.power_report_text(report(self.root)))
        self.assertIn("1.88 A out", text)
        self.assertNotIn("-1.88", text)
        self.assertIn("6.82 W", text)

    def test_benchmark_context_has_the_real_draw(self):
        self.assertEqual(a.bench_context(self.root, Runner())["battery_watts"], round(3.622 * 1.882, 3))

    def test_direction_from_the_sign_without_a_status(self):
        self.assertEqual(a.current_direction(None, -0.5), "out")
        self.assertEqual(a.current_direction("Unknown", 0.5), "in")
        self.assertIsNone(a.current_direction(None, 0))

    def test_no_minus_zero_input_limit_without_a_charger(self):
        put(self.root, "sys/class/power_supply/axp20x-usb/input_current_limit", -1)
        text = "\n".join(a.power_report_text(report(self.root)))
        self.assertIn("Input current limit: not available while no charger is connected", text)
        self.assertNotIn("-0.00", text)


class WifiProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        uconsole(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_leaving_battery_turns_power_save_back_off(self):
        runner = Runner(power_save="off")
        a.apply_profile("battery", self.root, runner, iw="/usr/sbin/iw")
        self.assertEqual(runner.power_save, "on")
        self.assertEqual(report(self.root, runner)["profile"]["name"], "battery")
        code, changed, _ = a.apply_profile("balanced", self.root, runner, iw="/usr/sbin/iw")
        self.assertEqual(code, 0)
        self.assertEqual(runner.power_save, "off")
        self.assertIn("Wi-Fi power save on wlan0: on -> off", changed)
        self.assertEqual(report(self.root, runner)["profile"]["name"], "balanced")

    def test_governor_alone_does_not_name_a_profile_when_power_save_disagrees(self):
        prof = report(self.root, Runner(power_save="on"))["profile"]
        self.assertEqual(prof["name"], "custom")
        self.assertIn("Wi-Fi power save is on, balanced turns it off", prof["differs"])

    def test_unreadable_power_save_is_judged_on_the_governor_and_left_alone(self):
        no_iw = lambda cmd, timeout=10: (0, "throttled=0x0") if cmd[0] == "vcgencmd" else (None, "")
        r = a.power_report(self.root, no_iw, rails_reader=lambda: None, iw=None)
        self.assertEqual(r["profile"]["name"], "balanced")
        code, changed, problems = a.apply_profile("battery", self.root, no_iw, iw="/nonexistent/iw")
        self.assertEqual((code, problems), (0, []))
        self.assertTrue(any(c.startswith("Left alone: Wi-Fi power save") for c in changed))
        with tempfile.TemporaryDirectory() as no_wifi:
            uconsole(no_wifi, wifi=False)
            code, changed, _ = a.apply_profile("performance", no_wifi, Runner(), iw="/usr/sbin/iw")
            self.assertIn("Left alone: Wi-Fi power save (no Wi-Fi on this unit).", changed)

    def test_left_alone_is_not_printed_as_a_change(self):
        out = io.StringIO()
        with redirect_stdout(out):
            a.power_profile_command(["battery"], euid=0, last_path=os.path.join(self.root, "l"),
                                    apply_fn=lambda n: (0, ["Left alone: Wi-Fi power save (no Wi-Fi on this unit)."], []),
                                    source_fn=lambda: None)
        self.assertIn("\nLeft alone: Wi-Fi", "\n" + out.getvalue())
        self.assertNotIn("Changed: Left", out.getvalue())
        self.assertIn("Already on the battery profile", out.getvalue())


class DiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def mounts(self, text):
        path = os.path.join(self.root, "mounts")
        with open(path, "w") as f:
            f.write(text)
        return path

    def test_fs_type_is_the_longest_mount_point(self):
        m = self.mounts("/dev/root / ext4 rw 0 0\ntmpfs /tmp tmpfs rw 0 0\n/dev/sda1 /tmp/disk ext4 rw 0 0\n")
        self.assertEqual(a.folder_fs_type("/tmp/x", m), "tmpfs")
        self.assertEqual(a.folder_fs_type("/tmp/disk/y", m), "ext4")
        self.assertEqual(a.folder_fs_type("/tmpfoo", m), "ext4")
        self.assertIsNone(a.folder_fs_type("/x", os.path.join(self.root, "none")))

    def test_a_folder_in_memory_gives_no_number(self):
        m = self.mounts(f"tmpfs {os.path.realpath(self.root)} tmpfs rw 0 0\n")
        r = a.bench_disk(self.root, mb=1, free=1 << 40, mounts_path=m)
        self.assertIn("is in memory", r["skipped"])
        self.assertIn("not be a disk speed", r["skipped"])
        self.assertNotIn("write_mb_s", r)

    def test_the_cache_drop_is_reported(self):
        m = self.mounts("/dev/root / ext4 rw 0 0\n")
        r = a.bench_disk(self.root, mb=1, free=1 << 40, mounts_path=m)
        self.assertEqual(r["cache_dropped"], hasattr(os, "posix_fadvise"))
        self.assertIn("page cache", r["read_note"])
        self.assertEqual(os.listdir(self.root), ["mounts"])


class FindingTests(unittest.TestCase):
    def test_all_optional_services_are_one_finding(self):
        services = [{"name": n, "what": "", "command": ""} for n in ("docker", "containerd", "cups")]
        found = a.power_findings({"services": services})
        self.assertEqual(found, ["3 optional services are running: docker, containerd, cups. They cost memory and "
                                 "some power. The list above has the command to stop each."])
        self.assertIn("docker is running", a.power_findings({"services": services[:1]})[0])


if __name__ == "__main__":
    unittest.main()

