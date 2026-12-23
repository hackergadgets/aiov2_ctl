# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# SPDX-License-Identifier: MIT
"""
Receive-only decoders that name a captured garage or gate remote: Chamberlain / LiftMaster / Craftsman
Security+ 1.0 and Microchip KeeLoq (HCS200/300).

Ported from Spectral's share/secplus.py and share/keeloq.py, keeping only the decode halves. There is no
encoder here and no path that builds keying, samples or frames for a transmitter: the test suite holds its
own small encoders purely as signal sources.

Sources (from Spectral's THIRD_PARTY.md):
  * Security+ 1.0: the expired patents US 6,980,655 B2 and US 8,233,625 B2 ("Rolling code security
    system", Farris and Fitzgibbon), with the step that hides the fixed code measured against rtl_433's
    own Secplus-v1 decoder used as a black box.
  * KeeLoq frame layout: Microchip's HCS200 data sheet DS21137G; the PWM split, preamble, guard and the
    button bit permutation measured against rtl_433's KeeLoq decoder used as a black box.

What a reading means, for the client walkthrough:
  * Security+ 1.0: the remote ID and button are fixed; the counter goes up by three on each press. The
    counter is shown as read-only evidence of a rolling code. Nothing here predicts or sends a next value.
  * KeeLoq: only the unencrypted half is read (serial, button, battery and repeat flags). The 32-bit
    hopping code is ciphertext under a manufacturer key that is not in the frame, so a KeeLoq remote
    cannot be replayed or opened from a capture. KEELOQ_NOTE says so in words the UI can show as is.

Improvements over the original: one entry point per protocol that never raises on bad input (returns
None or an empty list with a reason), KeeLoq read from rtl_433 sliced bits with preamble and trailing
sync tolerated, a consecutive-press check for the Security+ counter step, and plain-language notes for
the UI and report.
"""

# ---------------------------------------------------------------------------
# Security+ 1.0
# ---------------------------------------------------------------------------

SYMBOL_MS = {0: (1.5, 0.5), 1: (1.0, 1.0), 2: (0.5, 1.5)}   # patent FIG. 6: (carrier down, carrier up)
SYNC_MS = {1: 0.5, 2: 1.5}
SYMBOLS = 40
HALF = 20
BLOCK = 10
INCREMENT = 3
FIXED_FIRST = False          # the rolling digit comes first in each pair
MSB_FIRST = True
FIXED_MAX = 3 ** HALF - 1
SECPLUS_MHZ = (315.0, 390.0)
BUTTONS = {0: 'middle', 1: 'left', 2: 'right'}               # rtl_433's names

SECPLUS_NOTE = ('Security+ 1.0 is a rolling code: the counter goes up by three on every press, so a capture '
                'does not replay. The counter is shown as read-only evidence; this kit does not transmit.')
KEELOQ_NOTE = ('KeeLoq cannot be replayed or opened from a capture: the hopping code is encrypted with a '
               'manufacturer key that is not in the frame. Only the serial, button and battery state are '
               'read, which identifies the remote and nothing more.')


class Refused(Exception):
    """The input does not make a frame of this protocol."""


def from_trinary(digits):
    ds = list(digits) if MSB_FIRST else list(digits)[::-1]
    v = 0
    for d in ds:
        if d not in (0, 1, 2):
            raise Refused('a trinary digit is 0, 1 or 2, not %r' % (d,))
        v = v * 3 + int(d)
    return v


def _trinary(value, n=HALF):
    v, out = int(value), []
    for _ in range(n):
        out.append(v % 3)
        v //= 3
    if v:
        raise Refused('value needs more than %d trinary digits' % n)
    return out[::-1] if MSB_FIRST else out


def mirror32(value):
    return int(format(int(value) & 0xFFFFFFFF, '032b')[::-1], 2)


def counter_from_air(value):
    """The counter behind an on-air rolling value (its top bit is cleared on air, so it cannot be recovered)."""
    return mirror32(int(value) & 0x7FFFFFFF)


def deobfuscate(on_air_digits, rolling_digits):
    """The fixed digits out of what went on air: a first difference within each block of ten, minus rolling."""
    a, r = list(on_air_digits), list(rolling_digits)
    if len(a) != HALF or len(r) != HALF:
        raise Refused('both halves are %d trinary digits' % HALF)
    out = []
    for j in range(HALF):
        prev = 0 if j % BLOCK == 0 else a[j - 1]
        out.append((a[j] - prev - r[j]) % 3)
    return out


def split(symbols):
    s = list(symbols)
    if len(s) != SYMBOLS:
        raise Refused('a Security+ code is %d symbols; this is %d' % (SYMBOLS, len(s)))
    a, b = s[0::2], s[1::2]
    return (a, b) if FIXED_FIRST else (b, a)


