"""
Tests for the defensive Wi-Fi self-assessment: the pure findings module, the WPS
parsing added to the controller, and a source assertion that nothing on the
defensive path transmits.

    python3 -m unittest discover -s tests
"""
import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import assess  # noqa: E402
from ops_gui import wifi_panel  # noqa: E402
import aiov2_ctl as a  # noqa: E402


class EncryptionTests(unittest.TestCase):
    def test_classes(self):
        cases = {
            "Open": ("open", "insecure"), "none": ("open", "insecure"),
            "WEP": ("wep", "insecure"), "WPA": ("wpa", "weak"),
            "WPA1/WPA2": ("wpa2", "ok"), "WPA2": ("wpa2", "ok"),
            "WPA2/WPA3": ("wpa3", "strong"), "WPA3": ("wpa3", "strong"),
            "802.1X": ("enterprise", "strong"), "WPA2-Enterprise": ("enterprise", "strong"),
            "OWE": ("owe", "ok"), "": ("unknown", "unknown"), "unknown": ("unknown", "unknown"),
        }
        for word, expected in cases.items():
            self.assertEqual(assess.classify_encryption(word), expected, word)

    def test_findings(self):
        self.assertEqual(assess.encryption_finding({"ssid": "X", "security": "Open"})["severity"], "high")
        self.assertEqual(assess.encryption_finding({"ssid": "X", "security": "WEP"})["severity"], "high")
        self.assertEqual(assess.encryption_finding({"ssid": "X", "security": "WPA"})["severity"], "warn")
        self.assertIsNone(assess.encryption_finding({"ssid": "X", "security": "WPA2"}))
        self.assertIsNone(assess.encryption_finding({"ssid": "X", "security": "WPA3"}))


class FlagTests(unittest.TestCase):
    def test_wps(self):
        self.assertIsNone(assess.wps_finding({"ssid": "X"}))
        self.assertEqual(assess.wps_finding({"ssid": "X", "wps": True})["severity"], "warn")

    def test_hidden(self):
        self.assertIsNone(assess.hidden_ssid_finding({"ssid": "Named", "bssid": "a"}))
        self.assertIsNotNone(assess.hidden_ssid_finding({"ssid": "", "bssid": "a"}))
        self.assertIsNotNone(assess.hidden_ssid_finding({"ssid": "<hidden>", "bssid": "a"}))

    def test_band_of_channel(self):
        self.assertEqual(assess.band_of_channel(6), "2.4 GHz")
        self.assertEqual(assess.band_of_channel(149), "5 GHz")
        self.assertEqual(assess.band_of_channel(None), "an unknown band")


