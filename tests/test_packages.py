"""Per-feature packages, updating one feature, removing packages on uninstall and system updates. apt never runs:
its output is captured text and every command is caught."""
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiov2_ctl as a  # noqa: E402

POLICY = """gpsd:
  Installed: 3.22-4.1+b1
  Candidate: 3.22-4.1+deb12u1
  Version table:
     3.22-4.1+deb12u1 500
        500 http://deb.example.org/debian stable/main arm64 Packages
 *** 3.22-4.1+b1 100
        100 /var/lib/dpkg/status
rtl-sdr:
  Installed: 2.0.1-1
  Candidate: 2.0.1-1
  Version table:
 *** 2.0.1-1 500
        500 http://deb.example.org/debian stable/main arm64 Packages
        100 /var/lib/dpkg/status
iw:
  Installed: (none)
  Candidate: 5.19-1
  Version table:
     5.19-1 500
        500 http://deb.example.org/debian stable/main arm64 Packages
readsb:
  Installed: (none)
  Candidate: (none)
  Version table:
"""

SIM_UPGRADE = """NOTE: This is only a simulation!
Reading package lists...
The following packages will be upgraded:
  gpsd raspi-firmware zip
Inst gpsd [3.22-4.1+b1] (3.22-4.1+deb12u1 Debian:12/stable [arm64])
Inst raspi-firmware [1:1.20260521-1] (1:1.20260915-1 Example:stable [arm64])
Inst zip [3.0-13] (3.0-13+deb12u1 Debian:12/stable [arm64])
Conf gpsd (3.22-4.1+deb12u1 Debian:12/stable [arm64])
Conf raspi-firmware (1:1.20260915-1 Example:stable [arm64])
Conf zip (3.0-13+deb12u1 Debian:12/stable [arm64])
"""

SIM_FULL = SIM_UPGRADE + """Inst linux-image-6.12.1-rpi (6.12.1-1 Example:stable [arm64])
Inst linux-image-rpi [1:6.6.1-1] (1:6.12.1-1 Example:stable [arm64])
Remv old-thing [1.0-1]
"""

LISTS = {"present": True, "age": 3 * 86400}


def runner(outputs):
    """A fake _run_text: outputs maps the first two words of a command to (rc, stdout)."""
    calls = []

    def run(cmd, timeout=None, cwd=None):
        calls.append(list(cmd))
        rc, out = outputs.get(tuple(cmd[:2]), (1, ""))
        if cmd[:2] == ["apt-get", "-s"]:
            rc, out = outputs.get(("apt-get", "-s", cmd[2]), (1, ""))
        return rc, out, ""
    run.calls = calls
    return run


class Said(list):
    def __call__(self, text=""):
        self.append(str(text))

    def text(self):
        return "\n".join(self)


