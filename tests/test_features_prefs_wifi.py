"""#299: feature reconcile across every optional feature, preference restore, and the console Wi-Fi helpers.

All plain data in, plain data out. The one Qt/Textual touch is reading _apply_lora_preferences through a stand-in
`self`, so no app is built.
"""
import inspect
import os
import re
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiov2_ctl  # noqa: E402
from ops_agent import lora, preferences, wifi  # noqa: E402
from ops_gui import app, features  # noqa: E402

# ops_agent.ui cannot be imported without Textual (unavailable in CI), so _apply_lora_preferences is tested
# through the Textual-free helper it now delegates to, preferences.apply_lora_view. These mirror ui.LoRaWidget.
LORA_VIEW_MODES = ("radar", "alerts", "checkins", "lost", "detail")


def row(key, installed, **extra):
    base = {"key": key, "title": key.title(), "summary": "", "required": False, "installed": installed,
            "missing": [], "adds": [], "removes": [], "hardware": "", "hardware_found": None}
    base.update(extra)
    return base


class FeatureReconcileAcrossAll(unittest.TestCase):
    """The Features list reconciled against the per-user switch files for every switch-backed tab at once, so a
    mismatched key (browser vs IGA) would show up as the list and the live tab disagreeing."""

    def _full_report(self):
        return [
            row("core", installed=True, required=True),     # not switch-backed
            row("sdr", installed=True),                     # not switch-backed
            row("wiki", installed=False),
            row("ghost", installed=False),
            row("browser", installed=False, title="IGA browser"),
            row("media", installed=False),
            row("terminal", installed=True),
            row("wifi-active", installed=True),
        ]

    def test_every_switch_wins_over_a_stale_report(self):
        # The switch file is the truth each tab follows; reconcile must make `installed` agree with it.
        switches = {"wiki": True, "ghost": True, "browser": True, "media": True, "terminal": False,
                    "wifi-active": False}
        out = {r["key"]: r for r in features.reconcile(self._full_report(), switches)}
        self.assertTrue(out["wiki"]["installed"])
        self.assertTrue(out["ghost"]["installed"])
        self.assertTrue(out["browser"]["installed"])
        self.assertTrue(out["media"]["installed"])
        self.assertFalse(out["terminal"]["installed"])
        self.assertFalse(out["wifi-active"]["installed"])
        # non-switch features are left exactly as the report had them
        self.assertTrue(out["core"]["installed"])
        self.assertTrue(out["sdr"]["installed"])

    def test_the_offered_action_follows_the_reconciled_state(self):
        switches = {"browser": True, "wiki": False}
        out = {r["key"]: r for r in features.reconcile(self._full_report(), switches)}
        self.assertEqual(features.action(out["browser"]), "remove")   # now installed -> Remove, matching its tab
        self.assertEqual(features.action(out["wiki"]), "add")         # still off -> Add
        self.assertIsNone(features.action(out["core"]), "required features are never removable")

    def test_the_browser_feature_keys_off_browser_not_iga(self):
        # Guards the exact mismatch #299 names: the IGA browser's feature key is "browser". A switch under the
        # wrong name must change nothing.
        rows = [row("browser", installed=False, title="IGA browser")]
        self.assertTrue(features.reconcile(rows, {"browser": True})[0]["installed"])
        self.assertFalse(features.reconcile(rows, {"iga": True})[0]["installed"])

    def test_the_quiet_feature_is_filtered_off_the_visible_list(self):
        visible_keys = [r["key"] for r in features.visible(self._full_report())]
        self.assertNotIn("wifi-active", visible_keys)       # opt-in, managed by its own control
        self.assertIn("wiki", visible_keys)

    def test_the_apps_switch_keys_are_all_real_feature_keys(self):
        # The window builds {feature key: switch present} by hand (app.optional_switches). Every key it uses must
        # be a real feature key, or reconcile silently keys off a name the report never carries.
        block = inspect.getsource(app).split("def optional_switches", 1)[1].split("\n        def ", 1)[0]
        switch_keys = set(re.findall(r'"([a-z0-9-]+)":', block))
        self.assertEqual(switch_keys, {"wiki", "ghost", "browser", "media", "terminal", "together", "wifi-active"})
        real_keys = set(aiov2_ctl.feature_keys())
        self.assertTrue(switch_keys <= real_keys, switch_keys - real_keys)


