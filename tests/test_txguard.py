# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Every gate on the one transmit path: the band typo guard, the caps, the lock, the callsign gate, the
single-target and broadcast-refusal checks, the audit log, refuse-before-radio and the dry run making no IO.

There is no transmit capable radio in this kit, so the hardware send() path is never exercised: the tests use
dry_run and the individual gate functions, and assert that nothing reaches a radio."""
import os
import tempfile
import threading
import unittest

from ops_agent import txguard
from ops_agent.txguard import Refused


class BandGuardTests(unittest.TestCase):
    def test_ism_centres_pass(self):
        for mhz in txguard.BANDS:
            self.assertEqual(txguard.check_band(mhz), float(mhz))

    def test_uk_amateur_allocations_pass(self):
        self.assertEqual(txguard.check_band(txguard.APRS_MHZ), 144.800)   # UK APRS, in the 2 m band
        self.assertEqual(txguard.check_band(70.3), 70.3)                  # 4 m: a UK band, not in the US plan

    def test_us_only_frequencies_outside_the_uk_table_are_refused(self):
        self.assertEqual(txguard.APRS_MHZ, 144.800)                       # not the US 144.390
        with self.assertRaises(Refused):
            txguard.check_band(147.0)                                     # 2 m above the UK top of 146.0

    def test_protected_bands_are_refused(self):
        for mhz in (121.5, 156.8, 155.0, 1090.0, 43.392):
            with self.assertRaises(Refused):
                txguard.check_band(mhz)

    def test_rubbish_frequency_is_refused(self):
        with self.assertRaises(Refused):
            txguard.check_band('not a number')

    def test_edges_outside_the_band_are_refused(self):
        txguard.check_edges(433.92, below_hz=100000, above_hz=100000)     # well inside
        with self.assertRaises(Refused):
            txguard.check_edges(433.92, above_hz=2000000)                 # reaches past the slack


class CapTests(unittest.TestCase):
    def test_nothing_to_send_is_refused(self):
        with self.assertRaises(Refused):
            txguard.check_size(0)

    def test_too_many_samples_is_refused(self):
        with self.assertRaises(Refused):
            txguard.check_size(txguard.MAX_SAMPLES + 1)

    def test_byte_cap_catches_what_the_sample_cap_misses(self):
        # A count under MAX_SAMPLES whose bytes exceed MAX_BYTES must still be refused.
        n = txguard.MAX_BYTES // txguard.BYTES_PER_SAMPLE + 1
        self.assertLessEqual(n, txguard.MAX_SAMPLES)
        with self.assertRaises(Refused):
            txguard.check_size(n)

    def test_secs_cap_clamps_to_hard_max(self):
        self.assertEqual(txguard.check_secs(txguard.HARD_MAX_SECS + 100), txguard.HARD_MAX_SECS)
        with self.assertRaises(Refused):
            txguard.check_secs(0)
        with self.assertRaises(Refused):
            txguard.check_secs(float('nan'))

    def test_repeats_clamp_and_floor(self):
        self.assertEqual(txguard.check_repeats(txguard.MAX_REPEATS + 5), txguard.MAX_REPEATS)
        with self.assertRaises(Refused):
            txguard.check_repeats(0)

    def test_gain_default_and_bounds(self):
        self.assertEqual(txguard.check_gain(None), txguard.DEFAULT_GAIN_DB)
        self.assertEqual(txguard.check_gain(10), 10.0)
        with self.assertRaises(Refused):
            txguard.check_gain(txguard.MAX_GAIN_DB + 1)


class CallsignGateTests(unittest.TestCase):
    def test_refusal_when_no_callsign(self):
        for empty in (None, '', '   '):
            with self.assertRaises(Refused):
                txguard.check_callsign(empty)

    def test_valid_callsign_passes_and_is_upper_cased(self):
        self.assertEqual(txguard.check_callsign('m0abc'), 'M0ABC')

    def test_ssid_is_allowed_and_bounded(self):
        self.assertEqual(txguard.check_callsign('M0ABC-7'), 'M0ABC-7')
        with self.assertRaises(Refused):
            txguard.check_callsign('M0ABC-16')

    def test_malformed_callsign_is_refused(self):
        with self.assertRaises(Refused):
            txguard.check_callsign('TOOLONGCALL')


class TargetGateTests(unittest.TestCase):
    def test_single_target_passes(self):
        self.assertEqual(txguard.check_target('M0ABC'), 'M0ABC')
        self.assertEqual(txguard.check_target('aa:bb:cc:dd:ee:ff'), 'AA:BB:CC:DD:EE:FF')

    def test_no_target_is_refused(self):
        with self.assertRaises(Refused):
            txguard.check_target(None)

    def test_broadcast_names_are_refused(self):
        for bc in ('ALL', 'QST', 'CQ', 'BEACON', 'BROADCAST', 'ff:ff:ff:ff:ff:ff'):
            with self.assertRaises(Refused):
                txguard.check_target(bc)

    def test_wildcard_is_refused(self):
        with self.assertRaises(Refused):
            txguard.check_target('M0*')

    def test_broadcast_allowed_only_when_explicitly_permitted(self):
        self.assertEqual(txguard.check_target('ALL', allow_broadcast=True), 'ALL')


class LockTests(unittest.TestCase):
    def setUp(self):
        txguard.release()

    def tearDown(self):
        txguard.release()

    def test_one_transmission_at_a_time(self):
        self.assertTrue(txguard.claim())
        self.assertFalse(txguard.claim())
        txguard.release()
        self.assertTrue(txguard.claim())

    def test_concurrent_claims_only_one_wins(self):
        txguard.release()
        wins = []
        lock = threading.Lock()

        def grab():
            if txguard.claim():
                with lock:
                    wins.append(1)
        threads = [threading.Thread(target=grab) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(wins), 1)


class AuditTests(unittest.TestCase):
    def test_log_and_tail_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'sub', 'tx-audit.log')
            txguard.log('replay', 433.92, 'a frame', 0.1, 3, 'M0ABC', None, path=path)
            txguard.log('aprs', 144.8, 'a packet', 0.2, 1, 'M0XYZ', 'M0ME', path=path)
            tail = txguard.audit_tail(5, path=path)
            self.assertEqual(len(tail), 2)
            self.assertEqual(tail[-1]['kind'], 'aprs')
            self.assertEqual(tail[-1]['callsign'], 'M0ME')
            self.assertEqual(tail[0]['target'], 'M0ABC')

    def test_tail_of_missing_file_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(txguard.audit_tail(5, path=os.path.join(d, 'none.log')), [])


class SendGateTests(unittest.TestCase):
    """send() runs every gate before it ever looks for a radio, and a dry run does no IO."""

    def setUp(self):
        txguard.release()

    def tearDown(self):
        txguard.release()

    def _samples(self, n=1000):
        import numpy as np
        return np.zeros(n, dtype=np.complex64)

    def test_dry_run_makes_no_io_and_does_not_claim(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'tx-audit.log')
            # Point the audit at the temp file so the dry run's log line lands there, not the real log.
            old = txguard.AUDIT
            txguard.AUDIT = path
            try:
                res = txguard.send(self._samples(), 433.92, target='M0ABC', dry_run=True)
            finally:
                txguard.AUDIT = old
            self.assertFalse(res['sent'])
            self.assertTrue(res['dry_run'])
            # The lock was never taken, and no radio was opened.
            self.assertTrue(txguard.claim())
            # The intent was logged but nothing transmitted.
            tail = txguard.audit_tail(5, path=path)
            self.assertEqual(len(tail), 1)
            self.assertTrue(tail[0]['kind'].endswith(':dry-run'))

    def test_refusal_on_bad_band_before_any_radio(self):
        with self.assertRaises(Refused):
            txguard.send(self._samples(), 147.0, target='M0ABC', dry_run=True)

    def test_ham_frequency_refuses_without_callsign(self):
        with self.assertRaises(Refused):
            txguard.send(self._samples(), txguard.APRS_MHZ, target='M0ABC', dry_run=True)

    def test_ham_frequency_passes_with_callsign(self):
        res = txguard.send(self._samples(), txguard.APRS_MHZ, target='M0XYZ', callsign='M0ABC', dry_run=True)
        self.assertEqual(res['callsign'], 'M0ABC')

    def test_broadcast_target_is_refused(self):
        with self.assertRaises(Refused):
            txguard.send(self._samples(), 433.92, target='ALL', dry_run=True)

    def test_missing_target_is_refused(self):
        with self.assertRaises(Refused):
            txguard.send(self._samples(), 433.92, dry_run=True)

    def test_too_long_a_run_is_refused(self):
        rate = 1000
        n = int((txguard.HARD_MAX_SECS + 1) * rate)
        with self.assertRaises(Refused):
            txguard.send(self._samples(n), 433.92, rate=rate, target='M0ABC', dry_run=True)

    def test_dry_run_while_busy_still_validates_without_the_lock(self):
        # A dry run neither needs nor takes the lock, so it works even mid transmission.
        self.assertTrue(txguard.claim())
        try:
            res = txguard.send(self._samples(), 433.92, target='M0ABC', dry_run=True)
            self.assertTrue(res['dry_run'])
        finally:
            txguard.release()

    def test_ham_false_cannot_suppress_the_callsign_on_a_ham_frequency(self):
        # A caller must not be able to turn the callsign gate off by claiming the transmission is not ham: the
        # requirement is derived from the real frequency.
        with self.assertRaises(Refused):
            txguard.send(self._samples(), txguard.APRS_MHZ, target='M0XYZ', ham=False, dry_run=True)

    def test_broadcast_cannot_be_overridden_on_a_ham_frequency(self):
        with self.assertRaises(Refused):
            txguard.send(self._samples(), txguard.APRS_MHZ, target='ALL', callsign='M0ABC',
                         allow_broadcast=True, dry_run=True)

    def test_broadcast_exception_is_allowed_only_off_the_amateur_bands(self):
        from ops_agent import rdstx
        res = txguard.send(self._samples(), 98.1, target='BROADCAST', band_ok=rdstx.check_fm_band,
                           allow_broadcast=True, dry_run=True)
        self.assertEqual(res['target'], 'BROADCAST')
        self.assertIsNone(res['callsign'])

    def test_a_non_finite_sample_rate_is_refused(self):
        for rate in (0, -1, float('nan'), float('inf')):
            with self.assertRaises(Refused):
                txguard.send(self._samples(), 433.92, rate=rate, target='M0ABC', dry_run=True)

    def test_non_finite_samples_are_refused_before_a_radio(self):
        import numpy as np
        bad = np.zeros(1000, dtype=np.complex64)
        bad[7] = np.nan
        with self.assertRaises(Refused):
            txguard.send(bad, 433.92, target='M0ABC', dry_run=True)

    def test_dry_run_never_discovers_devices(self):
        # A dry run must return before any device discovery, so it cannot instantiate a real radio just to list
        # it. If tx_devices is ever called on the dry-run path this blows up.
        def boom():
            raise AssertionError('tx_devices must not be called on a dry run')
        old = txguard.tx_devices
        txguard.tx_devices = boom
        try:
            res = txguard.send(self._samples(), 433.92, target='M0ABC', dry_run=True)
            self.assertTrue(res['dry_run'])
        finally:
            txguard.tx_devices = old


if __name__ == '__main__':
    unittest.main()
