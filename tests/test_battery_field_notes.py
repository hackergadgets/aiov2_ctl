"""From a field test: the level flipped between 100% and 79% under a 12 W draw, and "about to cut out"
appeared beside a level of 60% with nothing to say why."""
import unittest

import aiov2_ctl as a


class StuckFullGaugeTests(unittest.TestCase):
    def test_a_full_gauge_is_not_believed_under_a_real_discharge(self):
        # 3.75 V at 3.2 A out is about 4.07 V at rest: 87% on the curve. The gauge's 100% used to be shown.
        self.assertEqual(a.choose_capacity(100, 3.75, -3.2), (87, "voltage"))

    def test_the_level_no_longer_flips_as_the_estimate_crosses_eighty(self):
        shown = [a.choose_capacity(100, volts, -3.2) for volts in (3.70, 3.68, 3.67, 3.69, 3.66)]
        self.assertEqual({source for _, source in shown}, {"voltage"})
        levels = [level for level, _ in shown]
        self.assertLessEqual(max(levels) - min(levels), 6)

    def test_a_full_gauge_is_still_believed_at_rest_and_when_the_voltage_agrees(self):
        self.assertEqual(a.choose_capacity(100, 4.15, -0.1), (100, "gauge"))       # idling, nearly no draw
        self.assertEqual(a.choose_capacity(100, 4.12, -0.6)[1], "gauge")           # a draw, but the cell reads full

    def test_a_gauge_below_full_is_left_alone_on_discharge(self):
        self.assertEqual(a.choose_capacity(90, 3.70, -3.0), (90, "gauge"))


class CutoutWordsTests(unittest.TestCase):
    def test_the_warning_says_why_charge_left_does_not_help(self):
        words = a.cutout_text(62, True, 3.6, 2.8)
        self.assertTrue(words.startswith("~62% is left, but the cell sags to 3.6 V at this draw"))
        self.assertIn("cuts out near 3.55 V", words)
        self.assertIn("Switch off rails you are not using", words)

    def test_it_names_the_floor_for_the_draw(self):
        self.assertIn("near 3.40 V", a.cutout_text(40, False, 3.38, 0.5))

    def test_a_nearly_empty_or_unread_level_is_not_quoted(self):
        for percent in (None, 10):
            words = a.cutout_text(percent, True, 3.3, 1.0)
            self.assertTrue(words.startswith("The cell sags to 3.3 V"), words)
        self.assertIn("too low a voltage", a.cutout_text(50, True, None, None))

    def test_the_guard_uses_these_words(self):
        guard = a.BatteryGuard()
        power = {"voltage": 3.5, "voltage_min": 3.2, "current": 2.5, "direction": "discharging",
                 "capacity": 60, "charger_online": False, "status": "Discharging"}
        events = guard.step(power, 1000.0)
        cutout = [e for e in events if e["kind"] == "cutout"]
        self.assertEqual(len(cutout), 1)
        self.assertIn("cell sags to 3.2 V", cutout[0]["body"])
        self.assertNotIn("\u2014", cutout[0]["body"])


if __name__ == "__main__":
    unittest.main()
