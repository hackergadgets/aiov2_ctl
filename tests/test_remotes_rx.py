# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Receive decoders for Security+ 1.0 and KeeLoq. The encoders below are test-only signal sources."""
import pytest

from ops_agent import remotes_rx as rx

HALF, BLOCK = 20, 10


# ---- test-only signal sources (never shipped) ----

def _tri(v, n=HALF):
    out = []
    for _ in range(n):
        out.append(v % 3)
        v //= 3
    return out[::-1]


def _obfuscate(f, r):
    out, acc = [], 0
    for j in range(HALF):
        if j % BLOCK == 0:
            acc = 0
        acc = (acc + f[j] + r[j]) % 3
        out.append(acc)
    return out


def _secplus_levels(fixed_value, counter, repeats=2):
    r = _tri(rx.mirror32(counter) & 0x7FFFFFFF)
    air = _obfuscate(_tri(fixed_value), r)
    syms = []
    for i in range(HALF):
        syms += [r[i], air[i]]
    out = []
    for _ in range(repeats):
        for which, part in ((1, syms[:HALF]), (2, syms[HALF:])):
            out.append((1, rx.SYNC_MS[which] * 1000))
            for s in part:
                d, u = rx.SYMBOL_MS[s]
                out += [(0, d * 1000), (1, u * 1000)]
            out.append((0, 25000.0))
    return out


def _keeloq_bits(serial, button, hop, vlow=0, rpt=0):
    lsb = lambda v, n: ''.join('1' if (v >> i) & 1 else '0' for i in range(n))
    air = ''.join('1' if button & rx.BUTTON_BITS[i] else '0' for i in range(4))
    return lsb(hop, 32) + lsb(serial, 28) + air + str(vlow) + str(rpt)


# ---- Security+ ----

def test_secplus_round_trip():
    fixed = 123456 * 27 + 1 * 9 + 2 * 3 + 1       # remote 123456, id1 1, id0 2, left button
    recs = rx.read_levels(_secplus_levels(fixed, 3000))
    assert recs, 'nothing decoded'
    r = recs[0]
    assert r['identity']['remote_id'] == 123456
    assert r['identity']['button'] == 'left'
    assert r['counter'] == 3000
    assert r['repeats'] == 'rolling'
    assert 'read only' in rx.secplus_words(r)


def test_secplus_counter_steps_by_three():
    fixed = 42 * 27 + 9
    reads = []
    for c in (300, 303, 306):
        reads += rx.read_levels(_secplus_levels(fixed, c))
    steps = rx.counter_steps(reads)
    assert steps == [2, 4]            # the lowest bit is not on air: 300, 302, 306 are read
    assert rx.steps_look_rolling(steps)
    assert not rx.steps_look_rolling([100])


def test_secplus_noise_reads_nothing():
    assert rx.read_levels([(1, 300), (0, 700), (1, 90)] * 50) == []
    assert rx.read_levels(None) == []
    assert rx.read_levels([('x', 'y')]) == []


def test_identity_bounds():
    with pytest.raises(rx.Refused):
        rx.identity(3 ** 20)


# ---- KeeLoq ----

def test_keeloq_fields():
    b = _keeloq_bits(0x0ABCDEF, 2, 0x12345678, vlow=1)
    r = rx.read_keeloq(b)
    assert r['serial_hex'] == '0ABCDEF' and r['button'] == 2 and r['hop_hex'] == '12345678'
    assert r['battery_ok'] == 0 and r['replayable'] is False
    w = rx.keeloq_words(r)
    assert 'LOW' in w and 'Cannot be replayed' in w


def test_keeloq_learn_and_extremes():
    r = rx.read_keeloq(_keeloq_bits(0xFFFFFFF, 0xF, 0xFFFFFFFF))
    assert r['learn'] == 1 and r['serial'] == 0xFFFFFFF


def test_keeloq_sliced_tolerates_trailing_and_preamble():
    b = _keeloq_bits(0x0000001, 8, 1)
    assert rx.keeloq_from_sliced(b + '1')['serial'] == 1
    assert rx.keeloq_from_sliced('10' * 6 + b)['button'] == 8
    assert rx.keeloq_from_sliced('0101') is None


def test_keeloq_refuses_bad_frame():
    with pytest.raises(rx.Refused):
        rx.read_keeloq('01' * 10)


def test_decode_capture():
    b = _keeloq_bits(0x1234567, 4, 9)
    assert rx.decode_capture({'rows': [{'bits': 66, 'binary': b}]})['serial_hex'] == '1234567'
    assert rx.decode_capture({}) is None


def test_no_transmit_surface():
    for name in ('for_press', 'levels', 'iq', 'frame', 'obfuscate', 'interleave', 'pulses', 'flex'):
        assert not hasattr(rx, name)
