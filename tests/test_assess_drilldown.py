"""
Tests for the defensive Wi-Fi drill-down (ops_gui.assess_drilldown).

Pure: no radio, no screen, no network. Also re-asserts the no-transmit boundary
over the new module's source, the same way tests/test_assess.py does for the
rest of the defensive path.

    python3 -m unittest tests.test_assess_drilldown
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import assess_drilldown as dd  # noqa: E402


def ap(ssid, bssid, security, channel=6, signal=-55):
    return {"ssid": ssid, "bssid": bssid, "security": security,
            "channel": channel, "signal_dbm": signal}


class ShapeTests(unittest.TestCase):
    def test_dossier_shape(self):
        aps = [ap("Home", "18:0c:7a:8f:1d:81", "WPA2")]
        d = dd.explain("18:0c:7a:8f:1d:81", aps, my_bssids=["18:0c:7a:8f:1d:81"])
        for key in ("subject", "ssid", "ownership_known", "evidence", "verdict",
                    "confidence", "summary", "reasons", "actions"):
            self.assertIn(key, d)
        self.assertEqual(d["ssid"], "Home")
        row = d["evidence"][0]
        for key in ("bssid", "vendor", "band", "channel", "signal", "security_class",
                    "security_grade", "mine", "same_device_as_mine", "is_subject"):
            self.assertIn(key, row)
        self.assertEqual(row["vendor"], "18:0c:7a")
        self.assertEqual(row["band"], "2.4 GHz")
        self.assertTrue(isinstance(d["reasons"], list) and isinstance(d["actions"], list))


class VerdictTests(unittest.TestCase):
    def test_own_router_second_band(self):
        # 2.4/5 GHz pair of one router, both WPA2, only :82 marked as mine.
        aps = [ap("Home", "18:0c:7a:8f:1d:81", "WPA2", channel=6),
               ap("Home", "18:0c:7a:8f:1d:82", "WPA2", channel=36)]
        d = dd.explain("18:0c:7a:8f:1d:81", aps, my_bssids=["18:0c:7a:8f:1d:82"])
        self.assertEqual(d["verdict"], "own_router")
        self.assertEqual(d["confidence"], "high")
        subj = [r for r in d["evidence"] if r["is_subject"]][0]
        self.assertTrue(subj["same_device_as_mine"])

    def test_own_router_when_subject_is_mine(self):
        aps = [ap("Home", "18:0c:7a:8f:1d:82", "WPA2")]
        d = dd.explain("18:0c:7a:8f:1d:82", aps, my_bssids=["18:0c:7a:8f:1d:82"])
        self.assertEqual(d["verdict"], "own_router")

    def test_likely_evil_twin_open_clone(self):
        aps = [ap("Home", "18:0c:7a:8f:1d:81", "WPA2"),
               ap("Home", "de:ad:be:ef:00:02", "Open")]
        d = dd.explain("de:ad:be:ef:00:02", aps, my_bssids=["18:0c:7a:8f:1d:81"])
        self.assertEqual(d["verdict"], "likely_evil_twin")
        self.assertEqual(d["confidence"], "high")

    def test_unknown_lookalike_foreign_secured(self):
        aps = [ap("Home", "18:0c:7a:8f:1d:81", "WPA2"),
               ap("Home", "de:ad:be:ef:00:02", "WPA2")]
        d = dd.explain("de:ad:be:ef:00:02", aps, my_bssids=["18:0c:7a:8f:1d:81"])
        self.assertEqual(d["verdict"], "unknown_lookalike")

    def test_benign_mesh_same_vendor_far(self):
        # Same vendor prefix and security as mine, but far enough that it is not
        # one physical device's two bands -> a mesh node / extender of mine.
        aps = [ap("Home", "18:0c:7a:8f:1d:01", "WPA2"),
               ap("Home", "18:0c:7a:8f:1d:90", "WPA2")]
        d = dd.explain("18:0c:7a:8f:1d:90", aps, my_bssids=["18:0c:7a:8f:1d:01"])
        self.assertEqual(d["verdict"], "benign_mesh")
        subj = [r for r in d["evidence"] if r["is_subject"]][0]
        self.assertFalse(subj["same_device_as_mine"])

    def test_unknown_ownership(self):
        aps = [ap("Home", "18:0c:7a:8f:1d:81", "WPA2"),
               ap("Home", "de:ad:be:ef:00:02", "WPA2")]
        d = dd.explain("de:ad:be:ef:00:02", aps)
        self.assertFalse(d["ownership_known"])
        self.assertEqual(d["verdict"], "unknown_lookalike")

    def test_subject_not_in_scan(self):
        aps = [ap("Home", "18:0c:7a:8f:1d:81", "WPA2")]
        d = dd.explain("de:ad:be:ef:00:99", aps, my_bssids=["18:0c:7a:8f:1d:81"])
        self.assertEqual(d["verdict"], "unknown_lookalike")
        self.assertEqual(d["confidence"], "low")


class NoTransmitBoundaryTests(unittest.TestCase):
    # The same tokens the existing boundary test (tests/test_assess.py) forbids,
    # now applied to the drill-down module too.
    FORBIDDEN = ("wifi-active", "wifi_active", "wifi_active_command", "deauth", "disassoc",
                 "marauder", "beaconspam", "beacon_spam", "--target", "probe_flood")

    def test_module_source_is_passive(self):
        with open(os.path.join(REPO, "ops_gui", "assess_drilldown.py")) as f:
            code = "\n".join(l for l in f.read().splitlines() if not l.lstrip().startswith("#"))
        low = code.lower()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, low, f"assess_drilldown must not reference {token}")


if __name__ == "__main__":
    unittest.main()

