"""Per-site dedupe and withdraw behaviour for the notification call sites.

These exercise the pure decision helpers behind each site, plus the flock call site end to end with a fake
notifier. Each site is checked three ways: it notifies once, it stays quiet while nothing changes, and it
re-notifies or defensively withdraws when the condition changes. No screen is needed.
"""
import os
import sys
import unittest
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import bt_panel, fieldlog, flock_view, gps_panel, mesh_hub, sense, settings_ui, survey  # noqa: E402


class FakeNotifier:
    """Records add/offer/withdraw so a test can see exactly what reached the corner."""

    def __init__(self, offer_result=True):
        self.added, self.offered, self.withdrawn = [], [], []
        self.offer_result = offer_result

    def add(self, source, title, body="", level="info"):
        self.added.append((source, title, body, level))

    def offer(self, source, title, body, actions, level="info", key=None):
        self.offered.append((source, title, key))
        return self.offer_result

    def withdraw(self, key):
        self.withdrawn.append(key)


class FieldlogWarnTests(unittest.TestCase):
    def test_raises_once_then_stays_quiet_while_still_failing(self):
        # First tick with a reason: add and mark warned. news() returns "" on later ticks while it stays failed.
        action, warned = fieldlog.warn_action("disk full", "disk full", True, False)
        self.assertEqual((action, warned), ("add", True))
        action, warned = fieldlog.warn_action("", "disk full", True, warned)
        self.assertEqual((action, warned), (None, True))        # still failing, nothing new to say

    def test_withdraws_when_logging_works_again(self):
        action, warned = fieldlog.warn_action("", "", True, True)
        self.assertEqual((action, warned), ("withdraw", False))

    def test_withdraws_when_switched_off(self):
        action, warned = fieldlog.warn_action("", "disk full", False, True)
        self.assertEqual((action, warned), ("withdraw", False))

    def test_nothing_to_do_when_never_warned_and_fine(self):
        self.assertEqual(fieldlog.warn_action("", "", True, False), (None, False))

    def test_a_stable_key_is_defined(self):
        self.assertTrue(fieldlog.FIELDLOG_WARN_KEY)


class SenseVaryingTests(unittest.TestCase):
    def test_notifies_once_then_suppresses_while_varying(self):
        action, warned = sense.varying_action("movement_start", False)
        self.assertEqual((action, warned), ("notify", True))
        # A repeated movement_start while already warned says nothing.
        action, warned = sense.varying_action("movement_start", warned)
        self.assertEqual((action, warned), (None, True))

    def test_withdraws_when_steady_again_then_can_renotify(self):
        action, warned = sense.varying_action("movement_end", True)
        self.assertEqual((action, warned), ("withdraw", False))
        # Steady when nothing was showing does nothing.
        self.assertEqual(sense.varying_action("movement_end", False), (None, False))
        # A fresh start after it went steady notifies again.
        action, warned = sense.varying_action("movement_start", False)
        self.assertEqual((action, warned), ("notify", True))

    def test_other_events_are_ignored(self):
        self.assertEqual(sense.varying_action("learned", True), (None, True))


class GnssWithdrawTests(unittest.TestCase):
    def test_withdraws_only_the_kinds_that_cleared(self):
        self.assertEqual(gps_panel.gnss_withdraw_keys({"jamming", "spoofing"}, {"spoofing"}), ["gnss:jamming"])

    def test_nothing_withdrawn_while_the_warning_stays(self):
        self.assertEqual(gps_panel.gnss_withdraw_keys({"jamming"}, {"jamming"}), [])

    def test_nothing_withdrawn_for_a_fresh_warning(self):
        self.assertEqual(gps_panel.gnss_withdraw_keys(set(), {"jamming"}), [])


class BtShouldTellTests(unittest.TestCase):
    def test_tells_once_then_holds_back_the_lingering_device(self):
        told = {}
        self.assertTrue(bt_panel.should_tell(told, "aa:bb", 0.0))
        self.assertFalse(bt_panel.should_tell(told, "aa:bb", 5.0))     # same device, still within the window

    def test_a_different_device_still_tells(self):
        told = {}
        self.assertTrue(bt_panel.should_tell(told, "aa:bb", 0.0))
        self.assertTrue(bt_panel.should_tell(told, "cc:dd", 1.0))

    def test_tells_again_once_the_window_has_passed(self):
        told = {}
        self.assertTrue(bt_panel.should_tell(told, "aa:bb", 0.0))
        self.assertTrue(bt_panel.should_tell(told, "aa:bb", bt_panel.BT_NOTIFY_DEDUPE_SECONDS + 1.0))

    def test_a_blank_address_always_tells(self):
        self.assertTrue(bt_panel.should_tell({}, "", 0.0))


