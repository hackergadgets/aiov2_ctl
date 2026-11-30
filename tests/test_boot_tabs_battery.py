"""Thinly-covered pure logic from #298: boot config precedence, tab-order edge cases and the battery window maths.

Nothing here needs hardware. The config tests point CONFIG_PATH / USER_CONFIG_PATH at a temp directory; the tab
and battery tests call plain functions.
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiov2_ctl as a  # noqa: E402
from ops_gui import data  # noqa: E402


class BootConfigPrecedence(unittest.TestCase):
    """load_config(), _rails_on_boot_from_config() and set_feature_on_boot() with conflicting and malformed files."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sys_path = os.path.join(self.tmp.name, "system.json")
        self.user_path = os.path.join(self.tmp.name, "user.json")
        for name, value in (("CONFIG_PATH", self.sys_path), ("USER_CONFIG_PATH", self.user_path)):
            patcher = mock.patch.object(a, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write(self, path, obj):
        with open(path, "w") as handle:
            json.dump(obj, handle)

    def _read(self, path):
        with open(path) as handle:
            return json.load(handle)

    def test_the_user_file_overrides_the_system_file_key_by_key(self):
        self._write(self.sys_path, {"theme": "dark", "volume": 3})
        self._write(self.user_path, {"volume": 9})
        config = a.load_config()
        self.assertEqual(config["theme"], "dark")       # only in system: kept
        self.assertEqual(config["volume"], 9)           # user wins

    def test_a_missing_or_unreadable_file_is_skipped(self):
        self._write(self.user_path, {"volume": 1})      # no system file at all
        self.assertEqual(a.load_config(), {"volume": 1})
        self._write(self.sys_path, "{ not json")        # unparseable system file
        self.assertEqual(a.load_config(), {"volume": 1})

    def test_rails_default_to_off_for_every_known_feature(self):
        rails = a._rails_on_boot_from_config({})
        self.assertEqual(set(rails), set(a.GPIO_MAP))
        self.assertTrue(all(value is False for value in rails.values()))

    def test_an_older_config_without_rail_settings_reads_as_all_off(self):
        rails = a._rails_on_boot_from_config({"theme": "dark"})
        self.assertTrue(all(value is False for value in rails.values()))

    def test_only_listed_rails_change_and_values_are_coerced_to_bool(self):
        rails = a._rails_on_boot_from_config({"rails_on_boot": {"GPS": 1, "LORA": 0, "SDR": "yes"}})
        self.assertIs(rails["GPS"], True)
        self.assertIs(rails["LORA"], False)
        self.assertIs(rails["SDR"], True)               # any truthy value means on
        self.assertIs(rails["USB"], False)              # untouched, so off

    def test_a_malformed_rails_block_is_ignored(self):
        for bad in ("on", ["GPS"], 5, None):
            rails = a._rails_on_boot_from_config({"rails_on_boot": bad})
            self.assertTrue(all(value is False for value in rails.values()), bad)

    def test_setting_a_feature_on_boot_persists_it_and_keeps_other_keys(self):
        self._write(self.sys_path, {"theme": "dark"})
        self.assertTrue(a.set_feature_on_boot("gps", True))        # lower case accepted
        saved = self._read(self.sys_path)
        self.assertEqual(saved["theme"], "dark")                   # unrelated key kept
        self.assertIs(saved["rails_on_boot"]["GPS"], True)
        self.assertIs(saved["rails_on_boot"]["LORA"], False)       # the rest written out explicitly, off

    def test_an_unknown_feature_is_refused_and_writes_nothing(self):
        self._write(self.sys_path, {"theme": "dark"})
        self.assertFalse(a.set_feature_on_boot("TELEPORT", True))
        self.assertNotIn("rails_on_boot", self._read(self.sys_path))


class TabOrderEdges(unittest.TestCase):
    """apply_order() beyond the happy path (#298): duplicates, odd shapes, an empty set and the unique invariant."""

    canonical = ["Home", "Everything", "Wi-Fi", "Settings", "Help"]

    def test_a_duplicated_saved_name_still_appears_only_once(self):
        saved = ["Help", "Help", "Settings", "Wi-Fi", "Everything", "Home"]
        out = data.apply_order(self.canonical, saved)
        self.assertEqual(out.count("Help"), 1)
        self.assertEqual(sorted(out), sorted(self.canonical))

    def test_the_output_is_always_exactly_the_present_set_once_each(self):
        out = data.apply_order(self.canonical, ["Gone", "Help", "Help", "Wi-Fi"])
        self.assertEqual(sorted(out), sorted(self.canonical))      # the unique-tab invariant

    def test_an_empty_canonical_set_gives_an_empty_order(self):
        self.assertEqual(data.apply_order([], None), [])
        self.assertEqual(data.apply_order([], ["Home", "Help"]), [])

    def test_wrongly_shaped_saved_values_are_ignored_not_fatal(self):
        # A saved order holding names that are not tabs (or no list at all) must not crash or drop real tabs.
        self.assertEqual(sorted(data.apply_order(self.canonical, [None, 5, "Home"])), sorted(self.canonical))
        self.assertEqual(sorted(data.apply_order(self.canonical, {"Help": 1})), sorted(self.canonical))

    def test_applying_the_result_again_is_stable(self):
        saved = ["Help", "Settings", "Wi-Fi", "Everything", "Home"]
        once = data.apply_order(self.canonical, saved)
        twice = data.apply_order(self.canonical, once)
        self.assertEqual(once, twice)


class BatteryWindow(unittest.TestCase):
    """choose_capacity(), moving_average() and recent_peak_draw() (#298)."""

    def test_no_gauge_falls_back_to_the_voltage_estimate(self):
        self.assertEqual(a.choose_capacity(None, 4.0, 0.0), (a.percent_from_voltage(4.0, 0.0), "voltage"))

    def test_no_gauge_and_no_usable_voltage_gives_nothing(self):
        self.assertEqual(a.choose_capacity(None, None, 0.0), (None, "gauge"))

    def test_a_gauge_with_no_voltage_to_check_it_is_passed_straight_through(self):
        self.assertEqual(a.choose_capacity(50, None, 0.0), (50, "gauge"))

    def test_a_gauge_the_voltage_agrees_with_is_kept(self):
        self.assertEqual(a.choose_capacity(90, 4.1, 0.0), (90, "gauge"))

    def test_an_unbelievable_gauge_is_overridden_by_the_voltage(self):
        pct, source = a.choose_capacity(99, 3.9, 0.0)
        self.assertEqual(source, "voltage")
        self.assertLess(pct, 99)

    def test_a_resting_full_gauge_the_voltage_rules_out_is_not_trusted(self):
        # gauge says ~full, but at rest the voltage says well under CONFIDENT_FULL_MIN, so the estimate wins.
        est = a.percent_from_voltage(3.95, 0.0)
        self.assertLess(est, a.CONFIDENT_FULL_MIN)
        self.assertFalse(a.gauge_unbelievable(99, est, amps=0.0))   # not the unbelievable branch: the full guard
        self.assertEqual(a.choose_capacity(99, 3.95, 0.0), (est, "voltage"))

    def test_moving_average_only_counts_samples_inside_the_window(self):
        now = 1000.0
        samples = [(now, 3.9), (now - 10, 4.1), (now - 40, 2.0)]     # the 40s-old one is outside a 30s window
        self.assertEqual(a.moving_average(samples, now, window=30), 4.0)

    def test_moving_average_includes_a_sample_exactly_on_the_window_edge(self):
        now = 1000.0
        self.assertEqual(a.moving_average([(now - 30, 4.0)], now, window=30), 4.0)

    def test_moving_average_skips_non_numeric_values_and_empties_to_none(self):
        now = 1000.0
        self.assertEqual(a.moving_average([(now, "x"), (now, None), (now, 4.0)], now, 30), 4.0)
        self.assertIsNone(a.moving_average([], now))
        self.assertIsNone(a.moving_average([(now, "x")], now, 30))

    def test_recent_peak_draw_is_the_biggest_recent_discharge_magnitude(self):
        now = 1000.0
        samples = [(now, 0, 0, -0.5), (now - 5, 0, 0, -1.2), (now - 40, 0, 0, -9.0), (now, 0, 0, 2.0)]
        # the -9.0 is too old; the +2.0 is a charge current, not a draw; so the peak is 1.2
        self.assertEqual(a.recent_peak_draw(samples, now, window=30), 1.2)

    def test_recent_peak_draw_counts_a_sample_on_the_window_edge(self):
        now = 1000.0
        self.assertEqual(a.recent_peak_draw([(now - 30, 0, 0, -0.7)], now, window=30), 0.7)

    def test_recent_peak_draw_is_zero_when_nothing_is_discharging(self):
        now = 1000.0
        self.assertEqual(a.recent_peak_draw([(now, 0, 0, 1.0)], now, 30), 0.0)
        self.assertEqual(a.recent_peak_draw([], now), 0.0)


if __name__ == "__main__":
    unittest.main()
