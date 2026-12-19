"""The Ham transceiver face's hold-to-talk key: every rail failing blocks the key, releasing, the hold dead-man and
leaving the page all unkey. A stand-in stream records calls; no radio is ever opened and nothing transmits."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ops_agent import txguard
from ops_gui import sdr_panel
from ops_gui import transmit_panel as tp

RADIO = lambda: [{"label": "stand-in"}]        # noqa: E731
FREE = lambda: False                           # noqa: E731


class FakeStream:
    def __init__(self, refuse=None):
        self.refuse = refuse
        self.started, self.stops, self.beats = [], [], 0
        self.on = False

    def start(self, mhz, mode, max_ptt=None, callsign=None, **kw):
        if self.refuse:
            raise txguard.Refused(self.refuse)
        self.started.append((mhz, mode, max_ptt, callsign))
        self.on = True

    def beat(self):
        self.beats += 1
        return self.on

    def stop(self, why="key up"):
        self.stops.append(why)
        self.on = False
        return True


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def key(stream=None, devices=RADIO, busy=FREE, clock=None):
    return tp.HamKey(stream=stream or FakeStream(), clock=clock or Clock(), devices=devices, busy=busy)


class EachGateBlocks(unittest.TestCase):
    def assert_blocked(self, k, *args):
        ok, why = k.press(*args)
        self.assertFalse(ok)
        self.assertFalse(k.down)
        self.assertEqual(k.stream.started, [])
        return why

    def test_all_pass_keys(self):
        k = key()
        self.assertTrue(k.press("145.500", "NFM", "M0ABC")[0])
        self.assertTrue(k.down)
        self.assertEqual(k.stream.started, [(145.5, "fm", tp.HAM_MAX_PTT, "M0ABC")])

    def test_off_band_blocks(self):
        self.assertIn("Band", self.assert_blocked(key(), "100.000", "NFM", "M0ABC"))
        self.assert_blocked(key(), "28.400", "USB", "M0ABC")     # below the Lime's floor
        self.assert_blocked(key(), "nonsense", "NFM", "M0ABC")

    def test_non_transmitting_mode_blocks(self):
        self.assertIn("Mode", self.assert_blocked(key(), "145.500", "WFM", "M0ABC"))
        self.assert_blocked(key(), "145.500", "AM", "M0ABC")

    def test_no_callsign_blocks(self):
        self.assertIn("Callsign", self.assert_blocked(key(), "145.500", "NFM", ""))
        self.assert_blocked(key(), "145.500", "NFM", "NOT A CALL")

    def test_transmitter_lock_taken_blocks(self):
        self.assertIn("lock", self.assert_blocked(key(busy=lambda: True), "145.500", "NFM", "M0ABC"))

    def test_lock_probe_error_fails_closed(self):
        def boom():
            raise RuntimeError("x")
        self.assert_blocked(key(busy=boom), "145.500", "NFM", "M0ABC")

    def test_no_tx_radio_blocks(self):
        self.assertIn("radio", self.assert_blocked(key(devices=lambda: []), "145.500", "NFM", "M0ABC"))

    def test_backend_refusal_blocks_and_leaves_nothing_keyed(self):
        k = key(stream=FakeStream(refuse="no radio"))
        ok, why = k.press("145.500", "NFM", "M0ABC")
        self.assertFalse(ok)
        self.assertFalse(k.down)
        self.assertIn("no radio", why)

    def test_exception_in_start_unkeys(self):
        s = FakeStream()
        s.start = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("bang"))
        k = key(stream=s)
        self.assertFalse(k.press("145.500", "NFM", "M0ABC")[0])
        self.assertFalse(k.down)
        self.assertTrue(s.stops)


class UnkeyPaths(unittest.TestCase):
    def keyed(self):
        clock = Clock()
        k = key(clock=clock)
        self.assertTrue(k.press("145.500", "NFM", "M0ABC")[0])
        return k, clock

    def test_release_unkeys(self):
        k, _ = self.keyed()
        self.assertTrue(k.release())
        self.assertFalse(k.down)
        self.assertEqual(k.stream.stops, ["key up"])

    def test_hold_heartbeat_keeps_it_up(self):
        k, clock = self.keyed()
        for _ in range(10):
            clock.t += 0.33
            self.assertTrue(k.hold())
            self.assertTrue(k.tick())
        self.assertEqual(k.stream.beats, 10)

    def test_dead_man_timeout_unkeys(self):
        k, clock = self.keyed()
        clock.t += tp.HOLD_DEADMAN + 0.01
        self.assertFalse(k.tick())
        self.assertFalse(k.down)
        self.assertEqual(k.stream.stops, ["lost the hold"])

    def test_stream_ending_itself_unkeys_the_face(self):
        k, _ = self.keyed()
        k.stream.on = False                     # the backend dead-man or time-out tripped
        self.assertFalse(k.hold())
        self.assertFalse(k.down)

    def test_max_duration_unkeys(self):
        k, clock = self.keyed()
        for _ in range(int(tp.HAM_MAX_PTT / 0.5) + 2):
            clock.t += 0.5
            k.hold()
            k.tick()
        self.assertFalse(k.down)
        self.assertIn("time-out", k.stream.stops)

    def test_cap_never_above_backend_ceiling(self):
        from ops_agent import txstream
        self.assertLessEqual(tp.HAM_MAX_PTT, txstream.MAX_PTT_CEIL)
        self.assertLess(tp.HOLD_DEADMAN, txstream.DEADMAN + 0.01)


class ScopeHelpers(unittest.TestCase):
    def test_memory_marks_in_window_only(self):
        st = [{"mhz": 145.5, "name": "S20"}, {"mhz": 150.0, "name": "far"}, {"mhz": "x"}]
        marks = sdr_panel.memory_marks(st, 145.5, 2_400_000)
        self.assertEqual([m[1] for m in marks], ["S20"])
        self.assertAlmostEqual(marks[0][0], 0.5)

    def test_snapshot_none_without_engine(self):
        self.assertIsNone(sdr_panel.scope_snapshot(None))

    def test_step(self):
        self.assertAlmostEqual(tp.ham_step("145.500", 12500, 1), 145.5125)


class PageLeaveUnkeys(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def build(self, call="M0ABC"):
        class Win:
            settings = {"tx_callsign": call}
            theme = "dark"
            pages = {}
        widget, activate, deactivate = tp.build_panel(Win())
        face = widget.ham_face
        face.key = tp.HamKey(stream=FakeStream(), devices=RADIO, busy=FREE)
        face.freq_edit.setText("145.5000")
        face.allow_sending.setChecked(True)
        return widget, face, activate, deactivate

    def test_allow_sending_blocks_key_and_disarms_on_leave(self):
        widget, face, _, deactivate = self.build()
        face.allow_sending.setChecked(False)
        self.assertFalse(face.ptt.isEnabled())
        face.press_key()
        self.assertFalse(face.key.down)
        face.allow_sending.setChecked(True)
        face.press_key()
        self.assertTrue(face.key.down)
        deactivate()
        self.assertFalse(face.allow_sending.isChecked())
        self.assertFalse(face.key.down)

    def test_page_leave_unkeys(self):
        widget, face, _, deactivate = self.build()
        face.press_key()
        self.assertTrue(face.key.down)
        deactivate()
        self.assertFalse(face.key.down)
        self.assertIn("left the page", face.key.stream.stops)

    def test_key_disabled_without_callsign(self):
        widget, face, _, _ = self.build(call="")
        face.refresh()
        self.assertFalse(face.ptt.isEnabled())
        face.press_key()
        self.assertFalse(face.key.down)

    def test_key_enabled_when_every_gate_passes(self):
        widget, face, _, _ = self.build()
        face.refresh()
        self.assertTrue(face.ptt.isEnabled())

    def test_heartbeat_with_button_not_held_unkeys(self):
        widget, face, _, _ = self.build()
        face.press_key()
        self.assertTrue(face.key.down)
        face.heartbeat()                        # the button is not physically down: the hold has ended
        self.assertFalse(face.key.down)

    def test_subpage_switch_unkeys_and_disarms(self):
        widget, face, activate, _ = self.build()
        activate()
        face.press_key()
        self.assertTrue(face.key.down)
        widget.setCurrentIndex(1)
        self.assertFalse(face.key.down)
        self.assertFalse(face.allow_sending.isChecked())

    def test_frequency_edit_unkeys(self):
        widget, face, _, _ = self.build()
        face.press_key()
        self.assertTrue(face.key.down)
        face.freq_edit.setText("145.5125")
        self.assertFalse(face.key.down)

    def test_retune_unkeys(self):
        widget, face, _, _ = self.build()
        face.press_key()
        self.assertTrue(face.key.down)
        face.mode_box.setCurrentIndex(1)
        self.assertFalse(face.key.down)


if __name__ == "__main__":
    unittest.main()
