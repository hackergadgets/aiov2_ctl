# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""The transmit-mode framers: that each mode builds complex I/Q, that the samples are bounded, and that every
build goes through the one gated path in txguard (so a protected band is refused, a ham band with no callsign
is refused, and a dry run touches no radio and no file).

There is no transmit-capable radio in this kit, so nothing here goes on the air: the builders return samples,
and the gate is exercised with dry_run and the individual gate functions. These tests exist because txmodes
had none, which let a modulator break through unseen.
"""
import os
import tempfile
import unittest

import numpy as np

from ops_agent import txmodes, txguard
from ops_agent.txguard import Refused

RATE = 200000               # a modest SDR rate: keeps the built arrays small and fast to check


def _bounded(arr):
    """A built transmission must be complex64, non-empty, and inside txguard's sample and byte caps."""
    return (arr.dtype == np.complex64 and arr.size > 0
            and arr.size <= txguard.MAX_SAMPLES
            and arr.size * txguard.BYTES_PER_SAMPLE <= txguard.MAX_BYTES)


class BuildTests(unittest.TestCase):
    """Each mode builds complex64 I/Q of a sane, bounded length."""

    def test_aprs_iq_builds_complex_iq(self):
        iq = txmodes.aprs_iq('M0ABC', 'M0XYZ', 'hello', rate=RATE)
        self.assertTrue(_bounded(iq))

    def test_aprs_audio_is_real_float_before_modulation(self):
        audio = txmodes.aprs_audio('M0ABC', 'M0XYZ', 'hello')
        self.assertEqual(audio.dtype, np.float32)
        self.assertGreater(audio.size, 0)

    def test_aprs_position_report_has_the_specified_shape(self):
        rep = txmodes.aprs_position(53.38, -1.47, '/>', 'on the move')
        self.assertTrue(rep.startswith('!'))
        self.assertIn('N', rep)
        self.assertIn('W', rep)

    def test_rtty_iq_builds_complex_iq(self):
        iq = txmodes.rtty_iq('CQ TEST', rate=RATE)
        self.assertTrue(_bounded(iq))

    def test_sstv_iq_builds_complex_iq_for_a_valid_mode(self):
        iq = txmodes.sstv_iq('martin1', 'HI', rate=48000)
        self.assertTrue(_bounded(iq))

    def test_sstv_iq_refuses_an_unknown_mode(self):
        with self.assertRaises(txmodes.Refused):
            txmodes.sstv_iq('nosuchmode', 'HI', rate=48000)

    def test_voice_iq_builds_complex_iq(self):
        audio = 0.5 * np.sin(2 * np.pi * 1000 * np.arange(4800) / 48000.0)
        iq = txmodes.voice_iq(audio, 48000, out_rate=RATE)
        self.assertTrue(_bounded(iq))

    def test_voice_iq_with_a_ctcss_tone_still_builds(self):
        audio = 0.5 * np.sin(2 * np.pi * 1000 * np.arange(4800) / 48000.0)
        iq = txmodes.voice_iq(audio, 48000, ctcss_hz=88.5, out_rate=RATE)
        self.assertTrue(_bounded(iq))

    def test_empty_voice_audio_is_refused(self):
        with self.assertRaises(txmodes.Refused):
            txmodes.voice_iq(np.zeros(0), 48000, out_rate=RATE)

    def test_tone_builder_paint_iq_builds_complex_iq(self):
        rows = txmodes.rows_for('HI')
        iq = txmodes.paint_iq(rows, rate=RATE)
        self.assertTrue(_bounded(iq))

    def test_paint_text_iq_builds_complex_iq(self):
        iq = txmodes.paint_text_iq('HI', rate=RATE)
        self.assertTrue(_bounded(iq))

    def test_paint_refuses_an_undrawable_string(self):
        with self.assertRaises(txmodes.Refused):
            txmodes.rows_for('☃')               # a snowman: nothing the font can draw


