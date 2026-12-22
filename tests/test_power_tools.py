"""
Tests for --power-report, --power-profile, --power-auto and --benchmark. Every reader runs against a temporary
folder laid out like /sys and a fake command runner, so no uConsole and no root are needed.

    python3 -m unittest discover -s tests
"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402

CPU = "sys/devices/system/cpu/cpufreq/policy0"


def put(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(str(text) + "\n")


def uconsole(root, governor="ondemand", on_battery=True, wifi=True):
    """A CM5 uConsole as measured: the AXP228 battery and chargers, a 0..9 backlight, wlan0."""
    put(root, f"{CPU}/scaling_governor", governor)
    put(root, f"{CPU}/scaling_available_governors", "conservative ondemand userspace powersave performance schedutil")
    put(root, f"{CPU}/scaling_min_freq", 1500000)
    put(root, f"{CPU}/scaling_max_freq", 2400000)
    put(root, f"{CPU}/scaling_cur_freq", 1800000)
    put(root, f"{CPU}/cpuinfo_min_freq", 1500000)
    put(root, f"{CPU}/cpuinfo_max_freq", 2400000)
    put(root, "sys/class/thermal/thermal_zone0/temp", 51250)
    b = "sys/class/power_supply/axp20x-battery"
    put(root, f"{b}/type", "Battery")
    put(root, f"{b}/capacity", 76)
    put(root, f"{b}/voltage_now", 3900000)
    put(root, f"{b}/current_now", 500000)
    put(root, f"{b}/power_now", 1950000)
    put(root, f"{b}/status", "Discharging" if on_battery else "Charging")
    put(root, f"{b}/health", "Good")
    put(root, f"{b}/constant_charge_current", 1200000)
    put(root, f"{b}/constant_charge_current_max", 1200000)
    put(root, f"{b}/energy_full", 21000000)
    put(root, f"{b}/energy_full_design", 28000000)
    put(root, "sys/class/power_supply/axp20x-usb/type", "USB")
    put(root, "sys/class/power_supply/axp20x-usb/online", 0 if on_battery else 1)
    put(root, "sys/class/power_supply/axp20x-usb/input_current_limit", 1500000)
    put(root, "sys/class/power_supply/axp22x-ac/type", "Mains")
    put(root, "sys/class/power_supply/axp22x-ac/online", 0)
    put(root, "sys/class/backlight/backlight@0/brightness", 9)
    put(root, "sys/class/backlight/backlight@0/max_brightness", 9)
    if wifi:
        os.makedirs(os.path.join(root, "sys/class/net/wlan0/wireless"))
    put(root, "proc/meminfo", "MemTotal: 16000000 kB\nMemAvailable: 8000000 kB\nSwapTotal: 2097152 kB\n"
                              "SwapFree: 2097152 kB\n")
    put(root, "proc/sys/vm/swappiness", 60)


class Runner:
    """A fake command runner: answers by the command's first words, records every call."""

    def __init__(self, throttled="0x0", power_save="off", active=None, iw_rc=0):
        self.calls = []
        self.throttled, self.power_save, self.active, self.iw_rc = throttled, power_save, active or {}, iw_rc

    def __call__(self, cmd, timeout=10):
        self.calls.append(cmd)
        if cmd[:2] == ["vcgencmd", "get_throttled"]:
            return (0, f"throttled={self.throttled}\n") if self.throttled else (None, "")
        if cmd[:1] == ["systemctl"]:
            return 3, "\n".join("active" if self.active.get(u) else "inactive" for u in cmd[2:]) + "\n"
        if cmd[1:3] == ["dev", "wlan0"] and cmd[3] == "get":
            return 0, f"Power save: {self.power_save}\n"
        if cmd[1:3] == ["dev", "wlan0"] and cmd[3] == "set":
            self.power_save = cmd[-1]
            return self.iw_rc, ""
        return None, ""


