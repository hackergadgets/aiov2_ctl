"""
Wiring the opt-in Wi-Fi+ feature into the graphical app: a discreet enable control in Settings and the tab's
visibility. This suite is pure; it never creates a QApplication. It checks that the control's shown state and
wording follow the per-user switch file, that the tab name is emitted and reconciled only when the feature is
on (a failed enable, which writes no switch, shows nothing), that the feature is kept off the normal Features
list, and that the Settings and app wiring reuse the existing install path rather than a copy of it.

    python3 -m unittest discover -s tests
"""
import os
import tempfile
import unittest

from ops_gui import data, features, wifi_active as wa

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def source(*parts):
    with open(os.path.join(HERE, *parts)) as f:
        return f.read()


def snap(**rails):
    return {"rails": rails}


def row(key, installed, **extra):
    base = {"key": key, "title": key.title(), "summary": "", "required": False, "installed": installed,
            "missing": [], "adds": [], "removes": [], "hardware": "", "hardware_found": None}
    base.update(extra)
    return base


class ControlStateFollowsTheSwitchFile(unittest.TestCase):
    def test_shown_state_label_and_action_follow_the_switch_file(self):
        with tempfile.TemporaryDirectory() as folder:
            # off: no switch file
            self.assertFalse(wa.wanted(folder))
            present = wa.wanted(folder)
            self.assertEqual(wa.control_label(present), "Enable")
            self.assertEqual(wa.control_action(present), "add")
            self.assertIn("Off", wa.control_status(present))
            # on: the switch file is there
            open(os.path.join(folder, "enabled"), "w").close()
            self.assertTrue(wa.wanted(folder))
            present = wa.wanted(folder)
            self.assertEqual(wa.control_label(present), "Disable")
            self.assertEqual(wa.control_action(present), "remove")
            self.assertIn("On", wa.control_status(present))

    def test_a_failed_enable_leaves_no_switch_so_the_control_reads_off(self):
        # A failed install writes no switch file, so wanted() is False and the control reads off: nothing to show.
        with tempfile.TemporaryDirectory() as folder:
            present = wa.wanted(folder)
            self.assertFalse(present)
            self.assertEqual(wa.control_label(present), "Enable")
            self.assertNotIn("Wi-Fi+", data.tab_names(snap(), False, wifi_active=present))


class TabNameEmittedAndReconciled(unittest.TestCase):
    def test_the_tab_name_appears_only_when_the_feature_is_on(self):
        self.assertNotIn("Wi-Fi+", data.tab_names(snap(), False))
        self.assertNotIn("Wi-Fi+", data.tab_names(snap(), False, wifi_active=False))
        self.assertEqual(data.tab_names(snap(), False, wifi_active=True)[-1], "Wi-Fi+")
        self.assertEqual(wa.TAB, "Wi-Fi+")

    def test_enabling_adds_the_tab_to_the_reconciled_order_and_disabling_removes_it(self):
        off = data.tab_names(snap(), False, wifi_active=False)
        on = data.tab_names(snap(), False, wifi_active=True)
        # enabling adds exactly the one tab name to the set the app reconciles
        self.assertEqual(set(on) - set(off), {"Wi-Fi+"})
        # and the drag-order reconcile keeps it, then drops it again when disabled
        kept = data.apply_order(on, None)
        self.assertIn("Wi-Fi+", kept)
        self.assertNotIn("Wi-Fi+", data.apply_order(off, kept))

    def test_it_sits_after_the_other_opt_in_tabs(self):
        names = data.tab_names(snap(), False, ghost=True, iga=True, wifi_active=True)
        self.assertEqual(names[-1], "Wi-Fi+")
        self.assertLess(names.index("Ghost hunt"), names.index("Wi-Fi+"))
        self.assertLess(names.index("IGA"), names.index("Wi-Fi+"))


class KeptOffTheNormalFeaturesList(unittest.TestCase):
    def test_visible_drops_the_quiet_key_whether_on_or_off(self):
        self.assertIn("wifi-active", features.QUIET_KEYS)
        rows = [row("core", installed=True, required=True), row("wifi-active", installed=True)]
        shown = features.visible(rows)
        self.assertEqual([r["key"] for r in shown], ["core"])
        # it is dropped the same way when the report has it as not installed
        rows = [row("core", installed=True), row("wifi-active", installed=False)]
        self.assertEqual([r["key"] for r in features.visible(rows)], ["core"])

    def test_the_settings_features_list_filters_through_visible(self):
        text = source("ops_gui", "settings_ui.py")
        self.assertIn("features.visible(features.reconcile(", text)


class WiringReusesTheExistingPath(unittest.TestCase):
    def test_the_tab_is_built_and_reconciled_only_when_the_switch_is_on(self):
        app = source("ops_gui", "app.py")
        self.assertIn("self.wifi_active_on = wifi_active.wanted()", app)
        self.assertIn("self.pages[wifi_active.TAB] = wifi_active.build(self)", app)
        self.assertIn('wifi_active=getattr(self, "wifi_active_on", False)', app)
        # the same switch is re-read live when a feature is enabled or disabled, no restart
        self.assertIn('("wifi_active_on", wifi_active.wanted, wifi_active.TAB, wifi_active.build)', app)

    def test_the_control_lives_in_debug_not_on_the_features_list_and_calls_change_feature(self):
        text = source("ops_gui", "settings_ui.py")
        # the control is built in the Debug sub-tab, before that tab is added
        self.assertLess(text.index("wa_reveal"), text.index('sub.addTab(scroll, "Debug")'))
        # it is revealed by a deliberate click and starts hidden
        self.assertIn("wa_card.hide()", text)
        self.assertIn("reveal.clicked.connect(wa_reveal)", text)
        # it turns the feature on/off through the existing install path, not a copy
        self.assertIn("change_feature(wa_state[\"row\"], wa.control_action(wa_present()))", text)
        self.assertNotIn("features.change_argv", text.split("def wa_toggle")[1].split("def wa_reveal")[0])

    def test_the_build_function_for_the_tab_exists(self):
        # the tab's contents are already built; this wiring only shows and hides it.
        self.assertIn("def build(win):", source("ops_gui", "wifi_active.py"))


if __name__ == "__main__":
    unittest.main()

