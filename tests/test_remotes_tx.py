# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Transmit builders for Security+ 1.0, KeeLoq, named-device remotes and the bounded OOK code sweep.

Pure logic only: frames are built and round-tripped through the remotes_rx decoders, every refusal is checked,
and the send paths are exercised only as dry runs (there is no transmit-capable radio in this kit). The real
txguard.send() hardware path is never reached here.
"""
import numpy as np
import pytest

from ops_agent import remotes_rx as rx
from ops_agent import remotes_tx as tx
from ops_agent import txguard


@pytest.fixture(autouse=True)
def _audit_to_tmp(tmp_path, monkeypatch):
    """Keep every dry-run audit line inside the test's own tmp dir."""
    monkeypatch.setattr(txguard, 'AUDIT', str(tmp_path / 'tx-audit.log'))
    txguard.release()                       # the lock is process-wide; never leave it taken between tests


# --------------------------------------------------------------------------- Security+ 1.0

class TestSecurityPlus:
    def test_counter_bumps_by_three(self):
        assert tx.bump(1000) == 1003

    def test_fixed_from_parts_round_trips_through_identity(self):
        fixed = tx.fixed_from(12345, button='left', id0=2, id1=1)
        idn = rx.identity(fixed)
        assert idn['remote_id'] == 12345
        assert idn['button'] == 'left'
        assert idn['id0'] == 2 and idn['id1'] == 1

    def test_id1_zero_is_refused(self):
        with pytest.raises(tx.Refused):
            tx.fixed_from(10, id1=0)

    def test_unknown_button_is_refused(self):
        with pytest.raises(tx.Refused):
            tx.fixed_from(10, button='sideways')

    def test_obfuscate_is_the_inverse_of_deobfuscate(self):
        f = [0, 1, 2] * 6 + [1, 2]
        r = [2, 1, 0] * 6 + [0, 1]
        air = tx.obfuscate(f, r)
        assert rx.deobfuscate(air, r) == f

    def test_interleave_decodes_back_to_the_same_remote(self):
        fixed = tx.fixed_from(777, button='right', id0=1, id1=2)
        counter = 4100                       # even, so the unsent lowest bit does not change it
        syms, first, second = tx.interleave(tx.trinary(fixed), counter)
        assert len(syms) == tx.SYMBOLS and len(first) == tx.HALF and len(second) == tx.HALF
        rec = rx.decode_symbols(syms)
        assert rx.from_trinary(rec['fixed']) == fixed
        assert rec['counter'] == rx.counter_from_air(tx.rolling_on_air(counter))
        assert rec['identity']['remote_id'] == 777
        assert rec['identity']['button'] == 'right'

    def test_levels_read_back_through_the_rx_level_decoder(self):
        fixed = tx.fixed_from(5000, button='middle')
        lv = tx.secplus_for_press(fixed, counter=1200, repeats=2)
        readings = rx.read_levels(lv)
        assert readings and readings[0]['identity']['remote_id'] == 5000

    def test_out_of_range_fixed_is_refused(self):
        with pytest.raises(tx.Refused):
            tx.secplus_for_press(tx.FIXED_MAX + 1, counter=0)

    def test_send_dry_run_logs_and_opens_no_radio(self):
        fixed = tx.fixed_from(321, button='left')
        r = tx.secplus_send(fixed, counter=99, mhz=315.0, repeats=2, dry_run=True)
        assert r['dry_run'] is True and r['sent'] is False
        assert r['target'] == '321'                       # defaults to the remote id: a single named target
        tail = txguard.audit_tail(1, path=txguard.AUDIT)
        assert tail and tail[0]['kind'] == 'remote:dry-run'


# --------------------------------------------------------------------------- KeeLoq

class TestKeeLoq:
    def test_frame_round_trips_through_read_keeloq(self):
        bits = tx.keeloq_frame(serial=0x0ABCDEF, button=0x2, hop=0x12345678, vlow=1, rpt=0)
        rd = rx.read_keeloq(bits)
        assert rd['serial'] == 0x0ABCDEF
        assert rd['button'] == 0x2
        assert rd['hop_hex'] == '%08X' % 0x12345678
        assert rd['battery_ok'] == 0                      # vlow set reads as battery not ok

    def test_button_to_air_is_the_inverse_of_air_to_button(self):
        for b in range(16):
            assert rx.air_to_button(tx.button_to_air(b)) == b

    def test_learn_nibble_is_all_four(self):
        rd = rx.read_keeloq(tx.keeloq_frame(1, tx.LEARN, 0))
        assert rd['learn'] == 1

    def test_serial_out_of_range_is_refused(self):
        with pytest.raises(tx.Refused):
            tx.keeloq_frame(serial=1 << tx.SERIAL_BITS, button=0, hop=0)

    def test_bad_te_is_refused(self):
        with pytest.raises(tx.Refused):
            tx.keeloq_pulses(tx.keeloq_frame(1, 1, 1), te=333)

    def test_pulses_count_matches_the_frame(self):
        bits = tx.keeloq_frame(1, 1, 1)
        pulses = tx.keeloq_pulses(bits)
        assert len(pulses) == (tx.PREAMBLE_TE - 1) + 1 + tx.KEELOQ_BITS

    def test_for_press_carries_the_reading(self):
        p = tx.keeloq_for_press(0x55, 0x4, 0xDEADBEEF)
        assert p['read']['serial'] == 0x55 and p['read']['button'] == 0x4

    def test_send_dry_run_aims_at_the_serial(self):
        r = tx.keeloq_send(0x55, 0x4, 0xDEADBEEF, mhz=433.92, repeats=2, dry_run=True)
        assert r['dry_run'] is True and r['target'] == '0000055'


