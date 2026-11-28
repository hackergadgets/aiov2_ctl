import unittest

import aiov2_ctl as a
from ops_gui import battery_guard as bg
from ops_gui import data

TODAY = {"source": "BAT", "status": "Discharging", "capacity": 100, "direction": "discharging",
         "voltage": 3.45, "current": 2.8, "power": 9.66, "mode": "Battery powering system"}


class AppGuardTests(unittest.TestCase):
    def test_the_controller_loads(self):
        self.assertIsNotNone(bg.controller())

    def test_an_old_snapshot_showing_100_is_corrected_and_marked(self):
        snap = bg.normalise({"rails": {}, "power": dict(TODAY)}, a)
        self.assertTrue(data.battery_estimated(snap))
        pct = snap["power"]["capacity"]
        self.assertLess(pct, 100)
        self.assertEqual(data.percent_text(pct, True), f"~{pct}%")
        self.assertEqual(snap["power"]["capacity_gauge"], 100)
        big, _lines, _level = data.battery_card(snap)
        self.assertTrue(big.startswith("~"))

    def test_a_healthy_cell_is_left_alone(self):
        healthy = dict(TODAY, capacity=95, voltage=4.15, current=0.5)
        snap = bg.normalise({"rails": {}, "power": healthy}, a)
        self.assertEqual(snap["power"]["capacity"], 95)
        self.assertFalse(data.battery_estimated(snap))

    def test_nothing_to_do_without_a_reading(self):
        self.assertEqual(bg.normalise({}, a), {})
        self.assertEqual(bg.normalise({"rails": {}}, a), {"rails": {}})

    def test_plans(self):
        low = a.guard_event("low", "Battery low: ~36%", "Plug in the charger soon.", "warn", "safe_shutdown")
        self.assertEqual(bg.plan(low)[0], "offer_safe")
        self.assertEqual(bg.plan(dict(low, offer=None))[0], "notify")
        self.assertEqual(bg.plan({"kind": "countdown", "title": "t", "body": "b"})[0], "countdown")
        self.assertEqual(bg.plan({"kind": "shutdown"}), ("shutdown", None))
        self.assertEqual(bg.plan({"kind": "cancelled", "title": "t", "body": "b"})[0], "notify_good")
        self.assertEqual(bg.plan({"kind": "sync"}), ("sync", None))
        self.assertEqual(bg.plan({"kind": "shed", "title": "t", "body": "b"})[0], "shed")
        self.assertIn("--shutdown-now", bg.SHUTDOWN_COMMAND)
        self.assertIn("--latched", bg.SHUTDOWN_COMMAND)

    def test_the_tray_mapping(self):
        self.assertEqual(a.tray_guard_action({"kind": "low"}), "message")
        self.assertEqual(a.tray_guard_action({"kind": "countdown"}), "countdown")
        self.assertEqual(a.tray_guard_action({"kind": "stopped"}), "close")
        self.assertEqual(a.tray_guard_action({"kind": "shutdown"}), "shutdown")


if __name__ == "__main__":
    unittest.main()

