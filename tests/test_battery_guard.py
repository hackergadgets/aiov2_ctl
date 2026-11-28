import json
import os
import tempfile
import unittest

import aiov2_ctl as a


def reading(volts, amps_mag=1.0, gauge=100, direction="discharging", source="BAT", vmin=None):
    return {"source": source, "status": direction.title(), "capacity": gauge, "capacity_gauge": gauge,
            "direction": direction, "voltage": volts, "voltage_min": volts if vmin is None else vmin,
            "current": abs(amps_mag), "power": volts * amps_mag}


# The exact incident: raw 3.45 V, 2.8 A out, gauge 100.
TODAY = reading(3.45, 2.8, 100)
HEALTHY = reading(4.15, 0.5, 95)


class CompensationTests(unittest.TestCase):
    def test_load_compensation_and_its_current_clamp(self):
        self.assertAlmostEqual(a.load_compensated_volts(3.45, -2.8), 3.73, places=3)
        # clamped by current (4 A), so a real 0.10 ohm pack at 2.8 A is not clipped but 20 A is
        self.assertAlmostEqual(a.load_compensated_volts(3.45, -20), 3.45 + 4 * a.CELL_RESISTANCE, places=3)
        self.assertLess(a.load_compensated_volts(4.1, 1.5), 4.1)
        self.assertIsNone(a.load_compensated_volts(None))

    def test_predicted_sag(self):
        self.assertAlmostEqual(a.predict_min_volts(3.73, 3.3), 3.40, places=3)
        self.assertIsNone(a.predict_min_volts(None, 3))
        self.assertIsNone(a.predict_min_volts(3.7, None))

    def test_cutout_floor_rises_with_load(self):
        self.assertEqual(a.cutout_floor_for(0.5), 3.40)
        self.assertEqual(a.cutout_floor_for(1.0), 3.40)
        self.assertEqual(a.cutout_floor_for(2.0), 3.55)
        self.assertEqual(a.cutout_floor_for(3.0), 3.55)
        self.assertAlmostEqual(a.cutout_floor_for(1.5), 3.475, places=3)


class TrustedFigureTests(unittest.TestCase):
    def test_the_incident_is_an_estimate_not_a_confident_full(self):
        t = a.trusted_battery(TODAY)
        self.assertTrue(t["estimated"])
        self.assertNotEqual(t["percent"], 100)
        self.assertTrue(t["discharging"])
        self.assertAlmostEqual(t["ocv"], 3.73, places=2)

    def test_a_healthy_full_cell_gives_the_gauge(self):
        t = a.trusted_battery(HEALTHY)
        self.assertEqual((t["percent"], t["estimated"]), (95, False))

    def test_an_older_snapshot_without_voltage_min_still_works(self):
        old = {k: v for k, v in TODAY.items() if k not in ("capacity_gauge", "voltage_min")}
        t = a.trusted_battery(old)
        self.assertTrue(t["estimated"])
        self.assertEqual(t["volts_min"], old["voltage"])


class CutoutDecisionTests(unittest.TestCase):
    def test_the_incident_reaches_cutout(self):
        self.assertEqual(a.cutout_decision(3.45, 2.8, False, True, 3.73), "under")

    def test_light_load_uses_the_lower_floor(self):
        self.assertIsNone(a.cutout_decision(3.45, 0.5, False, True, 3.90))
        self.assertEqual(a.cutout_decision(3.38, 0.5, False, True, 3.80), "under")

    def test_under_three_point_three_is_immediate(self):
        self.assertEqual(a.cutout_decision(3.25, 0.2, False, True, 3.3), "now")

    def test_the_pi_under_voltage_flag_is_immediate_on_battery(self):
        self.assertEqual(a.cutout_decision(3.9, 0.2, False, True, 3.95, undervoltage=True), "now")

    def test_charging_suppresses_but_a_pull_does_not(self):
        self.assertIsNone(a.cutout_decision(3.45, 2.8, True, False, 3.73))          # charging: left alone
        self.assertEqual(a.cutout_decision(3.45, 2.8, False, True, 3.73), "under")  # discharging: trips
        self.assertEqual(a.cutout_decision(3.25, 0.0, False, False, 3.25), "now")   # empty at idle still trips

    def test_predicted_sag_trips_before_the_raw_floor(self):
        # raw 3.62 V looks acceptable, but a 3 A pull is predicted to sag it under the freeze floor
        self.assertEqual(a.cutout_decision(3.62, 3.0, False, True, 3.90), "under")

    def test_a_collapse_counts(self):
        self.assertEqual(a.cutout_decision(3.7, 1.0, False, True, 3.8, dropped=True), "under")


