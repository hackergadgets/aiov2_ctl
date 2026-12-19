# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""signalling: calling ONE unit or ONE pager, and reading one off the air.

Ported and merged from Spectral's share/signalling.py, share/mdc.py and share/hammic.py. Three jobs that are
the same shape: a venue's two-way radios signal each other with a short tone sequence that names a unit
(selective call, and the same sequences carry an all-call); a venue's coaster pagers are POCSAG (an address, a
function, and sometimes text); and Motorola MDC-1200 is a short data burst a commercial two-way radio sends at
the front of a transmission (a unit's own number, a radio check). All three are "say something to one device,
by number".

WHAT TRANSMITS HERE, AND HOW IT IS GATED. Nothing in this module opens a radio by itself. Every build/send path
routes through ops_agent/txguard.send(), which applies the band typo guard, the time and byte caps, the single
target and broadcast refusal, the callsign gate for amateur frequencies, the one transmission at a time lock,
the on kit audit log, and the refuse before radio and dry run behaviours. The modes that may transmit are
selective call, DTMF, POCSAG (coaster pagers) and MDC-1200, each the subject of a deliberate lift of the
project's original pager bar on 1 December 2026. FLEX, 2-Tone and the SAME alert headers are RECEIVE ONLY and
are never built for transmit here: 2-Tone transmit could dispatch a fire department, and SAME transmit imitates
the Emergency Alert System and stays on the not built list for good.

HOW EACH BUILT FRAME IS CHECKED. multimon-ng, a decoder this project did not write, reads from a file. Each
selcall family and each POCSAG rate is built here, handed to multimon-ng, and has to come back as the digits or
the message asked for. Seven selcall families read back exactly (ZVEI1, ZVEI2, ZVEI3, DZVEI, CCIR, EEA, EIA)
plus DTMF; PZVEI is NOT shipped because the reference decoder's table for it has no 0 and no repeat tone, so a
sequence built here could not be read back. The tone tables were settled by sending each family's sixteen tones
one at a time and asking the decoder what it called each one (ZVEI3's digits turned out to be ZVEI1's, and
CCIR's A, C and F are permuted against the first table tried).

TWO-TONE IS OURS. multimon-ng has no two-tone decoder, so that half is written here: it finds stretches of
steady single tone, measures each one's frequency by interpolating the spectral peak, and reports the two tones
and how long each lasted. It does NOT map them to a pager, because which pair belongs to which pager is set by
that system's own programming; there is no invented tone chart anywhere in this.

MDC-1200 WAS MEASURED, NOT PUBLISHED. Motorola publishes no frame specification. The format here was measured
off a reference implementation (atmatthewat/mdc-encode-decode, GPL-2) used strictly as a black box, its
encoder as a signal source and its decoder as an oracle, its algorithm source deliberately unread. What was
measured, in the order it was found:

  * MODULATION. 1200 bits a second, two audio tones with continuous phase: a 1 is 1800 Hz, a 0 is 1200 Hz.
  * FRAMING. 55 bit-times of steady 1 (the preamble), then a 40-bit sync word 0xC246DFB32C, then one block of
    112 bits. The reference encoder's extra preamble argument adds 8 bit-times per unit. A double packet is a
    SECOND 112-bit block immediately after the first, with no second sync word.
  * THE BLOCK. Each block carries FOUR BYTES and is an affine function of them over GF(2), proved by predicting
    held out frames bit for bit from 33 measurements. First block: op, arg, unit ID low byte, unit ID high
    byte. Second block: the four extra bytes, which is the first block's generator with its last two input
    bytes swapped. The two baselines differ in exactly one bit (position 1, the block marker). Bits within a
    byte go least significant first.
  * BIT 0 IS A PARITY BIT, the parity of the block before it (inverted). In the first block there is nothing
    before it, so it is a constant.
  * WHAT IT CORRECTS. The code has 80 parity checks over 112 bits and the smallest distance between two valid
    frames is 21 bits, so up to 10 wrong bits can be put right; beyond its reach it goes quiet rather than
    guessing. The code is not cyclic and has no shift structure, so it is carried here as the measured 32x112
    generator rather than as a generator polynomial.

The mic helper (ported from hammic) reads the kit's own microphone as blocks of audio for the amateur transmit
key in ops_agent/txstream; it opens no radio and transmits nothing.
"""
import os
import re
import subprocess
import tempfile

from . import txguard

# Refusals are unified with the gated path so a refusal reads the same wherever it is raised.
Refused = txguard.Refused

MULTIMON = os.environ.get('DIGI_MULTIMON', 'multimon-ng')
AUDIO_RATE = 22050                 # what multimon-ng reads as raw signed 16-bit
LEAD_SECS = 0.08                   # quiet before and after, so a decoder has an edge to find
MAX_DIGITS = 20
MAX_TEXT = 80


def _np():
    try:
        import numpy as np
    except ImportError:
        raise Refused('numpy is not on this kit, so samples cannot be built')
    return np


# ---------------------------------------------------------------------------------------------------------
# local FM / FSK modulation, ours (Spectral kept these in its txlib; this project's txguard is the gate,
# not a DSP library, so the two modulators a signalling send needs live here and feed txguard.send)
# ---------------------------------------------------------------------------------------------------------
def _fm_iq(audio, audio_rate, rate, dev_hz, amp=0.9):
    """Audio frequency modulated to complex baseband at the SDR rate, capped before it is allocated."""
    np = _np()
    a = np.asarray(audio, dtype=np.float64)
    if not len(a):
        raise Refused('there is nothing to modulate')
    n = txguard.check_size(int(round(len(a) * float(rate) / float(audio_rate))), 'that transmission')
    up = (np.interp(np.linspace(0.0, len(a) - 1, n), np.arange(len(a)), a) if len(a) > 1
          else np.full(n, a[0]))
    phase = np.cumsum(2.0 * np.pi * float(dev_hz) * up / float(rate))
    return (float(amp) * np.exp(1j * phase)).astype(np.complex64)


def _fsk_iq(bits_str, baud, dev_hz, rate, amp=0.9):
    """Two-level FSK to complex baseband: a '1' on the upper frequency, continuous phase across bits."""
    np = _np()
    spb = float(rate) / float(baud)
    n = txguard.check_size(int(round(len(bits_str) * spb)), 'that transmission')
    inst = np.empty(n, dtype=np.float64)
    pos = 0.0
    for b in bits_str:
        a = int(round(pos))
        pos += spb
        z = min(int(round(pos)), n)
        if z > a:
            inst[a:z] = float(dev_hz) if b == '1' else -float(dev_hz)
    phase = np.cumsum(2.0 * np.pi * inst / float(rate))
    return (float(amp) * np.exp(1j * phase)).astype(np.complex64)


# ---------------------------------------------------------------------------------------------------------
# selective call: the tone sequences that name one radio
# ---------------------------------------------------------------------------------------------------------
# Each family is {symbol: Hz}, a tone length in milliseconds, and the symbol that stands for "the same digit
# again" (a repeated digit is never sent as the same tone twice). Every table here was read back symbol for
# symbol from multimon-ng; see the module docstring.
SELCALL = {
    'ZVEI1': {'ms': 70.0, 'repeat': 'E', 'tones': {
        '0': 2400, '1': 1060, '2': 1160, '3': 1270, '4': 1400, '5': 1530, '6': 1670, '7': 1830, '8': 2000,
        '9': 2200, 'A': 2800, 'B': 810, 'C': 970, 'D': 885, 'E': 2600, 'F': 680}},
    'ZVEI2': {'ms': 70.0, 'repeat': 'E', 'tones': {
        '0': 2400, '1': 1060, '2': 1160, '3': 1270, '4': 1400, '5': 1530, '6': 1670, '7': 1830, '8': 2000,
        '9': 2200, 'A': 885, 'B': 825, 'C': 740, 'D': 680, 'E': 970, 'F': 2600}},
    'ZVEI3': {'ms': 70.0, 'repeat': 'E', 'tones': {
        '0': 2400, '1': 1060, '2': 1160, '3': 1270, '4': 1400, '5': 1530, '6': 1670, '7': 1830, '8': 2000,
        '9': 2200, 'A': 885, 'B': 810, 'C': 2800, 'D': 680, 'E': 970, 'F': 2600}},
    'DZVEI': {'ms': 70.0, 'repeat': 'E', 'tones': {
        '0': 2200, '1': 970, '2': 1060, '3': 1160, '4': 1270, '5': 1400, '6': 1530, '7': 1670, '8': 1830,
        '9': 2000, 'A': 825, 'B': 740, 'C': 2600, 'D': 885, 'E': 2400, 'F': 680}},
    'CCIR': {'ms': 100.0, 'repeat': 'E', 'tones': {
        '0': 1981, '1': 1124, '2': 1197, '3': 1275, '4': 1358, '5': 1446, '6': 1540, '7': 1640, '8': 1747,
        '9': 1860, 'A': 2400, 'B': 930, 'C': 2247, 'D': 991, 'E': 2110, 'F': 1055}},
    'EEA': {'ms': 40.0, 'repeat': 'E', 'tones': {
        '0': 1981, '1': 1124, '2': 1197, '3': 1275, '4': 1358, '5': 1446, '6': 1540, '7': 1640, '8': 1747,
        '9': 1860, 'A': 1055, 'B': 930, 'C': 2400, 'D': 991, 'E': 2110, 'F': 2247}},
    'EIA': {'ms': 33.0, 'repeat': 'E', 'tones': {
        '0': 600, '1': 741, '2': 882, '3': 1023, '4': 1164, '5': 1305, '6': 1446, '7': 1587, '8': 1728,
        '9': 1869, 'A': 2151, 'B': 2433, 'C': 2010, 'D': 2292, 'E': 459, 'F': 1091}},
}
NOT_SHIPPED = {'PZVEI': 'the reference decoder\'s table for it has no 0 and no repeat tone, so a sequence '
                        'built here could not be read back, and an unverifiable frame does not ship'}

# DTMF, the published pair-per-key table. Used for selective call on a lot of commercial radio too.
DTMF_ROWS = (697, 770, 852, 941)
DTMF_COLS = (1209, 1336, 1477, 1633)
DTMF_KEYS = {'1': (0, 0), '2': (0, 1), '3': (0, 2), 'A': (0, 3),
             '4': (1, 0), '5': (1, 1), '6': (1, 2), 'B': (1, 3),
             '7': (2, 0), '8': (2, 1), '9': (2, 2), 'C': (2, 3),
             '*': (3, 0), '0': (3, 1), '#': (3, 2), 'D': (3, 3)}
DTMF_MS = 120.0
DTMF_GAP_MS = 60.0

# ---------------------------------------------------------------------------------------------------------
# POCSAG: the coaster pager
# ---------------------------------------------------------------------------------------------------------
SYNC_WORD = 0x7CD215D8             # the batch sync codeword, from the standard
IDLE_WORD = 0x7A89C197             # what fills a frame with nothing in it
BCH_GEN = 0b11101101001            # BCH(31,21): x^10 + x^9 + x^8 + x^6 + x^5 + x^3 + 1
PREAMBLE_BITS = 576                # 1010... so a receiver can find the bit clock before the first sync
POCSAG_BAUDS = (512, 1200, 2400)
POCSAG_DEV_HZ = 4500.0             # the standard's deviation, and a '1' is the LOWER frequency (see below)
RIC_MAX = (1 << 21) - 1
FUNCTIONS = {0: 'A (often the first button)', 1: 'B', 2: 'C', 3: 'D (often alphanumeric)'}
NUMERIC_MAP = {'0': 0x0, '1': 0x1, '2': 0x2, '3': 0x3, '4': 0x4, '5': 0x5, '6': 0x6, '7': 0x7, '8': 0x8,
               '9': 0x9, 'S': 0xA, 'U': 0xB, ' ': 0xC, '-': 0xD, ']': 0xE, '[': 0xF}


# ---------------------------------------------------------------------------------------------------------
def families():
    """What this kit can signal with, for the screen."""
    out = []
    for name in sorted(SELCALL):
        f = SELCALL[name]
        out.append({'key': name, 'name': name, 'kind': 'selcall', 'ms': f['ms'], 'repeat': f['repeat'],
                    'symbols': ''.join(sorted(f['tones'], key=lambda c: '0123456789ABCDEF'.index(c))),
                    'what': 'A %g ms tone for each symbol. A repeated digit goes out as %s, because two '
                            'identical tones in a row cannot be told from one long one.' % (f['ms'], f['repeat']),
                    'checked': 'multimon-ng, which we did not write, reads every one of its sixteen tones back '
                               'in order, and these tables were settled by asking it, tone by tone'})
    out.append({'key': 'DTMF', 'name': 'DTMF', 'kind': 'dtmf', 'ms': DTMF_MS, 'repeat': '',
                'symbols': '0123456789ABCD*#',
                'what': 'The telephone keypad pairs, %g ms a key with a %g ms gap. Used for selective call on '
                        'a lot of commercial radio.' % (DTMF_MS, DTMF_GAP_MS),
                'checked': 'multimon-ng reads the keys back'})
    for b in POCSAG_BAUDS:
        out.append({'key': 'POCSAG%d' % b, 'name': 'POCSAG %d' % b, 'kind': 'pocsag', 'baud': b, 'repeat': '',
                    'symbols': '', 'what': 'A coaster pager: an address up to %d, a function A-D, and text or '
                                           'digits. %d bits a second, %g kHz deviation.'
                                           % (RIC_MAX, b, POCSAG_DEV_HZ / 1000.0),
                    'checked': 'multimon-ng checks the BCH itself and reads the address, the function and the '
                               'message back'})
    return out


# ---------------------------------------------------------------------------------------------------------
# selective call
# ---------------------------------------------------------------------------------------------------------
def selcall_symbols(std, digits):
    """The symbols that actually go on air: the repeat symbol in place of any digit sent twice running."""
    f = SELCALL.get(str(std).upper())
    if f is None:
        why = NOT_SHIPPED.get(str(std).upper())
        raise Refused(('%s is not built: %s' % (std, why)) if why else
                      'the families are %s' % ', '.join(sorted(SELCALL)))
    d = str(digits or '').strip().upper()
    if not d:
        raise Refused('there are no digits to send')
    if len(d) > MAX_DIGITS:
        raise Refused('up to %d digits' % MAX_DIGITS)
    bad = [c for c in d if c not in f['tones']]
    if bad:
        raise Refused('%s has no tone for %s, its symbols are %s'
                      % (std, ', '.join(sorted(set(bad))), ''.join(sorted(f['tones']))))
    # The rule is about two identical TONES in a row, so what matters is the last symbol actually sent: 111
    # goes out as 1, repeat, 1 - the third digit does not follow its own tone.
    out = []
    for c in d:
        out.append(f['repeat'] if (out and c == out[-1]) else c)
    return ''.join(out)


def selcall_audio(std, digits, rate=AUDIO_RATE, amp=0.8, lead_secs=LEAD_SECS):
    """The tone sequence as sound, which is what a radio's microphone input would see."""
    np = _np()
    f = SELCALL[str(std).upper()]
    syms = selcall_symbols(std, digits)
    parts = [np.zeros(int(lead_secs * rate))]
    for c in syms:
        n = int(f['ms'] / 1000.0 * rate)
        t = np.arange(n) / float(rate)
        parts.append(amp * np.sin(2 * np.pi * f['tones'][c] * t))
    parts.append(np.zeros(int(lead_secs * rate)))
    return np.concatenate(parts).astype(np.float32)


def dtmf_audio(keys, rate=AUDIO_RATE, amp=0.4, ms=DTMF_MS, gap_ms=DTMF_GAP_MS, lead_secs=LEAD_SECS):
    """The keypad pairs as sound."""
    np = _np()
    k = str(keys or '').strip().upper()
    if not k:
        raise Refused('there are no keys to send')
    if len(k) > MAX_DIGITS:
        raise Refused('up to %d keys' % MAX_DIGITS)
    bad = [c for c in k if c not in DTMF_KEYS]
    if bad:
        raise Refused('DTMF has no key for %s' % ', '.join(sorted(set(bad))))
    parts = [np.zeros(int(lead_secs * rate))]
    for c in k:
        r, col = DTMF_KEYS[c]
        n = int(ms / 1000.0 * rate)
        t = np.arange(n) / float(rate)
        parts.append(amp * (np.sin(2 * np.pi * DTMF_ROWS[r] * t) + np.sin(2 * np.pi * DTMF_COLS[col] * t)))
        parts.append(np.zeros(int(gap_ms / 1000.0 * rate)))
    parts.append(np.zeros(int(lead_secs * rate)))
    return np.concatenate(parts).astype(np.float32)


# ---------------------------------------------------------------------------------------------------------
# POCSAG
# ---------------------------------------------------------------------------------------------------------
def bch(word21):
    """A 21-bit payload as a full 32-bit codeword: ten BCH check bits, then one even parity bit.

    Checked the cheap way: the standard's own sync codeword re-encodes to itself, 0x7CD215D8, which it cannot
    do if the generator or the bit order is wrong.
    """
    v = int(word21) & 0x1FFFFF
    cw = v << 10
    for i in range(30, 9, -1):
        if cw & (1 << i):
            cw ^= BCH_GEN << (i - 10)
    cw = (v << 10) | (cw & 0x3FF)
    return (cw << 1) | (bin(cw).count('1') & 1)


def addr_word(ric, func=3):
    """The address codeword. The RIC's bottom three bits choose the FRAME, not the codeword's contents."""
    r = int(ric)
    if not 0 <= r <= RIC_MAX:
        raise Refused('a pager address is 0 to %d' % RIC_MAX)
    if int(func) not in FUNCTIONS:
        raise Refused('the function is 0 to 3 (A to D)')
    return bch((((r >> 3) & 0x3FFFF) << 2) | (int(func) & 3))


def msg_word(data20):
    """A message codeword: the top bit marks it as a message, then twenty bits of payload."""
    return bch((1 << 20) | (int(data20) & 0xFFFFF))


def alpha_bits(text):
    """Text as 7-bit characters, least significant bit first, padded to a whole codeword.

    The last character is nearly always part full and the standard pads it with zero bits, which a decoder
    renders as a trailing NUL or two; that is the protocol showing through, and check_pocsag compares without
    it.
    """
    t = str(text or '')
    if len(t) > MAX_TEXT:
        raise Refused('up to %d characters' % MAX_TEXT)
    out = []
    for ch in t:
        b = ord(ch)
        if b > 0x7F:
            raise Refused('POCSAG text is 7-bit: %r will not go' % ch)
        out += [(b >> i) & 1 for i in range(7)]
    while len(out) % 20:
        out.append(0)
    return out


def numeric_bits(digits):
    """Digits as POCSAG's four-bit codes, least significant bit first, padded with spaces."""
    d = str(digits or '').upper()
    if len(d) > MAX_TEXT:
        raise Refused('up to %d digits' % MAX_TEXT)
    bad = [c for c in d if c not in NUMERIC_MAP]
    if bad:
        raise Refused('a numeric message takes %s, not %s'
                      % (''.join(sorted(NUMERIC_MAP)), ', '.join(sorted(set(bad)))))
    out = []
    for ch in d:
        v = NUMERIC_MAP[ch]
        out += [(v >> i) & 1 for i in range(4)]
    while len(out) % 20:
        out += [(NUMERIC_MAP[' '] >> i) & 1 for i in range(4)]
    return out


def codewords(ric, func=3, bits20=()):
    """The batches: the address in the frame its RIC chooses, the message codewords after it, idle elsewhere."""
    b = list(bits20)
    words = [sum(v << (19 - j) for j, v in enumerate(b[i:i + 20])) for i in range(0, len(b), 20)]
    frame = int(ric) & 7
    slots = [IDLE_WORD] * 16
    slots[frame * 2] = addr_word(ric, func)
    k = frame * 2 + 1
    spill = []
    for w in words:
        if k < 16:
            slots[k] = msg_word(w)
            k += 1
        else:
            spill.append(w)
    out = [SYNC_WORD] + slots
    while spill:
        s = [IDLE_WORD] * 16
        for i, w in enumerate(spill[:16]):
            s[i] = msg_word(w)
        spill = spill[16:]
        out += [SYNC_WORD] + s
    return out


def pocsag_bits(ric, func=3, text=None, digits=None, preamble=PREAMBLE_BITS):
    """The whole bitstream: preamble, then the batches."""
    if text is not None and digits is not None:
        raise Refused('a message is either text or digits, not both')
    payload = alpha_bits(text) if text is not None else (numeric_bits(digits) if digits is not None else [])
    bits = [1, 0] * (int(preamble) // 2)
    for w in codewords(ric, func, payload):
        bits += [(w >> i) & 1 for i in range(31, -1, -1)]
    return bits


def pocsag_audio(bits, baud=1200, rate=AUDIO_RATE, amp=0.8):
    """What an FM receiver's own audio looks like for this bitstream.

    A POCSAG '1' is the LOWER of the two frequencies, so it comes out of a discriminator NEGATIVE. With it the
    wrong way round multimon-ng decodes nothing at any of the three rates.
    """
    np = _np()
    if int(baud) not in POCSAG_BAUDS:
        raise Refused('POCSAG runs at %s bits a second' % ', '.join(str(b) for b in POCSAG_BAUDS))
    spb = float(rate) / float(baud)
    out = np.zeros(int(len(bits) * spb), dtype=np.float32)
    for i, b in enumerate(bits):
        a, z = int(i * spb), int((i + 1) * spb)
        out[a:z] = -amp if b else amp
    return out


def pocsag_iq(bits, baud=1200, rate=None, dev_hz=POCSAG_DEV_HZ, amp=0.9):
    """The real thing: two-level FSK at the standard's deviation, a '1' on the lower frequency."""
    if int(baud) not in POCSAG_BAUDS:
        raise Refused('POCSAG runs at %s bits a second' % ', '.join(str(b) for b in POCSAG_BAUDS))
    flipped = ''.join('0' if b else '1' for b in bits)       # a POCSAG '1' is the lower frequency
    return _fsk_iq(flipped, float(baud), float(dev_hz), rate or txguard.DEFAULT_RATE, amp=amp)


def to_audio(d, rate_in, rate_out=AUDIO_RATE, frac=0.0):
    """A discriminator output resampled onto the EXACT output grid, with a boxcar first.

    multimon-ng reads raw samples at 22050 and takes no rate argument, so the output has to really be 22050:
    decimating by the nearest whole number leaves a recording running a few per cent fast, which is a bit of
    slip inside every 32-bit codeword. And a bare resample folds everything above half the output rate back in,
    which read CCIR's 1234 as 12, hence the boxcar. Returns the samples and where the next chunk starts.
    """
    np = _np()
    ratio = float(rate_in) / float(rate_out)
    if ratio < 1.0:
        raise Refused('%d samples a second is below the %d this reads' % (rate_in, rate_out))
    wide = max(1, int(ratio))
    if wide > 1:
        d = np.convolve(d, np.ones(wide) / wide, mode='same')
    if len(d) < 2:
        return np.zeros(0, dtype=np.float32), frac - max(0, len(d) - 1)
    want = np.arange(frac, len(d) - 1, ratio)
    nxt = (want[-1] + ratio - (len(d) - 1)) if len(want) else (frac - (len(d) - 1))
    return np.interp(want, np.arange(len(d)), d).astype(np.float32), nxt


def fm_demod(iq, rate, out_rate=AUDIO_RATE):
    """Our own discriminator, so a built I/Q burst can be handed to the reference decoder as audio."""
    np = _np()
    a = np.asarray(iq)
    if len(a) < 3:
        raise Refused('there is nothing to demodulate')
    au, _ = to_audio(np.angle(a[1:] * np.conj(a[:-1])), rate, out_rate)
    if not len(au):
        raise Refused('there is nothing to demodulate')
    peak = float(np.max(np.abs(au))) or 1.0
    return (au / peak * 0.8).astype(np.float32)


# ---------------------------------------------------------------------------------------------------------
# the check: a decoder we did not write, reading our own samples
# ---------------------------------------------------------------------------------------------------------
def have_multimon():
    from shutil import which
    return bool(which(MULTIMON))


def read_back(audio, demods, rate=AUDIO_RATE, timeout=120):
    """Hand samples to multimon-ng and return what it printed, line by line."""
    np = _np()
    if not have_multimon():
        raise Refused('multimon-ng is not on this kit, so a sequence cannot be checked')
    d = tempfile.mkdtemp(prefix='ops-sig-')
    try:
        p = os.path.join(d, 'a.raw')
        (np.clip(np.asarray(audio, dtype='float64'), -1, 1) * 32767).astype('<i2').tofile(p)
        cmd = [MULTIMON, '-t', 'raw', '-q', '-c']
        for x in demods:
            cmd += ['-a', x]
        try:
            r = subprocess.run(cmd + [p], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refused('multimon-ng did not run: %s' % str(exc)[:60])
        return [ln.strip() for ln in ((r.stdout or '') + '\n' + (r.stderr or '')).splitlines() if ln.strip()]
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)


def check_selcall(std, digits):
    """Build the sequence, read it back with multimon-ng, and say whether the symbols match."""
    name = str(std).upper()
    want = selcall_symbols(name, digits)
    lines = read_back(selcall_audio(name, digits), [name])
    got = ''.join(re.sub(r'^%s:\s*' % re.escape(name), '', ln) for ln in lines if ln.startswith(name + ':'))
    got = got.replace(' ', '')
    return {'standard': name, 'digits': str(digits).upper(), 'on_air': want, 'read': got,
            'match': got == want, 'lines': lines[:6], 'ran': True}


def check_dtmf(keys):
    k = str(keys or '').strip().upper()
    dtmf_audio(k)                                 # refuse a bad key before running anything
    lines = read_back(dtmf_audio(k), ['DTMF'])
    got = ''.join(ln.split(':', 1)[1].strip() for ln in lines if ln.startswith('DTMF:'))
    return {'standard': 'DTMF', 'digits': k, 'on_air': k, 'read': got, 'match': got == k,
            'lines': lines[:6], 'ran': True}


def check_pocsag(ric, func=3, text=None, digits=None, baud=1200, from_iq=False):
    """Build a pager message and let multimon-ng (which checks the BCH itself) read it back.

    from_iq runs it the long way: build the real FSK samples, demodulate them with our own discriminator, and
    decode THAT. It proves the modulation and not only the codewords.
    """
    bits = pocsag_bits(ric, func, text=text, digits=digits)
    if from_iq:
        iq = pocsag_iq(bits, baud=baud, rate=txguard.DEFAULT_RATE)
        audio = fm_demod(iq, txguard.DEFAULT_RATE)
    else:
        audio = pocsag_audio(bits, baud=baud)
    lines = read_back(audio, ['POCSAG%d' % int(baud)])
    want_addr = str(int(ric))
    body = str(text if text is not None else (digits if digits is not None else ''))
    hit = None
    for ln in lines:
        if 'Address:' in ln and want_addr in ln:
            hit = ln
            break
    said = ''
    if hit:
        m = re.search(r'(?:Alpha|Numeric):\s*(.*)$', hit)
        said = (m.group(1).strip() if m else '')
    clean = re.sub(r'(?:<(?:NUL|ETX|EOT|DEL)>)+$', '', said).strip()
    return {'standard': 'POCSAG%d' % int(baud), 'address': int(ric), 'function': int(func),
            'message': body, 'read': clean, 'read_raw': said, 'padding': said != clean,
            'from_iq': bool(from_iq),
            'match': bool(hit) and (clean == body.strip() if body else True),
            'lines': lines[:6], 'ran': True}


def words(r):
    """One line for the screen."""
    if not r or not r.get('ran'):
        return 'nothing came back'
    if r.get('standard', '').startswith('POCSAG'):
        if r.get('match'):
            return ('multimon-ng read it back%s: address %s, %s%s'
                    % (' after a real demodulation' if r.get('from_iq') else '', r['address'],
                       ('%r' % r['read']) if r.get('read') else 'no message',
                       ' (plus the last codeword\'s padding)' if r.get('padding') else ''))
        return ('multimon-ng did NOT read it back as built (wanted address %s %r, got %s)'
                % (r.get('address'), r.get('message'), r.get('lines') or 'nothing'))
    if r.get('match'):
        extra = (' (a repeated digit goes out as the repeat tone, so %s is on air as %s)'
                 % (r['digits'], r['on_air'])) if r.get('on_air') != r.get('digits') else ''
        return 'multimon-ng read back %s exactly%s' % (r['on_air'], extra)
    return ('multimon-ng read %s, not the %s we built'
            % (r.get('read') or 'nothing', r.get('on_air')))


# ---------------------------------------------------------------------------------------------------------
# gated transmit: every path below hands built samples to txguard.send, which is the one gate
# ---------------------------------------------------------------------------------------------------------
def _send(iq, mhz, target, callsign, kind, detail, rate, dry_run):
    """The single call into the gated path, so every transmit here is identical in how it is checked."""
    return txguard.send(iq, mhz, rate=rate or txguard.DEFAULT_RATE, kind=kind, detail=detail,
                        target=str(target), callsign=callsign, dry_run=dry_run)


def selcall_send(std, digits, mhz, callsign=None, dev_hz=2500.0, rate=None, dry_run=False):
    """Transmit a selective call. The frequency gate, the caps, the single target refusal and the callsign gate
    for amateur frequencies are all applied by txguard.send before any radio is opened."""
    name = str(std).upper()
    audio = selcall_audio(name, digits)
    iq = _fm_iq(audio, AUDIO_RATE, rate or txguard.DEFAULT_RATE, dev_hz)
    return _send(iq, mhz, target=str(digits).upper(), callsign=callsign, kind='selcall:%s' % name,
                 detail='%s %s' % (name, str(digits).upper()), rate=rate, dry_run=dry_run)


def dtmf_send(keys, mhz, callsign=None, dev_hz=2500.0, rate=None, dry_run=False):
    """Transmit DTMF, gated through txguard.send."""
    k = str(keys or '').strip().upper()
    audio = dtmf_audio(k)
    iq = _fm_iq(audio, AUDIO_RATE, rate or txguard.DEFAULT_RATE, dev_hz)
    return _send(iq, mhz, target=k, callsign=callsign, kind='dtmf', detail='DTMF %s' % k,
                 rate=rate, dry_run=dry_run)


def pocsag_send(ric, func=3, text=None, digits=None, baud=1200, mhz=433.92, callsign=None, rate=None,
                dry_run=False):
    """Transmit a POCSAG coaster-pager message, gated through txguard.send. The RIC is the single target."""
    bits = pocsag_bits(ric, func, text=text, digits=digits)
    iq = pocsag_iq(bits, baud=baud, rate=rate or txguard.DEFAULT_RATE)
    body = str(text if text is not None else (digits if digits is not None else ''))
    return _send(iq, mhz, target=str(int(ric)), callsign=callsign, kind='pocsag%d' % int(baud),
                 detail='address %d func %d %r' % (int(ric), int(func), body), rate=rate, dry_run=dry_run)


# ---------------------------------------------------------------------------------------------------------
# the receive half: what is in a recording
# ---------------------------------------------------------------------------------------------------------
# Receive has no band guard: it reads a recording the operator already made. The same audio carries selective
# call and DTMF, so those are read out of it in the same pass for nothing. FLEX, the SAME alert headers and
# POCSAG are read too; FLEX and SAME are receive only, always.
RX_PAGER = ('POCSAG512', 'POCSAG1200', 'POCSAG2400')
RX_FLEX = ('FLEX', 'FLEX_NEXT')    # receive only: FLEX decodes message TEXT, and there is no transmit path here
RX_ALERT = ('EAS',)                # SAME alert headers off NOAA weather radio: a public broadcast, receive only
RX_TONE = ('DTMF', 'ZVEI1', 'ZVEI2', 'ZVEI3', 'DZVEI', 'CCIR', 'EEA', 'EIA')
RX_DEMODS = RX_PAGER + RX_FLEX + RX_ALERT + RX_TONE
RX_MAX_SECS = 180.0
CHUNK = 1 << 20
RX_DEV_HZ = 5000.0                 # the deviation a narrow-FM channel is built around: scale to this
RX_TONE_GAIN = 2.0                 # selcall sits around 2.5 kHz deviation, half the pager file's reference
RE_POCSAG = re.compile(r'^(POCSAG\d+):\s*Address:\s*(\d+)\s*Function:\s*(\d+)(?:\s*(Alpha|Numeric):\s*(.*))?$')
RE_TONES = re.compile(r'^(DTMF|ZVEI[123]|DZVEI|CCIR|EEA|EIA):\s*(.+)$')
# FLEX is anchored on the BRACKETED capcode, which is always there, because the header in front varies.
RE_FLEX = re.compile(r'^(FLEX(?:_NEXT)?):\s*(.*?)\[(\d+)\]\s*(\S+)?\s*(.*)$')
RE_EAS = re.compile(r'^(EAS):\s*(.+)$')

# ------------------------------------------------------------------- two-tone sequential paging, our own
# multimon-ng has no decoder for it. It reports the two tones it MEASURED and how long each lasted, and stops
# there: which pager a given pair belongs to is set by that system's own programming. No invented tone chart.
TT_LOW_HZ = 250.0
TT_HIGH_HZ = 3000.0
TT_WIN = 0.050
TT_HOP = 0.025
TT_PURITY = 0.55                   # how much of the window's energy must sit at the peak to count as a tone
TT_DRIFT = 0.03                    # how far the measured frequency may wander inside one run
TT_MIN_RUN = 0.12                  # shorter than this is not a paging tone
TT_A_SECS = (0.3, 2.0)             # the first tone of a pair: the standard is about one second
TT_B_SECS = (1.0, 8.0)             # the second: about three
TT_GAP = 0.35                      # the most silence allowed between the two and still be one page


def tone_runs(audio, rate, lo=TT_LOW_HZ, hi=TT_HIGH_HZ):
    """Every stretch of steady single tone in the audio: its frequency, when it started and how long.

    A paging tone is one frequency held for a long time, which a short window's spectrum shows as a single
    dominant peak. Windows whose peak agrees within a few per cent are joined into a run.
    """
    np = _np()
    a = np.asarray(audio, dtype=np.float64)
    n = int(TT_WIN * rate)
    hop = max(1, int(TT_HOP * rate))
    if len(a) < n * 2:
        return []
    win = np.hanning(n)
    freqs = np.fft.rfftfreq(n, 1.0 / float(rate))
    band = (freqs >= lo) & (freqs <= hi)
    runs, cur = [], None
    for start in range(0, len(a) - n, hop):
        seg = a[start:start + n]
        sp = np.abs(np.fft.rfft(seg * win)) ** 2
        tot = float(sp[band].sum()) + 1e-20
        k = int(np.argmax(np.where(band, sp, 0.0)))
        peak = float(sp[max(0, k - 1):k + 2].sum())
        # Interpolate the peak with a parabola in dB through the three bins: a 50 ms window has 20 Hz bins,
        # and adjacent tones on these systems are only about 3 % apart, so the bin alone is not enough.
        f = float(freqs[k])
        if 0 < k < len(sp) - 1:
            lo_, mid_, hi_ = (np.log(max(sp[k - 1], 1e-30)), np.log(max(sp[k], 1e-30)),
                              np.log(max(sp[k + 1], 1e-30)))
            den = lo_ - 2.0 * mid_ + hi_
            if den != 0:
                shift = 0.5 * (lo_ - hi_) / den
                if abs(shift) <= 1.0:
                    f += shift * (freqs[1] - freqs[0])
        strong = peak / tot >= TT_PURITY and float(np.sqrt(np.mean(seg ** 2))) > 0.01
        if strong and cur is not None and abs(f - cur['hz']) <= TT_DRIFT * cur['hz']:
            cur['n'] += 1
            cur['sum'] += f
            cur['hz'] = cur['sum'] / cur['n']
            cur['end'] = (start + n) / float(rate)
        elif strong:
            if cur is not None and cur['end'] - cur['at'] >= TT_MIN_RUN:
                runs.append(cur)
            cur = {'hz': f, 'sum': f, 'n': 1, 'at': start / float(rate), 'end': (start + n) / float(rate)}
        else:
            if cur is not None and cur['end'] - cur['at'] >= TT_MIN_RUN:
                runs.append(cur)
            cur = None
    if cur is not None and cur['end'] - cur['at'] >= TT_MIN_RUN:
        runs.append(cur)
    return [{'hz': round(r['hz'], 1), 'at': round(r['at'], 2), 'secs': round(r['end'] - r['at'], 2)}
            for r in runs]


def two_tone_in(audio, rate):
    """Two-tone sequential pages: a short tone, then a longer one on a different frequency.

    A single long tone on its own is reported too (an all-call or a group call) rather than thrown away.
    """
    runs = tone_runs(audio, rate)
    out, used = [], set()
    for i in range(len(runs) - 1):
        if i in used:
            continue
        a, b = runs[i], runs[i + 1]
        gap = b['at'] - (a['at'] + a['secs'])
        if (TT_A_SECS[0] <= a['secs'] <= TT_A_SECS[1] and TT_B_SECS[0] <= b['secs'] <= TT_B_SECS[1]
                and 0 <= gap <= TT_GAP and abs(a['hz'] - b['hz']) > TT_DRIFT * a['hz']):
            out.append({'kind': 'pair', 'a_hz': a['hz'], 'b_hz': b['hz'], 'a_secs': a['secs'],
                        'b_secs': b['secs'], 'at': a['at'], 'gap': round(gap, 2)})
            used.add(i)
            used.add(i + 1)
    for i, r in enumerate(runs):
        if i not in used and r['secs'] >= TT_B_SECS[0]:
            out.append({'kind': 'long', 'a_hz': r['hz'], 'b_hz': None, 'a_secs': r['secs'],
                        'b_secs': None, 'at': r['at'], 'gap': None})
    return sorted(out, key=lambda x: x['at'])[:20]


def two_tone_words(t):
    """One line a person can read, with no claim about which pager it is."""
    if t['kind'] == 'long':
        return '%.1f Hz held %.2f s (a single long tone, an all-call on these systems)' % (t['a_hz'],
                                                                                            t['a_secs'])
    return ('%.1f Hz for %.2f s, then %.1f Hz for %.2f s'
            % (t['a_hz'], t['a_secs'], t['b_hz'], t['b_secs']))


def demod_recording(path, out_dir, rate_out=AUDIO_RATE, max_secs=RX_MAX_SECS):
    """A raw I/Q recording frequency-demodulated into one audio file, a megabyte of samples at a time.

    The phase is carried across chunk boundaries so no bit is lost at a join, and the fractional resample
    position is carried too so the output really is 22050 samples a second (decimating by a whole number runs
    a few per cent fast, which POCSAG will not decode).
    """
    import wave
    np = _np()
    with wave.open(str(path), 'rb') as w:
        ch, sw, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        if ch != 2 or sw != 2:
            raise Refused('this needs a raw I/Q recording (2 channels, 16-bit); that one is %d channel%s, '
                          '%d-bit' % (ch, '' if ch == 1 else 's', sw * 8))
        secs = n / float(rate or 1)
        if secs > max_secs:
            raise Refused('that recording is %.0f s; this reads up to %.0f s' % (secs, max_secs))
        if float(rate) < float(rate_out):
            raise Refused('that recording is %d samples a second, which is below the %d this reads'
                          % (rate, rate_out))
        # TWO files at TWO fixed gains, no peak tracking: 5 kHz deviation is full scale for the pager file,
        # 2.5 kHz for the tone file. The pager bursts clip in the tone file, which costs nothing.
        gain = 0.8 / (2 * 3.141592653589793 * RX_DEV_HZ / float(rate))
        out = os.path.join(out_dir, 'audio.raw')
        hot = os.path.join(out_dir, 'audio-hot.raw')
        last, frac = None, 0.0
        with open(out, 'wb') as fh, open(hot, 'wb') as fh2:
            left = n
            while left > 0:
                take = min(left, CHUNK)
                raw = w.readframes(take)
                if not raw:
                    break
                a = np.frombuffer(raw, dtype='<i2').astype(np.float32)
                iq = (a[0::2] + 1j * a[1::2]) / 32768.0
                if last is not None:
                    iq = np.concatenate(([last], iq))
                last = iq[-1]
                d = np.angle(iq[1:] * np.conj(iq[:-1]))
                if len(d) < 2:
                    left -= take
                    continue
                au, frac = to_audio(d, rate, rate_out, frac)
                if not len(au):
                    left -= take
                    continue
                (np.clip(au * gain, -1, 1) * 32767).astype('<i2').tofile(fh)
                (np.clip(au * gain * RX_TONE_GAIN, -1, 1) * 32767).astype('<i2').tofile(fh2)
                left -= take
        return {'path': out, 'hot': hot, 'rate': int(rate_out), 'secs': round(secs, 2),
                'sample_rate': int(rate)}


def signals_in(path, timeout=300, also=None):
    """Every pager address and tone sequence in a recording, with the demodulators that found them.

    also, if given, is called with the demodulation info BEFORE the temporary audio is thrown away, and
    whatever it returns comes back under 'also' (the MDC reader uses this so the expensive demodulation is not
    paid for twice). If it raises, the message comes back under 'also_err' rather than being swallowed.
    """
    import shutil
    if not os.path.isfile(str(path)):
        raise Refused('there is no such recording')
    if not have_multimon():
        raise Refused('multimon-ng is not on this kit, so a recording cannot be read for pagers')
    d = tempfile.mkdtemp(prefix='ops-sigrx-')
    try:
        info = demod_recording(path, d)
        # One pass per TONE family (run together they truncate each other's sequences), and one pass for the
        # three pager rates together with FLEX and the SAME headers (all wide data on a narrow-FM channel).
        text = ''
        groups = ([(RX_PAGER, 'path'), (RX_FLEX, 'path'), (RX_ALERT, 'path')]
                  + [((t,), 'hot') for t in RX_TONE])
        for group, which in groups:
            cmd = [MULTIMON, '-t', 'raw', '-q', '-c']
            for x in group:
                cmd += ['-a', x]
            try:
                r = subprocess.run(cmd + [info[which]], capture_output=True, text=True, timeout=timeout)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise Refused('multimon-ng did not finish: %s' % str(exc)[:60])
            text += (r.stdout or '') + '\n' + (r.stderr or '') + '\n'
        pagers, tones, flex, alerts, seen = [], [], [], [], set()
        # Several demodulators write to the same stream and do not always end a line, so split on the next
        # decoder's own prefix rather than on newlines.
        PREFIX = re.compile(r'(?=(?:%s):)' % '|'.join(RX_DEMODS))
        for ln in PREFIX.split(text):
            ln = ln.strip()
            m = RE_POCSAG.match(ln)
            if m:
                row = {'standard': m.group(1), 'address': int(m.group(2)), 'function': int(m.group(3)),
                       'kind': (m.group(4) or '').lower(), 'message': (m.group(5) or '').strip()}
                key = (row['standard'], row['address'], row['message'])
                if key in seen:
                    for p in pagers:
                        if (p['standard'], p['address'], p['message']) == key:
                            p['count'] += 1
                            break
                    continue
                seen.add(key)
                row['count'] = 1
                pagers.append(row)
                continue
            m = RE_FLEX.match(ln)
            if m:
                flex.append({'standard': m.group(1), 'header': (m.group(2) or '').strip()[:60],
                             'capcode': int(m.group(3)), 'kind': (m.group(4) or '').strip(),
                             'message': (m.group(5) or '').strip()[:200]})
                continue
            m = RE_EAS.match(ln)
            if m:
                alerts.append({'standard': m.group(1), 'text': m.group(2).strip()[:200]})
                continue
            m = RE_TONES.match(ln)
            if m:
                tones.append({'standard': m.group(1), 'digits': m.group(2).strip()})
        twotone = []
        try:
            np = _np()
            raw = np.fromfile(info['hot'], dtype='<i2').astype(np.float64) / 32768.0
            twotone = two_tone_in(raw, AUDIO_RATE)
        except Exception:
            twotone = []
        extra, extra_err = None, ''
        if also is not None:
            try:
                extra = also(info)
            except Exception as exc:
                extra_err = '%s: %s' % (type(exc).__name__, str(exc)[:90])
        return {'file': {'name': os.path.basename(str(path)), 'secs': info['secs'],
                         'sample_rate': info['sample_rate']},
                'pagers': pagers[:40], 'tones': group_tones(tones)[:40], 'also': extra,
                'flex': flex[:40], 'alerts': alerts[:20], 'twotone': twotone,
                'also_err': extra_err,
                'summary': rx_words(info, pagers, group_tones(tones), flex, alerts, twotone)}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def group_tones(tones):
    """One row per sequence heard, naming every standard that read it that way.

    The ZVEI families share their digit tones, so one burst is reported by three or four decoders at once; the
    row carries every reading and the operator picks the family their radios use. Single symbols are dropped.
    """
    by = {}
    for t in tones:
        d = str(t.get('digits') or '').strip()
        if len(d) < 2:
            continue
        by.setdefault(d, []).append(t['standard'])
    out = [{'digits': d, 'standards': sorted(set(v)), 'count': len(v)} for d, v in by.items()]
    return sorted(out, key=lambda r: (-len(r['digits']), r['digits']))


def rx_words(info, pagers, tones, flex=(), alerts=(), twotone=()):
    """One line for the screen."""
    parts = ['%.1f s of samples' % info['secs']]
    if pagers:
        who = sorted({p['address'] for p in pagers})
        parts.append('%d pager message%s to %d address%s (%s)'
                     % (len(pagers), '' if len(pagers) == 1 else 's', len(who),
                        '' if len(who) == 1 else 'es', ', '.join(str(a) for a in who[:5])))
    if tones:
        parts.append('%d tone sequence%s (%s)'
                     % (len(tones), '' if len(tones) == 1 else 's',
                        ', '.join(t['digits'] for t in tones[:4])))
    if flex:
        who = sorted({f['capcode'] for f in flex})
        parts.append('%d FLEX message%s to %d capcode%s (%s)'
                     % (len(flex), '' if len(flex) == 1 else 's', len(who),
                        '' if len(who) == 1 else 's', ', '.join(str(a) for a in who[:4])))
    if twotone:
        pairs = sum(1 for t in twotone if t['kind'] == 'pair')
        parts.append('%d two-tone page%s%s' % (pairs, '' if pairs == 1 else 's',
                                               (' and %d long tone' % (len(twotone) - pairs))
                                               if len(twotone) - pairs else ''))
    if alerts:
        parts.append('%d SAME alert header%s' % (len(alerts), '' if len(alerts) == 1 else 's'))
    if not (pagers or tones or flex or alerts or twotone):
        parts.append('nothing in it: no pager traffic, no tone sequences, no FLEX and no alert headers')
    return ' / '.join(parts)


# =========================================================================================================
# MDC-1200 (ported from Spectral's share/mdc.py). Measured off a reference implementation used as a black
# box; see the module docstring for the account.
# =========================================================================================================
MDC_BAUD = 1200.0
MDC_TONE_0 = 1200.0                # a 0 is the lower tone
MDC_TONE_1 = 1800.0                # a 1 is the upper tone
MDC_SYNC = '1100001001000110110111111011001100101100'      # 0xC246DFB32C, 40 bits
MDC_PREAMBLE_BITS = 55             # with the reference encoder's extra preamble set to zero
MDC_PREAMBLE_STEP = 8              # each unit of extra preamble adds this many bit-times
MDC_BLOCK = 112                    # bits in one block
MDC_AUDIO_RATE = 48000             # audio modes are built at 48 kS/s, not at a megasample
MDC_DEV_HZ = 2500.0                # narrow-FM deviation for the audio when it goes out as I/Q
MDC_MAX_PREAMBLE = 40              # a bounded burst: a third of a second of preamble
MDC_MAX_SECS = 180.0               # the longest recording this will read
MDC_DMIN = 21                      # smallest difference found between two valid frames
MDC_CORRECTS = (MDC_DMIN - 1) // 2 # so this many wrong bits can be put right

# The measured generator: 32 rows of 112 bits, one per input bit (byte 0 bit 0 first, least significant first
# within each byte), and the baseline a frame carries with every input bit clear.
_MDC_ROWS_HEX = (
    '62e18283c2e28003050486648065', '0032e2e18283c2e2800305048664',
    '03324032e2e18283c2e280030504', '028243324032e2e18283c2e28003',
    '0000c0000331403364e742830367', '01b2828280030330c635a4e78306',
    '01824330c2818002853606356562', '32b141824330c281800285360635',
    '031ab2b141824330c28180028536', '029b031ab2b141824330c2818002',
    '000000194319b2b0c78483300304', '0182400000194319b2b0c7848330',
    '0199430000030018c51f72b00601', '0301831b03030002861e051fb335',
    '199a8301831b03030002861e051f', '028fd99a8301831b03030002861e',
    '03024006c1860c0f0505030c0006', '000303024006c1860c0f0505030c',
    '0186000303024006c1860c0f0505', '02828186000303024006c1860c0f',
    '0606c000c1850002850480060003', '00018606c000c185000285048006',
    '000300018606c000c18500028504', '0282400300018606c000c1850002',
    '030f028fd99a8301831b03030002', '0001430f028fd99a8301831b0303',
    '01818001430f028fd99a8301831b', '018d81818001430f028fd99a8301',
    '0181830fc1828000c509c28f181f', '0c0e8303c30cc18306060509030a',
    '01850c0e8303c30cc18306060509', '028481850c0e8303c30cc1830606',
)
_MDC_BASE_HEX = '4280c280028302800486c4860501'

MDC_ROWS = tuple(int(h, 16) for h in _MDC_ROWS_HEX)
MDC_BASE_FIRST = int(_MDC_BASE_HEX, 16)                 # the first block's baseline
MDC_MARKER = 1 << (MDC_BLOCK - 1 - 1)                   # bit 1: set in the first block, clear in the second
MDC_BASE_SECOND = MDC_BASE_FIRST & ~MDC_MARKER
MDC_PARITY_BIT = 1 << (MDC_BLOCK - 1)                   # bit 0: the parity of the block before this one

# Which of the four bytes each input bit belongs to, per block. The second block's own generator was the
# first's with the bytes permuted, so the permutation lives here instead of a second matrix.
_MDC_ORDER_FIRST = tuple(range(32))                                 # op, arg, unit high, unit low
_MDC_ORDER_SECOND = tuple(list(range(0, 16)) + list(range(24, 32)) + list(range(16, 24)))

# Column p as a 32-bit mask of the input bits that reach it: used to solve, built once.
MDC_COLS = tuple(
    sum(1 << i for i in range(32) if (MDC_ROWS[i] >> (MDC_BLOCK - 1 - p)) & 1)
    for p in range(MDC_BLOCK)
)
MDC_FREE = tuple(p for p in range(MDC_BLOCK) if MDC_COLS[p])        # bit 0 carries no input


# ----------------------------------------------------------------------------------------- building a frame
def mdc_check_unit(uid):
    """A unit ID is four digits on the radio's display, which is 16 bits here."""
    n = int(uid)
    if not 0 <= n <= 0xFFFF:
        raise Refused('a unit ID is 0 to 65535 (four hex digits on the radio), not %r' % (uid,))
    return n


def mdc_check_byte(v, what):
    n = int(v)
    if not 0 <= n <= 0xFF:
        raise Refused('%s is one byte, 0 to 255, not %r' % (what, v))
    return n


def mdc_payload_bytes(op, arg, uid):
    """The first block's four bytes: op, arg, then the unit ID LOW byte and high byte (that order was
    measured, and getting it the other way round is the first thing that went wrong here)."""
    op = mdc_check_byte(op, 'the op')
    arg = mdc_check_byte(arg, 'the arg')
    uid = mdc_check_unit(uid)
    return (op, arg, uid & 0xFF, (uid >> 8) & 0xFF)


def _mdc_inputs(four, order):
    """The 32 input bits as one integer, least significant bit of each byte first."""
    v = 0
    for k in range(32):
        if (four[order[k] // 8] >> (order[k] % 8)) & 1:
            v |= 1 << k
    return v


def mdc_block(four, first=True, prev_bits=None):
    """One 112-bit block over four bytes, as a string of '0' and '1'."""
    if len(four) != 4:
        raise Refused('a block carries exactly four bytes, not %d' % len(four))
    four = tuple(mdc_check_byte(b, 'a block byte') for b in four)
    order = _MDC_ORDER_FIRST if first else _MDC_ORDER_SECOND
    v = _mdc_inputs(four, order)
    out = MDC_BASE_FIRST if first else MDC_BASE_SECOND
    for i in range(32):
        if (v >> i) & 1:
            out ^= MDC_ROWS[i]
    if prev_bits is not None:
        out &= ~MDC_PARITY_BIT
        if (sum(1 for c in prev_bits if c == '1') + 1) % 2:
            out |= MDC_PARITY_BIT
    return format(out, '0%db' % MDC_BLOCK)


def mdc_frame_bits(op, arg, uid, extra=None, preamble=0):
    """A whole frame: preamble, sync word, one block, and a second block if there are extra bytes."""
    pre = int(preamble)
    if not 0 <= pre <= MDC_MAX_PREAMBLE:
        raise Refused('extra preamble is 0 to %d units of 8 bit-times, not %r' % (MDC_MAX_PREAMBLE, preamble))
    b1 = mdc_block(mdc_payload_bytes(op, arg, uid), first=True)
    out = '1' * (MDC_PREAMBLE_BITS + MDC_PREAMBLE_STEP * pre) + MDC_SYNC + b1
    if extra is not None:
        ex = tuple(mdc_check_byte(b, 'an extra byte') for b in extra)
        if len(ex) != 4:
            raise Refused('a double packet carries exactly four extra bytes, not %d' % len(ex))
        out += mdc_block(ex, first=False, prev_bits=b1)
    return out


def mdc_frame_secs(bits):
    return len(bits) / MDC_BAUD


# --------------------------------------------------------------------------------------------------- audio
def mdc_audio(bits, rate=MDC_AUDIO_RATE, amp=0.8):
    """The two tones with continuous phase, which is what the radio's own modulator sees.

    The bit boundaries are kept on a float running position and rounded once each, because rounding every
    segment's length on its own drifts by hundreds of samples over a long signal and nothing reads it back.
    """
    np = _np()
    spb = float(rate) / MDC_BAUD
    n = int(round(len(bits) * spb))
    txguard.check_size(n, 'that burst')
    f = np.empty(n, dtype=np.float64)
    pos = 0.0
    for i, b in enumerate(bits):
        a = int(round(pos))
        pos += spb
        z = min(int(round(pos)), n)
        if z > a:
            f[a:z] = MDC_TONE_1 if b == '1' else MDC_TONE_0
    ph = np.cumsum(2.0 * np.pi * f / float(rate))
    return (float(amp) * np.sin(ph)).astype(np.float32)


def mdc_iq(bits, rate=None, dev_hz=MDC_DEV_HZ, amp=0.9, audio_rate=MDC_AUDIO_RATE):
    """On the air: the audio above, frequency-modulated the way the radio would send it."""
    a = mdc_audio(bits, rate=audio_rate)
    return _fm_iq(a, audio_rate, rate or txguard.DEFAULT_RATE, float(dev_hz), amp=amp)


def mdc_for_unit(uid, op=0x01, arg=0x80, extra=None, preamble=0):
    """The ordinary case: say 'this is unit N'. The op and arg are whatever these radios are programmed for
    (0x01/0x80 is the pairing the reference encoder's own examples use for a PTT ID) and are passed straight
    through rather than looked up in a table this module has no authority to invent."""
    return mdc_frame_bits(op, arg, uid, extra=extra, preamble=preamble)


def mdc_send(uid, op=0x01, arg=0x80, extra=None, preamble=0, mhz=433.92, callsign=None, rate=None,
             dry_run=False):
    """Transmit one MDC burst, gated through txguard.send. The unit ID is the single target."""
    bits = mdc_frame_bits(op, arg, uid, extra=extra, preamble=preamble)
    iq = mdc_iq(bits, rate=rate or txguard.DEFAULT_RATE)
    return _send(iq, mhz, target='%04d' % mdc_check_unit(uid), callsign=callsign, kind='mdc',
                 detail='unit %d op %02X arg %02X' % (int(uid), int(op), int(arg)), rate=rate, dry_run=dry_run)


# ------------------------------------------------------------------------------------------------ receiving
def _mdc_mixed(samples, rate):
    """The two tones mixed down and running-summed, once for the whole recording.

    A running sum computed once answers how much of each tone is in any bit period by subtraction, so the
    per-window DFT bin never has to be recomputed a sample at a time in Python.
    """
    np = _np()
    x = np.asarray(samples, dtype=np.float64)
    t = np.arange(len(x))
    out = []
    for f in (MDC_TONE_0, MDC_TONE_1):
        z = x * np.exp(-2j * np.pi * float(f) * t / float(rate))
        out.append(np.concatenate([[0.0 + 0.0j], np.cumsum(z)]))
    return out


def mdc_soft_bits(mix, n_samples, rate, offset=0.0):
    """Bits and a confidence each, from the running sums, at one sub-bit timing."""
    np = _np()
    spb = float(rate) / MDC_BAUD
    n = int((n_samples - offset) / spb)
    if n < len(MDC_SYNC) + MDC_BLOCK:
        return np.zeros(0, dtype=np.uint8), np.zeros(0)
    i = np.arange(n)
    a = (offset + i * spb).astype(np.int64)
    b = np.minimum((offset + (i + 1) * spb).astype(np.int64), n_samples)
    e0 = np.abs(mix[0][b] - mix[0][a]) ** 2
    e1 = np.abs(mix[1][b] - mix[1][a]) ** 2
    tot = e0 + e1 + 1e-18
    return (e1 > e0).astype(np.uint8), np.abs(e1 - e0) / tot


def _mdc_sync_at(bits, tol=4):
    """Where the sync word is, and how many of its bits were wrong. -1 if it is not there."""
    np = _np()
    want = np.array([1 if c == '1' else -1 for c in MDC_SYNC], dtype=np.float64)
    if len(bits) < len(want) + MDC_BLOCK:
        return (len(want) + 1, -1)
    sig = np.where(np.asarray(bits) > 0, 1.0, -1.0)
    corr = np.correlate(sig, want, mode='valid')
    corr = corr[:len(bits) - len(want) - MDC_BLOCK + 1]
    if not len(corr):
        return (len(want) + 1, -1)
    i = int(np.argmax(corr))
    d = int(round((len(want) - corr[i]) / 2.0))
    return (d, i) if d <= tol else (d, -1)


def mdc_demod(samples, rate, phases=8):
    """Find the burst: try sub-bit timings and both tone polarities, keep whichever reads the sync cleanest."""
    spb = float(rate) / MDC_BAUD
    mix = _mdc_mixed(samples, rate)
    n = len(samples)
    best = None
    for p in range(int(phases)):
        off = p * spb / float(phases)
        b, conf = mdc_soft_bits(mix, n, rate, off)
        if not len(b):
            continue
        for inv in (False, True):
            bb = (b ^ 1).astype(b.dtype) if inv else b
            d, at = _mdc_sync_at(bb)
            if at >= 0 and (best is None or d < best['sync_errors']):
                best = {'sync_errors': d, 'sync_at': at, 'bits': bb, 'conf': conf,
                        'inverted': inv, 'offset': off}
    return best


def _mdc_solve_from(positions, y):
    """Take bit positions in the order given, keep the ones that add something, and solve for the inputs.

    Feeding positions in order of the demodulator's confidence picks the most reliable 32 equations there are.
    Returns None if 32 independent ones never turn up.
    """
    piv = {}
    for p in positions:
        c, r = MDC_COLS[p], int(y[p])
        while c:
            b = c.bit_length() - 1
            if b in piv:
                pc, pr = piv[b]
                c ^= pc
                r ^= pr
            else:
                piv[b] = (c, r)
                break
        if len(piv) == 32:
            break
    if len(piv) < 32:
        return None
    x = 0
    for b in sorted(piv):                  # each pivot row's other bits are below it, so climb
        c, r = piv[b]
        v = r
        rest = c ^ (1 << b)
        while rest:
            i = rest.bit_length() - 1
            v ^= (x >> i) & 1
            rest ^= 1 << i
        if v:
            x |= 1 << b
    return x


def _mdc_encode_int(v, first):
    out = MDC_BASE_FIRST if first else MDC_BASE_SECOND
    for i in range(32):
        if (v >> i) & 1:
            out ^= MDC_ROWS[i]
    return out


def _mdc_bytes_of(v, order):
    four = [0, 0, 0, 0]
    for k in range(32):
        if (v >> k) & 1:
            four[order[k] // 8] |= 1 << (order[k] % 8)
    return tuple(four)


def mdc_read_block(bits, conf=None, first=True, tries=150):
    """Read one block: recover its four bytes, correcting what the code can correct.

    Picks its 32 equations from the bits the demodulator was most sure of, solves, re-encodes, and counts
    what is left over, then tries other sets of equations and keeps the best answer. Bit 0 is the parity of
    the block before and bit 1 is the block marker, so neither is scored as a data bit.
    """
    import random
    np = _np()
    b = np.asarray([int(c) for c in bits], dtype=np.uint8) if isinstance(bits, str) else np.asarray(bits)
    if len(b) != MDC_BLOCK:
        raise Refused('a block is %d bits, not %d' % (MDC_BLOCK, len(b)))
    base = MDC_BASE_FIRST if first else MDC_BASE_SECOND
    basebits = np.array([int(c) for c in format(base, '0%db' % MDC_BLOCK)], dtype=np.uint8)
    y = (b ^ basebits)                                   # what the code itself has to explain
    order = _MDC_ORDER_FIRST if first else _MDC_ORDER_SECOND
    score = list(MDC_FREE)
    conf = None if conf is None else np.asarray(conf)
    if conf is not None and len(conf) >= MDC_BLOCK:
        ranked = sorted(score, key=lambda p: -float(conf[p]))
    else:
        ranked = list(score)
    rnd = random.Random(0xC246)
    best = None
    suspect = set()
    for attempt in range(int(tries) + 1):
        if attempt == 0:
            pool = ranked
        elif suspect and best is not None and best[0] <= 2 * MDC_CORRECTS and attempt % 3:
            head = [p for p in ranked if p not in suspect]
            rnd.shuffle(head)
            pool = head + [p for p in ranked if p in suspect]
        else:
            pool = rnd.sample(score, len(score))
        x = _mdc_solve_from(pool, y)
        if x is None:
            continue
        got = _mdc_encode_int(x, first)
        gotbits = np.array([int(c) for c in format(got, '0%db' % MDC_BLOCK)], dtype=np.uint8)
        bad = np.flatnonzero(gotbits[2:] ^ b[2:]) + 2
        wrong = int(len(bad))
        if best is None or wrong < best[0]:
            best = (wrong, x, gotbits)
            suspect = set(int(p) for p in bad)
        if best[0] == 0:
            break
    if best is None:
        return None
    wrong, x, gotbits = best
    if wrong > MDC_CORRECTS:
        return None
    return {'bytes': _mdc_bytes_of(x, order), 'corrected': wrong,
            'bits': ''.join(map(str, gotbits.tolist()))}


def mdc_read_frames(samples, rate, limit=4):
    """Every MDC burst in a stretch of audio, as op / arg / unit and any extra bytes."""
    np = _np()
    out = []
    pos = 0
    data = np.asarray(samples, dtype=np.float64)
    spb = float(rate) / MDC_BAUD
    while len(out) < int(limit):
        r = mdc_demod(data[pos:], rate)
        if r is None:
            break
        at = r['sync_at'] + len(MDC_SYNC)
        bits, conf = r['bits'], r['conf']
        if at + MDC_BLOCK > len(bits):
            break
        one = mdc_read_block(bits[at:at + MDC_BLOCK], conf[at:at + MDC_BLOCK], first=True)
        if one is None:
            pos += int((r['sync_at'] + len(MDC_SYNC)) * spb) + 1
            continue
        op, arg, lo, hi = one['bytes']
        got = {'op': op, 'arg': arg, 'unit': (hi << 8) | lo, 'corrected': one['corrected'],
               'sync_errors': r['sync_errors'], 'inverted': r['inverted'], 'double': False, 'extra': None,
               'at': int(pos + r['offset'] + r['sync_at'] * spb)}
        used = at + MDC_BLOCK
        if used + MDC_BLOCK <= len(bits):
            two = mdc_read_block(bits[used:used + MDC_BLOCK], conf[used:used + MDC_BLOCK], first=False)
            if two is not None:
                want = (sum(1 for c in one['bits'] if c == '1') + 1) % 2
                if int(bits[used]) == want:
                    got['double'] = True
                    got['extra'] = two['bytes']
                    got['corrected'] += two['corrected']
                    used += MDC_BLOCK
        out.append(got)
        pos += int(used * spb) + 1
        if pos >= len(data):
            break
    return out


def mdc_packets_in(path, out_dir=None, timeout=300):
    """Read a raw I/Q recording for MDC bursts, through the same demodulation the pager reader uses."""
    import wave
    tmp = out_dir or tempfile.mkdtemp(prefix='ops-mdc-')
    info = demod_recording(path, tmp, max_secs=MDC_MAX_SECS)
    wav = info['path'] if isinstance(info, dict) else info
    np = _np()
    raw = np.fromfile(wav, dtype='<i2').astype(np.float64) / 32768.0
    return {'rate': int(AUDIO_RATE), 'frames': mdc_read_frames(raw, AUDIO_RATE), 'audio': wav}


def mdc_describe(f):
    """One line a person can read, with no claim about what the op byte means."""
    s = 'unit %04d' % f['unit'] if f['unit'] < 10000 else 'unit %d' % f['unit']
    s += '  op %02X arg %02X' % (f['op'], f['arg'])
    if f.get('double') and f.get('extra'):
        s += '  extra %s' % ' '.join('%02X' % b for b in f['extra'])
    if f.get('corrected'):
        s += '  (%d bit%s corrected)' % (f['corrected'], '' if f['corrected'] == 1 else 's')
    return s


def mdc_self_check(rate=MDC_AUDIO_RATE, errors=(0, 1, 3, 6, 10)):
    """The closed loop, on the kit, with no reference implementation needed: build a frame, modulate it,
    demodulate it, read it back, and do it again with bits deliberately broken."""
    cases = []
    for uid, op, arg, extra in ((1234, 0x01, 0x80, None), (65535, 0x55, 0xAA, (1, 2, 3, 4)),
                                (1, 0x23, 0x00, None)):
        bits = mdc_frame_bits(op, arg, uid, extra=extra)
        a = mdc_audio(bits, rate=rate)
        got = mdc_read_frames(a, rate)
        ok = (len(got) == 1 and got[0]['unit'] == uid and got[0]['op'] == op and got[0]['arg'] == arg
              and (extra is None or tuple(got[0]['extra'] or ()) == extra))
        cases.append(('unit %d%s' % (uid, ' double' if extra else ''), ok, 0))
    bits = mdc_frame_bits(0x01, 0x80, 4321)
    for e in errors:
        broken = list(bits)
        start = MDC_PREAMBLE_BITS + len(MDC_SYNC)
        rnd = __import__('random').Random(e or 1)
        for p in rnd.sample(range(start, start + MDC_BLOCK), e):
            broken[p] = '1' if broken[p] == '0' else '0'
        a = mdc_audio(''.join(broken), rate=rate)
        got = mdc_read_frames(a, rate)
        ok = len(got) == 1 and got[0]['unit'] == 4321
        cases.append(('%d bits broken' % e, ok, e))
    return cases


# =========================================================================================================
# the amateur transmit mic (ported from Spectral's share/hammic.py)
# =========================================================================================================
# The transmit engine (ops_agent/txstream) takes a `mic` function returning the next block of audio. This
# reads the kit's own USB microphone as 48 kHz mono 16-bit and hands back one block as floats, blocking until
# the microphone has that much audio, which paces a live transmission to real time. It opens no radio and
# transmits nothing; the capture command is overridable (DIGI_HAM_MIC) so the tests exercise it without a real
# microphone.
MIC_RATE = 48000
MIC_CH = 1


def ham_mic_cmd(rate=MIC_RATE):
    """How to capture the default microphone as raw 16-bit mono at `rate`: pw-record if PipeWire is there, else
    arecord off the default device. DIGI_HAM_MIC overrides the whole thing."""
    env = os.environ.get('DIGI_HAM_MIC')
    if env:
        import shlex
        return shlex.split(env)
    from shutil import which
    if which('pw-record'):
        return ['pw-record', '--rate', str(rate), '--channels', str(MIC_CH), '--format', 's16', '--raw',
                '--latency', '100ms', '-']
    return ['arecord', '-q', '-t', 'raw', '-f', 'S16_LE', '-r', str(rate), '-c', str(MIC_CH), '-']


def _mic_f32(raw, np):
    return (np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0)


class MicReader:
    """A microphone as blocks of audio. start() opens the capture, read(n) returns n float samples (or None
    when the microphone has stopped), stop() closes it. Robust to the microphone not being there: read()
    returns None and the caller sends silence."""

    def __init__(self, cmd=None, rate=MIC_RATE):
        self.cmd = cmd or ham_mic_cmd(rate)
        self.rate = rate
        self.proc = None
        self.err = ''

    def start(self):
        import subprocess as sp
        try:
            self.proc = sp.Popen(self.cmd, stdout=sp.PIPE, stderr=sp.DEVNULL, bufsize=0)
        except OSError as exc:
            self.proc, self.err = None, str(exc)[:80]
        return self.proc is not None

    def read(self, n):
        """n audio samples as a float array (-1..1), or None when the microphone has ended. Blocks for the
        audio."""
        if self.proc is None or self.proc.stdout is None:
            return None
        import numpy as np
        want = int(n) * 2                                 # 16-bit mono
        buf = b''
        while len(buf) < want:
            chunk = self.proc.stdout.read(want - len(buf))
            if not chunk:                                 # the capture ended: hand back whole samples only
                buf = buf[:len(buf) & ~1]
                return _mic_f32(buf, np) if buf else None
            buf += chunk
        return _mic_f32(buf, np)

    def block_reader(self, block):
        """A zero-argument function returning one `block` of samples: what txstream.Stream wants for `mic`."""
        return lambda: self.read(block)

    def stop(self):
        import subprocess as sp
        if self.proc is not None:
            try:
                self.proc.terminate()
                try:
                    self.proc.wait(2)
                except sp.TimeoutExpired:
                    self.proc.kill()
            except Exception:
                pass
            self.proc = None

    def alive(self):
        return self.proc is not None and self.proc.poll() is None