class PolicyTests(unittest.TestCase):
    def test_policy_is_read_per_package(self):
        got = a.parse_apt_policy(POLICY)
        self.assertEqual(got["gpsd"], {"installed": "3.22-4.1+b1", "candidate": "3.22-4.1+deb12u1"})
        self.assertEqual(got["iw"], {"installed": None, "candidate": "5.19-1"})
        self.assertEqual(got["readsb"], {"installed": None, "candidate": None})
        self.assertEqual(a.parse_apt_policy(""), {})
        self.assertEqual(a.parse_apt_policy(None), {})

    def test_each_package_has_a_state(self):
        p = a.parse_apt_policy(POLICY)
        self.assertEqual(a.package_state("gpsd", p), "upgradable")
        self.assertEqual(a.package_state("rtl-sdr", p), "ok")
        self.assertEqual(a.package_state("iw", p), "missing")
        self.assertEqual(a.package_state("readsb", p), "unavailable")
        self.assertEqual(a.package_state("never-heard-of", p), "unavailable")

    def test_a_feature_counts_what_is_missing_and_upgradable(self):
        p = a.parse_apt_policy(POLICY)
        gps = a.feature_packages("gps", p)
        self.assertEqual(gps["upgradable"], ["gpsd"])
        self.assertEqual(gps["missing"], [])
        self.assertEqual(a.feature_packages("listening", p)["missing"], ["iw"])
        self.assertEqual(a.feature_packages("adsb", p)["unavailable"], ["readsb"])
        self.assertEqual(a.feature_packages("core", p)["packages"], [])

    def test_no_apt_cache_is_not_available_and_never_a_crash(self):
        self.assertIsNone(a.read_policy(["gpsd"], runner({})))
        rep = a.packages_report(None, {"present": False, "age": None})
        self.assertFalse(rep["available"])
        self.assertIn("not available", a.format_packages(rep))

    def test_reading_only_asks_apt_cache_once(self):
        run = runner({("apt-cache", "policy"): (0, POLICY)})
        self.assertIn("gpsd", a.read_policy(["gpsd", "iw"], run))
        self.assertEqual(run.calls, [["apt-cache", "policy", "gpsd", "iw"]])

    def test_list_age(self):
        names = ["x_dists_stable_main_binary-arm64_Packages", "x_InRelease"]
        got = a.lists_info(lambda p: names, lambda p: 1000.0, now=1000.0 + 7200)
        self.assertEqual(got, {"present": True, "age": 7200})
        self.assertFalse(a.lists_info(lambda p: ["lock"], lambda p: 0, now=5)["present"])

        def boom(p):
            raise OSError("no")
        self.assertEqual(a.lists_info(boom, boom), {"present": False, "age": None})
        self.assertEqual(a.age_text(7200), "2 hours old")
        self.assertEqual(a.age_text(86400), "1 day old")
        self.assertEqual(a.age_text(5), "just fetched")
        self.assertIn("refresh", a.lists_text({"present": True, "age": 9 * 86400}))
        self.assertIn("package servers", a.lists_text({"present": True, "age": 9 * 86400}))
        self.assertIn("never been fetched", a.lists_text({"present": False, "age": None}))

    def test_the_features_report_counts_packages(self):
        st = {"installed": {"gpsd"}, "present": set(), "unavailable": set()}
        rows = {r["key"]: r for r in a.features_report(st, {"features": ["core", "gps"]}, {}, "sudo",
                                                        policy=a.parse_apt_policy(POLICY))["features"]}
        self.assertEqual(rows["gps"]["packages_upgradable"], 1)
        self.assertEqual(rows["gps"]["packages_missing"], 0)
        self.assertEqual(rows["listening"]["packages_missing"], 1)
        rows = a.features_report(st, {}, {}, None)["features"]
        self.assertIsNone(rows[0]["packages_missing"])


