"""The pixel confirm and alert must keep the native box's button meanings, defaults and close behaviour.

Only the pure shape is tested here: building the Qt dialog needs a screen, so it is left out of the suite, as
with the other GUI modules. The module must import without a display."""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import dialogs  # noqa: E402


class ConfirmSpecTests(unittest.TestCase):
    def test_no_sits_left_and_yes_right_as_the_native_box_orders_them(self):
        spec = dialogs.confirm_spec()
        self.assertEqual([b.label for b in spec.buttons], ["No", "Yes"])
        self.assertEqual([b.value for b in spec.buttons], [False, True])

    def test_default_is_no_to_match_win_ask(self):
        spec = dialogs.confirm_spec()
        self.assertEqual(spec.default_index, 0)
        self.assertEqual(spec.buttons[spec.default_index].label, "No")

    def test_default_yes_matches_a_bare_question_box(self):
        spec = dialogs.confirm_spec(default="yes")
        self.assertEqual(spec.default_index, 1)
        self.assertEqual(spec.buttons[spec.default_index].label, "Yes")

    def test_closing_a_confirm_cancels_to_no(self):
        self.assertIs(dialogs.confirm_spec().reject_value, False)
        self.assertIs(dialogs.confirm_spec(default="yes").reject_value, False)

    def test_custom_wording_is_kept(self):
        spec = dialogs.confirm_spec(yes="Start", no="Cancel")
        self.assertEqual([b.label for b in spec.buttons], ["Cancel", "Start"])
        self.assertEqual([b.value for b in spec.buttons], [False, True])


class AlertSpecTests(unittest.TestCase):
    def test_one_ok_button_that_is_the_default(self):
        spec = dialogs.alert_spec()
        self.assertEqual([b.label for b in spec.buttons], ["OK"])
        self.assertEqual(spec.default_index, 0)

    def test_closing_an_alert_returns_its_only_value(self):
        spec = dialogs.alert_spec()
        self.assertIs(spec.reject_value, True)

    def test_custom_button_wording_is_kept(self):
        self.assertEqual(dialogs.alert_spec(ok="Got it").buttons[0].label, "Got it")


if __name__ == "__main__":
    unittest.main()
