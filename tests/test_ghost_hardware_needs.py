import unittest
from ops_gui import ghost_tools as gt


class HardwareNeedsTests(unittest.TestCase):
    def test_empty_when_nothing_active(self):
        self.assertEqual(gt.hardware_needs([]), set())

    def test_spiritbox_never_makes_the_app_start_the_sdr(self):
        # The real ghost box sweeps only a radio you started yourself; it must never drive the app to switch
        # the SDR rail on, so the SDR-off path stays the calm prompt with no auto-start.
        self.assertNotIn("sdr", gt.hardware_needs(["spiritbox"]))
        self.assertIn("spiritbox", gt.NO_AUTOSTART)
        self.assertNotIn("static", gt.NO_AUTOSTART)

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


class NeedsRunningTests(unittest.TestCase):
    def test_sdr_off_means_no_need_even_with_static_active(self):
        # Ghost never switches a radio on by itself: with the SDR rail off, an active STATIC needs nothing,
        # so sdr_sync has no rail to turn on and STATIC shows its own calm prompt.
        self.assertIn("sdr", gt.hardware_needs(["static"]))           # it WOULD need the SDR if the rail were on
        self.assertEqual(gt.needs_running(["static"], {"sdr": False, "gps": False}), set())

    def test_sdr_on_with_static_active_keeps_the_sdr(self):
        self.assertEqual(gt.needs_running(["static"], {"sdr": True, "gps": False}), {"sdr"})

    def test_a_rail_missing_from_the_map_is_treated_as_off(self):
        self.assertEqual(gt.needs_running(["static"], {}), set())

    def test_only_rails_that_are_on_are_kept(self):
        gps_ids = [t["id"] for t in gt.TOOLS if t.get("needs") == "gps"]
        active = ["static"] + gps_ids
        self.assertEqual(gt.needs_running(active, {"sdr": True, "gps": False}), {"sdr"})
        self.assertEqual(gt.needs_running(active, {"sdr": False, "gps": True}), {"gps"})

    def test_empty_when_nothing_active(self):
        self.assertEqual(gt.needs_running([], {"sdr": True, "gps": True}), set())


if __name__ == "__main__":
    unittest.main()