def identity(fixed_value):
    v = int(fixed_value)
    if not 0 <= v <= FIXED_MAX:
        raise Refused('a Security+ fixed code is %d trinary digits' % HALF)
    d = _trinary(v, HALF)
    id1, id0, switch = d[HALF - 3], d[HALF - 2], d[HALF - 1]
    return {'fixed': v, 'remote_id': v // 27, 'id1': id1, 'id0': id0, 'switch': switch,
            'button': BUTTONS.get(switch, '?'), 'a_remote': id1 != 0}


def decode_symbols(symbols):
    """40 interleaved symbols -> a Security+ reading."""
    air, r = split(symbols)
    rolling = from_trinary(r)
    f = deobfuscate(air, r)
    return {'protocol': 'secplus1', 'symbols': list(symbols), 'fixed': f, 'rolling': rolling,
            'counter': counter_from_air(rolling), 'identity': identity(from_trinary(f)),
            'repeats': 'rolling', 'note': SECPLUS_NOTE}


def read_levels(lv, tol=0.3):
    """[(carrier on, microseconds), ...] -> one reading per complete 40-symbol code. Never raises on noise.

    A long quiet then a sync pulse precedes each frame; a sync only counts after a quiet, since a 0.5 ms sync
    is the same length as a symbol's carrier-up. A run that is no symbol restarts the code.
    """
    try:
        runs = [(bool(on), float(us) / 1000.0) for on, us in (lv or ()) if float(us) > 0]
    except (TypeError, ValueError):
        return []
    near = lambda a, b: abs(a - b) <= tol * b
    quiet = lambda run: (not run[0]) and run[1] > 5.0
    out, syms, i = [], [], 0
    while i < len(runs):
        on, ms = runs[i]
        if quiet(runs[i]):
            i += 1
            continue
        if on and (near(ms, SYNC_MS[1]) or near(ms, SYNC_MS[2])) and (i == 0 or quiet(runs[i - 1])):
            i += 1
            continue
        if (not on) and i + 1 < len(runs) and runs[i + 1][0]:
            down, up = ms, runs[i + 1][1]
            got = next((s for s, (d, u) in SYMBOL_MS.items() if near(down, d) and near(up, u)), None)
            if got is None:
                syms = []
                i += 1
                continue
            syms.append(got)
            i += 2
            if len(syms) == SYMBOLS:
                try:
                    out.append(decode_symbols(syms))
                except Refused:
                    pass
                syms = []
            continue
        i += 1
    return out


def _halves(packages):
    """[(1 or 2, levels)] for each half code in rtl_433's packages, in the order heard.

    A code goes out as two frames of twenty symbols, a 0.5 ms sync before the first and a 1.5 ms sync before the
    second, with a quiet between long enough that rtl_433 ends a package at it."""
    out = []
    for levels in packages:
        part = []
        for on, us in list(levels or ()) + [(0, 1e6)]:
            if on or us <= 5000:
                part.append((on, us))
                continue
            if len(part) == 1 + 2 * HALF and part[0][0]:
                which = next((n for n, ms in SYNC_MS.items() if abs(part[0][1] / 1000.0 - ms) <= 0.3 * ms), None)
                if which:
                    out.append((which, part))
            part = []
    return out


def read_packages(packages):
    """Security+ readings from a run's packages (a list of level lists), one for each distinct code, with how
    many `copies` of it were heard. A second half is only joined to the first half heard just before it: halves
    of two codes put together would still count forty symbols and read as a wrong remote."""
    halves, found = _halves(packages), {}
    for (a, first), (b, second) in zip(halves, halves[1:]):
        if (a, b) != (1, 2):
            continue
        for r in read_levels(first + [(0, 25000)] + second):
            found.setdefault(tuple(r['symbols']), dict(r, copies=0))['copies'] += 1
    return list(found.values())


def counter_steps(readings):
    """Steps between consecutive DISTINCT counters of the same remote: a list of ints. Repeats while a button
    is held carry the same counter and are skipped. Evidence only: a real remote steps by INCREMENT, but the
    counter's lowest bit is not sent (the mirrored top bit is cleared on air), so a read step is 2, 3 or 4."""
    seen, steps = [], []
    for r in readings or ():
        c = r.get('counter')
        if c is None or (seen and seen[-1] == c):
            continue
        if seen:
            steps.append((c - seen[-1]) & 0xFFFFFFFF)
        seen.append(c)
    return steps


def steps_look_rolling(steps):
    """True when every step is what a Security+ 1.0 press gives once the unsent lowest bit is allowed for."""
    return bool(steps) and all(INCREMENT - 1 <= s <= INCREMENT + 1 for s in steps)


