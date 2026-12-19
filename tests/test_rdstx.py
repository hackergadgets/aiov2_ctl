# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Tests for ops_agent.rdstx: the RDS group encoder and its FM multiplex, routed through txguard.

The core assertions are on the GROUP BYTES: that groups_for builds the right information words, that each 26-bit
block carries the right checkword and offset word, and that group_bytes packs them MSB-first without padding. The
expected values are fixed constants computed from IEC 62106, so the test does not depend on the encoder it checks.
The remaining tests pin the safety gating carried over from Spectral: the FM-only band gate, the 10 dB gain
ceiling, refuse-before-radio through txguard, the single (non-broadcast) target, and the dry run.
"""
import numpy as np
import pytest

from ops_agent import rdstx
from ops_agent import rds
from ops_agent import txguard


# --------------------------------------------------------------------------- the group bytes
def test_text_bytes_ascii_high_and_unknown():
    assert rdstx.text_bytes('AB') == [0x41, 0x42]
    # the high set maps to 0x80 + index; anything outside both sets becomes a space
    assert rdstx.text_bytes('á') == [0x80 + rds.HIGH_CHARS.index('á')]
    assert rdstx.text_bytes('❤') == [0x20]
    assert rdstx.text_bytes(None) == []


def test_block_words_checkword_and_offsets():
    # a single 0A group: PI 0x2ABC, TP set, PTY 5, segment 0, PS chars 'A','B'
    head = (0 << 12) | (0 << 11) | (1 << 10) | (5 << 5) | (1 << 3) | 0
    g = (0x2ABC, head, 0xE0CD, ord('A') << 8 | ord('B'))
    bw = rdstx.block_words([g])[0]
    # each block = (16-bit word << 10) | (checkword ^ offset word)
    want = tuple((w << 10) | (rds.checkword(w) ^ off)
                 for w, off in zip(g, (rds.OFFSETS['A'], rds.OFFSETS['B'], rds.OFFSETS['C'], rds.OFFSETS['D'])))
    assert bw == want
    # and the syndrome of a whole block is its offset word (the receiver's invariant)
    for word, name in zip(bw, ('A', 'B', 'C', 'D')):
        assert rds.syndrome(word) == rds.OFFSETS[name]


def test_version_b_uses_c_prime_offset():
    gs = rdstx.groups_for(0x2ABC, 'TEST', 'X', pty=0, version_b=True)
    bw = rdstx.block_words(gs)[0]
    assert rds.syndrome(bw[2]) == rds.OFFSETS["C'"]


def test_group_bytes_fixed_vector():
    head = (0 << 12) | (0 << 11) | (1 << 10) | (5 << 5) | (1 << 3) | 0
    g = (0x2ABC, head, 0xE0CD, ord('A') << 8 | ord('B'))
    # 4 blocks x 26 bits = 104 bits = 13 whole bytes, MSB first, no padding
    assert rdstx.group_bytes([g]).hex() == '2abc3e812a342e0cd7a50508ca'


def test_group_bits_length_is_104_per_group():
    gs = rdstx.groups(0x1234, 'STATION1', 'Some RadioText here', pty=3)
    assert len(rdstx.group_bits(gs)) == 104 * len(gs)
    assert len(rdstx.group_bytes(gs)) == 13 * len(gs)
    assert set(rdstx.group_bits(gs)) <= {0, 1}


def test_groups_name_and_text_segments():
    gs = rdstx.groups(0x2ABC, 'BBC R1', 'Hi')
    # every group's first word is the PI; the 0A groups carry 'no other frequencies' filler in block 3
    assert all(g[0] == 0x2ABC for g in gs)
    oa = [g for g in gs if (g[1] >> 12) == 0 and (g[1] >> 11 & 1) == 0]
    assert oa and all(g[2] == 0xE0CD for g in oa)


def test_time_group_appended_when_ct_given():
    plain = rdstx.groups(0x2ABC, 'TEST', 'X')
    timed = rdstx.groups(0x2ABC, 'TEST', 'X', ct=(58000, 12, 30, 2))
    assert len(timed) == len(plain) + 1
    assert (timed[-1][1] >> 12) == 4            # the last group is a 4A time group


# --------------------------------------------------------------------------- field validation
def test_groups_rejects_bad_pi_pty_and_empty_name():
    with pytest.raises(rdstx.Refused):
        rdstx.groups(0x1FFFF, 'TEST', 'X')      # PI over 16 bits
    with pytest.raises(rdstx.Refused):
        rdstx.groups('notnum', 'TEST', 'X')
    with pytest.raises(rdstx.Refused):
        rdstx.groups(0x1234, 'TEST', 'X', pty=32)
    with pytest.raises(rdstx.Refused):
        rdstx.groups(0x1234, '   ', 'X')        # no station name


# --------------------------------------------------------------------------- the band and power rails
def test_fm_band_gate():
    assert rdstx.check_fm_band(98.1) == 98.1
    for bad in (87.5, 108.0, 433.92, 144.8, 'x'):
        with pytest.raises(rdstx.Refused):
            rdstx.check_fm_band(bad)


def test_gain_ceiling_below_txguard():
    assert rdstx.MAX_GAIN_DB < txguard.MAX_GAIN_DB
    assert rdstx.check_gain(None) == 0
    assert rdstx.check_gain(10) == 10
    with pytest.raises(rdstx.Refused):
        rdstx.check_gain(11)
    with pytest.raises(rdstx.Refused):
        rdstx.check_gain(40)


def test_secs_capped():
    assert rdstx.check_secs(5) == 5
    assert rdstx.check_secs(1000) == rdstx.MAX_SECS
    with pytest.raises(rdstx.Refused):
        rdstx.check_secs(0)


# --------------------------------------------------------------------------- the multiplex and the send path
def test_mpx_within_deviation_and_tone():
    gs = rdstx.groups(0x2ABC, 'TEST', 'X')
    f = rdstx.mpx(gs, secs=0.1)
    assert f.shape[0] == int(round(0.1 * rdstx.RATE))
    assert np.max(np.abs(f)) <= rdstx.MAX_DEV
    ft = rdstx.mpx(gs, secs=0.1, tone_hz=1000)
    assert np.max(np.abs(ft)) <= rdstx.MAX_DEV


def test_iq_is_complex_unit_envelope():
    gs = rdstx.groups(0x2ABC, 'TEST', 'X')
    z = rdstx.iq(gs, secs=0.05, amp=0.9)
    assert z.dtype == np.complex64
    assert np.allclose(np.abs(z), 0.9, atol=1e-3)


def test_send_dry_run_routes_through_txguard(tmp_path, monkeypatch):
    monkeypatch.setattr(txguard, 'AUDIT', str(tmp_path / 'tx.log'))
    r = rdstx.send(0x2ABC, 'BBC R1', 'Hi', pty=10, mhz=98.1, secs=0.05, dry_run=True)
    assert r['sent'] is False and r['dry_run'] is True
    assert r['mhz'] == 98.1
    assert r['target'] == 'RDS2ABC'             # a single, non-broadcast target (the PI code)
    assert r['callsign'] is None                # FM broadcast is not a ham transmission
    tail = txguard.audit_tail(5, path=str(tmp_path / 'tx.log'))
    assert tail and tail[-1]['kind'] == 'rds:dry-run' and tail[-1]['mhz'] == 98.1


def test_send_refuses_out_of_band_before_radio():
    with pytest.raises(rdstx.Refused):
        rdstx.send(0x2ABC, 'TEST', 'X', mhz=145.0, dry_run=True)


def test_send_refuses_over_gain_ceiling():
    with pytest.raises(rdstx.Refused):
        rdstx.send(0x2ABC, 'TEST', 'X', mhz=98.1, gain=20, dry_run=True)


def test_plan_reports_without_building():
    p = rdstx.plan(0x2ABC, 'BBC R1', 'Hello', pty=10, mhz=98.1)
    assert p['mhz'] == 98.1 and p['pi'] == 0x2ABC
    assert p['ptyn'] == rds.PTY_NAMES_RBDS[10]
    assert '47 CFR 15.239' in p['rule']