def report(root, runner=None, rails=None):
    return a.power_report(root, runner or Runner(), rails_reader=lambda: rails, iw="/usr/sbin/iw")


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_full_uconsole_reads_in_plain_units(self):
        uconsole(self.root)
        r = report(self.root, rails={"GPS": "off", "LORA": "off", "SDR": "off", "USB": "off"})
        self.assertEqual(r["cpu"]["governor"], "ondemand")
        self.assertEqual(r["cpu"]["hw_max_khz"], 2400000)
        self.assertEqual(r["temperature_c"], 51.2)
        self.assertIsNone(r["rp1_temperature_c"])                  # a CM4, or an older kernel
        self.assertNotIn("RP1", "\n".join(a.power_report_text(r)))
        self.assertIn("RP1 chip temperature:  56.6 C", a.power_report_text({**r, "rp1_temperature_c": 56.6}))
        put(self.root, "sys/class/hwmon/hwmon0/name", "cpu_thermal")
        put(self.root, "sys/class/hwmon/hwmon0/temp1_input", 46850)
        put(self.root, "sys/class/hwmon/hwmon1/name", "rp1_adc")
        put(self.root, "sys/class/hwmon/hwmon1/temp1_input", 56634)
        self.assertEqual(a.read_rp1_temperature(self.root), 56.6)
        put(self.root, "sys/class/hwmon/hwmon1/temp1_input", "bad")
        self.assertIsNone(a.read_rp1_temperature(self.root))
        bat = r["battery"]
        self.assertEqual((bat["percent"], bat["volts"], bat["amps"], bat["watts"]), (76, 3.9, 0.5, 1.95))
        self.assertEqual(bat["wear_percent"], 25)
        self.assertTrue(bat["on_battery"])
        self.assertFalse(bat["charger_online"])
        self.assertIsNone(bat["input_limit_a"])
        put(self.root, "sys/class/power_supply/axp20x-usb/online", 1)
        self.assertEqual(a.read_battery(self.root)["input_limit_a"], 1.5)
        self.assertEqual(r["backlight"]["level"], 9)
        self.assertFalse(r["wifi"]["power_save"])
        self.assertEqual(r["memory"]["total_mb"], 15625)
        self.assertEqual(r["profile"]["name"], "balanced")

    def test_an_empty_unit_reads_as_not_available_and_never_crashes(self):
        r = a.power_report(self.root, lambda cmd, timeout=10: (None, ""), rails_reader=lambda: None, iw=None)
        self.assertIsNone(r["cpu"]["governor"])
        self.assertIsNone(r["temperature_c"])
        self.assertIsNone(r["throttled"])
        self.assertEqual(r["throttle_flags"], [])
        self.assertFalse(r["battery"]["present"])
        self.assertIsNone(r["services"])
        self.assertIsNone(r["profile"]["name"])
        text = "\n".join(a.power_report_text(r))
        self.assertIn(a.PT_NA, text)
        self.assertNotIn("None", text)

    def test_partial_cpu_and_thermal_report_matches_installed_controller(self):
        from pathlib import Path
        from unittest.mock import patch
        from aio_controller import power

        put(self.root, CPU + "/scaling_cur_freq", 900000)
        put(self.root, "sys/class/thermal/thermal_zone0/temp", 0)
        results = []
        for module in (power, a):
            with patch.object(module, "load_system_config", return_value={}), \
                    patch.object(module.os, "cpu_count", return_value=None):
                reading = module.power_report(Path(self.root), Runner(throttled=None), None, "/fake/iw")
                self.assertEqual(reading["temperature_c"], 0.0)
                self.assertEqual(reading["cpu"]["cur_khz"], 900000)
                self.assertIsNone(reading["cpu"]["cores"])
                self.assertIsNone(reading["cpu"]["min_khz"])
                self.assertIsNone(reading["throttled"])
                self.assertIsNone(reading["rails"])
                results.append((reading, module.power_report_text(reading)))
        self.assertEqual(results[0], results[1])

    def test_temperature_falls_back_to_vcgencmd(self):
        got = a.read_temperature(self.root, lambda cmd, timeout=10: (0, "temp=48.9'C\n"))
        self.assertEqual(got, 48.9)

    def test_throttle_flags_are_decoded_bit_by_bit(self):
        flags = {f["key"]: f["set"] for f in a.decode_throttled(0x50005)}
        self.assertTrue(flags["under-voltage now"])
        self.assertTrue(flags["throttled now"])
        self.assertFalse(flags["frequency capped now"])
        self.assertTrue(flags["under-voltage has happened"])
        self.assertTrue(flags["throttled has happened"])
        self.assertFalse(flags["soft temperature limit has happened"])
        self.assertEqual(len(a.decode_throttled(0)), 8)

    def test_wear_needs_both_capacities(self):
        self.assertIsNone(a.wear_percent(None, 28))
        self.assertIsNone(a.wear_percent(20, 0))
        self.assertEqual(a.wear_percent(28, 28), 0)

    def test_running_optional_services_come_with_a_command_that_is_only_shown(self):
        uconsole(self.root)
        runner = Runner(active={"docker.service": True, "cups.service": True})
        r = report(self.root, runner)
        names = [s["name"] for s in r["services"]]
        self.assertEqual(names, ["docker", "cups"])
        self.assertIn("systemctl disable --now docker.service", r["services"][0]["command"])
        self.assertIn("2 optional services are running: docker, cups.", " ".join(r["findings"]))
        self.assertFalse(any("disable" in " ".join(c) for c in runner.calls))

    def test_findings_on_battery(self):
        uconsole(self.root, governor="performance")
        r = report(self.root, Runner(throttled="0x50000", power_save="off"), rails={"GPS": "on", "SDR": "off"})
        text = " ".join(r["findings"])
        self.assertIn("'performance' on battery", text)
        self.assertIn("Wi-Fi power save is off", text)
        self.assertIn("full brightness", text)
        self.assertIn("GPS", text)
        self.assertIn("Under-voltage has happened", text)
        self.assertIn("75% of its design", text)

    def test_nothing_to_say_says_so(self):
        uconsole(self.root, on_battery=False)
        put(self.root, "sys/class/power_supply/axp20x-battery/energy_full", 28000000)
        r = report(self.root)
        self.assertEqual(r["findings"], ["Nothing obvious is costing battery or performance right now."])

    def test_json_report_is_valid(self):
        uconsole(self.root)
        out = io.StringIO()
        with redirect_stdout(out):
            a.power_report_command(["--json"], report_fn=lambda: report(self.root))
        self.assertEqual(json.loads(out.getvalue())["cpu"]["governor"], "ondemand")


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        uconsole(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, key):
        with open(os.path.join(self.root, CPU, key)) as f:
            return f.read().strip()

    def test_plans(self):
        cpu = a.read_cpu(self.root)
        self.assertEqual(a.profile_plan("performance", cpu)[0]["governor"], "performance")
        self.assertEqual(a.profile_plan("balanced", cpu)[0]["governor"], "ondemand")
        plan = a.profile_plan("battery", cpu, True)[0]
        self.assertEqual((plan["governor"], plan["wifi_power_save"]), ("powersave", True))
        self.assertEqual((plan["min_khz"], plan["max_khz"]), (1500000, 2400000))

    def test_balanced_uses_schedutil_without_ondemand(self):
        cpu = dict(a.read_cpu(self.root), governors=["performance", "powersave", "schedutil"])
        self.assertEqual(a.profile_plan("balanced", cpu)[0]["governor"], "schedutil")

    def test_a_missing_governor_is_a_clear_message_and_no_change(self):
        cpu = dict(a.read_cpu(self.root), governors=["performance", "schedutil"])
        plan, err = a.profile_plan("battery", cpu)
        self.assertIsNone(plan)
        self.assertIn("no 'powersave'", err)
        self.assertIn("Nothing was changed", err)

    def test_no_cpufreq_cannot_apply(self):
        with tempfile.TemporaryDirectory() as empty:
            code, changed, problems = a.apply_profile("performance", empty, Runner())
        self.assertEqual((code, changed), (1, []))
        self.assertIn(a.PT_NA, problems[0])

    def test_apply_battery_writes_only_the_cpu_policy_and_wifi(self):
        runner = Runner(power_save="off")
        put(self.root, f"{CPU}/scaling_max_freq", 2000000)
        code, changed, problems = a.apply_profile("battery", self.root, runner, iw="/usr/sbin/iw")
        self.assertEqual((code, problems), (0, []))
        self.assertEqual(self.read("scaling_governor"), "powersave")
        self.assertEqual(self.read("scaling_max_freq"), "2400000")
        self.assertIn("Wi-Fi power save on wlan0: off -> on", changed)
        self.assertEqual(len(changed), 3)
        self.assertIn(["/usr/sbin/iw", "dev", "wlan0", "set", "power_save", "on"], runner.calls)

    def test_a_refused_write_is_reported_and_non_zero(self):
        def refuse(path, text):
            raise PermissionError(13, "Permission denied")
        code, changed, problems = a.apply_profile("performance", self.root, Runner(), writer=refuse)
        self.assertEqual(code, 1)
        self.assertIn("Could not set policy0 scaling_governor", problems[0])

    def test_status_names_the_profile_or_custom_with_what_differs(self):
        self.assertEqual(report(self.root)["profile"]["name"], "balanced")
        put(self.root, f"{CPU}/scaling_max_freq", 2000000)
        prof = report(self.root)["profile"]
        self.assertEqual(prof["name"], "custom")
        self.assertIn("highest frequency is 2000 MHz", prof["differs"][0])
        put(self.root, f"{CPU}/scaling_max_freq", 2400000)
        put(self.root, f"{CPU}/scaling_governor", "powersave")
        self.assertEqual(report(self.root, Runner(power_save="off"))["profile"]["name"], "custom")
        self.assertEqual(report(self.root, Runner(power_save="on"))["profile"]["name"], "battery")

    def test_changing_needs_sudo(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = a.power_profile_command(["performance"], euid=1000, apply_fn=lambda n: self.fail("applied"))
        self.assertEqual(code, 1)
        self.assertIn("This command requires sudo.", out.getvalue())
        self.assertIn("sudo aiov2_ctl --power-profile performance", out.getvalue())

    def test_applying_says_what_changed_that_it_does_not_last_and_who_set_it(self):
        last = os.path.join(self.root, "run", "last.json")
        out = io.StringIO()
        with redirect_stdout(out):
            code = a.power_profile_command(["performance", "--by", "rule"], euid=0, last_path=last,
                                           apply_fn=lambda n: (0, ["policy0 scaling_governor: x -> y"], []),
                                           source_fn=lambda: "charging")
        self.assertEqual(code, 0)
        self.assertIn("Changed: policy0", out.getvalue())
        self.assertIn("until the next reboot", out.getvalue())
        self.assertEqual(a.read_power_last(last)["by"], "rule")

    def test_a_failed_apply_returns_non_zero(self):
        with redirect_stdout(io.StringIO()):
            code = a.power_profile_command(["battery"], euid=0, last_path=os.path.join(self.root, "l.json"),
                                           apply_fn=lambda n: (1, [], ["nope"]), source_fn=lambda: None)
        self.assertEqual(code, 1)
        self.assertIsNone(a.read_power_last(os.path.join(self.root, "l.json")))

    def test_unknown_words_are_refused(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(a.power_profile_command(["turbo"], euid=0), 1)
            self.assertEqual(a.power_profile_command(["battery", "--by", "cat"], euid=0), 1)

    def test_sudoers_has_exact_profile_rules(self):
        text = a.build_sudoers("shane")
        for p in a.POWER_PROFILES:
            self.assertIn(f"{a.INSTALLED_PATH} --power-profile {p}", text)
            self.assertIn(f"{a.INSTALLED_PATH} --power-profile {p} --by rule", text)


class AutoTests(unittest.TestCase):
    RULE = {"enabled": True, "battery": "battery", "charging": "performance"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_decision(self):
        d = a.power_auto_decision
        self.assertEqual(d(dict(self.RULE, enabled=False), "battery", "balanced")[0], "none")
        self.assertEqual(d(self.RULE, None, "balanced")[0], "none")
        self.assertEqual(d(self.RULE, "sideways", "balanced")[0], "none")
        self.assertEqual(d(self.RULE, "battery", "balanced")[:2], ("apply", "battery"))
        self.assertEqual(d(self.RULE, "charging", "balanced")[:2], ("apply", "performance"))
        self.assertEqual(d(self.RULE, "battery", "battery")[0], "none")
        self.assertEqual(d(self.RULE, "battery", "custom")[:2], ("apply", "battery"))

    def test_a_hand_choice_holds_until_the_source_changes(self):
        last = {"by": "hand", "profile": "performance", "source": "battery"}
        action, _, reason = a.power_auto_decision(self.RULE, "battery", "performance", last)
        self.assertEqual(action, "none")
        self.assertIn("Performance was chosen by hand. The rule takes over again when you plug in or unplug.", reason)
        self.assertEqual(a.power_auto_decision(self.RULE, "charging", "battery", last)[0], "apply")
        self.assertEqual(a.power_auto_decision(self.RULE, "battery", "balanced", dict(last, by="rule"))[0], "apply")

    def test_rule_is_stored_in_the_user_config_keeping_other_settings(self):
        path = os.path.join(self.root, "config.json")
        put(self.root, "config.json", json.dumps({"rails_on_boot": {"GPS": True}}))
        self.assertEqual(a.read_power_auto(path), a.POWER_AUTO_DEFAULT)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(a.power_auto_command(["set", "battery=performance"], rule_path=path), 0)
            self.assertEqual(a.power_auto_command(["on"], rule_path=path), 0)
            self.assertEqual(a.power_auto_command(["set", "charging=turbo"], rule_path=path), 1)
            self.assertEqual(a.power_auto_command(["set"], rule_path=path), 1)
        with open(path) as f:
            saved = json.load(f)
        self.assertEqual(saved["rails_on_boot"], {"GPS": True})
        self.assertEqual(saved["power_auto"], {"enabled": True, "battery": "performance", "charging": "balanced"})

    def test_a_broken_rule_falls_back_to_defaults(self):
        put(self.root, "c.json", json.dumps({"power_auto": {"enabled": "yes", "battery": "turbo"}}))
        self.assertEqual(a.read_power_auto(os.path.join(self.root, "c.json")), a.POWER_AUTO_DEFAULT)

    def test_automatic_profiles_are_independent_in_both_controller_forms(self):
        from aio_controller import power

        path = os.path.join(self.root, "c.json")
        put(self.root, "c.json", json.dumps({"power_auto": self.RULE}))
        for module in (power, a):
            rule = module.read_power_auto(path)
            self.assertEqual(rule, self.RULE)
            self.assertEqual(module.power_auto_decision(rule, "charging", "battery")[:2],
                             ("apply", "performance"))
            rule["enabled"] = False
            self.assertTrue(module.read_power_auto(path)["enabled"])
            self.assertFalse(module.POWER_AUTO_DEFAULT["enabled"])
            self.assertEqual(module.source_text(None), module.PT_NA)

    def test_power_source(self):
        uconsole(self.root, on_battery=True)
        self.assertEqual(a.read_power_source(self.root), "battery")
        put(self.root, "sys/class/power_supply/axp22x-ac/online", 1)
        self.assertEqual(a.read_power_source(self.root), "charging")
        with tempfile.TemporaryDirectory() as other:
            self.assertIsNone(a.read_power_source(other))
            put(other, "sys/class/power_supply/BAT0/type", "Battery")
            put(other, "sys/class/power_supply/BAT0/status", "Discharging")
            self.assertEqual(a.read_power_source(other), "battery")

    def test_source_watch_waits_for_a_steady_source(self):
        w = a.SourceWatch(steady=5)
        self.assertIsNone(w.feed("battery", 0))
        self.assertIsNone(w.feed("battery", 3))
        self.assertEqual(w.feed("battery", 5), "battery")      # first steady reading: applied once on start
        self.assertIsNone(w.feed("battery", 9))
        self.assertIsNone(w.feed("charging", 10))              # wobbly cable
        self.assertIsNone(w.feed("battery", 11))
        self.assertIsNone(w.feed("battery", 20))               # back where it was: nothing to do
        self.assertIsNone(w.feed("charging", 21))
        self.assertEqual(w.feed("charging", 27), "charging")
        self.assertIsNone(w.feed(None, 30))
        self.assertIsNone(w.feed(None, 40))

    def test_apply_goes_through_sudo_when_not_root(self):
        uconsole(self.root, on_battery=True)
        path = os.path.join(self.root, "c.json")
        put(self.root, "c.json", json.dumps({"power_auto": self.RULE}))
        asked = []
        code, msg = a.power_auto_apply(self.root, path, os.path.join(self.root, "last"), euid=1000, runner=Runner(),
                                       privileged=lambda args: (asked.append(args), (0, ""))[1])
        self.assertEqual(code, 0)
        self.assertEqual(asked, [["--power-profile", "battery", "--by", "rule"]])
        self.assertIn("switching to battery", msg)

    def test_apply_does_nothing_when_off(self):
        uconsole(self.root)
        code, msg = a.power_auto_apply(self.root, os.path.join(self.root, "none.json"), "/nonexistent", euid=0,
                                       runner=Runner(), apply_fn=lambda n: self.fail("applied"))
        self.assertEqual((code, msg), (0, "The automatic rule is off."))

    def test_status_says_who_applies_the_rule(self):
        lines = a.power_auto_status(a.POWER_AUTO_DEFAULT, None, {"name": "balanced"}, None)
        text = "\n".join(lines)
        self.assertIn("not a system service", text)
        self.assertIn("Power source now: " + a.PT_NA, text)
        self.assertIn("not known since boot", text)


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_openssl_parse(self):
        text = ("type 16 bytes 64 bytes 256 bytes 1024 bytes 8192 bytes 16384 bytes\n"
                "sha256  37290.68k  120000.00k  500000.12k  1100000.00k  1480000.00k  1491500.00k\n")
        self.assertEqual(a.parse_openssl_speed(text), 1491.5)
        self.assertIsNone(a.parse_openssl_speed("nothing"))

    def test_cpu_is_timed_and_scored(self):
        ticks = iter([0, 2, 10, 14])
        r = a.bench_cpu(work=1000, cores=2, clock=lambda: next(ticks), which=lambda n: None)
        self.assertEqual((r["single_seconds"], r["multi_seconds"]), (2, 4))
        self.assertEqual(r["single_score"], round(1000 / 2 / 1e6, 2))
        self.assertIsNone(r["openssl_sha256_mb_s"])

    def test_disk_skips_when_short_of_space_and_cleans_up(self):
        # memory_backed=False so the short-of-space path is exercised even when /tmp is tmpfs
        self.assertIn("Less than 1 GB",
                      a.bench_disk(self.root, mb=1, free=10, memory_backed=False)["skipped"])
        r = a.bench_disk(self.root, mb=2, free=1 << 40, memory_backed=False)
        self.assertEqual(r["mb"], 2)
        self.assertEqual(os.listdir(self.root), [])

    def test_disk_deletes_its_file_even_on_error(self):
        def boom():
            raise RuntimeError("clock broke")
        with self.assertRaises(RuntimeError):
            # memory_backed=False so the write/error path is reached even when /tmp is tmpfs
            a.bench_disk(self.root, mb=1, free=1 << 40, clock=boom, memory_backed=False)
        self.assertEqual(os.listdir(self.root), [])

    def test_disk_refuses_a_memory_backed_folder(self):
        # the tmpfs guard itself still fires (detection forced on), and nothing is written
        skip = a.bench_disk(self.root, mb=1, free=1 << 40, memory_backed=True)["skipped"]
        self.assertIn("in memory", skip)
        self.assertEqual(os.listdir(self.root), [])

    def test_disk_detects_tmpfs_from_proc_mounts(self):
        # the real guard end to end: detection reads /proc/mounts (here a fake marking the dir tmpfs)
        mounts = os.path.join(self.root, "mounts")
        with open(mounts, "w") as f:
            f.write("dev %s tmpfs rw 0 0\n" % os.path.realpath(self.root))
        skip = a.bench_disk(self.root, mb=1, free=1 << 40, mounts_path=mounts)["skipped"]
        self.assertIn("tmpfs", skip)
        self.assertEqual(os.listdir(self.root), ["mounts"])

    def test_memory(self):
        self.assertGreater(a.bench_memory(mb=1, rounds=2)["copy_gb_s"], 0)

    def test_each_test_has_a_before_and_after_and_failures_are_kept(self):
        uconsole(self.root)
        entry = a.run_benchmark("all", root=self.root, runner=Runner(throttled="0x4"),
                                tests={"cpu": lambda: {"single_score": 1}, "memory": lambda: 1 / 0,
                                       "disk": lambda: {"skipped": "x"}}, now=lambda: 100)
        self.assertEqual(entry["profile"], "balanced")
        self.assertEqual(entry["tests"]["cpu"]["before"]["throttled"], "0x4")
        self.assertEqual(entry["tests"]["cpu"]["after"]["battery_watts"], 1.95)
        self.assertIn("division", entry["tests"]["memory"]["error"])
        text = "\n".join(a.bench_entry_text(entry))
        self.assertIn("throttled at the end", text)

    def test_zero_elapsed_runs_keep_unknown_speed_in_both_controllers(self):
        from aio_controller import power

        for module in (power, a):
            entry = module.run_benchmark(
                "memory", root=self.root, runner=Runner(), now=lambda: 123,
                tests={"memory": lambda: module.bench_memory(mb=1, rounds=1, clock=lambda: 10)})
            self.assertIsNone(entry["tests"]["memory"]["copy_gb_s"])
            self.assertEqual(entry["time"], 123)
            self.assertIn(module.PT_NA, "\n".join(module.bench_entry_text(entry)))
            self.assertEqual(json.loads(json.dumps(entry)), entry)

    def test_history_is_bounded(self):
        path = os.path.join(self.root, "state", "benchmark.jsonl")
        for i in range(55):
            rows = a.save_bench_entry(path, {"time": i, "tests": {}})
        self.assertEqual(len(rows), 50)
        self.assertEqual(a.load_bench_history(path)[0]["time"], 5)

    def test_command_saves_and_prints_history(self):
        path = os.path.join(self.root, "h.jsonl")
        fake = lambda which, folder=None, progress=None: {"time": 1, "profile": "battery",
                                                         "tests": {which: {"copy_gb_s": 2, "seconds": 1}}}
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(a.benchmark_command(["memory", "--json"], history_path=path, run=fake), 0)
            self.assertEqual(a.benchmark_command(["turbo"], history_path=path, run=fake), 1)
        out = io.StringIO()
        with redirect_stdout(out):
            a.benchmark_command(["history", "--json"], history_path=path)
        self.assertEqual(json.loads(out.getvalue())[0]["profile"], "battery")

    def test_history_paths_and_replacement_in_both_controllers(self):
        from pathlib import Path
        from unittest.mock import patch
        from aio_controller import power

        for module in (power, a):
            home = Path(self.root) / module.__name__
            with patch.dict(os.environ, HOME=str(home)):
                self.assertEqual(module.bench_cache_dir({}), str(home / ".cache"))
                self.assertEqual(module.bench_state_dir({}), str(home / ".local/state/aiov2_ctl"))
                env = {"XDG_STATE_HOME": str(home / "custom state"), "XDG_CACHE_HOME": "/other/cache/"}
                self.assertEqual(module.bench_cache_dir(env), "/other/cache/")
                path = home / "custom state/aiov2_ctl/benchmark.jsonl"
                self.assertEqual(module.bench_history_path(env), str(path))
                module.save_bench_entry(path, {"time": 1})
                with path.open("a") as out:
                    out.write("incomplete record\n")
                module.save_bench_entry(str(path), {"time": 2})
                self.assertEqual(module.load_bench_history(path), [{"time": 1}, {"time": 2}])
                damaged = Path(str(path) + ".corrupt")
                self.assertEqual(damaged.read_text().splitlines()[-1], "incomplete record")
                self.assertEqual(set(path.parent.iterdir()), {path, damaged})

    def test_state_dir_follows_xdg(self):
        self.assertEqual(a.bench_history_path({"XDG_STATE_HOME": "/s"}), "/s/aiov2_ctl/benchmark.jsonl")


if __name__ == "__main__":
    unittest.main()

