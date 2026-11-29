import unittest
from ops_gui import ghost_tools as gt


class HardwareNeedsTests(unittest.TestCase):
    def test_empty_when_nothing_active(self):
        self.assertEqual(gt.hardware_needs([]), set())

    def test_spiritbox_needs_sdr(self):
        self.assertIn("sdr", gt.hardware_needs(["spiritbox"]))

    def test_static_needs_sdr(self):
        self.assertIn("sdr", gt.hardware_needs(["static"]))

    def test_sense_backed_tools_need_no_radio_rail(self):
        sense_ids = [t["id"] for t in gt.TOOLS if t.get("needs") == "sense"]
        needs = gt.hardware_needs(sense_ids)
        self.assertNotIn("sdr", needs)
        self.assertNotIn("gps", needs)

    def test_gps_backed_tools_need_gps(self):
        gps_ids = [t["id"] for t in gt.TOOLS if t.get("needs") == "gps"]
        for tid in gps_ids:
            self.assertIn("gps", gt.hardware_needs([tid]))

    def test_unknown_ids_ignored(self):
        self.assertEqual(gt.hardware_needs(["not-a-tool"]), set())


if __name__ == "__main__":
    unittest.main()
