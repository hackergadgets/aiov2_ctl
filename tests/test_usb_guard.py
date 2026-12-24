"""
Tests for the USB-rail brown-out guard (ops_gui/usb_guard.py).

Pure decision logic and a thin file marker, so no uConsole and no Qt are needed.

    python3 -m unittest tests.test_usb_guard
"""
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import usb_guard


class SymptomSeenTests(unittest.TestCase):
    def test_card_dropped_is_symptom(self):
        # enumerated then gone a few seconds later
        self.assertTrue(usb_guard.symptom_seen(True, False, None, None, None))

    def test_reset_delta_positive_is_symptom(self):
        self.assertTrue(usb_guard.symptom_seen(None, None, 1, None, None))

    def test_voltage_sag_at_threshold_is_symptom(self):
        # a 0.20 V fall is exactly the default threshold
        self.assertTrue(usb_guard.symptom_seen(None, None, None, 3.80, 3.60))

    def test_big_voltage_sag_is_symptom(self):
        self.assertTrue(usb_guard.symptom_seen(None, None, None, 3.90, 3.40))

    def test_nothing_is_not_a_symptom(self):
        self.assertFalse(usb_guard.symptom_seen(None, None, None, None, None))

    def test_card_still_present_is_not_a_symptom(self):
        self.assertFalse(usb_guard.symptom_seen(True, True, 0, 3.80, 3.80))

    def test_card_appearing_is_not_a_symptom(self):
        # off (absent) -> on (present) is the normal, healthy case
        self.assertFalse(usb_guard.symptom_seen(False, True, 0, 3.80, 3.79))

    def test_small_sag_below_threshold_is_not_a_symptom(self):
        # a 0.10 V wobble is a transient, not a brown-out
        self.assertFalse(usb_guard.symptom_seen(None, None, 0, 3.80, 3.70))

    def test_missing_after_voltage_is_not_a_symptom(self):
        self.assertFalse(usb_guard.symptom_seen(None, None, None, 3.80, None))

    def test_missing_before_voltage_is_not_a_symptom(self):
        self.assertFalse(usb_guard.symptom_seen(None, None, None, None, 3.40))

    def test_zero_reset_delta_is_not_a_symptom(self):
        self.assertFalse(usb_guard.symptom_seen(None, None, 0, None, None))

    def test_bools_are_not_treated_as_reset_numbers(self):
        # a stray True must not read as reset_delta > 0
        self.assertFalse(usb_guard.symptom_seen(None, None, True, None, None))

    def test_custom_sag_threshold(self):
        self.assertFalse(usb_guard.symptom_seen(None, None, None, 3.80, 3.70, sag_v=0.30))
        self.assertTrue(usb_guard.symptom_seen(None, None, None, 3.80, 3.49, sag_v=0.30))


class RunDetectionTests(unittest.TestCase):
    def test_reset_delta_from_samples(self):
        before = {"card": True, "volts": 3.8, "resets": 2}
        after = {"card": True, "volts": 3.8, "resets": 5}
        self.assertTrue(usb_guard.run_detection(before, after))

    def test_no_change_is_quiet(self):
        before = {"card": True, "volts": 3.8, "resets": 2}
        after = {"card": True, "volts": 3.79, "resets": 2}
        self.assertFalse(usb_guard.run_detection(before, after))

    def test_card_drop_from_samples(self):
        before = {"card": True, "volts": None, "resets": None}
        after = {"card": False, "volts": None, "resets": None}
        self.assertTrue(usb_guard.run_detection(before, after))

    def test_empty_samples_are_quiet(self):
        self.assertFalse(usb_guard.run_detection({}, {}))
        self.assertFalse(usb_guard.run_detection(None, None))


class WarningTextTests(unittest.TestCase):
    def test_contains_wiki_url(self):
        self.assertIn(usb_guard.WIKI_URL, usb_guard.warning_text())

    def test_custom_url_used(self):
        url = "https://example.test/wiki/USB"
        self.assertIn(url, usb_guard.warning_text(url))

    def test_mentions_the_rail_and_the_card(self):
        text = usb_guard.warning_text().lower()
        self.assertIn("usb", text)
        self.assertIn("bluetooth", text)


class MarkerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "nested", "usb_rail_affected")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_round_trip(self):
        self.assertFalse(usb_guard.is_affected(self.path))
        self.assertTrue(usb_guard.mark_affected(self.path))
        self.assertTrue(usb_guard.is_affected(self.path))
        self.assertTrue(usb_guard.clear_affected(self.path))
        self.assertFalse(usb_guard.is_affected(self.path))

    def test_clear_when_absent_is_ok(self):
        self.assertTrue(usb_guard.clear_affected(self.path))

    def test_mark_is_idempotent(self):
        self.assertTrue(usb_guard.mark_affected(self.path))
        self.assertTrue(usb_guard.mark_affected(self.path))
        self.assertTrue(usb_guard.is_affected(self.path))


class GuardUsbOnTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "usb_rail_affected")
        self.turned_off = []

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def _off(self):
        self.turned_off.append(True)

    def test_symptom_marks_and_turns_off(self):
        before = {"card": True, "volts": 3.85, "resets": None}
        after = {"card": False, "volts": 3.85, "resets": None}
        note = usb_guard.guard_usb_on(lambda: (before, after), self._off, path=self.path)
        self.assertIn(usb_guard.WIKI_URL, note)
        self.assertEqual(self.turned_off, [True])
        self.assertTrue(usb_guard.is_affected(self.path))

    def test_a_rail_that_would_not_go_off_again_is_said_plainly(self):
        before, after = {"card": True}, {"card": False}
        note = usb_guard.guard_usb_on(lambda: (before, after), lambda: 1, path=self.path)
        self.assertIn("could NOT be switched off", note)
        self.assertNotIn("left OFF", note)
        self.assertIn("left OFF", usb_guard.guard_usb_on(lambda: (before, after), lambda: 0, path=self.path))

    def test_the_command_fails_when_the_rail_would_not_go_off_again(self):
        from unittest import mock
        from aio_controller import devices, gpio, install
        for off, code in ((0, 0), (1, 1)):
            said, seen = [], iter([{devices.MT7921_USB_ID}, set()])
            guard = mock.Mock(wraps=usb_guard, WIKI_URL=usb_guard.WIKI_URL)
            guard.is_affected.side_effect = guard.is_checked.side_effect = lambda: False
            guard.guard_usb_on.side_effect = lambda sample, turn_off: usb_guard.guard_usb_on(sample, turn_off, path=self.path)
            with mock.patch.object(gpio, "_usb_guard_module", return_value=guard), mock.patch.object(gpio.time, "sleep"), \
                    mock.patch.object(install, "usb_ids_present", side_effect=lambda: next(seen)), \
                    mock.patch.object(gpio.GpioController, "set_feature", side_effect=lambda f, on: 0 if on else off):
                self.assertEqual(gpio.usb_rail_on_guarded(said.append), code)
            self.assertEqual("could NOT" in said[0], bool(off))

    def test_no_symptom_stays_silent(self):
        before = {"card": True, "volts": 3.85, "resets": None}
        after = {"card": True, "volts": 3.84, "resets": None}
        note = usb_guard.guard_usb_on(lambda: (before, after), self._off, path=self.path)
        self.assertEqual(note, "")
        self.assertEqual(self.turned_off, [])
        self.assertFalse(usb_guard.is_affected(self.path))


if __name__ == "__main__":
    unittest.main()



import os as _os
import tempfile as _tempfile
import unittest as _unittest
from ops_gui import usb_guard as _ug


class CheckedMarkerTests(_unittest.TestCase):
    def test_checked_marker_round_trips(self):
        d = _tempfile.mkdtemp()
        p = _os.path.join(d, "usb_rail_checked")
        self.assertFalse(_ug.is_checked(p))
        self.assertTrue(_ug.mark_checked(p))
        self.assertTrue(_ug.is_checked(p))
        self.assertTrue(_ug.clear_checked(p))
        self.assertFalse(_ug.is_checked(p))

    def test_clear_checked_when_absent_is_ok(self):
        self.assertTrue(_ug.clear_checked(_os.path.join(_tempfile.mkdtemp(), "nope")))


if __name__ == "__main__":
    _unittest.main()