class CoercePreferences(unittest.TestCase):
    def test_a_non_dict_lora_section_is_dropped_on_load(self):
        # So _apply_lora_preferences never meets a list where it does lora_prefs.get(...).
        for bad in ([1, 2], "lora", 5, None):
            clean = preferences.coerce_preferences({"lora": bad, "volume": 3})
            self.assertNotIn("lora", clean)
            self.assertEqual(clean["volume"], 3)

    def test_a_good_lora_section_and_unknown_keys_survive(self):
        clean = preferences.coerce_preferences({"lora": {"selected_channel": 2}, "mystery": [1]})
        self.assertEqual(clean["lora"], {"selected_channel": 2})
        self.assertEqual(clean["mystery"], [1])


class ApplyLoraPreferences(unittest.TestCase):
    """preferences.apply_lora_view restoring a saved LoRa view onto a fresh engine and widget. This is the body
    of ui.OpsApp._apply_lora_preferences, pulled out so it can run without Textual."""

    def _apply(self, lora_prefs):
        widget = types.SimpleNamespace(VIEW_MODES=LORA_VIEW_MODES, view_mode="radar", selected_node_id=None)
        engine = lora.LoRa()
        preferences.apply_lora_view(lora_prefs, engine, widget)
        return engine, widget

    def test_missing_fields_leave_the_defaults_untouched(self):
        engine, widget = self._apply({})
        self.assertEqual(engine.selected_channel, 0)
        self.assertFalse(engine.auto_follow_channel)
        self.assertFalse(engine.channel_locked)
        self.assertEqual(engine.proximity_radius_km, 1.0)
        self.assertEqual(widget.view_mode, "radar")

    def test_a_known_view_mode_is_restored_and_an_unknown_one_ignored(self):
        _, widget = self._apply({"view_mode": "alerts"})
        self.assertEqual(widget.view_mode, "alerts")
        _, widget = self._apply({"view_mode": "nonsense"})
        self.assertEqual(widget.view_mode, "radar")         # left as it was

    def test_the_selected_node_id_is_kept_as_a_string_and_a_falsy_one_ignored(self):
        _, widget = self._apply({"selected_node_id": 1234})
        self.assertEqual(widget.selected_node_id, "1234")
        _, widget = self._apply({"selected_node_id": ""})
        self.assertIsNone(widget.selected_node_id)

    def test_channel_and_flags_are_restored_and_coerced(self):
        engine, _ = self._apply({"selected_channel": "3", "auto_follow_channel": 1, "channel_locked": 0})
        self.assertEqual(engine.selected_channel, 3)        # normalised to int
        self.assertTrue(engine.auto_follow_channel)
        self.assertFalse(engine.channel_locked)

    def test_a_bad_channel_normalises_to_zero_and_a_missing_one_is_left_alone(self):
        engine, _ = self._apply({"selected_channel": "not-a-channel"})
        self.assertEqual(engine.selected_channel, 0)

    def test_a_good_radius_is_applied_and_a_bad_one_ignored(self):
        engine, _ = self._apply({"proximity_radius_km": 2.5})
        self.assertEqual(engine.proximity_radius_km, 2.5)
        for bad in ("abc", 0, -1, None):
            engine, _ = self._apply({"proximity_radius_km": bad})
            self.assertEqual(engine.proximity_radius_km, 1.0, bad)

    def test_oversized_histories_are_trimmed_to_the_most_recent(self):
        alerts = [{"message": f"a{i}"} for i in range(50)]
        checkins = [{"note": f"c{i}"} for i in range(50)]
        engine, _ = self._apply({"recent_alerts": alerts, "recent_checkins": checkins})
        self.assertEqual(len(engine.recent_alerts), engine.max_alerts)
        self.assertEqual(len(engine.recent_checkins), engine.max_checkins)
        self.assertEqual(engine.recent_alerts[-1]["message"], "a49")    # the newest kept
        self.assertEqual(engine.recent_checkins[-1]["note"], "c49")

    def test_a_non_list_history_is_ignored(self):
        engine, _ = self._apply({"recent_alerts": "oops", "recent_checkins": {"not": "a list"}})
        self.assertEqual(engine.recent_alerts, [])
        self.assertEqual(engine.recent_checkins, [])


