# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Reading 406 MHz Cospas-Sarsat distress beacons (EPIRB, ELT, PLB) out of a recording. RECEIVE ONLY.

Ported from Spectral's share/epirb.py. The frame, sync patterns, modulation, BCH(82,61) and BCH(38,26)
codes and both position layouts follow Cospas-Sarsat C/S T.001 (Issue 4 Rev. 4, February 2019, and
Issue 4 Rev. 14, 15 October 2026, which agree on every figure used here).

Rules kept from the original:
  * There is no transmit path and no burst synthesiser in this module. A synthesiser exists only in
    tests/test_epirb.py as a signal source; a fake beacon is a false distress alert.
  * Nothing is saved. Beacon IDs are reported to the caller and never persisted here.

Additions for Ops: UK (MCA, MIDs 232 to 235) country handling, a country name for the MID, an operator
banner that says when a reading is a real alert and who to call, reading our own cu8 recordings and
their sidecars as well as 16-bit I/Q WAV, decimating wideband dongle captures before the phase search,
and a cached single-bit syndrome table so error correction is not rebuilt for every burst.
"""
from contextlib import contextmanager
import functools
import json
import os
import re

BITS_SHORT, BITS_LONG = 112, 144
SYNC_BITS = '111111111111111'           # fifteen ones
FRAME_NORMAL = '000101111'
FRAME_TEST = '011010000'                # the last eight complemented: a self-test, not an alert
BAUD = 400.0
CHIPS = 2                               # biphase-L: two chips a bit
CARRIER_MS = 160.0
BAND_MHZ = (406.0, 406.1)
BCH1_G = 0b1001101101100111100011       # 22 bits
BCH2_G = 0b1010100111001                # 13 bits
BCH1_BITS, BCH2_BITS = 21, 12
PDF1 = (25, 85)                         # inclusive, 1-based, as the specification numbers them
BCH1 = (86, 106)
PDF2 = (107, 132)
BCH2 = (133, 144)
MAX_SECS = 180.0
CHUNK = 1 << 20
# Protocol codes. Location protocols use four bits (37-40), user protocols three (37-39).
LOC_PROTOCOL = {0b0010: 'EPIRB, MMSI', 0b0011: 'ELT, 24-bit aircraft address',
                0b0101: 'ELT, operator designator and serial', 0b0110: 'EPIRB, serial',
                0b0111: 'PLB, serial', 0b0100: 'ELT, serial', 0b1000: 'ELT, national',
                0b1100: 'ship security', 0b1110: 'TEST', 0b1101: 'RLS', 0b1001: 'ELT(DT)', 0b1010: 'EPIRB, national',
                0b1011: 'PLB, national', 0b1111: 'TEST (national)'}
USER_PROTOCOL = {0b010: 'maritime (MMSI or radio call sign)', 0b110: 'radio call sign',
                 0b001: 'aircraft nationality and registration', 0b011: 'serial (ELT, PLB, EPIRB)',
                 0b111: 'TEST'}


class Refused(Exception):
    """The recording or the request is not something this can read. Nothing is written."""


def _np():
    try:
        import numpy as np
    except ImportError:
        raise Refused('NumPy could not load. Check the Beacon recordings feature and its dependencies.')
    return np


# ---------------------------------------------------------------------------------------------------------
# the error-correcting codes
# ---------------------------------------------------------------------------------------------------------
def bch(bits, gen, nparity):
    """The check field for a run of data bits: the remainder of (data << nparity) / gen, modulo 2."""
    s = ''.join(c for c in str(bits) if c in '01')
    if not s:
        raise Refused('there are no bits to protect')
    glen = gen.bit_length()
    v = int(s, 2) << nparity
    for i in range(len(s) + nparity - 1, nparity - 1, -1):
        if v & (1 << i):
            v ^= gen << (i - glen + 1)
    return format(v & ((1 << nparity) - 1), '0%db' % nparity)


def syndrome(field, gen, nparity):
    """Zero when the whole protected field (data followed by its check bits) is consistent."""
    s = ''.join(c for c in str(field) if c in '01')
    glen = gen.bit_length()
    v = int(s, 2)
    for i in range(len(s) - 1, glen - 2, -1):
        if v & (1 << i):
            v ^= gen << (i - glen + 1)
    return v & ((1 << nparity) - 1)


@functools.lru_cache(maxsize=8)
def _single_table(n, gen, nparity):
    """Syndrome of a single wrong bit at each position of an n-bit field (the code is linear)."""
    table = {}
    for i in range(n):
        table[_syn_int(1 << (n - 1 - i), n, gen, nparity)] = i
    return table


def _syn_int(v, n, gen, nparity):
    glen = gen.bit_length()
    for i in range(n - 1, glen - 2, -1):
        if v & (1 << i):
            v ^= gen << (i - glen + 1)
    return v & ((1 << nparity) - 1)


def correct(field, gen, nparity, max_errors=2):
    """Find and fix up to `max_errors` wrong bits in a protected field.

    By syndrome table rather than by a full algebraic decoder: the syndrome of a single wrong bit at each
    position is precomputed, so one error is a lookup and two are a pairwise match. That is the honest
    extent of it - BCH-1 can correct three in principle and this stops at two, which the result says.

    Returns (fixed bits, [positions], True) or (the field unchanged, [], False).
    """
    s = ''.join(c for c in str(field) if c in '01')
    n = len(s)
    if syndrome(s, gen, nparity) == 0:
        return s, [], True
    single = _single_table(n, gen, nparity)
    want = syndrome(s, gen, nparity)
    if want in single:
        i = single[want]
        return s[:i] + ('1' if s[i] == '0' else '0') + s[i + 1:], [i], True
    if max_errors >= 2:
        keys = list(single)
        for a in keys:
            b = want ^ a
            if b in single and single[b] != single[a]:
                i, j = sorted((single[a], single[b]))
                out = list(s)
                for k in (i, j):
                    out[k] = '1' if out[k] == '0' else '0'
                out = ''.join(out)
                if syndrome(out, gen, nparity) == 0:
                    return out, [i, j], True
    return s, [], False


# ---------------------------------------------------------------------------------------------------------
# the message
# ---------------------------------------------------------------------------------------------------------
def _slice(bits, a, b):
    """Bits a..b inclusive, numbered from 1 the way the specification numbers them."""
    return bits[a - 1:b]


# C/S T.001 Annex A: for the location protocols the position bits inside bits 26-85 are replaced by their
# default values, so the 15 Hex ID stays the same wherever the beacon is.
STANDARD_LOC_CODES = (0b0010, 0b0011, 0b0100, 0b0101, 0b0110, 0b0111, 0b1100, 0b1110)
NATIONAL_LOC_CODES = (0b1000, 0b1010, 0b1011, 0b1111)
STANDARD_DEFAULT = (65, '0111111111' + '01111111111')                       # bits 65-85
USER_LOC_DEFAULT = '0' + '1111111' + '0000' + '0' + '11111111' + '0000'     # bits 108-132: no fix
RLS_ELTDT_CODES = (0b1101, 0b1001)
RLS_ELTDT_DEFAULT = (67, '0111111110' + '111111111')                            # bits 67-85
NATIONAL_DEFAULT = (59, '0111111100000' + '01111111100000')                 # bits 59-85


def hex_id(bits):
    """The 15 Hex ID: bits 26-85 with any position bits set to their defaults (C/S T.001), which is what a
    rescue coordination centre looks the beacon up by."""
    v = _slice(bits, 26, 85)
    if len(v) != 60:
        return ''
    if v[0] == '0':                                   # bit 26: location protocol
        code = int(_slice(bits, 37, 40), 2)
        default = STANDARD_DEFAULT if code in STANDARD_LOC_CODES else \
            NATIONAL_DEFAULT if code in NATIONAL_LOC_CODES else \
            RLS_ELTDT_DEFAULT if code in RLS_ELTDT_CODES else None
        if default:
            at, pat = default
            v = v[:at - 26] + pat
    return '%015X' % int(v, 2)


def position_standard(bits):
    """Coarse position from PDF-1 and the offset from PDF-2, for the location protocols (Figure A8)."""
    lat_ns, lat_deg = _slice(bits, 65, 65), _slice(bits, 66, 74)
    lon_ew, lon_deg = _slice(bits, 75, 75), _slice(bits, 76, 85)
    if len(lon_deg) != 10:
        return None
    lat = int(lat_deg, 2) * 0.25
    lon = int(lon_deg, 2) * 0.25
    fine = None
    if len(bits) >= BITS_LONG:
        dlat_sign, dlat_min, dlat_sec = _slice(bits, 113, 113), _slice(bits, 114, 118), _slice(bits, 119, 122)
        dlon_sign, dlon_min, dlon_sec = _slice(bits, 123, 123), _slice(bits, 124, 128), _slice(bits, 129, 132)
        if len(dlon_sec) == 4:
            dla = (int(dlat_min, 2) + int(dlat_sec, 2) * 4 / 60.0) / 60.0
            dlo = (int(dlon_min, 2) + int(dlon_sec, 2) * 4 / 60.0) / 60.0
            # the offset sign: 0 is minus, 1 is plus, and it is applied to the MAGNITUDE, so a westerly
            # longitude plus an offset goes further west (the specification spells this out with examples)
            lat += dla if dlat_sign == '1' else -dla
            lon += dlo if dlon_sign == '1' else -dlo
            fine = True
    return {'lat': round(lat * (-1 if lat_ns == '1' else 1), 5),
            'lon': round(lon * (-1 if lon_ew == '1' else 1), 5),
            'resolution': '4 seconds' if fine else '15 minutes (no offset in this message)',
            'from': 'standard location protocol'}


def position_user(bits):
    """The position itself, out of PDF-2, for the user-location protocols (Figure A7).

    This is the layout the specification's own BCH-2 worked example uses, so it is checked by that example.
    """
    if len(bits) < BITS_LONG:
        return None
    ns, deg, minutes = _slice(bits, 108, 108), _slice(bits, 109, 115), _slice(bits, 116, 119)
    ew, dego, mino = _slice(bits, 120, 120), _slice(bits, 121, 128), _slice(bits, 129, 132)
    if len(mino) != 4:
        return None
    lat = int(deg, 2) + int(minutes, 2) * 4 / 60.0
    lon = int(dego, 2) + int(mino, 2) * 4 / 60.0
    return {'lat': round(lat * (-1 if ns == '1' else 1), 5),
            'lon': round(lon * (-1 if ew == '1' else 1), 5),
            'resolution': '4 minutes', 'from': 'user-location protocol',
            'source': 'internal' if _slice(bits, 107, 107) == '1' else 'external'}


def decode(bits, self_test=False):
    """A whole transmission as its parts.

    `bits` is the complete 112 or 144 bits INCLUDING the 24 sync bits, so every index here is the
    specification's own bit number. Passing only the part after the sync puts every field 24 bits out, which
    is the first thing that went wrong building this.
    """
    s = ''.join(c for c in str(bits) if c in '01')
    if len(s) not in (BITS_SHORT, BITS_LONG):
        raise Refused('a beacon transmission is %d or %d bits in all, the 24 sync bits included; this is %d'
                      % (BITS_SHORT, BITS_LONG, len(s)))
    out = {'bits': len(s), 'self_test': bool(self_test)}
    # the first protected field
    field1 = _slice(s, PDF1[0], BCH1[1])
    fixed1, where1, ok1 = correct(field1, BCH1_G, BCH1_BITS)
    out['bch1'] = {'ok': ok1, 'corrected': where1, 'was': _slice(s, BCH1[0], BCH1[1]),
                   'recomputed': bch(_slice(s, PDF1[0], PDF1[1]), BCH1_G, BCH1_BITS)}
    if where1:
        s = s[:PDF1[0] - 1] + fixed1 + s[BCH1[1]:]
    # every field is read from the corrected message, never from the raw bits
    long_msg = _slice(s, 25, 25) == '1'
    out.update({'format': 'long' if long_msg else 'short',
           'format_flag': _slice(s, 25, 25), 'protocol_flag': _slice(s, 26, 26),
           'country': int(_slice(s, 27, 36), 2), 'hex_id': hex_id(s)})
    if _slice(s, 26, 26) == '0':
        code = int(_slice(s, 37, 40), 2)
        out['protocol'] = LOC_PROTOCOL.get(code, 'location protocol, code %s' % _slice(s, 37, 40))
        out['protocol_bits'] = _slice(s, 37, 40)
        out['kind'] = 'location'
    else:
        code = int(_slice(s, 37, 39), 2)
        out['protocol'] = USER_PROTOCOL.get(code, 'user protocol, code %s' % _slice(s, 37, 39))
        out['protocol_bits'] = _slice(s, 37, 39)
        out['kind'] = 'user'
    if long_msg and len(s) < BITS_LONG:
        # the corrected format flag says long, but only a short frame was captured: PDF-2 is missing, so the
        # reading cannot be trusted
        out['bch2'] = {'ok': False, 'corrected': [], 'was': '', 'recomputed': ''}
        out['position'] = None
    elif long_msg:
        field2 = _slice(s, PDF2[0], BCH2[1])
        fixed2, where2, ok2 = correct(field2, BCH2_G, BCH2_BITS)
        out['bch2'] = {'ok': ok2, 'corrected': where2, 'was': _slice(s, BCH2[0], BCH2[1]),
                       'recomputed': bch(_slice(s, PDF2[0], PDF2[1]), BCH2_G, BCH2_BITS)}
        if where2:
            s = s[:PDF2[0] - 1] + fixed2
        if out['kind'] == 'user':
            out['position'] = None if _slice(s, 108, 132) == USER_LOC_DEFAULT else position_user(s)
        elif code in STANDARD_LOC_CODES and _slice(s, 65, 85) != STANDARD_DEFAULT[1]:
            out['position'] = position_standard(s)
        else:
            out['position'] = None      # no fix (default bits) or a layout not decoded here
        if out['kind'] == 'location':
            out['homing_121'] = _slice(s, 112, 112) == '1'
    else:
        out['position'] = None
    # C/S T.001 Annex A, A3.3.7 and A3.3.8. Only the corrected fields count.
    if out['kind'] == 'location':
        if ((code == 0b1101 and _slice(s, 41, 42) == '11') or
                (code == 0b1001 and _slice(s, 43, 66) in ('0' * 24, '1' * 24))):
            out['protocol'] += ' TEST'
        if code == 0b1001 and _slice(s, 67, 85) == '1111110101111111010':
            out['cancellation'] = True
    out['message'] = s
    return out


# ---------------------------------------------------------------------------------------------------------
# countries and the operator banner (Ops additions)
# ---------------------------------------------------------------------------------------------------------
# ITU Maritime Identification Digits. Only the ones an operator in or near the UK is likely to meet are
# named; anything else is reported by number. 232 to 235 are all the United Kingdom.
UK_MIDS = (232, 233, 234, 235)
MID_NAMES = {232: 'United Kingdom', 233: 'United Kingdom', 234: 'United Kingdom', 235: 'United Kingdom',
             250: 'Ireland', 226: 'France', 227: 'France', 228: 'France', 211: 'Germany', 218: 'Germany',
             244: 'Netherlands', 245: 'Netherlands', 246: 'Netherlands', 205: 'Belgium', 219: 'Denmark',
             220: 'Denmark', 257: 'Norway', 258: 'Norway', 259: 'Norway', 265: 'Sweden', 266: 'Sweden',
             224: 'Spain', 225: 'Spain', 263: 'Portugal', 247: 'Italy', 231: 'Faroe Islands',
             236: 'Gibraltar', 338: 'United States', 366: 'United States', 367: 'United States',
             368: 'United States', 369: 'United States', 316: 'Canada', 503: 'Australia',
             512: 'New Zealand'}
UK_COASTGUARD = ('A saved recording cannot establish a current emergency. '
                 'For a UK emergency at sea call 999 and ask for the Coastguard.')


def country(mid):
    """Name and UK flag for a Maritime Identification Digit."""
    try:
        mid = int(mid)
    except (TypeError, ValueError):
        return {'mid': None, 'name': 'unknown', 'uk': False}
    return {'mid': mid, 'name': MID_NAMES.get(mid, 'MID %d' % mid), 'uk': mid in UK_MIDS}


def reliable(m):
    """True when every BCH field present checked out (after correction)."""
    if not m:
        return False
    b1 = m.get('bch1') or {}
    if not b1.get('ok'):
        return False
    if (m.get('bits') == BITS_LONG or m.get('format') == 'long') and not (m.get('bch2') or {}).get('ok'):
        return False
    return True


def banner(m):
    """The operator banner: (level, text). level is 'alert', 'test', 'unreliable' or 'none'."""
    if not m:
        return 'none', ''
    if not reliable(m):
        return 'unreliable', ('Beacon-like burst, but error correction failed: do not act on this ID or '
                              'position.')
    if m.get('cancellation'):
        return 'cancellation', 'Recorded cancellation pattern. Current status unknown.'
    if is_test(m):
        return 'test', 'Self-test beacon: not a distress alert.'
    c = country(m.get('country'))
    where = ''
    p = m.get('position')
    if p:
        where = ' at %.4f, %.4f' % (p['lat'], p['lon'])
    head = 'Recorded 406 MHz distress signal, country code for %s%s. ' % (c['name'], where)
    return 'alert', head + UK_COASTGUARD


NOTIFY_SOURCE = 'epirb'


def notification(m):
    """A notification payload {"source", "title", "body", "level"} for a reading, or None.

    Only a clean, non-test reading raises a notification at all: a self-test is not an alert and a reading
    whose error correction failed must not look like one. A UK-registered beacon says so in the title."""
    level, text = banner(m)
    if level != 'alert':
        return None
    c = country(m.get('country'))
    title = 'Recorded beacon %s%s' % (m.get('hex_id') or '?', ' (UK)' if c['uk'] else ' (%s)' % c['name'])
    return {'source': NOTIFY_SOURCE, 'title': title, 'body': text, 'level': 'hot'}


def is_test(m):
    """A self-test burst or a test-protocol message: never a distress alert."""
    if m.get('self_test') or 'TEST' in str(m.get('protocol') or ''):
        return True
    return (m.get('kind'), m.get('protocol_bits')) in (('location', '1110'), ('location', '1111'), ('user', '111'),
                                                     ('user', '000'))     # orbitography / calibration


def event(m):
    """The decoder event for the watch list: fields by name and the one-line reading as text, or None for a
    self-test or a reading whose error correction failed, which must never be matched against the watch list."""
    if not m or m.get('cancellation') or is_test(m) or not reliable(m):
        return None
    p = m.get('position') or {}
    fields = {'hex_id': m.get('hex_id') or '', 'country': m.get('country'),
              'country_name': country(m.get('country'))['name'], 'protocol': m.get('protocol') or '',
              'self_test': bool(m.get('self_test')), 'reliable': reliable(m)}
    if p:
        fields['lat'], fields['lon'] = p.get('lat'), p.get('lon')
    return {'kind': 'beacon', 'fields': fields, 'text': words(m)}


def words(m):
    """One line for the screen: what an operator needs to read off it and nothing more."""
    if not m:
        return 'nothing read'
    c = country(m.get('country'))
    parts = ['SELF-TEST beacon' if is_test(m) else 'Recorded 406 MHz burst',
             '%s message' % m.get('format'),
             'country %s (%s)' % (m.get('country'), c['name']),
             m.get('protocol') or '?',
             '15 Hex ID %s' % m.get('hex_id')]
    p = m.get('position')
    if p:
        parts.append('%.4f, %.4f (to %s)' % (p['lat'], p['lon'], p['resolution']))
    if reliable(m):
        fixed = len((m.get('bch1') or {}).get('corrected') or []) + \
            len((m.get('bch2') or {}).get('corrected') or [])
        parts.append('error correction clean' if not fixed else
                     '%d bit%s corrected' % (fixed, '' if fixed == 1 else 's'))
    else:
        parts.append('ERROR CORRECTION FAILED: treat the reading as unreliable')
    return ' · '.join(parts)


# ---------------------------------------------------------------------------------------------------------
# reading it out of a recording
# ---------------------------------------------------------------------------------------------------------
TARGET_RATE = 48000


def mhz_of(path):
    """Centre frequency from the sidecar, our file name ('...-406.025MHz') or Spectral's 'baseband_NHz'."""
    p = str(path or '')
    side = os.path.splitext(p)[0] + '.json'
    try:
        with open(side, encoding='utf-8') as fh:
            data = json.load(fh)
        for k in ('freq_hz', 'frequency_hz', 'centre_hz', 'center_hz'):
            if isinstance(data, dict) and data.get(k):
                return float(data[k]) / 1e6
    except (OSError, ValueError, TypeError, OverflowError):
        pass
    name = os.path.basename(p)
    m = re.search(r'(\d+(?:\.\d+)?)MHz', name)
    if m:
        return float(m.group(1))
    m = re.search(r'baseband_(\d+)Hz', name, re.I)
    return (int(m.group(1)) / 1e6) if m else None


