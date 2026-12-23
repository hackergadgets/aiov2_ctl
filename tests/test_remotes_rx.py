# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Receive decoders for Security+ 1.0 and KeeLoq. The encoders below are test-only signal sources."""
import pytest

from ops_agent import remotes_rx as rx, subghz_survey as sg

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


def _rfraw(levels):
    """A package's timing as rtl_433 25.12 prints it (src/pulse_analyzer.c), written from that source."""
    def bins(widths):
        out = []
        for w in widths:
            if not any(abs(w - x) <= 0.2 * max(w, x) for x in out):
                out.append(w)
        return sorted(out)

    find = lambda table, w: min(range(len(table)), key=lambda i: abs(table[i] - w))
    pairs = [(levels[i][1], levels[i + 1][1]) for i in range(0, len(levels), 2)]
    times, gaps = bins([w for p in pairs for w in p]), bins([g for _, g in pairs])
    assert len(times) <= 8
    head = b''.join(min(int(w), 65535).to_bytes(2, 'big') for w in times)
    code = lambda p, g: 0x80 | find(times, p) << 4 | find(times, g)
    if len(gaps) <= 2:
        return (b'\xaa\xb1' + bytes([len(times)]) + head + bytes(code(*p) for p in pairs) + b'\x55').hex().upper()
    groups, now = [], []
    for p, g in pairs:
        now.append(code(p, g))
        if g >= gaps[min(3, len(gaps) - 1)] * 0.8:
            groups, now = groups + [bytes(now)], []
    groups += [bytes(now)] if now else []
    out = []
    for data in groups:
        if out and out[-1][0] == data:
            out[-1][1] += 1
        else:
            out.append([data, 1])
    one = lambda data, n: b'\xaa\xb0' + bytes([len(head) + len(data) + 3, len(times), n]) + head + data + b'\x55'
    return '+'.join(one(*x).hex().upper() for x in out)


def analyzer_text(levels, jitter=1.0, drop=()):
    """An rtl_433 -A run: a package for each frame, since rtl_433 ends one at a quiet this long."""
    blocks, part = [], []
    for on, us in levels:
        part.append((on, us * (jitter if us < 5000 else 1)))
        if not on and us > 5000:
            blocks.append(part)
            part = []
    return '\n'.join('Detected OOK package\t@%d.0s\nGuessing modulation: No clue...\n'
                     'view at https://triq.org/pdv/#%s' % (i, _rfraw(b)) for i, b in enumerate(blocks) if i not in drop)


# ---- Security+ ----

@pytest.mark.parametrize('jitter', [0.85, 1.0, 1.2])
def test_secplus_from_a_survey_run(jitter):
    fixed = 123456 * 27 + 1 * 9 + 2 * 3 + 1
    recs = sg.analyse_text(analyzer_text(_secplus_levels(fixed, 3000, repeats=3), jitter), mhz=315.0)
    rec, = recs                                      # six half frames, one remote
    assert rec['family_key'] == 'secplus1' and rec['repeats'] == 'rolling' and rec['secplus']['copies'] == 3
    assert rx.decode_capture(rec)['identity']['remote_id'] == 123456
    assert 'counter 3000 (read only)' in rec['summary'] and 'does not replay' in rec['summary']


def test_secplus_halves_of_two_codes_are_never_joined():
    fixed = 42 * 27 + 9
    text = analyzer_text(_secplus_levels(fixed, 300, 1) + _secplus_levels(fixed, 303, 1), drop=(1,))
    rec = next(r for r in sg.analyse_text(text) if r.get('secplus'))
    assert rec['secplus']['counter'] == 302 and rec['secplus']['copies'] == 1
    assert 'not confirmed' in rec['summary'] and rec['confidence'] == 'possible'
    swapped = analyzer_text(_secplus_levels(fixed, 300, 1), drop=(0,))
    assert not any(r.get('secplus') for r in sg.analyse_text(swapped))


def test_secplus_presses_judge_as_rolling_and_the_report_keeps_no_numbers(tmp_path):
    fixed = 1234567 * 27 + 9
    s = sg.Survey()
    for counter in (7000000, 7000003):
        ok, _ = s.add_window(sg.analyse_text(analyzer_text(_secplus_levels(fixed, counter)), mhz=390.0))
        assert ok
    v = s.current()
    assert v['repeats'] == 'rolling' and v['basis'] == 'presses' and '1234567' in v['summary']
    assert not s.add_window(sg.analyse_text(analyzer_text(_secplus_levels(9, 1))))[0]
    text = open(sg.export_report(s.verdicts(), str(tmp_path / 'r.json'))).read()
    assert '1234567' not in text and '70000' not in text and 'Security+ 1.0' in text


def test_rfraw_layouts_and_damage():
    levels = [(1, 500), (0, 1000), (1, 500), (0, 9000)]
    assert sg.rfraw_levels('view at https://triq.org/pdv/#' + _rfraw(levels)) == levels           # B1
    b0 = 'AAB009020201F403E88081' + '55'
    assert sg.rfraw_levels('triq.org/pdv/#' + b0) == [(1, 500), (0, 500), (1, 500), (0, 1000)] * 2
    for bad in ('', 'AAB1', 'AAB102', 'AAB10201F403E88F55', 'AAB10101F40055', 'ZZ', 'AAB2020055', b0[:-2] + '54'):
        assert sg.rfraw_levels('triq.org/pdv/#' + bad) == []
    assert sg.parse_analyzer('Guessing modulation: No clue...')['levels'] == []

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
    assert rx.keeloq_from_sliced('110010' + b) is None         # a longer frame of something else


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
