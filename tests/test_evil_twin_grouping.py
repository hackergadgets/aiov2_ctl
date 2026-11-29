import unittest
from ops_gui import assess


def ap(ssid, bssid, security="WPA2"):
    return {"ssid": ssid, "bssid": bssid, "security": security}


def sevs(findings):
    return [f["severity"] for f in findings]


class SameRadioGroupTests(unittest.TestCase):
    def test_consecutive_same_vendor_same_security_is_one_device(self):
        a = ap("VM9611446", "18:0c:7a:8f:1d:82")
        b = ap("VM9611446", "18:0c:7a:8f:1d:81")
        self.assertTrue(assess.same_radio_group("18:0c:7a:8f:1d:82", "18:0c:7a:8f:1d:81", a, b))

    def test_different_vendor_is_not_one_device(self):
        a = ap("VM9611446", "18:0c:7a:8f:1d:82")
        b = ap("VM9611446", "aa:bb:cc:dd:ee:ff")
        self.assertFalse(assess.same_radio_group("18:0c:7a:8f:1d:82", "aa:bb:cc:dd:ee:ff", a, b))

    def test_far_address_is_not_one_device(self):
        a = ap("VM9611446", "18:0c:7a:8f:1d:82")
        b = ap("VM9611446", "18:0c:7a:8f:ff:ff")
        self.assertFalse(assess.same_radio_group("18:0c:7a:8f:1d:82", "18:0c:7a:8f:ff:ff", a, b))


class GroupingFindingsTests(unittest.TestCase):
    def test_own_second_band_collapses_to_info_no_warn(self):
        aps = [ap("VM9611446", "18:0c:7a:8f:1d:82"), ap("VM9611446", "18:0c:7a:8f:1d:81")]
        f = assess.evil_twin_findings(aps, my_bssids=["18:0c:7a:8f:1d:82"])
        s = sevs(f)
        self.assertIn("info", s)
        self.assertNotIn("warn", s)
        self.assertNotIn("high", s)

    def test_open_lookalike_while_secured_is_high(self):
        aps = [ap("VM9611446", "18:0c:7a:8f:1d:82", "WPA2"),
               ap("VM9611446", "aa:bb:cc:dd:ee:ff", "Open")]
        f = assess.evil_twin_findings(aps, my_bssids=["18:0c:7a:8f:1d:82"])
        self.assertIn("high", sevs(f))

    def test_foreign_secured_lookalike_is_warn_not_high(self):
        aps = [ap("VM9611446", "18:0c:7a:8f:1d:82", "WPA2"),
               ap("VM9611446", "aa:bb:cc:dd:ee:ff", "WPA2")]
        f = assess.evil_twin_findings(aps, my_bssids=["18:0c:7a:8f:1d:82"])
        s = sevs(f)
        self.assertIn("warn", s)
        self.assertNotIn("high", s)


if __name__ == "__main__":
    unittest.main()