# --------------------------------------------------------------------------- named-device frames

class TestBrands:
    def test_touchtunes_reproduces_the_published_worked_example(self):
        # PIN 000, On/Off -> ffff00 a2888a2 aaaa 8888aa2aa2220 (the source's published symbol string). The
        # published hex pads its final gap to a byte boundary with zeros; our symbols are that example exactly,
        # up to that padding, which carries no further carrier.
        syms = tx.tt_symbols(tx.TOUCHTUNES['onoff'], pin=0)
        published = bin(int('ffff00a2888a2aaaa8888aa2aa2220', 16))[2:]
        assert syms == published[:len(syms)]
        assert set(published[len(syms):]) <= {'0'}
        # the 32 payload bits decode to preamble 0x5D, PIN 0x00, command 0x78, command nibble-swapped 0x87
        assert tx.tt_bits(tx.TOUCHTUNES['onoff'], 0) == '01011101000000000111100010000111'

    def test_brands_listing_has_touchtunes(self):
        keys = [b['key'] for b in tx.brands()]
        assert 'touchtunes' in keys

    def test_unknown_brand_is_refused(self):
        with pytest.raises(tx.Unknown):
            tx.build('ferrari', 'start')

    def test_unknown_button_is_refused(self):
        with pytest.raises(tx.Unknown):
            tx.build('touchtunes', 'self_destruct')

    def test_pin_out_of_range_is_refused(self):
        with pytest.raises(tx.Unknown):
            tx.build('touchtunes', 'onoff', pin=999)

    def test_send_dry_run_aims_at_brand_and_button(self):
        r = tx.brand_send('touchtunes', 'onoff', dry_run=True)
        assert r['dry_run'] is True and r['target'] == 'TOUCHTUNES:ONOFF'   # txguard upper-cases the target
        assert abs(r['mhz'] - 433.92) < 0.01


# --------------------------------------------------------------------------- the bounded OOK code sweep

FLEX = {'m': 'OOK_PWM', 's': 250, 'l': 500, 'g': 5000}
BASE = '1' * 8 + '0' * 4                     # a 12-bit frame; the low 4 bits are the swept field


class TestSweep:
    def test_plan_counts_the_codes_and_is_shown_first(self):
        p = tx.sweep_plan(BASE, lo=8, hi=12, flex=FLEX, mhz=433.92, target='gate-1')
        assert p['codes'] == 16 and p['width'] == 4
        assert p['runs'] and p['runs'][-1][1] == 16
        assert 'values' in p['words']

    def test_field_wider_than_the_cap_is_refused(self):
        wide = '0' * 16
        with pytest.raises(tx.Refused):
            tx.sweep_plan(wide, lo=0, hi=16, flex=FLEX, mhz=433.92, target='gate-1')

    def test_broadcast_target_is_refused_before_a_plan_is_shown(self):
        with pytest.raises(txguard.Refused):
            tx.sweep_plan(BASE, lo=8, hi=12, flex=FLEX, mhz=433.92, target='ALL')

    def test_bad_band_is_refused(self):
        with pytest.raises(txguard.Refused):
            tx.sweep_plan(BASE, lo=8, hi=12, flex=FLEX, mhz=121.5, target='gate-1')

    def test_code_bits_holds_the_rest_still(self):
        assert tx.code_bits(BASE, 8, 12, 0b1010) == '1' * 8 + '1010'

    def test_run_samples_cover_every_code_in_the_run(self):
        p = tx.sweep_plan(BASE, lo=8, hi=12, flex=FLEX, mhz=433.92, target='gate-1', per_code=2)
        samples, nxt, secs = tx.sweep_run_samples(p, p['runs'][0][0])
        assert isinstance(samples, np.ndarray) and len(samples) > 0
        assert nxt == p['runs'][0][1] and secs <= tx.RUN_SECS + 0.5

    def test_go_before_show_is_refused(self):
        s = tx.Sweep()
        with pytest.raises(tx.Refused):
            s.go('no-such-plan')

    def test_show_then_go_dry_run_advances_and_logs(self):
        s = tx.Sweep()
        state = s.show(BASE, lo=8, hi=12, flex=FLEX, mhz=433.92, target='gate-1', per_code=2)
        assert state['id']
        out = s.go(state['id'], dry_run=True)
        assert out['dry_run'] is True
        assert out['state']['at'] == out['last'] + 1       # the place moved past this run
        tail = txguard.audit_tail(1, path=txguard.AUDIT)
        assert tail and tail[0]['kind'] == 'brute:dry-run' and tail[0]['target'] == 'GATE-1'

    def test_stale_plan_is_refused(self):
        clock = [0.0]
        s = tx.Sweep(clock=lambda: clock[0])
        state = s.show(BASE, lo=8, hi=12, flex=FLEX, mhz=433.92, target='gate-1')
        clock[0] = tx.PLAN_LIFE + 1
        with pytest.raises(tx.Refused):
            s.go(state['id'], dry_run=True)

    def test_stop_throws_the_plan_away(self):
        s = tx.Sweep()
        state = s.show(BASE, lo=8, hi=12, flex=FLEX, mhz=433.92, target='gate-1')
        assert s.stop() in (True, False)
        assert s.state()['id'] == ''