def secplus_words(rec):
    if not rec:
        return 'nothing read'
    idn = rec.get('identity') or identity(from_trinary(rec.get('fixed') or [0] * HALF))
    s = ('Security+ 1.0: remote %d, %s button, counter %d (read only), rolling code'
         % (idn['remote_id'], idn['button'], rec.get('counter', 0)))
    # There is no check digit in the frame, so one copy alone is not proof of a clean read.
    return s + ' (heard once, so not confirmed)' if rec.get('copies') == 1 else s


# ---------------------------------------------------------------------------
# KeeLoq (HCS200/300), the unencrypted half only
# ---------------------------------------------------------------------------

KEELOQ_BITS = 66
HOP_BITS = 32
SERIAL_BITS = 28
BUTTON_BITS_N = 4
BUTTON_BITS = (8, 1, 2, 4)        # on-air bit i -> reported button value, measured against rtl_433
LEARN = 0xF
KEELOQ_MHZ = (300.0, 315.0, 390.0, 418.0, 433.92)


def air_to_button(bits):
    out = 0
    for i, b in enumerate(list(bits)[:BUTTON_BITS_N]):
        if int(b):
            out |= BUTTON_BITS[i]
    return out


def _lsb_val(s):
    return sum((1 << i) for i, c in enumerate(s) if c == '1')


def read_keeloq(bits):
    """A 66-bit frame (LSB first, hopping half first) -> its fields. Raises Refused for anything else."""
    bits = str(bits or '').strip().replace(' ', '')
    if len(bits) != KEELOQ_BITS or set(bits) - {'0', '1'}:
        raise Refused('a KeeLoq frame is %d bits of 0 and 1, not %d characters' % (KEELOQ_BITS, len(bits)))
    hop = _lsb_val(bits[:HOP_BITS])
    serial = _lsb_val(bits[HOP_BITS:HOP_BITS + SERIAL_BITS])
    button = air_to_button(bits[HOP_BITS + SERIAL_BITS:HOP_BITS + SERIAL_BITS + BUTTON_BITS_N])
    vlow = int(bits[-2])
    return {'protocol': 'keeloq', 'serial': serial, 'serial_hex': '%07X' % serial, 'button': button,
            'buttons': [i for i in range(4) if button & (1 << i)], 'learn': 1 if button == LEARN else 0,
            'hop_hex': '%08X' % hop, 'vlow': vlow, 'battery_ok': 0 if vlow else 1, 'rpt': int(bits[-1]),
            'bits': bits, 'repeats': 'rolling', 'replayable': False, 'note': KEELOQ_NOTE}


def keeloq_from_sliced(binary):
    """rtl_433 -A sliced bits (short pulse = 1, which is KeeLoq's own 1) -> a reading or None.

    Tolerates a trailing guard or sync bit (67 to 69 bits: the first 66 are taken) and a leading 50 % duty
    preamble that sliced into the same row (a run of alternating bits before the 66; the last 66 are taken
    when the row is longer than 69).
    """
    b = ''.join(c for c in str(binary or '') if c in '01')
    if len(b) < KEELOQ_BITS:
        return None
    lead = b[:-KEELOQ_BITS]
    if len(lead) > 3 and ('00' in lead or '11' in lead):
        return None                                    # some other long frame, not a preamble and a KeeLoq word
    cand = b[:KEELOQ_BITS] if len(b) <= KEELOQ_BITS + 3 else b[-KEELOQ_BITS:]
    try:
        return read_keeloq(cand)
    except Refused:
        return None


def keeloq_words(r):
    if not r:
        return 'nothing read'
    s = 'KeeLoq remote %s, button %X' % (r['serial_hex'], r['button'])
    if r.get('learn'):
        s += ' (all four: the learn indication)'
    s += ', battery %s' % ('ok' if r.get('battery_ok') else 'LOW')
    if r.get('rpt'):
        s += ', a repeat of the press before'
    return s + '. Cannot be replayed or opened.'


def decode_capture(rec):
    """A subghz_survey record -> a remotes_rx reading or None: Security+ from its pulse timing, else KeeLoq on
    the longest row."""
    rec = rec or {}
    if rec.get('secplus'):
        return rec['secplus']
    got = read_packages([rec.get('levels')])
    if got:
        return got[0]
    rows = rec.get('rows') or []
    if not rows:
        return None
    best = max(rows, key=lambda r: r.get('bits') or 0)
    return keeloq_from_sliced(best.get('binary') or '')


def readings_from_captures(captures, read=None):
    """subghz_survey captures -> [(file, words)] for every one a reader here can name (#502, #504).
    `read(name)` loads the full record of a saved one; a row that already holds its record is used as it is."""
    out = []
    for row in captures or []:
        rec = read(row.get('file')) if read and 'rows' not in row else row
        r = decode_capture(rec)
        if r:
            words = secplus_words(r) if r['protocol'] == 'secplus1' else keeloq_words(r)
            out.append((row.get('file', ''), words))
    return out
