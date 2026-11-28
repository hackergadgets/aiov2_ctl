import json
import os
import tempfile
import unittest

import aiov2_ctl as a

# What the controller printed shortly before the unit ran flat: the gauge at 100%, 3.45 V with 2.8 A drawn.
TODAY = {"source": "BAT", "status": "Discharging", "capacity": 100, "capacity_gauge": 100,
         "direction": "discharging", "voltage": 3.45, "current": 2.8, "power": 9.66}
HEALTHY = {"source": "BAT", "status": "Discharging", "capacity": 95, "capacity_gauge": 95,
           "direction": "discharging", "voltage": 4.15, "current": 0.5, "power": 2.1}


def reading(volts, amps=1.0, gauge=100, direction="discharging", source="BAT"):
    return {"source": source, "status": direction.title(), "capacity": gauge, "capacity_gauge": gauge,
            "direction": direction, "voltage": volts, "current": amps, "power": volts * amps}


class TrustedFigureTests(unittest.TestCase):
    def test_todays_readings_give_an_estimate_not_a_confident_full(self):
        t = a.trusted_battery(TODAY)
        self.assertTrue(t["estimated"])
        self.assertLess(t["percent"], 45)
        self.assertTrue(a.level_text(t["percent"], t["estimated"]).startswith("~"))
        self.assertIn(a.guard_level(t["percent"], t["charger"]), ("low", "critical"))

    def test_todays_exact_case(self):
        # raw 3.45 V, 2.8 A out, gauge 100: compensated about 3.45 + 0.28 = 3.73 V. Warn, not critical, and the
        # gauge is overridden by an estimate.
        t = a.trusted_battery(TODAY)
        self.assertAlmostEqual(t["ocv"], 3.73, places=2)
        self.assertEqual(a.guard_level(t["percent"], t["charger"], ocv=t["ocv"]), "low")
        self.assertTrue(t["estimated"])
        self.assertNotEqual(t["percent"], 100)
        self.assertIsNone(a.cutout_reading(t["volts"], t["charger"]))

    def test_a_healthy_full_cell_gives_the_gauge(self):
        t = a.trusted_battery(HEALTHY)
        self.assertEqual((t["percent"], t["estimated"]), (95, False))

    def test_a_snapshot_from_an_older_controller_is_judged_too(self):
        old = {k: v for k, v in TODAY.items() if k != "capacity_gauge"}
        self.assertTrue(a.trusted_battery(old)["estimated"])

    def test_load_compensation_and_its_clamp(self):
        self.assertAlmostEqual(a.load_compensated_volts(3.45, -2.8), 3.73, places=3)
        self.assertAlmostEqual(a.load_compensated_volts(3.45, -20), 3.45 + a.CELL_SAG_MAX_V, places=3)
        self.assertLess(a.load_compensated_volts(4.1, 1.5), 4.1)
        self.assertIsNone(a.load_compensated_volts(None))

    def test_a_full_gauge_off_charge_is_not_believed_when_the_voltage_says_otherwise(self):
        # 3.90 V at rest is about 66%: inside the old tolerance, but nowhere near full
        self.assertEqual(a.choose_capacity(100, 3.90, 0.0)[1], "voltage")
        self.assertEqual(a.choose_capacity(100, 4.18, -0.3)[1], "gauge")

    def test_doctor_says_plainly_the_gauge_is_overridden(self):
        summary = dict(TODAY, capacity=19, capacity_source="voltage")
        level, text = a.check_battery(summary, 0)[0]
        self.assertEqual(level, "warn")
        self.assertIn("overridden", text)
        self.assertIn("100%", text)

    def test_status_says_so_too(self):
        self.assertIn("overridden", a.capacity_text(dict(TODAY, capacity=19, capacity_source="voltage")))


