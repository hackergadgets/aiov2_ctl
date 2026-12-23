"""
The opt-in, operator-only active radio feature: hidden from the normal feature listing, installed only on
request, one switch file written as the user, and a set of PURE argv-builders and gates that are tested here
without a radio or a screen (there is none on the dev box).

    python3 -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402
from ops_gui import wifi_active as wa  # noqa: E402

FACTS = {"aio_board": True, "internal_card": True, "flipper": True, "desktop": True}
BSSID = "AA:BB:CC:DD:EE:FF"
CLIENT = "11:22:33:44:55:66"


def state(**changes):
    base = {"user": "u", "home": "/home/u", "app_source": "/home/u/aiov2_ctl", "old_checkout": False,
            "installed": set(), "unavailable": set(), "sudoers_listening": False, "present": set(),
            "wiki_pictures": {"count": 0, "bytes": 0}, "remote": None}
    base.update(changes)
    return base


class HiddenFeatureInvisibleEverywhereTests(unittest.TestCase):
    """A hidden feature must be absent from every install surface unless named with --only, or already
    installed (then it may show so it can be managed and removed). One assertion over every hidden feature in
    the registry guards all of them at once, so a new hidden feature is covered without a new test."""

    def hidden_keys(self):
        return [f["key"] for f in a.FEATURES if f.get("hidden")]

    def installed_state(self, key):
        return state(installed=set(a.feature_row(key)["apt"]),
                     present=set(a.FEATURE_MARKERS.get(key, ())))

    def test_a_hidden_feature_is_invisible_everywhere_but_only_or_once_installed(self):
        hidden = self.hidden_keys()
        self.assertIn("wifi-active", hidden)            # the one hidden feature today
        fresh = state()                                 # nothing installed
        for key in hidden:
            title = a.feature_row(key)["title"]

            # not in the --all / everything selection, nor its install plan
            self.assertNotIn(key, a.select_features(["--all"], FACTS, fresh))
            all_plan = a.install_plan(a.select_features(["--all"], FACTS, fresh), FACTS, fresh)
            self.assertNotIn(key, [s["feature"] for s in all_plan])

            # not in the terminal picker's key list, lines, or the installer rows
            picker = a.FeaturePicker(state=fresh)
            self.assertNotIn(key, picker.keys)
            self.assertNotIn(key, picker.selected())
            self.assertNotIn(title, " ".join(t for t, _ in a.picker_lines(picker, fresh, FACTS)))
            self.assertNotIn(key, [r["key"] for r in a.installer_rows(picker, fresh, FACTS)])

            # pressing 'a' (everything) in the picker still does not tick it
            picker.press("a")
            self.assertNotIn(key, picker.selected())

            # not suggested in the "Valid features" error text
            with self.assertRaises(a.InstallError) as caught:
                a.select_features(["--only", "nope"], FACTS, fresh)
            self.assertNotIn(key, str(caught.exception))

            # --only <hidden> stays the one way in, and still resolves and plans it
            only = a.select_features(["--only", key], FACTS, fresh)
            self.assertIn(key, only)
            self.assertIn(key, [s["feature"] for s in a.install_plan(only, FACTS, fresh)])

            # once installed it reappears in the picker and rows so it can be managed or removed
            inst = self.installed_state(key)
            self.assertEqual(a.feature_installed(key, inst), "yes")
            picker2 = a.FeaturePicker(state=inst)
            self.assertIn(key, picker2.keys)
            self.assertIn(key, [r["key"] for r in a.installer_rows(picker2, inst, FACTS)])


class FeatureRegistryTests(unittest.TestCase):
    def test_off_by_default_hidden_and_carries_the_combined_package_set(self):
        row = a.feature_row("wifi-active")
        self.assertFalse(row["default"])
        self.assertFalse(row["required"])
        self.assertTrue(row["hidden"])
        self.assertEqual(row["needs"], ("core",))
        self.assertEqual(set(row["apt"]), set(wa.PACKAGES))
        for pkg in ("aircrack-ng", "hcxdumptool", "hcxtools", "reaver", "bully", "mdk4", "hostapd", "dnsmasq",
                    "bettercap", "kismet"):
            self.assertIn(pkg, row["apt"])

    def test_not_in_the_usual_set_nor_all_but_installable_with_only(self):
        self.assertNotIn("wifi-active", a.select_features([], FACTS))
        # hidden, so --all/everything leaves it out too; only an explicit --only reaches it.
        self.assertNotIn("wifi-active", a.select_features(["--all"], FACTS))
        self.assertEqual(a.select_features(["--only", "wifi-active"], FACTS), ["core", "wifi-active"])

    def test_hidden_from_the_normal_listing_and_report_until_installed(self):
        self.assertNotIn("wifi-active", a.format_features(state(), FACTS))
        self.assertIn("wifi-active", a.format_features(state(), FACTS, show_hidden=True))
        rep = a.features_report(state(), {}, FACTS)
        self.assertFalse(any(r["key"] == "wifi-active" for r in rep["features"]))
        rep2 = a.features_report(state(), {}, FACTS, show_hidden=True)
        self.assertTrue(any(r["key"] == "wifi-active" for r in rep2["features"]))

    def test_shows_once_installed_even_without_the_flag(self):
        st = state(installed=set(a.feature_row("wifi-active")["apt"]), present={"wifi-active-on"})
        self.assertIn("wifi-active", a.format_features(st, FACTS))
        rep = a.features_report(st, {"features": ["wifi-active"]}, FACTS)
        self.assertTrue(any(r["key"] == "wifi-active" for r in rep["features"]))

    def test_install_plan_is_apt_then_notice_then_one_switch_file_as_the_user(self):
        plan = [s for s in a.install_plan(["wifi-active"], FACTS, state()) if s["feature"] == "wifi-active"]
        ids = [(s["id"], s["kind"], s["root"]) for s in plan]
        self.assertIn(("wifi-active.on", "wifi-active-on", False), ids)
        self.assertTrue(any(s["kind"] == "apt" for s in plan))
        self.assertTrue(any("Authorised use only" in s["detail"] for s in plan))
        on = next(s for s in plan if s["id"] == "wifi-active.on")
        self.assertEqual(on["path"], "/home/u/.local/share/aiov2_ctl/wifi-active")
        for words in ("single-target", "per-run authorisation", "switches no rail", "/enabled"):
            self.assertIn(words, on["detail"])
        self.assertIsNotNone(a.step_action(on))

    def test_without_a_user_it_writes_nothing(self):
        plan = [s for s in a.install_plan(["wifi-active"], FACTS, state(user=None, home=None))
                if s["feature"] == "wifi-active" and s["kind"] == "wifi-active-on"]
        self.assertEqual(plan, [])

    def test_enable_installs_the_scoped_one_time_sudoers_rule(self):
        plan = [s for s in a.install_plan(["wifi-active"], FACTS, state()) if s["feature"] == "wifi-active"]
        sudo = [s for s in plan if s["kind"] == "wifi-active-sudoers"]
        self.assertEqual(len(sudo), 1)
        self.assertTrue(sudo[0]["root"])
        for words in ("scoped", "per-run authorisation", "removed when the feature is disabled"):
            self.assertIn(words, sudo[0]["detail"])
        self.assertIsNotNone(a.step_action(sudo[0]))

    def test_the_scoped_rule_covers_only_the_wifi_active_path(self):
        line = a.build_wifi_active_sudoers("shane")
        # sudo-rs refuses a wildcard, so stopping has an exact line that both kinds of sudo accept.
        self.assertIn(f"shane ALL=(root) NOPASSWD: {a.INSTALLED_PATH} --wifi-active stop\n", line)
        self.assertIn("shane ALL=(root) NOPASSWD:", line)
        self.assertIn(a.INSTALLED_PATH + " --wifi-active *", line)
        self.assertNotIn("--wifi-listen", line)
        self.assertNotIn("--boot-rail", line)
        granted = [text for text in line.splitlines() if "NOPASSWD:" in text]
        self.assertEqual(granted, [f"shane ALL=(root) NOPASSWD: {a.INSTALLED_PATH} --wifi-active {what}"
                                   for what in ("stop", "*")])

    def test_uninstall_switches_it_off_removes_the_rule_and_keeps_the_captures(self):
        plan = [s for s in a.uninstall_plan(["wifi-active"], state()) if s["feature"] == "wifi-active"]
        self.assertEqual([s["id"] for s in plan], ["un.wifi-active.off", "un.wifi-active.sudoers"])
        off = next(s for s in plan if s["id"] == "un.wifi-active.off")
        self.assertIn("captures", off["detail"])
        self.assertIn("/home/u/.local/share/aiov2_ctl/wifi-active/enabled", off["paths"])
        rule = next(s for s in plan if s["id"] == "un.wifi-active.sudoers")
        self.assertEqual(rule["kind"], "wifi-active-sudoers-off")
        self.assertTrue(rule["root"])


class SwitchGateTests(unittest.TestCase):
    def test_wanted_follows_the_switch_file(self):
        with tempfile.TemporaryDirectory() as home:
            folder = wa.user_folder(home)
            self.assertFalse(wa.enabled(folder))
            os.makedirs(folder)
            open(os.path.join(folder, "enabled"), "w").close()
            self.assertTrue(wa.enabled(folder))
            self.assertTrue(wa.wanted(folder))


class AuthorisationTests(unittest.TestCase):
    def test_needs_affirmation_and_a_specific_valid_target(self):
        self.assertFalse(wa.authorisation_ok({"affirmed": False, "target": BSSID, "target_kind": "bssid"}))
        self.assertFalse(wa.authorisation_ok({"affirmed": True, "target": "", "target_kind": "bssid"}))
        self.assertFalse(wa.authorisation_ok({"affirmed": True, "target": "not-a-mac", "target_kind": "bssid"}))
        self.assertTrue(wa.authorisation_ok({"affirmed": True, "target": BSSID, "target_kind": "bssid"}))
        self.assertTrue(wa.authorisation_ok({"affirmed": True, "target": "MyLab", "target_kind": "essid"}))

    def test_unknown_or_missing_target_kind_is_refused(self):
        # The run must name an explicit, known kind. A valid-looking target no longer slips through on an
        # unlabelled or unrecognised kind: the fallback refuses rather than guessing the scope.
        self.assertFalse(wa.authorisation_ok({"affirmed": True, "target": BSSID, "target_kind": None}))
        self.assertFalse(wa.authorisation_ok({"affirmed": True, "target": BSSID}))
        self.assertFalse(wa.authorisation_ok({"affirmed": True, "target": BSSID, "target_kind": "mac"}))
        self.assertFalse(wa.authorisation_ok({"affirmed": True, "target": "MyLab", "target_kind": ""}))

    def test_no_blanket_consent_broadcast_is_never_a_target(self):
        self.assertFalse(wa.authorisation_ok({"affirmed": True, "target": wa.BROADCAST, "target_kind": "bssid"}))

    def test_ack_text_names_the_one_target(self):
        self.assertIn(BSSID, wa.ack_text(BSSID))
        self.assertIn(wa.ACK_PROMPT, wa.ack_text(BSSID))


class ReconTests(unittest.TestCase):
    def test_airodump_recon_single_channel_optionally_one_bssid(self):
        argv = wa.airodump_recon_argv("wlan1", 6, "/tmp/pre")
        self.assertEqual(argv[0], "airodump-ng")
        self.assertIn("--channel", argv)
        self.assertEqual(argv[-1], "wlan1")
        self.assertIn("--bssid", wa.airodump_recon_argv("wlan1", 6, "/tmp/pre", bssid=BSSID))
        with self.assertRaises(wa.Refused):
            wa.airodump_recon_argv("wlan1", 999, "/tmp/pre")

    def test_kismet_is_one_source_only(self):
        self.assertEqual(wa.kismet_argv("wlan1")[:3], ["kismet", "-c", "wlan1"])

    def test_parse_airodump_csv(self):
        csv = ("BSSID, First time seen, Last time seen, channel, Speed, Privacy, Cipher, Authentication, Power, "
               "# beacons, # IV, LAN IP, ID-length, ESSID, Key\n"
               "AA:BB:CC:DD:EE:FF, t, t, 6, 54, WPA2, CCMP, PSK, -40, 10, 0, 0.0.0.0, 5, MyLab, \n"
               "\nStation MAC, First time seen, Last time seen, Power, # packets, BSSID, Probed ESSIDs\n"
               "11:22:33:44:55:66, t, t, -50, 20, AA:BB:CC:DD:EE:FF, \n")
        out = wa.parse_airodump_csv(csv)
        self.assertEqual(out["aps"][0]["bssid"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(out["aps"][0]["essid"], "MyLab")
        self.assertEqual(out["clients"][0]["station"], "11:22:33:44:55:66")


class CaptureTests(unittest.TestCase):
    def test_handshake_single_bssid(self):
        argv = wa.handshake_capture_argv("wlan1", BSSID, 6, "/tmp/cap")
        self.assertIn("--bssid", argv)
        self.assertIn("aa:bb:cc:dd:ee:ff", argv)
        with self.assertRaises(wa.Refused):
            wa.handshake_capture_argv("wlan1", None, 6, "/tmp/cap")

    def test_pmkid_and_conversion(self):
        self.assertIn("aa:bb:cc:dd:ee:ff".replace(":", ""), " ".join(wa.hcxdumptool_pmkid_argv("wlan1", BSSID, "/tmp/o.pcapng")))
        self.assertEqual(wa.hcxpcapngtool_argv("in.pcapng", "out.22000"),
                         ["hcxpcapngtool", "-o", "out.22000", "in.pcapng"])


class DeauthTests(unittest.TestCase):
    def test_single_target_and_cap(self):
        argv = wa.deauth_argv("wlan1", BSSID, client=CLIENT, count=10)
        self.assertEqual(argv, ["aireplay-ng", "--deauth", "10", "-a", "aa:bb:cc:dd:ee:ff",
                                "-c", "11:22:33:44:55:66", "wlan1"])

    def test_refuses_without_bssid_and_refuses_broadcast(self):
        with self.assertRaises(wa.Refused):
            wa.deauth_argv("wlan1", None)
        with self.assertRaises(wa.Refused):
            wa.deauth_argv("wlan1", wa.BROADCAST)

    def test_refuses_over_the_packet_cap(self):
        with self.assertRaises(wa.Refused):
            wa.deauth_argv("wlan1", BSSID, count=wa.DEAUTH_MAX_PACKETS + 1)

    def test_mdk4_is_time_capped_and_single_target(self):
        argv = wa.mdk4_deauth_argv("wlan1", BSSID, seconds=10)
        self.assertEqual(argv[0], "timeout")
        self.assertEqual(argv[1], "10")
        self.assertIn("-B", argv)
        with self.assertRaises(wa.Refused):
            wa.mdk4_deauth_argv("wlan1", BSSID, seconds=wa.DEAUTH_MAX_SECONDS + 1)
        with self.assertRaises(wa.Refused):
            wa.mdk4_deauth_argv("wlan1", None)


class WpsAndApTests(unittest.TestCase):
    def test_wps_needs_one_bssid(self):
        self.assertIn("-b", wa.reaver_argv("wlan1", BSSID))
        self.assertIn("-b", wa.bully_argv("wlan1", BSSID))
        for fn in (wa.reaver_argv, wa.bully_argv):
            with self.assertRaises(wa.Refused):
                fn("wlan1", None)

    def test_hostapd_conf_fixed_ssid(self):
        conf = wa.hostapd_conf("MyLab", 6)
        self.assertIn("ssid=MyLab", conf)
        self.assertIn("channel=6", conf)
        with self.assertRaises(wa.Refused):
            wa.hostapd_conf("bad,ssid", 6)
        wpe = wa.hostapd_conf("MyLab", 6, wpe=True)
        self.assertIn("eap_server=1", wpe)

    def test_dnsmasq_conf_and_argvs(self):
        self.assertIn("dhcp-range", wa.dnsmasq_conf("wlan1"))
        self.assertEqual(wa.hostapd_argv("/tmp/h.conf"), ["hostapd", "/tmp/h.conf"])
        self.assertEqual(wa.hostapd_argv("/tmp/h.conf", wpe=True)[0], "hostapd-wpe")
        self.assertIn("--conf-file=/tmp/d.conf", wa.dnsmasq_argv("/tmp/d.conf"))
        self.assertEqual(wa.bettercap_argv("wlan1")[:3], ["bettercap", "-iface", "wlan1"])

    def test_eap_scaffold(self):
        argv = wa.eaphammer_argv("wlan1", "MyLab", 6)
        self.assertIn("--essid", argv)


class PowerAndSdrTests(unittest.TestCase):
    def test_heavy_refuses_on_low_battery_warns_otherwise_allows_on_ac(self):
        ok, _w, reason = wa.tx_allowed({"source": "BAT", "capacity": 20}, "deauth")
        self.assertFalse(ok)
        self.assertIn("floor", reason)
        ok, warn, _r = wa.tx_allowed({"source": "BAT", "capacity": 80}, "deauth")
        self.assertTrue(ok)
        self.assertTrue(warn)
        ok, warn, _r = wa.tx_allowed({"source": "AC", "capacity": 20}, "deauth")
        self.assertTrue(ok)
        self.assertIsNone(warn)

    def test_light_modes_allowed_on_battery(self):
        ok, _w, _r = wa.tx_allowed({"source": "BAT", "capacity": 10}, "recon")
        self.assertTrue(ok)

    def test_unreadable_power_refuses_heavy(self):
        # When the safety telemetry a heavy mode needs cannot be read, refuse rather than run blind.
        for power in (None, {}, {"source": "?"}, "not-a-dict"):
            ok, warn, reason = wa.tx_allowed(power, "deauth")
            self.assertFalse(ok, power)
            self.assertIsNone(warn, power)
            self.assertIn("could not be read", reason)

    def test_unreadable_power_still_allows_light_modes(self):
        # Light modes never needed the battery guard, so a missing reading does not refuse them.
        ok, _w, reason = wa.tx_allowed(None, "recon")
        self.assertTrue(ok)
        self.assertIsNone(reason)

    def test_sdr_conflict(self):
        self.assertTrue(wa.sdr_conflict(True))
        self.assertEqual(wa.sdr_conflict(False), "")

    def test_heavy_set(self):
        self.assertTrue(wa.is_heavy("deauth") and wa.is_heavy("evil-ap") and wa.is_heavy("eap"))
        self.assertFalse(wa.is_heavy("recon") or wa.is_heavy("handshake"))


class LogAndKillTests(unittest.TestCase):
    def test_log_lines_carry_target_mode_ack(self):
        head = json.loads(wa.log_header_line(1000.0, BSSID, "deauth", wa.ACK_PROMPT))
        self.assertEqual(head["target"], BSSID)
        self.assertEqual(head["mode"], "deauth")
        self.assertEqual(head["operator_ack"], wa.ACK_PROMPT)
        ev = json.loads(wa.log_event_line("packets", when=1001.0, count=5))
        self.assertEqual(ev["kind"], "packets")
        self.assertEqual(ev["count"], 5)

    def test_open_log_is_private(self):
        with tempfile.TemporaryDirectory() as home:
            caps = wa.captures_folder(home)
            path, f = wa.open_log(caps, 1000.0)
            f.write("x\n")
            f.close()
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(caps).st_mode & 0o777, 0o700)

    def test_kill_steps_cover_every_child_tool_term_then_kill(self):
        steps = wa.kill_steps("wlan1")
        tools = {s[-1] for s in steps}
        for t in ("aireplay-ng", "mdk4", "hcxdumptool", "hostapd", "dnsmasq", "kismet", "bettercap"):
            self.assertIn(t, tools)
        self.assertTrue(any(s[1] == "-TERM" for s in steps))
        self.assertTrue(any(s[1] == "-KILL" for s in steps))


class ControllerCmdTests(unittest.TestCase):
    def test_transmit_needs_authorisation_and_target(self):
        cmd = wa.controller_cmd("deauth", BSSID, authorised=True, target_kind="bssid")
        self.assertEqual(cmd[:5], ["sudo", "-n", "aiov2_ctl", "--wifi-active", "deauth"])
        self.assertIn("--authorised", cmd)
        self.assertIn("--target", cmd)
        with self.assertRaises(wa.Refused):
            wa.controller_cmd("deauth", BSSID, authorised=False, target_kind="bssid")
        with self.assertRaises(wa.Refused):
            wa.controller_cmd("deauth", "bad,target", authorised=True, target_kind="essid")

    def test_transmit_carries_the_explicit_target_kind(self):
        # The kind the operator chose is passed straight through, not inferred controller-side.
        cmd = wa.controller_cmd("deauth", BSSID, authorised=True, target_kind="bssid")
        self.assertEqual(cmd[cmd.index("--target-kind") + 1], "bssid")
        self.assertEqual(cmd[cmd.index("--target") + 1], wa.norm_mac(BSSID))

    def test_transmit_refuses_without_an_explicit_kind(self):
        # No kind, or an unrecognised one, is refused before any command is built.
        with self.assertRaises(wa.Refused):
            wa.controller_cmd("deauth", BSSID, authorised=True)
        with self.assertRaises(wa.Refused):
            wa.controller_cmd("deauth", BSSID, authorised=True, target_kind="mac")

    def test_transmit_refuses_a_kind_the_target_does_not_match(self):
        # An ESSID labelled as a BSSID must not slip through: the target is validated against the named
        # kind, closing the old guess-from-text fallback end to end.
        with self.assertRaises(wa.Refused):
            wa.controller_cmd("deauth", "MyLab", authorised=True, target_kind="bssid")

    def test_status_and_stop_carry_no_authorisation(self):
        self.assertEqual(wa.controller_cmd("status"), ["sudo", "-n", "aiov2_ctl", "--wifi-active", "status"])
        self.assertEqual(wa.controller_cmd("stop"), ["sudo", "-n", "aiov2_ctl", "--wifi-active", "stop"])


if __name__ == "__main__":
    unittest.main()