class FeatureCommandTests(unittest.TestCase):
    def run_cmd(self, args, euid=0, yes_answer="n", isatty=True, outputs=None):
        said, calls = Said(), []
        run = runner({("apt-cache", "policy"): (0, POLICY), ("dpkg", "--audit"): (0, ""),
                      ("apt-get", "-s"): (0, ""), ("env", "LC_ALL=C"): (0, "")} if outputs is None else outputs)
        with mock.patch.object(a, "install_readiness", return_value=([], [])):
            code = a.packages_command(args, run=run, lists=LISTS, euid=euid, ask=lambda _: yes_answer, isatty=isatty,
                                      call=lambda argv, **kw: calls.append((argv, kw)) or 0, say=said)
        return code, said.text(), calls

    def test_optional_companion_stays_out_of_unrequested_package_lists(self):
        with mock.patch.object(a, "hardware_facts", side_effect=AssertionError("unexpected probe")), \
                mock.patch.object(a, "load_install_meta", return_value={"features": ["core"]}) as meta:
            for args in (["packages"], ["packages", "--json"]):
                code, text, calls = self.run_cmd(args, euid=1000)
                self.assertEqual((code, calls), (0, []))
                self.assertNotIn("flipper", text.lower())
            self.assertIn("Flipper", self.run_cmd(["packages", "flipper"])[1])
            meta.return_value = {"features": ["core", "flipper"]}
            self.assertIn("Flipper", self.run_cmd(["packages"])[1])

    def test_packages_reads_and_changes_nothing(self):
        code, out, calls = self.run_cmd(["packages", "gps"], euid=1000)
        self.assertEqual(code, 0)
        self.assertIn("gpsd", out)
        self.assertIn("3.22-4.1+deb12u1 available", out)
        self.assertIn("3 days old", out)
        self.assertEqual(calls, [])
        code, out, _ = self.run_cmd(["packages", "--json"], euid=1000)
        self.assertTrue(json.loads(out)["available"])

    def test_bad_words_are_refused(self):
        for args in (["packages", "nosuch"], ["update"], ["update", "gps", "sdr"], ["refresh", "gps"],
                     ["packages", "--yes"], ["update", "gps", "--frob"]):
            self.assertEqual(self.run_cmd(args)[0], 2, args)

    def test_update_needs_root(self):
        code, out, calls = self.run_cmd(["update", "gps", "--yes"], euid=1000)
        self.assertEqual(code, 1)
        self.assertIn("sudo aiov2_ctl --features update gps", out)
        self.assertEqual(calls, [])

    def test_update_asks_and_no_means_nothing(self):
        code, out, calls = self.run_cmd(["update", "gps"])
        self.assertEqual(code, 0)
        self.assertIn("Upgrade: gpsd", out)
        self.assertIn("Nothing was changed", out)
        self.assertEqual(calls, [])

    def test_update_without_a_terminal_needs_yes(self):
        self.assertEqual(self.run_cmd(["update", "gps"], isatty=False)[0], 1)

    def test_update_upgrades_only_that_feature_quietly(self):
        code, out, calls = self.run_cmd(["update", "gps", "--yes"])
        self.assertEqual(code, 0)
        argv, kw = calls[0]
        self.assertEqual(argv[:4], ["apt-get", "install", "--only-upgrade", "-y"])
        self.assertEqual(argv[-1], "gpsd")
        self.assertIn("Dpkg::Options::=--force-confold", argv)
        self.assertEqual(kw["env"]["DEBIAN_FRONTEND"], "noninteractive")
        self.assertIs(kw["stdin"], subprocess.DEVNULL)

    def test_update_installs_what_is_missing(self):
        _, _, calls = self.run_cmd(["update", "listening", "--yes"])
        self.assertEqual(calls[0][0], a.apt_install_argv(["iw"]))

    @mock.patch.object(a.shutil, "which", side_effect=lambda name: "/usr/bin/" + name)
    def test_nothing_to_update_runs_nothing(self, which):
        code, out, calls = self.run_cmd(["update", "sdr", "--yes"])
        self.assertEqual((code, calls), (0, []))
        self.assertIn("nothing to update", out)
        code, out, calls = self.run_cmd(["update", "adsb", "--yes"])
        self.assertEqual(calls, [])
        self.assertIn("readsb", out)

    def test_update_without_apt_cache(self):
        code, out, calls = self.run_cmd(["update", "gps", "--yes"], outputs={})
        self.assertEqual((code, calls), (1, []))
        self.assertIn("not available", out)

    def test_refresh_says_it_uses_the_network(self):
        code, out, calls = self.run_cmd(["refresh", "--yes"])
        self.assertEqual(calls[0][0], ["apt-get", "update", "-o", "APT::Update::Error-Mode=any"])
        self.assertIn("contacts the package servers", out)
        self.assertEqual(self.run_cmd(["refresh"])[2], [])