class LevelTests(unittest.TestCase):
    def test_percentage_hysteresis(self):
        self.assertEqual(a.guard_level(40, False), "low")
        self.assertEqual(a.guard_level(43, False, "low"), "low")
        self.assertEqual(a.guard_level(46, False, "low"), "ok")
        self.assertEqual(a.guard_level(15, False, "low"), "critical")
        self.assertEqual(a.guard_level(18, False, "critical"), "critical")
        self.assertEqual(a.guard_level(21, False, "critical"), "low")
        self.assertEqual(a.guard_level(5, True), "ok")

    def test_voltage_lines_bite_and_hold(self):
        self.assertEqual(a.guard_level(None, False, "ok", 3.74, True), "low")
        self.assertEqual(a.guard_level(None, False, "ok", 3.74, False), "ok")   # not held 30 s yet
        self.assertEqual(a.guard_level(None, False, "ok", 3.76, True), "ok")
        self.assertEqual(a.guard_level(None, False, "ok", 3.61), "critical")
        self.assertEqual(a.guard_level(None, False, "low", 3.84), "low")        # clears 0.10 V above warn
        self.assertEqual(a.guard_level(None, False, "low", 3.86), "ok")
        self.assertEqual(a.guard_level(None, False, ocv=3.9, warn_v=4.0), "low")  # every line is a parameter


class GuardTests(unittest.TestCase):
    def run_steps(self, guard, readings, start=1000.0, every=5, uptime=3600, safe_on=False,
                  undervoltage=False, load_shed=False):
        out, now = [], start
        for r in readings:
            up = None if uptime is None else uptime + now - start
            out += [(now, e) for e in guard.step(r, now, up, safe_on, undervoltage, load_shed)]
            now += every
        return out

    def kinds(self, events):
        return [e["kind"] for _, e in events]

    def test_the_incident_reaches_cutout_through_the_guard(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [TODAY] * 4)           # 0, 5, 10, 15 s: past the 10 s hold
        self.assertIn("cutout", self.kinds(ev))
        self.assertTrue(g.cutout)

    def test_low_is_raised_once_and_offers_safe_shutdown(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [TODAY, TODAY])
        lows = [e for _, e in ev if e["kind"] == "low"]
        self.assertEqual(len(lows), 1)
        self.assertEqual(lows[0]["offer"], "safe_shutdown")

    def test_the_offer_is_withheld_when_already_on_or_made_before(self):
        self.assertIsNone([e for _, e in self.run_steps(a.BatteryGuard(), [TODAY], safe_on=True)
                           if e["kind"] == "low"][0]["offer"])

    def test_default_sync_at_critical_and_rate_limited(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [reading(3.55, 2.0)] * 10, every=5)   # ~critical by voltage, 45 s span
        syncs = [t for t, e in ev if e["kind"] == "sync"]
        self.assertTrue(syncs)
        self.assertTrue(all(b - aa >= a.SYNC_MIN_INTERVAL_S for aa, b in zip(syncs, syncs[1:])))

    def test_a_single_charger_glitch_does_not_disable_the_guard(self):
        g = a.BatteryGuard()
        self.run_steps(g, [TODAY] * 3)
        glitch = reading(3.6, 0.1, 100, "charging", "AC")
        self.run_steps(g, [glitch], start=1015)         # one positive sample ...
        self.assertEqual(g.charger_streak, 1)           # ... not yet a charger
        ev = self.run_steps(g, [TODAY], start=1020)
        self.assertEqual(g.charger_streak, 0)
        self.assertTrue(g.cutout)

    def test_a_tick_gap_resets_the_holds(self):
        g = a.BatteryGuard()
        self.run_steps(g, [reading(3.38, 2.5)])         # starts an under-floor hold
        self.assertIsNotNone(g.under_since)
        self.run_steps(g, [reading(3.38, 2.5)], start=1100)   # 100 s later: gap reset, hold restarts
        self.assertEqual(g.under_since, 1100)
        self.assertFalse(g.cutout)

    def test_countdown_then_shutdown_does_not_snooze(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [reading(3.25, 2.5)] * 6, safe_on=True)   # under 3.30: immediate countdown
        kinds = self.kinds(ev)
        self.assertEqual(kinds.count("shutdown"), 1)
        self.assertTrue([e for _, e in ev if e["kind"] == "shutdown"][0]["latched"])
        self.assertIsNone(g.snooze_until)               # the silent-snooze bug: only Cancel snoozes

    def test_countdown_length_and_immediate(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [reading(3.45, 2.8)] * 20, safe_on=True)
        start = [t for t, e in ev if e["kind"] == "countdown"][0]
        end = [t for t, e in ev if e["kind"] == "shutdown"][0]
        self.assertEqual(end - start, a.SAFE_SHUTDOWN_COUNTDOWN_S)

    def test_load_shed_fires_at_countdown_when_on(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [reading(3.25, 2.5)] * 3, safe_on=True, load_shed=True)
        self.assertEqual(self.kinds(ev).count("shed"), 1)
        g2 = a.BatteryGuard()
        ev2 = self.run_steps(g2, [reading(3.25, 2.5)] * 3, safe_on=True, load_shed=False)
        self.assertNotIn("shed", self.kinds(ev2))

    def test_cancel_holds_off_for_ten_minutes(self):
        g = a.BatteryGuard()
        self.run_steps(g, [reading(3.25, 2.5)], safe_on=True)
        self.assertEqual(g.cancel(1001)["kind"], "cancelled")
        ev = self.run_steps(g, [reading(3.25, 2.5)] * 200, start=1005, every=5, safe_on=True)
        first = [t for t, e in ev if e["kind"] == "countdown"]
        self.assertTrue(first and first[0] >= 1001 + a.SAFE_SHUTDOWN_SNOOZE_S, first)

    def test_charging_never_shuts_down(self):
        g = a.BatteryGuard()
        ev = self.run_steps(g, [reading(3.25, 1.0, 5, "charging", "AC")] * 30, safe_on=True)
        self.assertFalse({"countdown", "shutdown", "cutout"} & set(self.kinds(ev)))
        self.assertFalse(g.cutout)

    def test_never_at_boot(self):
        self.assertNotIn("countdown", self.kinds(
            self.run_steps(a.BatteryGuard(), [reading(3.25, 2.5)] * 20, uptime=10, safe_on=True)))
        self.assertNotIn("countdown", self.kinds(
            self.run_steps(a.BatteryGuard(), [reading(3.25, 2.5)] * 3, uptime=None, safe_on=True)))


