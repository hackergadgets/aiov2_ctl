# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""The live push-to-talk key: that each modulator builds complex I/Q, that the band and tone gates refuse what
they must, and that a whole over - key-down, blocks, key-up - runs and ends cleanly against a stand-in radio
and a stand-in microphone. Nothing here touches a real radio.

These tests exist because txstream had none, which left the key, the dead-man and the time-out unchecked. The
radio is a pair of functions that keep every block; the microphone is a function returning audio.
"""
import threading
import time
import unittest

import numpy as np

from ops_agent import txstream, txguard
from ops_agent.txstream import Refused


def _mic(level=0.3):
    def mic():
        return level * np.sin(2 * np.pi * 1000 * np.arange(txstream.BLOCK) / txstream.MIC_RATE)
    return mic


def _fake_radio():
    """A stand-in radio: open returns a label, send keeps every block, close is a no-op."""
    sent = []
    funcs = {
        'open_radio': lambda mhz, gain, rate: 'FAKE-RADIO',
        'send': sent.append,
        'close_radio': lambda: None,
    }
    return sent, funcs


class ModulatorTests(unittest.TestCase):
    """Each modulator turns audio (or, for CW, a count) into complex64 samples."""

    def test_fm_mod_builds_complex64(self):
        iq = txstream.FmMod(txstream.RATE).feed(_mic()())
        self.assertEqual(iq.dtype, np.complex64)
        self.assertGreater(iq.size, 0)

    def test_fm_mod_with_a_ctcss_tone_builds_complex64(self):
        iq = txstream.FmMod(txstream.RATE, tone=88.5).feed(_mic()())
        self.assertEqual(iq.dtype, np.complex64)
        self.assertGreater(iq.size, 0)

    def test_ssb_usb_and_lsb_build_complex64(self):
        for usb in (True, False):
            iq = txstream.SsbMod(txstream.RATE, usb=usb).feed(_mic()())
            self.assertEqual(iq.dtype, np.complex64)
            self.assertGreater(iq.size, 0)

    def test_cw_mod_builds_complex64(self):
        cw = txstream.CwMod(txstream.RATE)
        cw.key(True)
        iq = cw.feed(int(txstream.RATE * txstream.BLOCK / txstream.MIC_RATE))
        self.assertEqual(iq.dtype, np.complex64)
        self.assertGreater(iq.size, 0)


class GateTests(unittest.TestCase):
    """The band, time-out, tone and callsign gates, before any radio is opened."""

    def test_amateur_band_above_the_lime_floor_passes(self):
        self.assertEqual(txstream.check_tx_band(145.5), 145.5)

    def test_protected_band_is_refused(self):
        for mhz in (147.0, 156.8):               # 2 m above the UK top; marine distress
            with self.assertRaises(Refused):
                txstream.check_tx_band(mhz)

    def test_hf_below_the_lime_floor_is_refused(self):
        with self.assertRaises(Refused):
            txstream.check_tx_band(14.1)         # 20 m: amateur, but below the 30 MHz TX floor

    def test_ism_centre_is_not_an_amateur_band(self):
        with self.assertRaises(Refused):
            txstream.check_tx_band(433.92)

    def test_nan_tone_is_refused(self):
        with self.assertRaises(Refused):
            txstream.check_tone(float('nan'))
        self.assertEqual(txstream.check_tone(0), 0.0)
        self.assertEqual(txstream.check_tone(None), 0.0)

    def test_ptt_secs_clamped_and_floored(self):
        self.assertEqual(txstream.check_ptt_secs(txstream.MAX_PTT_CEIL + 100), txstream.MAX_PTT_CEIL)
        with self.assertRaises(Refused):
            txstream.check_ptt_secs(0)

    def test_callsign_gate_refuses_when_none_is_configured(self):
        for empty in (None, '', '   '):
            with self.assertRaises(Refused):
                txstream.check_callsign(empty)

    def test_callsign_gate_accepts_a_valid_call_with_ssid(self):
        self.assertEqual(txstream.check_callsign('m0abc-7'), 'M0ABC-7')
        with self.assertRaises(Refused):
            txstream.check_callsign('M0ABC-16')


class KeyTests(unittest.TestCase):
    """A whole over against the stand-in radio: it keys up, sends blocks, and ends cleanly."""

    def setUp(self):
        txguard.release()

    def tearDown(self):
        txguard.release()

    def _wait_for(self, predicate, timeout=2.0):
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return True
            time.sleep(0.005)
        return False

    def test_start_refuses_an_unknown_mode(self):
        _sent, funcs = _fake_radio()
        s = txstream.Stream(mic=_mic(), **funcs)
        with self.assertRaises(Refused):
            s.start(145.5, mode='nosuch')

    def test_start_refuses_a_protected_band_before_opening_the_radio(self):
        opened = []
        _sent, funcs = _fake_radio()
        funcs['open_radio'] = lambda mhz, gain, rate: opened.append(mhz) or 'FAKE'
        s = txstream.Stream(mic=_mic(), **funcs)
        with self.assertRaises(Refused):
            s.start(156.8, callsign='M0ABC')
        self.assertEqual(opened, [])             # nothing was opened

    def test_ham_key_refuses_without_a_callsign_and_opens_nothing(self):
        opened = []
        _sent, funcs = _fake_radio()
        funcs['open_radio'] = lambda mhz, gain, rate: opened.append(mhz) or 'FAKE'
        s = txstream.Stream(mic=_mic(), **funcs)
        for call in (None, '', '   '):
            with self.assertRaises(Refused):
                s.start(145.5, mode='fm', max_ptt=5, callsign=call)
        self.assertEqual(opened, [])             # an amateur transmission needs a callsign: nothing opened
        self.assertFalse(txguard._busy[0])       # and the transmitter lock was never taken

    def test_the_lock_is_given_back_when_no_radio_can_be_opened(self):
        # The real path: no stand-in radio, so _open refuses. The lock is claimed before the open is tried, so
        # it must be released when the open fails, or every later transmit would be refused as "already running".
        s = txstream.Stream(mic=_mic())
        with self.assertRaises(Refused):
            s.start(145.5, mode='fm', max_ptt=5, callsign='M0ABC')
        self.assertFalse(txguard._busy[0])

    def test_key_down_sends_blocks_then_key_up_ends_the_over(self):
        sent, funcs = _fake_radio()
        s = txstream.Stream(mic=_mic(), **funcs)
        res = s.start(145.5, mode='fm', max_ptt=5, callsign='M0ABC')
        self.assertTrue(res['on'])
        self.assertEqual(res['radio'], 'FAKE-RADIO')
        th = s.thread
        self.assertTrue(self._wait_for(lambda: len(sent) > 0))
        self.assertEqual(sent[0].dtype, np.complex64)
        self.assertTrue(s.stop())
        th.join(timeout=2)
        self.assertFalse(th.is_alive())
        self.assertFalse(txguard._busy[0])        # the transmitter was given back
        last = s.state()['last']
        self.assertEqual(last['why'], 'key up')

    def test_two_keys_down_at_once_is_refused(self):
        _sent, funcs = _fake_radio()
        s = txstream.Stream(mic=_mic(), **funcs)
        s.start(145.5, mode='fm', max_ptt=5, callsign='M0ABC')
        try:
            with self.assertRaises(Refused):
                s.start(145.5, mode='fm', callsign='M0ABC')
        finally:
            s.stop()
            s.thread.join(timeout=2)

    def test_time_out_drops_the_carrier_on_its_own(self):
        # A real clock, no artificial advance: with no heartbeats sent, the 0.5 s time-out trips before the
        # 1.5 s dead-man does, so this isolates the time-out.
        sent, funcs = _fake_radio()
        s = txstream.Stream(mic=_mic(), **funcs)
        s.start(145.5, mode='fm', max_ptt=0.5, callsign='M0ABC')
        th = s.thread
        self.assertTrue(self._wait_for(lambda: len(sent) > 0))

        def beat_until_off():
            while s.state()['on']:
                s.beat()                          # keep the dead-man fed so the time-out is what trips
                time.sleep(0.05)
        beater = threading.Thread(target=beat_until_off, daemon=True)
        beater.start()
        self.assertTrue(self._wait_for(lambda: not s.state()['on'], timeout=3))
        beater.join(timeout=2)
        th.join(timeout=2)
        self.assertFalse(th.is_alive())
        self.assertFalse(txguard._busy[0])
        self.assertEqual(s.state()['last']['why'], 'time-out')

    def test_dead_man_ends_the_over_when_heartbeats_stop(self):
        sent, funcs = _fake_radio()
        clock = [1000.0]
        s = txstream.Stream(mic=_mic(), clock=lambda: clock[0], **funcs)
        s.start(145.5, mode='fm', max_ptt=60, callsign='M0ABC')
        th = s.thread
        self.assertTrue(self._wait_for(lambda: len(sent) > 0))
        clock[0] += txstream.DEADMAN + 5.0        # no heartbeat: the page is gone
        self.assertTrue(self._wait_for(lambda: not s.state()['on'], timeout=2))
        th.join(timeout=2)
        self.assertFalse(th.is_alive())
        self.assertFalse(txguard._busy[0])
        self.assertEqual(s.state()['last']['why'], 'lost the page')

    def test_cw_over_runs_without_a_microphone(self):
        sent, funcs = _fake_radio()
        s = txstream.Stream(mic=None, **funcs)    # CW keys from the card, not the mic
        s.start(145.5, mode='cw', max_ptt=5, callsign='M0ABC')
        self.assertTrue(self._wait_for(lambda: len(sent) > 0))
        self.assertEqual(sent[0].dtype, np.complex64)
        s.cw_key(False)
        s.stop()
        s.thread.join(timeout=2)
        self.assertFalse(txguard._busy[0])


if __name__ == '__main__':
    unittest.main()