class UninstallPackagesTests(unittest.TestCase):
    def test_only_packages_nothing_staying_uses(self):
        installed = {"python3-pyqt6", "git", "fonts-spleen", "python3-textual", "gpsd"}
        # Removing the app: git stays for the console, PyQt is protected and the tray uses it.
        self.assertEqual(a.packages_to_remove(["app"], ["core", "tray", "app", "console"], installed),
                         ["fonts-spleen"])
        self.assertEqual(a.packages_to_remove(["gps"], ["core", "gps"], installed), ["gpsd"])
        self.assertEqual(a.packages_to_remove(["gps"], ["core", "gps"], set()), [], "not installed")

    def test_protected_packages_never_go(self):
        everything = set(a.all_feature_packages())
        gone = a.packages_to_remove(a.feature_keys(), [], everything)
        for pkg in ("python3-pyqt6", "git", "python3"):
            self.assertIn(pkg, a.PROTECTED_PACKAGES)
            self.assertNotIn(pkg, gone)

    def test_remove_is_remove_not_purge_or_autoremove(self):
        argv = a.apt_remove_argv(["gpsd"])
        self.assertEqual(argv[:3], ["apt-get", "remove", "-y"])
        self.assertNotIn("purge", argv)
        self.assertNotIn("--purge", argv)
        self.assertNotIn("autoremove", argv)

    def uninstall(self, args, outcome="done", meta=None, also=(), answer="y"):
        said, calls = Said(), []
        st = {"user": "someone", "home": "/home/someone", "installed": {"gpsd", "git"}, "present": set(),
              "unavailable": set()}

        def execute(plan, ctx, say):
            return [(s, outcome, "") for s in plan]
        code = a.uninstall_command(args, state=st, execute=execute, ask=lambda _: answer, isatty=True, euid=0,
                                   say=said, forget=lambda *x: None,
                                   meta={"features": ["core", "gps"]} if meta is None else meta,
                                   look=lambda argv: {"upgrade": [], "install": [], "remove": ["gpsd", *also]},
                                   remove_call=lambda argv, **kw: calls.append(argv) or 0)
        return code, said.text(), calls

    def test_default_uninstall_leaves_packages(self):
        code, out, calls = self.uninstall(["--only", "gps", "--yes"])
        self.assertEqual(calls, [])
        self.assertIn("No package is removed", out)

    def test_packages_are_shown_then_removed(self):
        code, out, calls = self.uninstall(["--only", "gps", "--packages", "--yes"])
        self.assertIn("These packages are removed too", out)
        self.assertIn("gpsd", out)
        self.assertEqual(calls, [a.apt_remove_argv(["gpsd"])])

    def test_dry_run_removes_nothing(self):
        code, out, calls = self.uninstall(["--only", "gps", "--packages", "--dry-run"])
        self.assertEqual(calls, [])
        self.assertIn("gpsd", out)

    def test_a_feature_this_installer_never_recorded_keeps_its_packages(self):
        for meta in ({"features": ["core"]}, {}):
            code, out, calls = self.uninstall(["--packages", "--yes"], meta=meta)
            self.assertEqual((code, calls), (0, []))
            self.assertIn("No package needs removing", out)

    def test_it_stops_when_other_packages_would_go_too_unless_the_person_agrees(self):
        ask = ["--only", "gps", "--packages"]
        for args, answer in (([*ask, "--yes"], "y"), (ask, "n")):
            code, out, calls = self.uninstall(args, also=["my-chart-plotter:arm64"], answer=answer)
            self.assertEqual(calls, [])
            if "--yes" in args:
                self.assertEqual(code, 1)
                self.assertIn("my-chart-plotter", out)
                self.assertIn("No package was removed", out)
        code, out, calls = self.uninstall(ask, also=["my-chart-plotter"])
        self.assertEqual((code, calls), (0, [a.apt_remove_argv(["gpsd"])]))

    def test_a_rehearsal_that_fails_removes_nothing(self):
        def broken(argv):
            raise a.InstallError("dpkg was interrupted")
        said = []
        self.assertFalse(a._removal_agreed(["gpsd"], True, lambda _: "y", said.append, broken))
        self.assertIn("dpkg was interrupted", said[0])

    def test_a_feature_that_failed_keeps_its_packages(self):
        _, _, calls = self.uninstall(["--only", "gps", "--packages", "--yes"], outcome="failed")
        self.assertEqual(calls, [])