class HelperTests(unittest.TestCase):
    def test_undervoltage_parser(self):
        self.assertTrue(a.undervoltage_now("throttled=0x50005"))
        self.assertTrue(a.undervoltage_now(0x1))
        self.assertFalse(a.undervoltage_now("throttled=0x50000"))
        self.assertFalse(a.undervoltage_now("rubbish"))

    def test_poweroff_permitted(self):
        self.assertTrue(a.poweroff_permitted(lambda *_x, **_k: type("R", (), {"returncode": 0})()))
        self.assertFalse(a.poweroff_permitted(lambda *_x, **_k: type("R", (), {"returncode": 1})()))

    def test_shed_load_is_best_effort(self):
        done = []
        a.shed_load(sdr_off=lambda: done.append("sdr"),
                    dim=lambda: (_ for _ in ()).throw(OSError("no backlight")),
                    governor=lambda: done.append("gov"))
        self.assertIn("sdr", done)
        self.assertIn("gov", done)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.json")
        with open(self.path, "w") as f:
            json.dump({"other": 1}, f)
        self.out, self.calls, self.shed = [], [], []

    def tearDown(self):
        self.dir.cleanup()

    def run_cmd(self, args, power=TODAY, uptime=3600, rc=0, uv=False):
        def runner(cmd, **kw):
            self.calls.append(cmd)
            return type("R", (), {"returncode": rc, "stdout": ""})()
        return a.battery_guard_command(args, power_fn=lambda: power, config_path=self.path,
                                       uptime_fn=lambda: uptime, runner=runner,
                                       undervoltage_fn=lambda _r: uv, shed_fn=lambda: self.shed.append(1),
                                       out=self.out.append)

    def test_on_warns_when_sudoers_missing(self):
        self.run_cmd(["on"], rc=1)   # sudo -n -l fails
        self.assertTrue(a.read_safe_shutdown(self.path))
        self.assertIn("setup-sudoers", " ".join(self.out))
        with open(self.path) as f:
            self.assertEqual(json.load(f)["other"], 1)

    def test_shed_setting(self):
        self.assertEqual(self.run_cmd(["shed", "on"]), 0)
        self.assertTrue(a.read_load_shed(self.path))

    def test_status_json_has_the_prediction(self):
        self.run_cmd(["status", "--json"])
        got = json.loads(self.out[0])
        self.assertTrue(got["gauge_overridden"])
        self.assertEqual(got["gauge_percent"], 100)
        self.assertIn("predicted_min_volts", got)
        self.assertTrue(got["under_floor"])
        self.assertEqual(got["warning"], "cutout")

    def test_check_never_acts(self):
        self.run_cmd(["on"])
        self.run_cmd(["check"], power=reading(3.25, 2.5))
        self.assertEqual(self.calls, [self.calls[0]])   # only the poweroff_permitted probe from 'on'
        self.assertIn("does nothing", self.out[-1])

    def test_shutdown_now_syncs_sheds_and_is_latched(self):
        self.run_cmd(["on"])
        self.run_cmd(["shed", "on"])
        self.calls.clear()
        # a bounce to just above the floor, but --latched honours the guard's decision
        rc = self.run_cmd(["check", "--shutdown-now", "--latched"], power=reading(3.5, 0.2))
        self.assertEqual(rc, 0)
        self.assertEqual(self.shed, [1])
        self.assertIn(["sync"], self.calls)
        self.assertTrue(any(c[:2] == ["sudo", "-n"] and c[-1] == "poweroff" for c in self.calls))

    def test_shutdown_now_without_latch_rechecks(self):
        self.run_cmd(["on"])
        self.calls.clear()
        rc = self.run_cmd(["check", "--shutdown-now"], power=reading(3.8, 0.2))   # recovered
        self.assertEqual(rc, 1)
        self.assertNotIn(["sync"], self.calls)


if __name__ == "__main__":
    unittest.main()