def _rate_of(path):
    try:
        with open(os.path.splitext(str(path))[0] + '.json', encoding='utf-8') as fh:
            data = json.load(fh)
        return int(data.get('sample_rate') or 0) or None
    except (OSError, ValueError, AttributeError, TypeError, OverflowError):
        return None


@contextmanager
def _iq_source(path, sample_rate, max_secs):
    """Keep a single file open for both the envelope and the individual bursts."""
    import wave
    np = _np()
    p = str(path or '')
    if not os.path.isfile(p):
        raise Refused('there is no such recording')
    wav = p.lower().endswith('.wav')
    try:
        source = wave.open(p, 'rb') if wav else open(p, 'rb')
    except (wave.Error, EOFError, OSError) as exc:
        raise Refused('cannot open this recording (%s)' % str(exc)[:60]) from exc
    with source:
        if wav:
            if source.getnchannels() != 2 or source.getsampwidth() != 2:
                raise Refused('this needs a raw I/Q recording (2 channels, 16-bit)')
            rate, count = source.getframerate(), source.getnframes()
        else:
            rate = sample_rate or _rate_of(p)
            if not rate:
                raise Refused('the sample rate is unknown: no sidecar and none given')
            size = os.fstat(source.fileno()).st_size
            if size % 2:
                raise Refused('incomplete I/Q sample at the end of the recording')
            count = size // 2
        if not isinstance(rate, (int, float)) or not 1 <= rate <= 10000000:
            raise Refused('invalid or unsupported sample rate')
        rate = int(rate)
        if not count:
            raise Refused('the recording is empty')
        if max_secs and count / rate > max_secs:
            raise Refused('that recording is %.0f s; this reads up to %.0f s' % (count / rate, max_secs))

        def read(start, stop):
            frames = stop - start
            if wav:
                source.setpos(start)
                raw = source.readframes(frames)
            else:
                source.seek(start * 2)
                raw = source.read(frames * 2)
            if len(raw) != frames * (4 if wav else 2):
                raise Refused('recording ended before the expected sample count')
            data = np.frombuffer(raw, dtype='<i2' if wav else np.uint8).astype(np.float32)
            if not wav:
                data -= 127.5
            data /= 32768.0 if wav else 127.5
            return data.view(np.complex64)

        yield read, count, rate