class SystemUpdatesTests(unittest.TestCase):
    def test_the_simulation_is_read(self):
        got = a.parse_sim_upgrade(SIM_FULL)
        self.assertEqual([p["name"] for p in got["upgrade"]], ["gpsd", "raspi-firmware", "zip", "linux-image-rpi"])
        self.assertEqual(got["upgrade"][0], {"name": "gpsd", "from": "3.22-4.1+b1", "to": "3.22-4.1+deb12u1"})
        self.assertEqual(got["install"], [{"name": "linux-image-6.12.1-rpi", "to": "6.12.1-1"}])
        self.assertEqual(got["remove"], ["old-thing"])

    def test_restart_packages_are_flagged(self):
        for name in ("linux-image-rpi-2712", "raspi-firmware", "rpi-eeprom", "raspberrypi-bootloader",
                     "clockworkpi-kernel", "akrex-kernel", "firmware-brcm80211", "linux-firmware"):
            self.assertTrue(a.needs_restart(name), name)
        for name in ("zip", "gpsd", "linux-headers-rpi-2712", "python3-pyqt6"):
            self.assertFalse(a.needs_restart(name), name)

    def test_report(self):
        rep = a.system_updates_report(SIM_UPGRADE, SIM_FULL, LISTS)
        self.assertEqual(rep["count"], 3)
        self.assertEqual(rep["restart"], ["raspi-firmware"])
        self.assertEqual(rep["full"]["kept_back"], ["linux-image-rpi"])
        self.assertEqual(rep["full"]["install"], ["linux-image-6.12.1-rpi"])
        self.assertEqual(rep["full"]["remove"], ["old-thing"])
        text = a.format_system_updates(rep)
        self.assertIn("3 packages can be upgraded", text)
        self.assertIn("needs a restart", text)
        self.assertIn("REMOVE: old-thing", text)
        self.assertFalse(a.system_updates_report(None, None, LISTS)["available"])
        self.assertIn("not available", a.format_system_updates(a.system_updates_report(None, None, LISTS)))

    def test_check_kernel_still_warns_with_the_shared_parser(self):
        out = a.check_kernel(set(), "Remv clockworkpi-kernel [1.0]\nRemv zip [3.0]\n")
        self.assertTrue(any("REMOVE clockworkpi-kernel" in t and "zip" not in t for _, t in out))

    def apply(self, args, on_battery=False, euid=0, reboot=False, rc=0, answer="y", isatty=True):
        said, calls = Said(), []
        run = runner({("apt-get", "-s", "upgrade"): (0, SIM_UPGRADE), ("apt-get", "-s", "full-upgrade"): (0, SIM_FULL)})
        code = a.system_updates_command(args, run=run, lists=LISTS, euid=euid, ask=lambda _: answer, isatty=isatty,
                                        call=lambda argv, **kw: calls.append((argv, kw)) or rc,
                                        exists=lambda p: reboot, battery=lambda: on_battery, say=said)
        return code, said.text(), calls

    def test_reading_needs_no_root_and_changes_nothing(self):
        code, out, calls = self.apply([], euid=1000)
        self.assertEqual((code, calls), (0, []))
        code, out, calls = self.apply(["--json"], euid=1000)
        self.assertEqual(json.loads(out)["count"], 3)

    def test_apply_needs_root(self):
        self.assertEqual(self.apply(["apply", "--yes"], euid=1000)[2], [])

    def test_apply_refuses_on_battery(self):
        code, out, calls = self.apply(["apply", "--yes"], on_battery=True)
        self.assertEqual((code, calls), (1, []))
        self.assertIn("on battery", out)
        code, out, calls = self.apply(["apply", "--yes", "--on-battery"], on_battery=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)

    def test_apply_runs_a_plain_upgrade_quietly_and_says_about_restart(self):
        code, out, calls = self.apply(["apply", "--yes"])
        argv, kw = calls[0]
        self.assertEqual(argv[:3], ["apt-get", "upgrade", "-y"])
        self.assertEqual(kw["env"]["DEBIAN_FRONTEND"], "noninteractive")
        self.assertIn("Restart needed: yes (raspi-firmware)", out)

    def test_full_only_with_full(self):
        code, out, calls = self.apply(["apply", "--full", "--yes"])
        self.assertEqual(calls[0][0][1], "full-upgrade")
        self.assertIn("REMOVE: old-thing", out)
        self.assertIn("linux-image-rpi", out.splitlines()[-1])

    def test_no_means_nothing(self):
        code, out, calls = self.apply(["apply"], answer="n")
        self.assertEqual(calls, [])
        self.assertIn("Nothing was changed", out)
        self.assertEqual(self.apply(["apply"], isatty=False)[2], [])

    def test_a_failed_upgrade_says_so(self):
        code, out, _ = self.apply(["apply", "--yes"], rc=100, reboot=True)
        self.assertEqual(code, 1)
        self.assertIn("did not finish", out)
        self.assertIn("Restart needed: yes", out.splitlines()[-1])

    def test_restart_line(self):
        self.assertEqual(a.restart_line(False, []), "Restart needed: no.")
        self.assertTrue(a.restart_line(True, []).startswith("Restart needed: yes"))

    def test_bad_arguments(self):
        for args in (["apply", "--now"], ["go"]):
            self.assertEqual(self.apply(args)[0], 2)

    def test_battery_from_the_charger(self):
        self.assertTrue(a.charger_on_battery(False))
        self.assertFalse(a.charger_on_battery(True))


if __name__ == "__main__":
    unittest.main()


def test_a_full_uninstall_takes_its_empty_folders_and_nothing_that_holds_a_file(tmp_path, monkeypatch):
    import aiov2_ctl as ctl
    share = tmp_path / ".local/share/aiov2_ctl"
    for name in ("ghost", "media", "together/deep", "models"):
        (share / name).mkdir(parents=True)
    (share / "models/mine.gguf").write_text("x")
    monkeypatch.setattr(ctl, "as_user", lambda _user, argv, **_: argv)
    ctl._remove_empty_home_folders({"user": "me", "home": str(tmp_path)})
    assert sorted(p.name for p in share.iterdir()) == ["models"] and (share / "models/mine.gguf").exists()
    (share / "models/mine.gguf").unlink()
    ctl._remove_empty_home_folders({"user": "me", "home": str(tmp_path)})
    assert not share.exists() and (tmp_path / ".local/share").is_dir()
    ctl._remove_empty_home_folders({"user": None, "home": None})
