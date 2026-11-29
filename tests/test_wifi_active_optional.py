import unittest
import aiov2_ctl as a


class WifiActiveOptionalTests(unittest.TestCase):
    def test_kismet_optional_for_wifi_active(self):
        self.assertIn("kismet", a.OPTIONAL_PACKAGES.get("wifi-active", ()))

    def test_core_active_tools_stay_required(self):
        # the tools that actually do the work must not be optional
        opt = a.OPTIONAL_PACKAGES.get("wifi-active", ())
        for p in ("aircrack-ng", "hcxdumptool", "reaver", "bettercap"):
            self.assertNotIn(p, opt)

    def test_kismet_has_a_hint(self):
        self.assertIn("kismet", a.PACKAGE_HINTS)


if __name__ == "__main__":
    unittest.main()