class LevelTests(unittest.TestCase):
    def test_percentage_hysteresis(self):
        self.assertEqual(a.guard_level(40, False), "low")
        self.assertEqual(a.guard_level(43, False, "low"), "low")       # wobbling up a little: still low
        self.assertEqual(a.guard_level(46, False, "low"), "ok")
        self.assertEqual(a.guard_level(15, False, "low"), "critical")
        self.assertEqual(a.guard_level(18, False, "critical"), "critical")
        self.assertEqual(a.guard_level(21, False, "critical"), "low")
        self.assertEqual(a.guard_level(5, True), "ok")

    def test_voltage_boundaries_and_hysteresis(self):
        self.assertEqual(a.guard_level(None, False, "ok", 3.54, True), "low")
        self.assertEqual(a.guard_level(None, False, "ok", 3.54, False), "ok")      # not yet held 30 s
        self.assertEqual(a.guard_level(None, False, "ok", 3.56, True), "ok")
        self.assertEqual(a.guard_level(None, False, "low", 3.64), "low")           # clears only 0.10 V above
        self.assertEqual(a.guard_level(None, False, "low", 3.66), "ok")
        self.assertEqual(a.guard_level(None, False, "ok", 3.44), "critical")
        self.assertEqual(a.guard_level(None, False, "critical", 3.54), "critical")
        self.assertEqual(a.guard_level(None, False, "critical", 3.56), "low")
        self.assertEqual(a.guard_level(None, False, ocv=3.7, warn_v=3.8), "low")   # every level is a parameter

    def test_cutout_reading_is_on_raw_voltage(self):
        self.assertEqual(a.cutout_reading(3.29, False), "now")
        self.assertEqual(a.cutout_reading(3.39, False), "under")
        self.assertIsNone(a.cutout_reading(3.41, False))
        self.assertIsNone(a.cutout_reading(3.10, True))
        self.assertEqual(a.cutout_reading(3.45, False, raw_v=3.5), "under")

    def test_moving_average(self):
        self.assertEqual(a.moving_average([(0, 3.0), (20, 3.6), (40, 3.8)], 45), 3.7)
        self.assertIsNone(a.moving_average([], 0))


