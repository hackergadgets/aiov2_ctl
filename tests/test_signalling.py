# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""signalling: the pure decoders tested in full (selcall symbol rules, the POCSAG BCH, the two-tone measurer,
the whole MDC-1200 closed loop with error correction), and every transmit path proved to route through
ops_agent.txguard.send (the band guard, the caps, the single-target and broadcast refusal, the callsign gate
for amateur frequencies, the dry run making no IO). There is no transmit capable radio in this kit, so the
sends use dry_run and the hardware path is never exercised.

Any alert-frame generation is marked and stays inside a test: nothing here builds SAME/EAS or a 406 MHz EPIRB;
those remain decode-or-receive only in the module."""
import os
import tempfile
import unittest

from ops_agent import signalling as sig
from ops_agent import txguard
from ops_agent.txguard import Refused

try:
    import numpy as np
except ImportError:                     # the module refuses without numpy; the suite needs it to build samples
    np = None


# ---------------------------------------------------------------------------------------------------------
class SelcallSymbolTests(unittest.TestCase):
    def test_repeated_digit_becomes_the_repeat_tone(self):
        # 111 goes out as 1, repeat, 1 - never two identical tones in a row
        self.assertEqual(sig.selcall_symbols('ZVEI1', '111'), '1E1')
        self.assertEqual(sig.selcall_symbols('CCIR', '1234'), '1234')

    def test_the_rule_is_about_the_last_symbol_actually_sent(self):
        self.assertEqual(sig.selcall_symbols('ZVEI1', '1111'), '1E1E')

    def test_unknown_family_and_pzvei_are_refused(self):
        with self.assertRaises(Refused):
            sig.selcall_symbols('NOPE', '12')
        with self.assertRaises(Refused):
            sig.selcall_symbols('PZVEI', '12')

    def test_bad_symbol_and_empty_and_too_long_are_refused(self):
        with self.assertRaises(Refused):
            sig.selcall_symbols('ZVEI1', 'XYZ')
        with self.assertRaises(Refused):
            sig.selcall_symbols('ZVEI1', '')
        with self.assertRaises(Refused):
            sig.selcall_symbols('ZVEI1', '1' * (sig.MAX_DIGITS + 1))

    def test_families_lists_every_shipped_mode(self):
        keys = {f['key'] for f in sig.families()}
        self.assertTrue({'ZVEI1', 'CCIR', 'EIA', 'DTMF', 'POCSAG1200'} <= keys)
        self.assertNotIn('PZVEI', keys)


# ---------------------------------------------------------------------------------------------------------
class PocsagBchTests(unittest.TestCase):
    def test_sync_word_re_encodes_to_itself(self):
        # the cheap check from the standard: the sync codeword's payload re-encodes to the sync codeword
        self.assertEqual(sig.bch(sig.SYNC_WORD >> 11), sig.SYNC_WORD)

    def test_address_frame_and_function_bounds(self):
        with self.assertRaises(Refused):
            sig.addr_word(sig.RIC_MAX + 1)
        with self.assertRaises(Refused):
            sig.addr_word(10, func=4)

    def test_message_either_text_or_digits_not_both(self):
        with self.assertRaises(Refused):
            sig.pocsag_bits(100, text='HI', digits='123')

    def test_text_is_seven_bit(self):
        with self.assertRaises(Refused):
            sig.alpha_bits('é')

    def test_bitstream_starts_with_the_preamble_and_a_sync_word(self):
        bits = sig.pocsag_bits(100, text='A')
        self.assertEqual(bits[:4], [1, 0, 1, 0])
        self.assertGreaterEqual(len(bits), sig.PREAMBLE_BITS)
        # a sync codeword lands on a 32-bit boundary after the preamble
        off = sig.PREAMBLE_BITS
        word = sum(bits[off + i] << (31 - i) for i in range(32))
        self.assertEqual(word, sig.SYNC_WORD)


# ---------------------------------------------------------------------------------------------------------
@unittest.skipIf(np is None, 'numpy required')
class TwoToneTests(unittest.TestCase):
    def _tone(self, hz, secs, rate):
        t = np.arange(int(secs * rate)) / float(rate)
        return 0.9 * np.sin(2 * np.pi * hz * t)

    def test_a_pair_is_measured(self):
        rate = sig.AUDIO_RATE
        sil = np.zeros(int(0.1 * rate))
        audio = np.concatenate([sil, self._tone(1000.0, 1.0, rate), self._tone(1800.0, 3.0, rate), sil])
        pages = sig.two_tone_in(audio.astype(np.float32), rate)
        pair = [p for p in pages if p['kind'] == 'pair']
        self.assertEqual(len(pair), 1)
        self.assertAlmostEqual(pair[0]['a_hz'], 1000.0, delta=20.0)
        self.assertAlmostEqual(pair[0]['b_hz'], 1800.0, delta=20.0)

    def test_a_lone_long_tone_is_reported_as_an_all_call(self):
        rate = sig.AUDIO_RATE
        audio = np.concatenate([np.zeros(int(0.1 * rate)), self._tone(1200.0, 4.0, rate)])
        pages = sig.two_tone_in(audio.astype(np.float32), rate)
        longs = [p for p in pages if p['kind'] == 'long']
        self.assertEqual(len(longs), 1)
        self.assertIn('all-call', sig.two_tone_words(longs[0]))

    def test_silence_has_no_tones(self):
        self.assertEqual(sig.tone_runs(np.zeros(sig.AUDIO_RATE, dtype=np.float32), sig.AUDIO_RATE), [])


# ---------------------------------------------------------------------------------------------------------
@unittest.skipIf(np is None, 'numpy required')
class MdcClosedLoopTests(unittest.TestCase):
    def test_self_check_reads_every_frame_and_corrects_errors(self):
        # the whole account: build, modulate, demodulate, decode, with up to 10 bits deliberately broken
        cases = sig.mdc_self_check()
        for name, ok, _ in cases:
            self.assertTrue(ok, 'MDC self-check failed for %s' % name)

    def test_round_trip_recovers_unit_op_and_arg(self):
        bits = sig.mdc_frame_bits(0x23, 0x45, 4321)
        audio = sig.mdc_audio(bits)
        got = sig.mdc_read_frames(audio, sig.MDC_AUDIO_RATE)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]['unit'], 4321)
        self.assertEqual(got[0]['op'], 0x23)
        self.assertEqual(got[0]['arg'], 0x45)
        self.assertFalse(got[0]['double'])

    def test_double_packet_carries_the_extra_bytes(self):
        bits = sig.mdc_frame_bits(0x01, 0x80, 7, extra=(9, 8, 7, 6))
        got = sig.mdc_read_frames(sig.mdc_audio(bits), sig.MDC_AUDIO_RATE)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0]['double'])
        self.assertEqual(tuple(got[0]['extra']), (9, 8, 7, 6))

    def test_describe_names_the_unit(self):
        got = sig.mdc_read_frames(sig.mdc_audio(sig.mdc_for_unit(1234)), sig.MDC_AUDIO_RATE)
        self.assertIn('unit 1234', sig.mdc_describe(got[0]))

    def test_frame_building_refuses_bad_values(self):
        with self.assertRaises(Refused):
            sig.mdc_check_unit(70000)
        with self.assertRaises(Refused):
            sig.mdc_block((1, 2, 3))                      # a block is four bytes
        with self.assertRaises(Refused):
            sig.mdc_frame_bits(0x01, 0x80, 1, preamble=sig.MDC_MAX_PREAMBLE + 1)


# ---------------------------------------------------------------------------------------------------------
@unittest.skipIf(np is None, 'numpy required')
class GatedTransmitTests(unittest.TestCase):
    """Every send routes through txguard.send: it is the band guard, the caps, the single-target and
    broadcast refusal, the callsign gate and the audit log. These use dry_run so no radio is opened."""

    def setUp(self):
        self._audit = tempfile.mkdtemp(prefix='ops-sig-test-')
        self._old = txguard.AUDIT
        txguard.AUDIT = os.path.join(self._audit, 'tx-audit.log')

    def tearDown(self):
        txguard.AUDIT = self._old
        import shutil
        shutil.rmtree(self._audit, ignore_errors=True)

    def test_pocsag_send_passes_in_dry_run(self):
        # 433.92 is an ISM centre but also overlaps the 70 cm amateur band, so the callsign gate applies: a
        # coaster system there still needs a licensed callsign, which is the gating, not a loosening of it
        r = sig.pocsag_send(123456, text='HI', mhz=433.92, callsign='M0ABC', dry_run=True)
        self.assertTrue(r['dry_run'])
        self.assertFalse(r['sent'])
        self.assertEqual(r['target'], '123456')
        self.assertEqual(r['mhz'], 433.92)

    def test_dry_run_still_refuses_a_protected_band_before_any_radio(self):
        with self.assertRaises(Refused):
            sig.pocsag_send(100, text='HI', mhz=156.8, dry_run=True)     # marine: outside the guard

    def test_selcall_on_an_amateur_band_needs_a_callsign(self):
        with self.assertRaises(Refused):
            sig.selcall_send('ZVEI1', '12345', mhz=145.5, dry_run=True)  # 2 m, ham, no callsign
        r = sig.selcall_send('ZVEI1', '12345', mhz=145.5, callsign='M0ABC', dry_run=True)
        self.assertTrue(r['dry_run'])
        self.assertEqual(r['callsign'], 'M0ABC')

    def test_mdc_send_targets_the_unit_and_logs(self):
        r = sig.mdc_send(4321, mhz=433.92, callsign='M0ABC', dry_run=True)
        self.assertEqual(r['target'], '4321')
        self.assertTrue(r['dry_run'])
        tail = txguard.audit_tail(5)
        self.assertTrue(any('mdc' in t.get('kind', '') for t in tail))

    def test_a_broadcast_target_is_refused(self):
        # DTMF keys can spell a broadcast word; the guard refuses it before any radio
        with self.assertRaises(Refused):
            sig.dtmf_send('ALL', mhz=433.92, callsign='M0ABC', dry_run=True)

    def test_oversized_synthesis_is_refused_by_the_cap(self):
        # a huge preamble would blow the sample cap; check_size refuses before a radio is opened
        with self.assertRaises(Refused):
            sig._fsk_iq('1' * 10, baud=1, dev_hz=100.0, rate=txguard.MAX_SAMPLES + 10 ** 7)


# ---------------------------------------------------------------------------------------------------------
class MicReaderTests(unittest.TestCase):
    def test_command_is_overridable_by_env(self):
        old = os.environ.get('DIGI_HAM_MIC')
        os.environ['DIGI_HAM_MIC'] = 'echo hello'
        try:
            self.assertEqual(sig.ham_mic_cmd(), ['echo', 'hello'])
        finally:
            if old is None:
                os.environ.pop('DIGI_HAM_MIC', None)
            else:
                os.environ['DIGI_HAM_MIC'] = old

    @unittest.skipIf(np is None, 'numpy required')
    def test_reads_a_known_tone_from_a_mock_capture(self):
        # a capture command that emits raw 16-bit samples, so the mic is exercised without hardware
        n = 480
        path = os.path.join(tempfile.mkdtemp(prefix='ops-mic-'), 'tone.raw')
        data = (np.sin(2 * np.pi * 1000.0 * np.arange(n) / sig.MIC_RATE) * 20000).astype('<i2')
        data.tofile(path)
        r = sig.MicReader(cmd=['cat', path])
        self.assertTrue(r.start())
        block = r.read(n)
        r.stop()
        self.assertIsNotNone(block)
        self.assertEqual(len(block), n)
        self.assertLessEqual(float(np.max(np.abs(block))), 1.0)


if __name__ == '__main__':
    unittest.main()