def load_iq(path, sample_rate=None, max_secs=None):
    """Read a whole I/Q clip when explicitly requested."""
    with _iq_source(path, sample_rate, max_secs) as (read, count, rate):
        return read(0, count), rate


def _burst_windows(read, count, rate):
    """Keep one magnitude per millisecond, then apply the 10 ms window across block boundaries."""
    np = _np()
    stride = max(1, round(rate / 1000))
    block = max(1, CHUNK // stride) * stride
    levels = np.empty((count + stride - 1) // stride, dtype=np.float32)
    for start in range(0, count, block):
        mag = np.abs(read(start, min(start + block, count)))
        n = len(mag) // stride
        offset = start // stride
        levels[offset:offset + n] = mag[:n * stride].reshape(n, stride).mean(axis=1)
        if len(mag) % stride:
            levels[offset + n] = mag[n * stride:].mean()
    width = min(len(levels), max(1, round(rate * 0.01 / stride)))
    env = np.convolve(levels, np.ones(width) / width, mode='same')
    med = float(np.median(env))
    thr = med + 4 * (float(np.median(np.abs(env - med))) + 1e-9)
    loud = env > max(thr, float(np.max(env)) * 0.25)
    edges = np.flatnonzero(np.diff(np.concatenate(([0], loud.astype(np.int8), [0]))))
    for left, right in zip(edges[0::2], edges[1::2]):
        yield int(left) * stride, min(count, int(right) * stride)


def narrow(iq, rate, target=TARGET_RATE):
    """Mix the strongest carrier to zero and decimate a wideband burst to about `target` samples a second.

    A dongle records 406.0 to 406.1 MHz at a megasample or more; the message is 800 chips a second. A
    boxcar average over each decimation block is ample filtering for that and keeps it numpy only.
    """
    np = _np()
    a = np.asarray(iq)
    if rate <= 2 * target:
        return a, rate
    step = int(rate // target)
    n = 1 << int(np.floor(np.log2(min(len(a), 1 << 20))))
    sp = np.abs(np.fft.fft(a[:n] * np.hanning(n)))
    k = int(np.argmax(sp))
    if k > n // 2:
        k -= n
    off = k * float(rate) / n
    out = np.empty(len(a) // step, dtype=np.complex64)
    block = max(1, CHUNK // step)
    for start in range(0, len(out), block):
        stop = min(start + block, len(out))
        lo, hi = start * step, stop * step
        t = np.arange(lo, hi) / float(rate)
        base = a[lo:hi] * np.exp(-2j * np.pi * off * t)
        out[start:stop] = base.reshape(-1, step).mean(axis=1)
    return out, rate / float(step)


def phase_of(iq, rate):
    """The carrier taken out, leaving the phase modulation: this is what biphase-L rides on.

    The samples are TRIMMED TO THE BURST first, and that is not tidiness. Phase is meaningless where there
    is no signal: ten milliseconds of noise on either end unwraps into whatever it likes, and the straight
    line fitted to take the carrier drift out then tilts the whole burst with it. Trimmed, the same burst
    reads perfectly; untrimmed, it would not decode at all - which is exactly what happened the first time
    a burst was read out of a whole recording rather than on its own.

    After trimming, the carrier is the strongest bin of the burst's own spectrum, removed; what is left
    swings between about +1.1 and -1.1 radians.
    """
    np = _np()
    a = np.asarray(iq)
    if len(a) < int(rate * 0.05):
        raise Refused('that is too short to hold a beacon burst')
    mag = np.abs(a)
    strong = mag > 0.5 * float(np.median(np.sort(mag)[-max(1, len(mag) // 10):]))
    where = np.where(strong)[0]
    if len(where) > int(rate * 0.05):
        # exactly to the strong region and no further in: trimming a couple of milliseconds off the inside
        # as well looked tidier and cost the last bit of the message (111 of 112 came back clean).
        a = a[where[0]:where[-1] + 1]
        if len(a) < int(rate * 0.05):
            raise Refused('the burst is too short once its quiet ends are trimmed')
    n = 1 << int(np.floor(np.log2(min(len(a), 1 << 20))))      # the largest power of two that FITS
    sp = np.fft.fftshift(np.abs(np.fft.fft(a[:n] * np.hanning(n))))
    k = int(np.argmax(sp)) - n // 2
    off = k * float(rate) / n
    t = np.arange(len(a)) / float(rate)
    base = a * np.exp(-2j * np.pi * off * t)
    ph = np.unwrap(np.angle(base))
    # take out any residual slope, so the two phase states sit either side of zero
    if len(ph) > 2:
        sl = np.polyfit(np.arange(len(ph)), ph, 1)
        ph = ph - np.polyval(sl, np.arange(len(ph)))
    return ph.astype(np.float32), off


def bits_from_phase(ph, rate, baud=BAUD):
    """Biphase-L bits out of the phase signal, by trying every bit-clock offset and both senses.

    No phase-locked loop: a burst is under four hundred milliseconds, the sync is twenty-four known bits, and
    a plain search over the clock offset finds it or there is nothing there. The two modulation senses are
    both tried for the same reason a real receiver must - the absolute phase of a received carrier is not
    knowable, so the sync pattern is what settles which way round it is.
    """
    np = _np()
    chip = float(rate) / (baud * CHIPS)
    nchips = int(len(ph) / chip)
    if nchips < 2 * (24 + BITS_SHORT):
        raise Refused('that is too short to hold a beacon message')
    best = None
    for frac in np.arange(0.0, 1.0, 0.1):
        idx = ((np.arange(nchips) + frac) * chip).astype(int)
        idx = idx[idx < len(ph)]
        lev = ph[idx]
        for sense in (1, -1):
            c = (lev * sense > 0).astype(np.int8)
            # biphase-L: a bit is two chips, and they must differ. 10 is one value, 01 the other.
            pairs = c[:len(c) // 2 * 2].reshape(-1, 2)
            good = pairs[:, 0] != pairs[:, 1]
            bits = ''.join('1' if (a and not b) else '0' if (b and not a) else 'x'
                           for a, b in pairs)
            for start in (0, 1):
                s = bits[start:] if start else bits
                hit = _find_sync(s)
                if hit is None:
                    continue
                at, test = hit
                score = float(np.mean(good))
                if best is None or score > best['score']:
                    best = {'bits': s, 'at': at, 'self_test': test, 'score': score,
                           'sense': sense, 'frac': float(frac), 'clean_chips': score}
    if best is None:
        raise Refused('no beacon frame in it: the bit and frame synchronisation patterns are not there')
    return best


def _find_sync(bits):
    """Where the 15 ones and the frame pattern are, and whether it is the self-test pattern."""
    for pat, test in ((FRAME_NORMAL, False), (FRAME_TEST, True)):
        want = SYNC_BITS + pat
        i = bits.find(want)
        if i >= 0:
            return i + len(want), test
        # a beacon that has been running repeats; allow a few of the fifteen ones to be missing at the start
        for drop in (1, 2, 3, 4, 5):
            j = bits.find(SYNC_BITS[drop:] + pat)
            if j >= 0:
                return j + len(SYNC_BITS) - drop + len(pat), test
    return None


def read_burst(iq, rate):
    """One burst of samples to a decoded message."""
    iq, rate = narrow(iq, rate)
    ph, off = phase_of(iq, rate)
    found = bits_from_phase(ph, rate)
    start = found['at'] - 24                       # back to bit 1: the frame includes its own sync
    if start < 0:
        raise Refused('the burst starts part way through its synchronisation')
    after = found['bits'][found['at']:]
    want = BITS_LONG if after[:1] == '1' else BITS_SHORT
    frame = found['bits'][start:start + want]
    if len(frame) < want or 'x' in frame:
        raise Refused('the message is incomplete or the bit clock slipped (%d of %d bits clean)'
                      % (sum(1 for c in frame if c in '01'), want))
    m = decode(frame, self_test=found['self_test'])
    m['carrier_offset_hz'] = round(off, 1)
    m['modulation_sense'] = found['sense']
    return m




def beacons_in(path, max_secs=MAX_SECS, sample_rate=None):
    """Every beacon burst in a recording. Nothing is saved and nothing is transmitted."""
    p = str(path)
    out, errs = [], []
    with _iq_source(path, sample_rate, max_secs) as (read, count, rate):
        secs = count / rate
        win = max(1, int(rate * 0.01))
        for i, j in _burst_windows(read, count, rate):
            if (j - i) / float(rate) < 0.30:                  # a message alone is 280 to 360 ms
                continue
            try:
                if j - i > rate * 1.5:
                    raise Refused('continuous signal, not an isolated beacon burst')
                m = read_burst(read(max(0, i - win), min(count, j + win)), rate)
                m['at'] = round(i / float(rate), 2)
                m['country_name'] = country(m.get('country'))['name']
                m['uk'] = country(m.get('country'))['uk']
                m['banner'] = banner(m)
                m['words'] = words(m)
                out.append(m)
            except Refused as exc:
                errs.append({'at': round(i / float(rate), 2), 'secs': round((j - i) / float(rate), 2),
                             'why': str(exc)[:90]})
    mhz = mhz_of(p)
    return {'file': {'name': os.path.basename(p), 'secs': round(secs, 2), 'sample_rate': int(rate),
                     'mhz': mhz},
            'beacons': out, 'skipped': errs[:6], 'summary': rx_words(secs, out, errs, mhz)}


def rx_words(secs, found, errs, mhz):
    parts = ['%.1f s%s' % (secs, (' at %g MHz' % mhz) if mhz else '')]
    if mhz is not None and not (BAND_MHZ[0] - 0.05 <= mhz <= BAND_MHZ[1] + 0.05):
        parts.append('NOT in the 406.0 to 406.1 MHz beacon band, so nothing was expected')
    if found:
        parts.append('%d beacon burst%s' % (len(found), '' if len(found) == 1 else 's'))
        tests = sum(1 for m in found if m.get('self_test'))
        if tests:
            parts.append('%d of them self-test' % tests)
    else:
        parts.append('no beacon burst decoded')
    if errs:
        parts.append('%d loud stretch%s that would not decode' % (len(errs), '' if len(errs) == 1 else 'es'))
    return ' · '.join(parts)