class GuardTests(unittest.TestCase):
    def run_steps(self, guard, readings, start=1000.0, every=5, uptime=3600, safe_on=False):
        out, now = [], start
        for r in readings:
            up = None if uptime is None else uptime + now - start
            out += [(now, e) for e in guard.step(r, now, up, safe_on)]
            now += every
        return out

    def kinds(self, events):
        return [e["kind"] for _, e in events]

    def test_low_is_raised_once_and_offers_safe_shutdown(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [TODAY, TODAY, TODAY])
        self.assertEqual(self.kinds(ev), ["low"])
        self.assertEqual(ev[0][1]["offer"], "safe_shutdown")
        self.assertIn("Plug in", ev[0][1]["body"])
        self.assertTrue(ev[0][1]["title"].endswith("%") and "~" in ev[0][1]["title"])

    def test_the_offer_is_not_made_when_it_is_already_on_or_made_before(self):
        g = a.BatteryGuard()
        self.assertIsNone(self.run_steps(g, [TODAY], safe_on=True)[0][1]["offer"])
        g = a.BatteryGuard()
        self.run_steps(g, [TODAY, reading(4.0, 0.5, 80)])
        self.assertIsNone(self.run_steps(g, [TODAY])[0][1]["offer"])

    def test_low_then_critical_and_no_flapping(self):
        g = a.BatteryGuard()
        wobble = [reading(v, 0.0, 100) for v in (3.68, 3.70, 3.68, 3.70, 3.68)]
        self.assertEqual(self.kinds(self.run_steps(g, wobble)), ["low"])
        self.assertEqual(self.kinds(self.run_steps(g, [reading(3.58, 0.0)])), ["critical"])

    def test_cutout_needs_ten_seconds_under_the_raw_floor(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [reading(3.38, 2.5)] * 2)          # 0 and 5 s
        self.assertNotIn("cutout", self.kinds(ev))
        ev = self.run_steps(g, [reading(3.38, 2.5)], start=1010)
        self.assertEqual(self.kinds(ev), ["cutout"])

    def test_a_brief_dip_does_not_count(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [reading(3.38, 2.5), reading(3.45, 2.5)] * 6)
        self.assertNotIn("cutout", self.kinds(ev))

    def test_the_voltage_warning_is_held_thirty_seconds(self):
        g = a.BatteryGuard()
        g.step(reading(3.30, 2.2), 0, 3600)
        self.assertEqual(g.warn_since, 0)
        g.step(reading(3.30, 2.2), 31, 3600)
        self.assertEqual(g.warn_since, 0)
        g.step(reading(3.6, 1.0, 5, "charging", "AC"), 35, 3600)
        self.assertIsNone(g.warn_since)

    def test_under_three_point_three_is_at_once(self):
        self.assertIn("cutout", self.kinds(self.run_steps(a.BatteryGuard(), [reading(3.28, 2.5)])))

    def test_safe_shutdown_off_never_counts_down(self):
        ev = self.run_steps(a.BatteryGuard(), [reading(3.18, 2.5)] * 30)
        self.assertFalse({"countdown", "shutdown"} & set(self.kinds(ev)))

    def test_countdown_then_shutdown_with_a_fake_clock(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [reading(3.18, 2.5)] * 14, safe_on=True)
        kinds = self.kinds(ev)
        self.assertEqual(kinds.count("countdown"), 1)
        self.assertEqual(kinds.count("shutdown"), 1)
        start = [t for t, e in ev if e["kind"] == "countdown"][0]
        end = [t for t, e in ev if e["kind"] == "shutdown"][0]
        self.assertEqual(end - start, a.SAFE_SHUTDOWN_COUNTDOWN_S)

    def test_cancel_holds_off_for_ten_minutes(self):
        g = a.BatteryGuard()
        self.run_steps(g, [reading(3.18, 2.5)], safe_on=True)
        self.assertEqual(g.cancel(1001)["kind"], "cancelled")
        ev = self.run_steps(g, [reading(3.18, 2.5)] * 200, start=1005, every=5, safe_on=True)
        first = [t for t, e in ev if e["kind"] == "countdown"]
        self.assertTrue(first and first[0] >= 1001 + a.SAFE_SHUTDOWN_SNOOZE_S, first)

    def test_charging_never_shuts_down(self):
        g = a.BatteryGuard()
        charging = reading(3.18, 1.0, 5, "charging", "AC")
        ev = self.run_steps(g, [charging] * 30, safe_on=True)
        self.assertEqual(ev, [])

    def test_a_charger_plugged_in_mid_countdown_calls_it_off(self):
        g = a.BatteryGuard()
        self.run_steps(g, [reading(3.18, 2.5)], safe_on=True)
        ev = self.run_steps(g, [reading(3.6, 1.0, 5, "charging", "AC")], start=1010, safe_on=True)
        self.assertEqual(self.kinds(ev), ["stopped"])
        self.assertIsNone(g.countdown_ends)

    def test_never_at_boot(self):
        ev = self.run_steps(a.BatteryGuard(), [reading(3.18, 2.5)] * 20, uptime=10, safe_on=True)
        self.assertNotIn("countdown", self.kinds(ev))
        ev = self.run_steps(a.BatteryGuard(), [reading(3.18, 2.5)] * 3, uptime=None, safe_on=True)
        self.assertNotIn("countdown", self.kinds(ev))


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.json")
        with open(self.path, "w") as f:
            json.dump({"other": 1}, f)
        self.out, self.calls = [], []

    def tearDown(self):
        self.dir.cleanup()

    def run_cmd(self, args, power=TODAY, uptime=3600, rc=0):
        def runner(cmd, **kw):
            self.calls.append(cmd)
            return type("R", (), {"returncode": rc})()
        return a.battery_guard_command(args, power_fn=lambda: power, config_path=self.path,
                                       uptime_fn=lambda: uptime, runner=runner, out=self.out.append)

    def test_on_and_off_keep_the_rest_of_the_config(self):
        self.assertFalse(a.read_safe_shutdown(self.path))
        self.assertEqual(self.run_cmd(["on"]), 0)
        self.assertTrue(a.read_safe_shutdown(self.path))
        with open(self.path) as f:
            self.assertEqual(json.load(f)["other"], 1)
        self.run_cmd(["off"])
        self.assertFalse(a.read_safe_shutdown(self.path))

    def test_status_json(self):
        self.run_cmd(["status", "--json"])
        got = json.loads(self.out[0])
        self.assertTrue(got["gauge_overridden"])
        self.assertTrue(got["level"].startswith("~"))
        self.assertEqual(got["gauge_percent"], 100)
        self.assertIn(got["warning"], ("low", "critical"))
        self.assertFalse(got["safe_shutdown"])
        self.assertIn("tray", got["applied_by"])

    def test_check_never_acts(self):
        self.run_cmd(["on"])
        self.run_cmd(["check"], power=reading(3.18, 2.5))
        self.assertEqual(self.calls, [])
        self.assertIn("does nothing", self.out[-1])
        self.assertIn("sync", self.out[-1])

    def test_shutdown_now_rechecks_first(self):
        self.assertEqual(self.run_cmd(["check", "--shutdown-now"], power=reading(3.18, 2.5)), 1)  # setting off
        self.run_cmd(["on"])
        self.assertEqual(self.run_cmd(["check", "--shutdown-now"], power=reading(3.18, 1, 5, "charging", "AC")), 1)
        self.assertEqual(self.run_cmd(["check", "--shutdown-now"], power=reading(3.18, 2.5), uptime=30), 1)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.run_cmd(["check", "--shutdown-now"], power=reading(3.18, 2.5)), 0)
        self.assertEqual(self.calls[0], ["sync"])                     # the card is flushed first
        self.assertEqual(self.calls[1][:2], ["sudo", "-n"])
        self.assertEqual(self.calls[1][-1], "poweroff")

    def test_the_sudoers_rule_is_exact(self):
        self.assertRegex(a.build_sudoers("pi"), r"/systemctl poweroff")


if __name__ == "__main__":
    unittest.main()

