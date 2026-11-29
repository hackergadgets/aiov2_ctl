import os
import tempfile
import unittest
from unittest import mock

import aiov2_ctl as a


class ResistanceConfigTests(unittest.TestCase):
    def setUp(self):
        self.store = {}                       # stands in for the shared config file
        self.load = lambda: dict(self.store)

        def save(cfg):
            self.store.clear()
            self.store.update(cfg)

        self.save = save
        a._active_resistance[0] = a.CELL_RESISTANCE

    def tearDown(self):
        a._active_resistance[0] = a.CELL_RESISTANCE

    def test_default_until_configured(self):
        self.assertEqual(a.read_resistance(self.load), a.CELL_RESISTANCE)
        self.assertTrue(a.write_resistance(0.14, self.load, self.save))
        self.assertEqual(self.store["cell_resistance"], 0.14)   # persisted via save_config
        self.assertEqual(a.read_resistance(self.load), 0.14)    # read back on a later run

    def test_out_of_range_is_refused_on_write_and_ignored_on_read(self):
        self.assertFalse(a.write_resistance(9.0, self.load, self.save))
        self.assertNotIn("cell_resistance", self.store)
        self.assertFalse(a.write_resistance(0.0, self.load, self.save))
        self.store["cell_resistance"] = 9.0     # a bad value somehow present in the config
        self.assertEqual(a.read_resistance(self.load), a.CELL_RESISTANCE)

    def test_the_configured_r_round_trips_and_feeds_the_compensation(self):
        self.assertTrue(a.write_resistance(0.20, self.load, self.save))
        self.assertEqual(a.read_resistance(self.load), 0.20)
        a.apply_configured_resistance(self.load)
        self.assertAlmostEqual(a.load_compensated_volts(3.45, -2.0), 3.45 + 2.0 * 0.20, places=3)
        self.assertEqual(a.active_resistance(), 0.20)

    def test_status_surfaces_the_configured_resistance(self):
        a.write_resistance(0.18, self.load, self.save)
        a.apply_configured_resistance(self.load)
        power = {"voltage": 3.9, "voltage_min": 3.9, "current": -1.0, "direction": "discharging",
                 "capacity_gauge": 60}
        rep = a.battery_guard_report(power)
        self.assertEqual(rep["cell_resistance"], 0.18)


class CalibrateTests(unittest.TestCase):
    def test_resistance_from_a_pair(self):
        light = {"voltage": 3.80, "current": -0.5}
        heavy = {"voltage": 3.55, "current": -2.8}
        self.assertAlmostEqual(a.resistance_from_pair(light, heavy), round(0.25 / 2.3, 3), places=3)
        self.assertIsNone(a.resistance_from_pair(light, {"voltage": 3.79, "current": -0.6}))  # tiny change

    def test_calibrate_toggles_and_restores_the_rail(self):
        rail = {"state": "on"}
        seq = iter([{"voltage": 3.80, "current": -0.5}, {"voltage": 3.56, "current": -2.6}] * 3)
        states = []

        def set_sdr(on):
            rail["state"] = "on" if on else "off"
            states.append(rail["state"])

        r, detail = a.calibrate_resistance(lambda: next(seq), lambda: rail["state"], set_sdr, lambda _s: None)
        self.assertIsNotNone(r)
        self.assertTrue(a.RESISTANCE_MIN <= r <= a.RESISTANCE_MAX)
        self.assertEqual(rail["state"], "on")          # put back to how it was found
        self.assertEqual(detail["usable"], 3)

    def test_calibrate_fails_cleanly_when_the_load_barely_moves(self):
        flat = iter([{"voltage": 3.8, "current": -0.5}] * 6)
        r, detail = a.calibrate_resistance(lambda: next(flat), lambda: "off", lambda _on: None, lambda _s: None)
        self.assertIsNone(r)
        self.assertIn("could not", detail["error"])

    def test_command_needs_consent_and_refuses_when_sdr_busy(self):
        out = []
        self.assertEqual(a.battery_guard_command(["calibrate"], out=out.append), 2)
        self.assertIn("--yes", out[-1])
        out.clear()
        self.assertEqual(a.battery_guard_command(["calibrate", "--yes"], sdr_in_use_fn=lambda: True,
                                                 out=out.append), 1)
        self.assertIn("in use", out[-1])

    def test_command_stores_the_measured_r(self):
        store = {}
        out = []
        with mock.patch.object(a, "load_config", lambda: dict(store)), \
                mock.patch.object(a, "save_config", lambda cfg: store.update(cfg)):
            rc = a.battery_guard_command(["calibrate", "--yes"], sdr_in_use_fn=lambda: False,
                                         calibrate_fn=lambda: (0.13, {"usable": 3}), out=out.append)
            self.assertEqual(rc, 0)
            self.assertEqual(store["cell_resistance"], 0.13)   # stored in the shared config
            self.assertEqual(a.read_resistance(), 0.13)        # a later run reads it through load_config
        self.assertIn("0.13", out[-1])
        a._active_resistance[0] = a.CELL_RESISTANCE


class BlackBoxTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.dir.name, "bb.jsonl")
        self.marker = os.path.join(self.dir.name, "bb.marker")

    def tearDown(self):
        self.dir.cleanup()

    def entry(self, v, level="low"):
        t = {"volts": v, "volts_min": v, "amps": -2.5, "ocv": v + 0.25}
        return a.blackbox_entry(t, level, undervoltage=False, now=100)

    def test_record_sets_a_marker_and_caps_the_file(self):
        for n in range(a.BLACKBOX_MAX + 10):
            a.blackbox_record(self.entry(3.5 - n * 0.001), self.log, self.marker)
        with open(self.log) as f:
            lines = [l for l in f.read().splitlines() if l.strip()]
        self.assertEqual(len(lines), a.BLACKBOX_MAX)
        self.assertIsNotNone(a.blackbox_unclean(self.marker))

    def test_a_cleared_marker_is_gone(self):
        a.blackbox_record(self.entry(3.4), self.log, self.marker)
        self.assertTrue(a.blackbox_clear(self.marker))
        self.assertIsNone(a.blackbox_unclean(self.marker))

    def test_a_surviving_marker_is_surfaced(self):
        a.blackbox_record(self.entry(3.35, "cutout"), self.log, self.marker)
        survivor = a.blackbox_unclean(self.marker)
        self.assertEqual(survivor["level"], "cutout")
        self.assertIn("uncleanly", a.blackbox_note(survivor))
        self.assertEqual(a.blackbox_note(None), "")

    def test_report_and_brownout_carry_the_survivor(self):
        survivor = self.entry(3.3, "cutout")
        rep = a.battery_guard_report({"voltage": 3.9, "voltage_min": 3.9, "current": 0.2, "direction": "idle",
                                      "capacity_gauge": 50}, last_unclean=survivor)
        self.assertEqual(rep["last_unclean"], survivor)
        sources = {"mounts": "/dev/x / ext4 rw,noatime,commit=60 0 0", "cmdline": "fsck.repair=yes",
                   "fstab": "x / ext4 defaults 0 1", "journald": "Storage=volatile", "log2ram": True,
                   "config": "arm_freq=1800", "governor": "powersave", "upower": "", "last_unclean": survivor}
        br = a.brownout_report(sources)
        self.assertTrue(any(i["item"] == "Last freeze" for i in br["items"]))


if __name__ == "__main__":
    unittest.main()

