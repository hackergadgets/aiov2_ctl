"""The optional "Turn on safe shutdown?" offer: it is raised only when it matters, withdrawn on recovery, and
the Home battery block toggles safe shutdown through the one shared read/write the Settings toggle uses."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ops_gui import battery_guard as bg
from ops_gui import home_panel, notify


class OfferGate(unittest.TestCase):
    def test_suppressed_above_the_threshold(self):
        # Above 25% the nag is noise, whatever the pack is doing.
        self.assertFalse(bg.should_offer_safe(26, safe_on=False, discharging=True))
        self.assertFalse(bg.should_offer_safe(100, safe_on=False, discharging=True))

    def test_raised_at_or_below_the_threshold_while_discharging(self):
        self.assertTrue(bg.should_offer_safe(25, safe_on=False, discharging=True))
        self.assertTrue(bg.should_offer_safe(10, safe_on=False, discharging=True))

    def test_not_raised_when_already_on_or_charging(self):
        self.assertFalse(bg.should_offer_safe(10, safe_on=True, discharging=True))
        self.assertFalse(bg.should_offer_safe(10, safe_on=False, discharging=False))

    def test_unknown_percent_defers_to_the_guard(self):
        # A genuine critical event that reached here must never be suppressed because the percent is missing.
        self.assertTrue(bg.should_offer_safe(None, safe_on=False, discharging=True))
        self.assertFalse(bg.should_offer_safe(None, safe_on=True, discharging=True))

    def test_withdraw_on_recovery_or_when_turned_on(self):
        self.assertTrue(bg.should_withdraw_safe_offer(26, safe_on=False))
        self.assertTrue(bg.should_withdraw_safe_offer(10, safe_on=True))
        self.assertFalse(bg.should_withdraw_safe_offer(10, safe_on=False))
        self.assertFalse(bg.should_withdraw_safe_offer(None, safe_on=False))


class NotifierWithdraw(unittest.TestCase):
    def setUp(self):
        from PyQt6.QtWidgets import QWidget
        if not __import__("PyQt6.QtWidgets", fromlist=["QApplication"]).QApplication.instance():
            self.skipTest("needs a QApplication")

        class Win(QWidget):
            pass

        self.win = Win()
        self.win.settings = {}
        self.win.activity = type("A", (), {"add": staticmethod(lambda *a: None)})()
        self.centre = notify.build(self.win, {})

    def test_a_keyed_offer_is_withdrawn_and_withdraw_is_idempotent(self):
        shown = self.centre.offer("warnings", "Turn on safe shutdown?", "Battery low", (("OK", lambda: None),),
                                  "warn", key=bg.OFFER_SAFE_KEY)
        self.assertTrue(shown)
        self.assertEqual(len(self.centre.stack), 1)
        self.centre.withdraw(bg.OFFER_SAFE_KEY)
        self.assertEqual(len(self.centre.stack), 0)
        # Safe to call again with nothing showing, and a mismatched key leaves other offers alone.
        self.centre.withdraw(bg.OFFER_SAFE_KEY)
        self.centre.offer("warnings", "Other", "body", (("OK", lambda: None),), "warn", key="something_else")
        self.centre.withdraw(bg.OFFER_SAFE_KEY)
        self.assertEqual(len(self.centre.stack), 1)


class HomeToggleWiring(unittest.TestCase):
    def test_toggle_reads_and_writes_through_the_shared_helper(self):
        state = {"on": False}
        orig_read, orig_write = bg.read_safe_shutdown, bg.write_safe_shutdown
        bg.read_safe_shutdown = lambda ctl=None: state["on"]

        def fake_write(value, ctl=None):
            state["on"] = bool(value)
            return True

        bg.write_safe_shutdown = fake_write
        try:
            self.assertFalse(home_panel.safe_shutdown_state())
            self.assertTrue(home_panel.toggle_safe_shutdown())     # off -> on, returns the state after
            self.assertTrue(state["on"])
            self.assertFalse(home_panel.toggle_safe_shutdown())    # on -> off
            self.assertFalse(state["on"])
        finally:
            bg.read_safe_shutdown, bg.write_safe_shutdown = orig_read, orig_write


if __name__ == "__main__":
    unittest.main()
