"""#156: the Features list, the per-user switch file and the live tab must agree. features.reconcile makes a
features report's `installed` follow the switch file the app's tab actually keys off, so a stale report cannot
show a feature as off while its tab is on (the bug seen with Ghost hunt)."""
import unittest

from ops_gui import features


def row(key, installed, **extra):
    base = {"key": key, "title": key.title(), "summary": "", "required": False, "installed": installed,
            "missing": [], "adds": [], "removes": [], "hardware": "", "hardware_found": None}
    base.update(extra)
    return base


class Reconcile(unittest.TestCase):
    def test_switch_present_makes_a_report_off_feature_read_installed(self):
        rows = [row("ghost", installed=False)]
        out = features.reconcile(rows, {"ghost": True})
        self.assertTrue(out[0]["installed"])
        # action() then offers Remove, matching the live tab, not Add
        self.assertEqual(features.action(out[0]), "remove")

    def test_switch_absent_makes_a_report_on_feature_read_not_installed(self):
        rows = [row("ghost", installed=True)]
        out = features.reconcile(rows, {"ghost": False})
        self.assertFalse(out[0]["installed"])
        self.assertEqual(features.action(out[0]), "add")

    def test_features_that_are_not_switch_backed_are_left_alone(self):
        rows = [row("core", installed=True, required=True), row("sdr", installed=False)]
        out = features.reconcile(rows, {"ghost": True})
        self.assertTrue(out[0]["installed"])
        self.assertFalse(out[1]["installed"])

    def test_agreement_is_left_unchanged(self):
        rows = [row("iga", installed=True)]
        out = features.reconcile(rows, {"iga": True})
        self.assertTrue(out[0]["installed"])

    def test_no_switches_is_a_no_op(self):
        rows = [row("ghost", installed=False), row("iga", installed=True)]
        self.assertEqual(features.reconcile(rows, {}), rows)
        self.assertEqual(features.reconcile(rows, None), rows)

    def test_does_not_mutate_the_input_rows(self):
        rows = [row("ghost", installed=False)]
        features.reconcile(rows, {"ghost": True})
        self.assertFalse(rows[0]["installed"])


if __name__ == "__main__":
    unittest.main()