class EvilTwinTests(unittest.TestCase):
    def test_duplicate_ssid_without_ownership(self):
        aps = [{"ssid": "Home", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2"},
               {"ssid": "Home", "bssid": "aa:bb:cc:00:00:02", "security": "WPA2"}]
        out = assess.evil_twin_findings(aps)
        self.assertTrue(any("announced by 2" in f["what"] for f in out))

    def test_foreign_address_for_my_name(self):
        # an OPEN look-alike of a secured network is escalated to a high-severity evil-twin warning
        aps = [{"ssid": "Home", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2"},
               {"ssid": "Home", "bssid": "de:ad:be:ef:00:02", "security": "Open"}]
        out = assess.evil_twin_findings(aps, my_bssids=["aa:bb:cc:00:00:01"])
        self.assertTrue(any(f["severity"] == "high" and "no password" in f["what"] for f in out))
        self.assertTrue(any("more than one security" in f["what"] for f in out))

    def test_foreign_secured_address_for_my_name_warns(self):
        # a secured foreign look-alike (different vendor) is a plain warning, still named not yours
        aps = [{"ssid": "Home", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2"},
               {"ssid": "Home", "bssid": "de:ad:be:ef:00:02", "security": "WPA2"}]
        out = assess.evil_twin_findings(aps, my_bssids=["aa:bb:cc:00:00:01"])
        self.assertTrue(any("not marked as yours" in f["what"] for f in out))

    def test_new_address_from_registry(self):
        aps = [{"ssid": "Home", "bssid": "de:ad:be:ef:00:09", "security": "WPA2"}]
        reg = {"aa:bb:cc:00:00:01": {"ssid": "Home", "security": "WPA2"}}
        out = assess.evil_twin_findings(aps, registry_entries=reg)
        self.assertTrue(any("new address" in f["what"] for f in out))

    def test_single_ap_quiet(self):
        aps = [{"ssid": "Home", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2"}]
        self.assertEqual(assess.evil_twin_findings(aps), [])


class PostureTests(unittest.TestCase):
    def test_non_owned_downgraded(self):
        aps = [{"ssid": "Mine", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2"},
               {"ssid": "Neighbour", "bssid": "11:22:33:44:55:66", "security": "WEP"}]
        rep = assess.posture_report(aps, my_bssids=["aa:bb:cc:00:00:01"])
        self.assertTrue(rep["ownership_known"])
        wep = [f for f in rep["findings"] if "WEP" in f["what"]][0]
        self.assertEqual(wep["severity"], "info")

    def test_unknown_ownership_keeps_severity(self):
        aps = [{"ssid": "Mine", "bssid": "11:22:33:44:55:66", "security": "WEP"}]
        rep = assess.posture_report(aps)
        self.assertFalse(rep["ownership_known"])
        self.assertEqual([f for f in rep["findings"] if "WEP" in f["what"]][0]["severity"], "high")

    def test_sorted_most_serious_first(self):
        aps = [{"ssid": "A", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2", "wps": True},
               {"ssid": "B", "bssid": "aa:bb:cc:00:00:02", "security": "Open"}]
        rep = assess.posture_report(aps)
        sevs = [assess.SEVERITY_ORDER[f["severity"]] for f in rep["findings"]]
        self.assertEqual(sevs, sorted(sevs))


class ServiceTests(unittest.TestCase):
    def test_exposed_services(self):
        out = assess.exposed_service_findings("192.168.1.5", [22, 23, 445, 8080], vendor="Acme")
        names = " ".join(f["what"] for f in out)
        self.assertIn("Telnet", names)
        self.assertIn("SMB", names)
        self.assertNotIn("8080", names)      # 22 and 8080 are not flagged
        self.assertNotIn("port 22", names)

    def test_inventory(self):
        inv = assess.device_inventory([{"ip": "192.168.1.5", "mac": "02:00:00:00:00:01",
                                        "vendor": "Acme", "open_ports": [23]}])
        self.assertEqual(len(inv["hosts"]), 1)
        self.assertEqual(len(inv["findings"]), 1)


class CaptivePortalTests(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(assess.captive_portal_verdict(204, "")["severity"], "ok")

    def test_redirect(self):
        self.assertEqual(assess.captive_portal_verdict(302, "", "http://login")["severity"], "warn")

    def test_other(self):
        self.assertEqual(assess.captive_portal_verdict(200, "hello")["severity"], "info")


class LinkTests(unittest.TestCase):
    def test_not_heard(self):
        out = assess.link_findings([None, None, None], channel=6)
        self.assertEqual(out[0]["severity"], "warn")
        self.assertIn("not heard", out[0]["what"])

    def test_weak_and_dropouts(self):
        out = assess.link_findings([-80, None, -82, None, -85, None], channel=36)
        text = " ".join(f["what"] for f in out)
        self.assertIn("weak", text)
        self.assertIn("dropped out", text)
        self.assertTrue(any("5 GHz" in f["what"] for f in out))

    def test_strong_steady(self):
        out = assess.link_findings([-50, -50, -51, -50], channel=6)
        self.assertEqual(out[0]["severity"], "ok")


class WpsParseTests(unittest.TestCase):
    """The WPS information element is detected in _ies and bubbled through the beacon record."""

    @staticmethod
    def _ie(eid, body):
        return bytes([eid, len(body)]) + body

    def test_ies_flags_wps(self):
        wps_ie = self._ie(221, b"\x00\x50\xf2\x04" + b"\x10\x4a\x00\x01\x10")
        self.assertTrue(a._ies(wps_ie).get("wps"))
        wpa_ie = self._ie(221, b"\x00\x50\xf2\x01" + b"\x01\x00")
        self.assertIsNone(a._ies(wpa_ie).get("wps"))

    def test_beacon_record_carries_wps(self):
        # A minimal beacon frame: 24-byte header, 12 bytes fixed params, then IEs (SSID, DS, WPS vendor IE).
        fc = b"\x80\x00"
        rest = b"\x00" * 2 + b"\xff\xff\xff\xff\xff\xff" + b"\x02\x22\x33\x44\x55\x66" \
               + b"\x02\x22\x33\x44\x55\x66" + b"\x00\x00"
        fixed = b"\x00" * 8 + b"\x64\x00" + b"\x11\x04"
        ies = self._ie(0, b"Net") + self._ie(3, b"\x06") + self._ie(221, b"\x00\x50\xf2\x04\x10\x4a\x00\x01\x10")
        frame = fc + rest + fixed + ies
        rec = a.parse_dot11(frame, 0)
        self.assertEqual(rec["kind"], "beacon")
        self.assertTrue(rec["wps"])


class PanelHelperTests(unittest.TestCase):
    def test_severity_colour(self):
        self.assertEqual(wifi_panel.severity_colour("high"), "#e03131")
        self.assertEqual(wifi_panel.severity_colour("whatever"), "#9e9e9e")

    def test_confirm_text_is_owner_scoped(self):
        text = wifi_panel.defensive_confirm_text().lower()
        self.assertIn("network you own", text)
        self.assertIn("never leaves your network", text)


class NoTransmitBoundaryTests(unittest.TestCase):
    """The defensive path must never reach a transmit path: not the active Wi-Fi modes, not the Marauder attack
    verbs, not any deauthentication path. This is a grep-style assertion over the source."""

    FORBIDDEN = ("wifi-active", "wifi_active", "wifi_active_command", "deauth", "disassoc",
                 "marauder", "beaconspam", "beacon_spam", "--target", "probe_flood")

    def _assert_clean(self, text, where):
        # Scan the code only: drop whole-line comments so the prose that describes the boundary (which names
        # the very paths it forbids) does not trip the check. What is left is the executable source.
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        low = code.lower()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, low, f"{where} must not reference a transmit path: {token}")

    def test_assess_module_source(self):
        with open(os.path.join(REPO, "ops_gui", "assess.py")) as f:
            self._assert_clean(f.read(), "ops_gui/assess.py")

    def test_controller_assess_block(self):
        with open(os.path.join(REPO, "aiov2_ctl.py")) as f:
            src = f.read()
        begin = src.index("# ---- assess (defensive Wi-Fi self-assessment) BEGIN")
        end = src.index("# ---- assess (defensive Wi-Fi self-assessment) END")
        block = src[begin:end]
        self._assert_clean(block, "the --assess controller block")
        # It must still gather only through the passive and owner-confirmed backends.
        self.assertIn("collect_wifi_scan", block)
        self.assertIn("net_neighbors", block)
        self.assertIn("monitor_run", block)
        # The active sweep and port check must stay behind the owner confirmation.
        self.assertIn("if yes:", block)

    def test_assess_module_imports_no_transmit(self):
        # It reaches other modules only for pure helpers (wifi_panel.channel_advice) and the registry.
        with open(os.path.join(REPO, "ops_gui", "assess.py")) as f:
            src = f.read()
        self.assertNotIn("import sense", src)
        self.assertNotIn("monitor_run", src)



class MfpTests(unittest.TestCase):
    def test_off_on_a_secured_ap_warns(self):
        f = assess.mfp_finding({"ssid": "X", "security": "WPA2", "mfp": False})
        self.assertEqual(f["severity"], "warn")
        self.assertIn("management-frame protection", f["what"])

    def test_silent_when_the_flag_was_never_gathered(self):
        self.assertIsNone(assess.mfp_finding({"ssid": "X", "security": "WPA2"}))
        self.assertIsNone(assess.mfp_finding({"ssid": "X", "security": "WPA2", "mfp": None}))

    def test_silent_when_on_or_when_not_secured(self):
        self.assertIsNone(assess.mfp_finding({"ssid": "X", "security": "WPA2", "mfp": True}))
        self.assertIsNone(assess.mfp_finding({"ssid": "X", "security": "Open", "mfp": False}))
        self.assertIsNone(assess.mfp_finding({"ssid": "X", "security": "WEP", "mfp": False}))

    def test_a_non_owned_ap_is_downgraded_in_the_report(self):
        aps = [{"ssid": "Mine", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2", "mfp": True},
               {"ssid": "Them", "bssid": "11:22:33:44:55:66", "security": "WPA2", "mfp": False}]
        rep = assess.posture_report(aps, my_bssids=["aa:bb:cc:00:00:01"])
        mfp = [f for f in rep["findings"] if "management-frame" in f["what"]][0]
        self.assertEqual(mfp["severity"], "info")


class ChannelCongestionTests(unittest.TestCase):
    def _scene(self):
        aps = [{"ssid": "Mine", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2", "channel": 6}]
        for i in range(5):
            aps.append({"ssid": f"N{i}", "bssid": f"de:ad:be:ef:00:0{i}", "security": "WPA2", "channel": 6})
        return aps

    def test_a_crowded_owned_channel_is_flagged_once(self):
        out = assess.channel_congestion_findings(self._scene(), my_bssids=["aa:bb:cc:00:00:01"])
        self.assertEqual(len(out), 1)
        self.assertIn("shares channel 6", out[0]["what"])
        self.assertIn("5 other networks", out[0]["what"])
        self.assertEqual(out[0]["severity"], "info")

    def test_a_quiet_channel_says_nothing(self):
        aps = [{"ssid": "Mine", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2", "channel": 36},
               {"ssid": "N", "bssid": "de:ad:be:ef:00:01", "security": "WPA2", "channel": 36}]
        self.assertEqual(assess.channel_congestion_findings(aps, my_bssids=["aa:bb:cc:00:00:01"]), [])

    def test_only_looks_at_owned_channels(self):
        # a crowded neighbour channel the owner is not on is ignored
        aps = [{"ssid": "Mine", "bssid": "aa:bb:cc:00:00:01", "security": "WPA2", "channel": 1}]
        aps += [{"ssid": f"N{i}", "bssid": f"de:ad:be:ef:00:0{i}", "security": "WPA2", "channel": 11}
                for i in range(6)]
        self.assertEqual(assess.channel_congestion_findings(aps, my_bssids=["aa:bb:cc:00:00:01"]), [])

    def test_nothing_without_ownership(self):
        self.assertEqual(assess.channel_congestion_findings(self._scene()), [])

    def test_it_reaches_the_report(self):
        rep = assess.posture_report(self._scene(), my_bssids=["aa:bb:cc:00:00:01"])
        self.assertTrue(any("shares channel 6" in f["what"] for f in rep["findings"]))


class PopulationTests(unittest.TestCase):
    def test_a_large_network_is_noted(self):
        hosts = [{"ip": f"192.168.1.{i}", "vendor": "Acme"} for i in range(30)]
        out = assess.network_population_findings(hosts)
        self.assertTrue(any("30 devices" in f["what"] for f in out))

    def test_a_small_network_is_quiet_about_its_size(self):
        hosts = [{"ip": "192.168.1.5", "vendor": "Acme"}]
        self.assertFalse(any("devices on your network" in f["what"] for f in assess.network_population_findings(hosts)))

    def test_unidentified_vendors_are_named(self):
        hosts = [{"ip": "192.168.1.5", "vendor": ""}, {"ip": "192.168.1.6", "vendor": "Acme"}]
        out = assess.network_population_findings(hosts)
        f = [x for x in out if "could not be identified" in x["what"]][0]
        self.assertIn("192.168.1.5", f["what"])
        self.assertNotIn("192.168.1.6", f["what"])

    def test_it_reaches_the_inventory(self):
        hosts = [{"ip": f"192.168.1.{i}", "mac": "", "vendor": "", "open_ports": []} for i in range(30)]
        inv = assess.device_inventory(hosts)
        texts = " ".join(f["what"] for f in inv["findings"])
        self.assertIn("30 devices", texts)
        self.assertIn("could not be identified", texts)


if __name__ == "__main__":
    unittest.main()