class RoutesThroughGuardTests(unittest.TestCase):
    """Every mode turns audio or bits into I/Q through txguard's shared modulators, so there is one place the
    sample cap lives and one gated path to the radio. Spy on those modulators to prove each build uses them."""

    def _spy(self, name):
        calls = []
        real = getattr(txguard, name)

        def wrapper(*a, **k):
            calls.append(True)
            return real(*a, **k)
        return calls, real, wrapper

    def test_aprs_voice_and_sstv_go_through_fm_iq(self):
        calls, real, wrapper = self._spy('fm_iq')
        txguard.fm_iq = wrapper
        try:
            txmodes.aprs_iq('M0ABC', 'M0XYZ', 'hi', rate=RATE)
            txmodes.voice_iq(0.5 * np.sin(np.arange(4800) / 10.0), 48000, out_rate=RATE)
            txmodes.sstv_iq('martin1', 'HI', rate=48000)
        finally:
            txguard.fm_iq = real
        self.assertEqual(len(calls), 3)

    def test_rtty_iq_keeps_the_fractional_stop_bit(self):
        # A bit-string FSK synthesis truncated 1.5 stop bits to 1; keying in samples must not. With one character
        # (one start + five data + the stop) the difference between a 1.5-bit and a 1.0-bit stop is exactly half
        # a bit, so the 1.5-bit frame is longer by round(0.5 * samples-per-bit).
        spb = RATE / float(txmodes.RTTY_BAUD)
        short = txmodes.rtty_iq('A', rate=RATE, idle=0, stop_bits=1.0)
        longer = txmodes.rtty_iq('A', rate=RATE, idle=0, stop_bits=1.5)
        self.assertEqual(longer.size - short.size, round(1.5 * spb) - round(1.0 * spb))
        self.assertTrue(_bounded(longer))

    def test_rtty_iq_is_capped_before_allocation(self):
        with self.assertRaises(txguard.Refused):
            txmodes.rtty_iq('A', rate=txguard.MAX_SAMPLES + 10 ** 7, baud=1.0)

    def test_paint_goes_through_the_sample_cap(self):
        calls, real, wrapper = self._spy('check_size')
        txguard.check_size = wrapper
        try:
            txmodes.paint_text_iq('HI', rate=RATE)
        finally:
            txguard.check_size = real
        self.assertGreaterEqual(len(calls), 1)


class GateRefusalTests(unittest.TestCase):
    """The built samples, handed to txguard.send, are refused on a protected band and on a ham band with no
    callsign, and a dry run neither claims the lock nor writes the real audit log."""

    def setUp(self):
        txguard.release()

    def tearDown(self):
        txguard.release()

    def _iq(self):
        return txmodes.aprs_iq('M0ABC', 'M0XYZ', 'hi', rate=RATE)

    def test_protected_band_is_refused(self):
        for mhz in (147.0, 156.8):               # 2 m above the UK top; marine distress
            with self.assertRaises(Refused):
                txguard.send(self._iq(), mhz, rate=RATE, target='M0XYZ', callsign='M0ABC', dry_run=True)

    def test_ham_band_without_a_callsign_is_refused(self):
        with self.assertRaises(Refused):
            txguard.send(self._iq(), txmodes.APRS_MHZ, rate=RATE, target='M0XYZ', dry_run=True)

    def test_dry_run_makes_no_io_and_does_not_claim(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'tx-audit.log')
            old = txguard.AUDIT
            txguard.AUDIT = path
            try:
                res = txguard.send(self._iq(), txmodes.APRS_MHZ, rate=RATE, target='M0XYZ',
                                   callsign='M0ABC', dry_run=True)
            finally:
                txguard.AUDIT = old
            self.assertFalse(res['sent'])
            self.assertTrue(res['dry_run'])
            self.assertTrue(txguard.claim())          # the lock was never taken
            tail = txguard.audit_tail(5, path=path)
            self.assertEqual(len(tail), 1)
            self.assertTrue(tail[0]['kind'].endswith(':dry-run'))


if __name__ == '__main__':
    unittest.main()
