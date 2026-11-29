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


if __name__ == "__main__":
    unittest.main()