class RegistryDedupeTests(unittest.TestCase):
    def test_tells_once_then_suppresses_the_same_event(self):
        told = {}
        ev = {"kind": "new", "bssid": "aa:bb:cc:00:11:22"}
        self.assertTrue(survey.registry_recently_told(told, ev, 0.0))
        self.assertFalse(survey.registry_recently_told(told, ev, 10.0))

    def test_a_different_bssid_or_kind_tells(self):
        told = {}
        self.assertTrue(survey.registry_recently_told(told, {"kind": "new", "bssid": "a"}, 0.0))
        self.assertTrue(survey.registry_recently_told(told, {"kind": "new", "bssid": "b"}, 1.0))
        self.assertTrue(survey.registry_recently_told(told, {"kind": "security", "bssid": "a"}, 2.0))

    def test_tells_again_once_the_window_has_passed(self):
        told = {}
        ev = {"kind": "new", "bssid": "a"}
        self.assertTrue(survey.registry_recently_told(told, ev, 0.0))
        self.assertTrue(survey.registry_recently_told(told, ev, survey.REGISTRY_DEDUPE_SECONDS + 1.0))


class MeshShouldTellTests(unittest.TestCase):
    def test_tells_once_then_suppresses_the_same_notice(self):
        told = {}
        key = ("mesh", "Alice", "hello")
        self.assertTrue(mesh_hub.mesh_should_tell(told, key, 0.0))
        self.assertFalse(mesh_hub.mesh_should_tell(told, key, 1.0))

    def test_a_different_notice_tells(self):
        told = {}
        self.assertTrue(mesh_hub.mesh_should_tell(told, ("mesh", "Alice", "hello"), 0.0))
        self.assertTrue(mesh_hub.mesh_should_tell(told, ("mesh", "Bob", "hi"), 1.0))

    def test_tells_again_once_the_window_has_passed(self):
        told = {}
        key = ("mesh", "Alice", "hello")
        self.assertTrue(mesh_hub.mesh_should_tell(told, key, 0.0))
        self.assertTrue(mesh_hub.mesh_should_tell(told, key, mesh_hub.MESH_DEDUPE_SECONDS + 1.0))


class UpdateOfferTests(unittest.TestCase):
    def test_offers_once_then_stays_quiet_for_the_same_update(self):
        self.assertEqual(settings_ui.update_offer_action({"id": "v2"}, None), "offer")
        self.assertIsNone(settings_ui.update_offer_action({"id": "v2"}, "v2"))

    def test_offers_a_newer_update(self):
        self.assertEqual(settings_ui.update_offer_action({"id": "v3"}, "v2"), "offer")

    def test_withdraws_once_nothing_is_pending(self):
        self.assertEqual(settings_ui.update_offer_action(None, "v2"), "withdraw")
        self.assertIsNone(settings_ui.update_offer_action(None, None))


class FlockTellTests(unittest.TestCase):
    def _win(self):
        told = []
        return SimpleNamespace(notify_user=lambda *a: told.append(a)), told

    def test_notifies_once_then_holds_back_the_same_camera(self):
        win, told = self._win()
        hit = {"alert": True, "name": "cam1", "source": "ble", "level": "high"}
        flock_view._tell(win, hit, now=0.0)
        flock_view._tell(win, hit, now=5.0)         # same camera within the window
        self.assertEqual(len(told), 1)
        self.assertEqual(told[0][0], "flock")

    def test_a_new_camera_still_notifies(self):
        win, told = self._win()
        flock_view._tell(win, {"alert": True, "name": "cam1", "source": "ble", "level": "high"}, now=0.0)
        flock_view._tell(win, {"alert": True, "name": "cam2", "source": "ble", "level": "warn"}, now=1.0)
        self.assertEqual(len(told), 2)

    def test_the_same_camera_notifies_again_after_the_window(self):
        win, told = self._win()
        hit = {"alert": True, "name": "cam1", "source": "ble", "level": "high"}
        flock_view._tell(win, hit, now=0.0)
        flock_view._tell(win, hit, now=flock_view.FLOCK_DEDUPE_SECONDS + 1.0)
        self.assertEqual(len(told), 2)

    def test_a_hit_without_an_alert_says_nothing(self):
        win, told = self._win()
        flock_view._tell(win, {"alert": False, "name": "cam1", "source": "ble", "level": "high"}, now=0.0)
        self.assertEqual(told, [])


class FieldlogFakeNotifierTests(unittest.TestCase):
    """The warn_action decision wired to a fake notifier the way the timer uses it."""

    def test_add_then_withdraw_reach_the_notifier(self):
        notifier = FakeNotifier()
        warned = False
        # Logging starts failing.
        action, warned = fieldlog.warn_action("disk full", "disk full", True, warned)
        if action == "add":
            notifier.add("warnings", "Field log not being written", "Logging is on, but disk full", "warn")
        # Logging works again.
        action, warned = fieldlog.warn_action("", "", True, warned)
        if action == "withdraw":
            notifier.withdraw(fieldlog.FIELDLOG_WARN_KEY)
        self.assertEqual(len(notifier.added), 1)
        self.assertEqual(notifier.withdrawn, [fieldlog.FIELDLOG_WARN_KEY])


if __name__ == "__main__":
    unittest.main()