class WifiConsoleHelpers(unittest.TestCase):
    def test_sort_by_signal_puts_the_strongest_first_and_missing_signals_last(self):
        nets = [{"ssid": "weak", "signal_dbm": -80}, {"ssid": "strong", "signal_dbm": -40},
                {"ssid": "unknown"}, "not-a-dict"]
        order = [n["ssid"] for n in wifi.sort_by_signal(nets)]
        self.assertEqual(order, ["strong", "weak", "unknown"])      # the non-dict is dropped entirely

    def test_an_empty_or_none_scan_sorts_to_nothing(self):
        self.assertEqual(wifi.sort_by_signal([]), [])
        self.assertEqual(wifi.sort_by_signal(None), [])

    def test_band_reads_the_frequency_then_falls_back_to_the_channel(self):
        self.assertEqual(wifi.band({"freq_mhz": 2412}), "2.4")
        self.assertEqual(wifi.band({"freq_mhz": 2999}), "2.4")
        self.assertEqual(wifi.band({"freq_mhz": 3000}), "5")        # band edge
        self.assertEqual(wifi.band({"freq_mhz": 5924}), "5")
        self.assertEqual(wifi.band({"freq_mhz": 5925}), "6")        # band edge
        self.assertEqual(wifi.band({"channel": 14}), "2.4")
        self.assertEqual(wifi.band({"channel": 36}), "5")
        self.assertEqual(wifi.band({}), "?")

    def test_channel_occupancy_counts_per_band_and_skips_channel_less_rows(self):
        nets = [{"channel": 6, "freq_mhz": 2437}, {"channel": 6, "freq_mhz": 2437},
                {"channel": 36, "freq_mhz": 5180}, {"ssid": "no channel"}]
        occ = wifi.channel_occupancy(nets)
        self.assertEqual(occ["2.4"], {6: 2})
        self.assertEqual(occ["5"], {36: 1})
        self.assertNotIn("6", occ)                                  # no 6 GHz rows, so that band is left out

    def test_busiest_breaks_a_tie_on_the_lower_channel(self):
        self.assertEqual(wifi.busiest({1: 3, 11: 3, 6: 1}), (1, 3))
        self.assertEqual(wifi.busiest({11: 5, 1: 2}), (11, 5))
        self.assertIsNone(wifi.busiest({}))

    def test_group_by_radio_keeps_each_radios_networks_strongest_first(self):
        nets = [{"ssid": "a", "signal_dbm": -70, "radio": "wlan0"},
                {"ssid": "b", "signal_dbm": -50, "radio": "wlan0"},
                {"ssid": "c", "signal_dbm": -60}]
        groups = wifi.group_by_radio(nets)
        self.assertEqual([n["ssid"] for n in groups["wlan0"]], ["b", "a"])
        self.assertIn("?", groups)                                  # a network with no radio is grouped under "?"

    def test_panel_lines_with_no_scan_asks_for_one(self):
        lines = wifi.panel_lines({}, radios=[{"name": "wlan1", "kind": "external-usb", "up": True}])
        self.assertTrue(lines[0].startswith("wlan1"))
        self.assertIn("No scan yet. Press l to scan once.", lines)

    def test_panel_lines_hides_a_hidden_ssid_and_reports_an_empty_scan(self):
        lines = wifi.panel_lines({"networks": []})
        self.assertIn("No networks heard.", lines)
        hidden = wifi.panel_lines({"networks": [{"channel": 6, "signal_dbm": -55}]})
        self.assertTrue(any("<hidden>" in line for line in hidden))

    def test_panel_lines_truncates_a_long_scan_and_counts_the_rest(self):
        nets = [{"ssid": f"net{i}", "channel": 1, "signal_dbm": -40 - i} for i in range(12)]
        lines = wifi.panel_lines({"networks": nets})
        self.assertIn(f"... and {12 - wifi.MAX_ROWS} more", lines)
        shown = [line for line in lines if "net" in line and "more" not in line]
        self.assertEqual(len(shown), wifi.MAX_ROWS)


if __name__ == "__main__":
    unittest.main()
