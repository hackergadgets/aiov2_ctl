# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# SPDX-License-Identifier: MIT
"""
Sub-GHz remote survey: what encoder is behind an unknown remote, and does it send the same code every press?

Ported from Spectral's share/subghz.py (the rtl_433 -A parser, family table, assessment and capture store)
and the read half of share/families.py (capture_logical, PT2262 pins). Receive and analysis only: rtl_433
demodulates, this module parses its pulse analyzer output into a capture record (pulse and gap
distributions, guessed modulation, flex decoder spec, sliced bits) and classifies it.

A fixed code is replayable and is a finding. A rolling code is not trivially replayable. Where a family
cannot be told apart from timing alone the verdict says so instead of naming a brand.

Improvements over the original:
  * a numeric confidence score (0 to 1) beside the likely / possible / weak label, so the UI can show it
    prominently and sort by it;
  * verdict() combines the timing guess with the empirical answer from several presses of one button
    (press_verdict), the empirical answer winning, and says which one it rests on;
  * decoded serial and button next to the verdict: EV1527 ID and button, PT2262 pins, and the KeeLoq
    serial, button and battery state via ops_agent.remotes_rx;
  * Survey holds the presses of one remote at a time in memory and judges them; a press is one listening
    window, because a held button repeats one frame even on a rolling-code remote;
  * report_rows / export_report persist verdicts (JSON or CSV) for client walkthroughs, with no code, serial,
    button or counter in them;
  * run_analyzer drives rtl_433 with an argv list through an injectable runner, so tests mock it.

Captures stay on the kit, under the operator's home directory. Nothing is sent anywhere.
"""
import collections
import csv
import io
import json
import os
import re
import subprocess
import time

from ops_agent import remotes_rx

from . import dongles
from .persistence import atomic_write_text

CAPDIR = os.environ.get('OPS_SUBGHZ_DIR') or os.path.join(os.path.expanduser('~'), 'Recordings', 'SubGHz')
CAP_MAX = 500                       # the most captures kept; the oldest go first
BANDS = (315.0, 390.0, 433.92, 868.3, 915.0)       # the ISM frequencies a remote is normally on
# The analyzer will happily slice a few bits out of ambient noise - a live test on the kit at 433.92 produced a
# 3-bit "frame" within seconds of starting, with nothing transmitting. No real remote protocol is shorter than
# the old 10-bit DIP-switch types, so anything under this is counted and not listed, which keeps a walkthrough's
# list to actual button presses.
MIN_BITS = 8
DEFAULT_MHZ = 433.92

# ---------------------------------------------------------------------------
# parsing rtl_433 -A output
# ---------------------------------------------------------------------------

# "Use a flex decoder with -X 'n=name,m=OOK_PWM,s=320,l=960,r=964,g=0,t=0,y=0'"
RE_FLEX = re.compile(r"-X\s*'([^']+)'")
# "Guessing modulation: Pulse Width Modulation with sync/delimiter"
RE_GUESS = re.compile(r'Guessing modulation:\s*(.+?)\s*$', re.M)
# The sliced frame. rtl_433 25.12's analyzer reports it as "codes     : {24}8e1cb4" (verified on the kit against
# a real run - see the loopback note below). Older/other builds print a bitbuffer row instead, like
# "[00] {24} 8e 1c b4 : 10001110 00011100 10110100", so both are accepted.
# A codes line can carry MORE THAN ONE code: a frame with a preamble makes rtl_433 end the package at the
# preamble's own gap, so the line reads "codes : {24}a5a5a1, {0}0, {24}a5a5a1, {0}0, ..." - the real frame and a
# zero-length one, alternating. The old pattern anchored to the end of the line and so matched none of it, which
# lost the bits of any remote that sends a preamble (found 1 Dec 2026 while building families.py, whose frames
# carry one). Each code on the line is read, in order, and the empty ones are dropped.
RE_CODES_LINE = re.compile(r'^\s*codes\s*:\s*(\S.*)$', re.M | re.I)
RE_CODE_ONE = re.compile(r'\{(\d+)\}\s*([0-9a-fA-F]+)')


MIN_FRAME_BITS = 8                 # shorter than this is the edge of a frame, not a frame: see analyse_text


def codes_in(text):
    """[(bits, hex), ...] from every codes line in `text`, in order, without the zero-length ones.

    Everything else is kept, short frames included: a two-bit slice of noise is still something heard, and the
    Remotes screen counts what it hears even when it will not list it. Which of them is the PAYLOAD is decided
    in analyse_text, not here.
    """
    out = []
    for line in RE_CODES_LINE.finditer(str(text or '')):
        for m in RE_CODE_ONE.finditer(line.group(1)):
            nbits, h = int(m.group(1)), m.group(2).lower()
            if nbits > 0:
                out.append((nbits, h))
    return out
RE_ROW = re.compile(r'^\s*\[\s*\d+\s*\]\s*\{(\d+)\}\s*([0-9a-fA-F ]*?)\s*(?::\s*([01 ]+))?\s*$', re.M)
# " [ 0] count:   25,  width:  320 us [316;324]"
RE_DIST = re.compile(r'^\s*\[\s*(\d+)\]\s*count:\s*(\d+),\s*width:\s*(\d+)\s*us', re.M)
RE_SECTION = re.compile(r'^(Pulse|Gap|Pulse period|Pulse timing)\s+width\s+distribution|^(Pulse period) distribution', re.M)
RE_RSSI = re.compile(r'RSSI:\s*(-?[\d.]+)\s*dB\s*SNR:\s*(-?[\d.]+)\s*dB')
# rtl_433 25.12 src/pulse_analyzer.c also prints the package's pulses and gaps, as RfRaw behind a link:
# "view at https://triq.org/pdv/#AAB1..." or several "AAB0..." groups joined by "+". Nothing here opens the link.
RE_RFRAW = re.compile(r'triq\.org/pdv/#([0-9A-Fa-f]+(?:\+[0-9A-Fa-f]+)*)')
RE_TOTAL = re.compile(r'Total count:\s*(\d+),\s*width:\s*([\d.]+)\s*(ms|us)')


def parse_flex(spec):
    """'n=x,m=OOK_PWM,s=320,l=960,r=964' -> {'n': 'x', 'm': 'OOK_PWM', 's': 320, 'l': 960, 'r': 964}.

    Numbers come back as ints (microseconds); everything else stays a string. A malformed pair is skipped rather
    than raising, because this text comes from a tool's stdout.
    """
    out = {}
    for part in str(spec or '').split(','):
        if '=' not in part:
            continue
        k, _, v = part.partition('=')
        k, v = k.strip(), v.strip()
        if not k:
            continue
        try:
            out[k] = int(v)
        except ValueError:
            out[k] = v
    return out


def flex_str(flex):
    """The reverse: a flex dict back to the string rtl_433 takes, keys in rtl_433's own order."""
    order = ['n', 'm', 's', 'l', 'g', 'r', 't', 'y', 'bits', 'match', 'repeats', 'invert', 'unique', 'countonly']
    seen, parts = set(), []
    for k in order:
        if k in flex:
            parts.append('%s=%s' % (k, flex[k]))
            seen.add(k)
    for k in sorted(flex):
        if k not in seen:
            parts.append('%s=%s' % (k, flex[k]))
    return ','.join(parts)


def hex_to_bits(hexs, nbits):
    """'8e1cb4' with nbits=24 -> '100011100001110010110100'.

    rtl_433 reports a frame as whole hex bytes, padded on the RIGHT, so the bits are the first nbits of the hex.
    """
    h = re.sub(r'[^0-9a-fA-F]', '', str(hexs or ''))
    if not h:
        return ''
    try:
        v = int(h, 16)
    except ValueError:
        return ''
    bits = bin(v)[2:].zfill(len(h) * 4)
    n = int(nbits or 0)
    return bits[:n] if 0 < n <= len(bits) else bits


def _dists(text):
    """The analyzer's width distributions, by section name, each a list of {count, width_us}.

    The section names are rtl_433 25.12's own, read off a real run on the kit: "Pulse width distribution",
    "Gap width distribution", "Pulse+gap period distribution", "Gap+pulse period distribution" and
    "Timing distribution". Earlier guesses at these names ("Pulse period distribution") were wrong.
    """
    out, cur = {}, None
    for line in str(text or '').splitlines():
        low = line.strip().lower()
        if low.startswith('pulse width distribution'):
            cur = 'pulse'
        elif low.startswith('gap width distribution'):
            cur = 'gap'
        elif low.startswith('pulse+gap period distribution') or low.startswith('pulse period distribution'):
            cur = 'period'
        elif low.startswith('gap+pulse period distribution'):
            cur = 'gapperiod'
        elif low.startswith('timing distribution') or low.startswith('pulse timing distribution'):
            cur = 'timing'
        elif low.startswith('level estimates') or low.startswith('guessing modulation') \
                or low.startswith('rssi:') or low.startswith('frequency offsets'):
            cur = None
        elif cur:
            m = RE_DIST.match(line)
            if m:
                out.setdefault(cur, []).append({'count': int(m.group(2)), 'width_us': int(m.group(3))})
            elif low and not low.startswith('['):
                cur = None
    return out


def rfraw_levels(text):
    """The package's own timing: [(carrier on, microseconds), ...], or [] when rtl_433 printed none.

    It prints one only when the widths fall into eight bins or fewer. The layout is rtl_433's: AA B1, the bin count,
    each bin's width as two bytes, then a byte per pulse and gap (0x80 | pulse bin << 4 | gap bin) and 55. AA B0 is
    the same with a length byte before the bin count and a repeat count after it."""
    m = RE_RFRAW.search(str(text or ''))
    out = []
    for group in m.group(1).split('+') if m else ():
        try:
            b = bytes.fromhex(group)
            at, repeats = {0xB1: (2, 1), 0xB0: (3, None)}[b[1]]
            bins = b[at]
            if repeats is None:
                at += 1
                repeats = b[at]
            at += 1
            widths = [b[at + 2 * i] << 8 | b[at + 2 * i + 1] for i in range(bins)]
            data = b[at + 2 * bins:-1]
            if b[0] != 0xAA or b[-1] != 0x55 or not all(x & 0x80 for x in data):
                return []
            pairs = [pair for x in data for pair in ((1, widths[x >> 4 & 7]), (0, widths[x & 7]))]
        except (KeyError, IndexError, ValueError):
            return []                                  # cut short or another layout: no timing is better than a guess
        out += pairs * repeats
    return out


def parse_analyzer(text):
    """An `rtl_433 -A` block -> a capture record. Returns None when the text holds no analysed package.

    Keys: modulation (rtl_433's guess, in words), flex (dict), flex_spec (string), rows (the sliced frames),
    bits (the longest row's bit count), dists, rssi, snr, pulses, width_us.
    """
    text = str(text or '')
    if ('Guessing modulation' not in text and 'Use a flex decoder' not in text and 'bitbuffer' not in text
            and not codes_in(text)):
        return None
    rec = {}
    m = RE_GUESS.search(text)
    rec['modulation'] = m.group(1).strip() if m else ''
    m = RE_FLEX.search(text)
    rec['flex_spec'] = m.group(1).strip() if m else ''
    rec['flex'] = parse_flex(rec['flex_spec'])
    rows, seen = [], set()
    for nbits, h in codes_in(text):                   # rtl_433 25.12's analyzer form
        if nbits <= 0 or (nbits, h) in seen:
            continue                                   # the same frame is reported once per repeat; keep it once
        seen.add((nbits, h))
        rows.append({'bits': nbits, 'hex': ' '.join(h[i:i + 2] for i in range(0, len(h), 2)),
                     'binary': hex_to_bits(h, nbits)})
    for m in RE_ROW.finditer(text):                   # a bitbuffer row, where a build prints one
        nbits = int(m.group(1))
        hexs = re.sub(r'\s+', ' ', (m.group(2) or '').strip())
        bits = re.sub(r'\s+', '', (m.group(3) or '')) or hex_to_bits(hexs, nbits)
        key = (nbits, re.sub(r'\s+', '', hexs).lower())
        if nbits <= 0 or key in seen:
            continue
        seen.add(key)
        rows.append({'bits': nbits, 'hex': hexs, 'binary': bits})
    rec['rows'] = rows
    rec['bits'] = max([r['bits'] for r in rows], default=0)
    rec['dists'] = _dists(text)
    rec['levels'] = rfraw_levels(text)
    m = RE_RSSI.search(text)
    rec['rssi'], rec['snr'] = (float(m.group(1)), float(m.group(2))) if m else (None, None)
    m = RE_TOTAL.search(text)
    if m:
        rec['pulses'] = int(m.group(1))
        w = float(m.group(2))
        rec['width_us'] = int(w * 1000) if m.group(3) == 'ms' else int(w)
    else:
        rec['pulses'], rec['width_us'] = None, None
    return rec


# ---------------------------------------------------------------------------
# classification: the encoder families, and whether the code repeats
# ---------------------------------------------------------------------------
#
# Each entry: the shape we can actually see from a capture, and what it means. "repeats" is the finding:
#   'fixed'   - the same code every press. Replayable; a finding in a report.
#   'rolling' - a counter or hopping code; a capture does not replay.
#   'unknown' - the shape does not settle it; say so.
#
# `bits` is the sliced frame length rtl_433 reports. `ratio` is long/short pulse width, which is the family's
# clearest timing signature. Where several chips share a shape they are named together, because a capture cannot
# tell them apart - the alternative is a confident wrong answer.

FAMILIES = [
    # 24 or 25 bits: a real remote closes every word with a short sync pulse, which rtl_433 slices as a 25th bit
    # (its own x1527 decoders require exactly that). Until 3 Dec 2026 only 24 was accepted here, so a real
    # EV1527 remote was never named EV1527 - only frames with no closing pulse were, which is what this kit's
    # own frame builder wrongly built until the same day (Spectral families.py).
    {'key': 'ev1527', 'name': 'EV1527 / RT1527 / HS1527 (24-bit)', 'bits': (24, 25), 'ratio': (2.4, 3.6),
     'mods': ('OOK_PWM',), 'repeats': 'fixed', 'confidence': 'likely',
     'note': 'A 20-bit chip ID set at the factory plus 4 data bits (the button). The ID never changes, so every '
             'press of a given button sends the same code. The most common chip in gate remotes, wireless '
             'doorbells, PIR sensors and cheap garage remotes.',
     'fields': [('id', 0, 20), ('button', 20, 24)]},
    {'key': 'pt2262', 'name': 'PT2262 / SC2262 / HX2262 (12 tri-state)', 'bits': (24, 25), 'ratio': (2.4, 3.6),
     'mods': ('OOK_PWM', 'OOK_PPM'), 'repeats': 'fixed', 'confidence': 'possible',
     'note': 'Twelve tri-state bits (0 / 1 / floating), each sent as two pulse pairs - so it slices to about 24 '
             'bits and looks much like an EV1527. Address is usually set by DIP switches or solder links, which '
             'means the code is fixed and often shared across a whole site.',
     'fields': []},
    {'key': 'ht12e', 'name': 'HT12E / HT12A (12-bit Holtek)', 'bits': (12,), 'ratio': (1.6, 2.6),
     'mods': ('OOK_PWM', 'OOK_PPM'), 'repeats': 'fixed', 'confidence': 'possible',
     'note': 'Eight address bits and four data bits. Address set by DIP switches, so the code is fixed and the '
             'address space is small.',
     'fields': [('address', 0, 8), ('data', 8, 12)]},
    {'key': 'came12', 'name': 'CAME / NICE FLO style (12-bit fixed)', 'bits': (12,), 'ratio': (2.4, 3.6),
     'mods': ('OOK_PWM', 'OOK_PPM'), 'repeats': 'fixed', 'confidence': 'possible',
     'note': 'A 12-bit fixed code used by several European gate-barrier brands. Twelve bits is a very small code '
             'space, which is the finding in itself.',
     'fields': []},
    {'key': 'wide24', 'name': 'a 24-bit fixed-code encoder', 'bits': (24,), 'ratio': (1.5, 6.0),
     'mods': (), 'repeats': 'fixed', 'confidence': 'weak',
     'note': 'A 24-bit frame on an ISM remote band. The timing does not match a family cleanly, but a frame this '
             'length that slices consistently is almost always a fixed-code encoder. Press the button again: if '
             'the code is identical, it is fixed.',
     'fields': []},
    # Layout confirmed against Microchip's HCS201 datasheet (DS41098D): 66 bits = a 32-bit encrypted portion sent
    # FIRST (4 button bits + 12 discrimination bits + the 16-bit sync counter), then a 34-bit fixed portion (the
    # 28-bit serial, 4 button bits, 2 status bits incl. VLOW). The family shares the 66-bit format; variants differ
    # in detail, so the name stays hedged rather than naming one part number.
    {'key': 'keeloq', 'name': 'KeeLoq (Microchip HCS2xx/3xx, 66-bit)', 'bits': (66, 67, 68, 69), 'ratio': (1.4, 2.6),
     'mods': ('OOK_PWM', 'OOK_PPM'), 'repeats': 'rolling', 'confidence': 'likely',
     'note': 'A 32-bit hopping code that changes every press, then a fixed portion holding the 28-bit serial, the '
             'button bits and a battery-low flag. Capturing one press does not let you replay it. But the serial '
             'number is sent IN THE CLEAR and never changes, so every remote on a site can still be told apart '
             'and counted - which is worth recording even though the code itself is not replayable.',
     'fields': [('hopping', 0, 32), ('serial', 32, 60), ('button', 60, 64), ('status', 64, 66)]},
    {'key': 'rolling_long', 'name': 'a rolling-code remote', 'bits': (), 'ratio': (),
     'mods': (), 'repeats': 'rolling', 'confidence': 'weak',
     'note': 'A long frame whose contents change between presses. Chamberlain/LiftMaster Security+, Genie '
             'Intellicode, FAAC SLH, BFT and Somfy all behave this way. Not replayable from a single capture.',
     'fields': []},
]
FAMILY_BY_KEY = {f['key']: f for f in FAMILIES}


def _ratio(flex):
    s, l = flex.get('s'), flex.get('l')
    try:
        if s and l and s > 0:
            return float(l) / float(s)
    except (TypeError, ValueError):
        pass
    return None


def _mod_key(rec):
    """OOK_PWM / OOK_PPM / OOK_MC_ZEROBIT / FSK_PCM ... from the flex spec, else from the words."""
    m = rec.get('flex', {}).get('m')
    if isinstance(m, str) and m:
        return m.upper()
    words = (rec.get('modulation') or '').lower()
    if 'width' in words:
        return 'OOK_PWM'
    if 'position' in words or 'distance' in words:
        return 'OOK_PPM'
    if 'manchester' in words:
        return 'OOK_MC_ZEROBIT'
    if 'fsk' in words or 'frequency shift' in words:
        return 'FSK_PCM'
    return ''


def match_families(rec):
    """Every family whose shape fits this capture, best first. Never raises; an empty list is a real answer."""
    bits, ratio, mod = rec.get('bits') or 0, _ratio(rec.get('flex', {})), _mod_key(rec)
    scored = []
    for f in FAMILIES:
        score = 0
        if f['bits']:
            if bits not in f['bits']:
                continue
            score += 3
        elif bits and bits >= 40:
            score += 1                      # the catch-all rolling entry: only for long frames
        else:
            continue
        if f['ratio'] and ratio is not None:
            lo, hi = f['ratio']
            if not (lo <= ratio <= hi):
                continue
            score += 2
        if f['mods'] and mod:
            if mod not in f['mods']:
                continue
            score += 1
        score += {'likely': 2, 'possible': 1, 'weak': 0}[f['confidence']]
        scored.append((score, f))
    scored.sort(key=lambda t: -t[0])
    return [f for _, f in scored]


def x1527_chip_bits(binary, rec):
    """An x1527 row as the CHIP's bits: rtl_433 reads a short pulse as 1, and the chip's 1 is a LONG pulse, so the
    row is the inverse of the chip's bits - with the closing sync pulse as a 25th bit when one followed the word.
    rtl_433's own x1527 decoders do the same ("invert bits, short pulse is 0, long pulse is 1"). None when the
    row is not that shape."""
    if _mod_key(rec) != 'OOK_PWM' or not binary:
        return None
    if len(binary) == 25 and binary[-1] == '1':
        binary = binary[:24]
    if len(binary) != 24 or set(binary) - {'0', '1'}:
        return None
    return ''.join('1' if c == '0' else '0' for c in binary)


def split_fields(binary, fields):
    """{'id': '01010...'} for a family that has a known layout, when the row is long enough."""
    out = {}
    for name, a, b in fields or ():
        if len(binary) >= b:
            out[name] = binary[a:b]
    return out


def bits_to_int(binary):
    return int(binary, 2) if binary and set(binary) <= {'0', '1'} else None


def too_short(rec):
    """True when this is noise rather than a remote: fewer bits than any real protocol uses."""
    return 0 < (rec or {}).get('bits', 0) < MIN_BITS


def _assess_base(rec):
    """The finding, in one record. Takes a parse_analyzer() result; returns it enriched, never raises.

    Adds: family (the best fit or None), alternatives, repeats, confidence, summary (one line in plain words),
    fields (the named parts of the frame, when the family has a known layout), noise (True when the frame is
    shorter than any real remote protocol - the caller should count it, not list it).
    """
    rec = dict(rec or {})
    rec['noise'] = too_short(rec)
    rows = rec.get('rows') or []
    best_row = max(rows, key=lambda r: r['bits']) if rows else None
    binary = (best_row or {}).get('binary') or ''
    fits = match_families(rec)
    f = fits[0] if fits else None
    rec['family'] = f['name'] if f else None
    rec['family_key'] = f['key'] if f else None
    rec['alternatives'] = [x['name'] for x in fits[1:4]]
    rec['repeats'] = f['repeats'] if f else 'unknown'
    rec['confidence'] = f['confidence'] if f else 'none'
    rec['note'] = f['note'] if f else ''
    if f and f['key'] == 'ev1527':
        chip = x1527_chip_bits(binary, rec)          # the chip's ID and button, not their inverse
        rec['fields'] = split_fields(chip, f.get('fields')) if chip else {}
    else:
        rec['fields'] = split_fields(binary, f.get('fields') if f else None)
    rec['code_hex'] = (best_row or {}).get('hex') or ''
    rec['code_int'] = bits_to_int(binary)
    rec['summary'] = summary(rec)
    return rec


def _summary_base(rec):
    """The one line an assessment needs: what it is, and whether a capture replays it."""
    bits = rec.get('bits') or 0
    fam = rec.get('family')
    rep = rec.get('repeats')
    conf = rec.get('confidence')
    if not bits:
        return 'A signal was seen but nothing sliced cleanly - try again closer, or with a different band.'
    head = '%d bits' % bits
    if fam:
        head += ', %s' % fam
        if conf in ('possible', 'weak'):
            head += ' (%s)' % conf
    if rep == 'fixed':
        tail = ('the same code every press, so a capture replays it - confirm by pressing twice and comparing, '
                'then record it as a finding')
    elif rep == 'rolling':
        tail = 'the code changes every press, so a single capture does not replay it'
    else:
        tail = 'press twice and compare the codes to tell whether it is fixed or rolling'
    return head + ' - ' + tail


def compare(a, b):
    """Two captures of the same button: 'fixed' when the codes match, 'rolling' when they differ, None when
    either did not slice. This is the empirical answer, and it beats any guess from timing."""
    ha = (a or {}).get('code_hex') or ''
    hb = (b or {}).get('code_hex') or ''
    if not ha or not hb:
        return None
    return 'fixed' if ha == hb else 'rolling'


# ---------------------------------------------------------------------------
# the capture store (the operator's own, on the kit)
# ---------------------------------------------------------------------------

def _safe(name):
    return re.sub(r'[^A-Za-z0-9._-]+', '-', str(name or ''))[:48].strip('-') or 'capture'


def cap_path(when=None, label='', mhz=DEFAULT_MHZ, d=None):
    t = time.localtime(when if when is not None else time.time())
    return os.path.join(d or CAPDIR, '%s_%s_%s.json'
                        % (time.strftime('%Y%m%d_%H%M%S', t), ('%.2f' % float(mhz)).replace('.', 'p'), _safe(label)))


def save_capture(rec, label='', mhz=DEFAULT_MHZ, raw=None, d=None, when=None):
    """Write one capture. `raw` is the path of an rtl_433 -S .cu8 file, if one was kept. Returns the path."""
    d = d or CAPDIR
    os.makedirs(d, exist_ok=True)
    out = dict(rec or {})
    out.update(label=str(label or ''), mhz=float(mhz), raw=raw or '', saved=time.time())
    p = cap_path(when, label, mhz, d)
    tmp = p + '.new'
    with open(tmp, 'w') as fh:
        json.dump(out, fh, sort_keys=True, indent=1)
    os.replace(tmp, p)
    prune(d)
    return p


def list_captures(d=None, limit=200):
    d = d or CAPDIR
    try:
        names = sorted((n for n in os.listdir(d) if n.endswith('.json')), reverse=True)
    except OSError:
        return []
    out = []
    for n in names[:limit]:
        try:
            with open(os.path.join(d, n)) as fh:
                j = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(j, dict) or j.get('kind') == REPORT_KIND:
            continue
        out.append({'file': n, 'label': j.get('label', ''), 'mhz': j.get('mhz'), 'bits': j.get('bits'),
                    'family': j.get('family'), 'repeats': j.get('repeats'), 'code_hex': j.get('code_hex', ''),
                    'saved': j.get('saved'), 'flex_spec': j.get('flex_spec', ''), 'raw': j.get('raw', '')})
    return out


def read_capture(name, d=None):
    p = os.path.join(d or CAPDIR, os.path.basename(str(name or '')))
    if not p.endswith('.json') or not os.path.exists(p):
        return None
    try:
        with open(p) as fh:
            j = json.load(fh)
    except (OSError, ValueError):
        return None
    return j if isinstance(j, dict) else None


def prune(d=None, keep=CAP_MAX):
    d = d or CAPDIR
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith('.json'))
    except OSError:
        return 0
    gone = 0
    for n in names[:-keep] if len(names) > keep else []:
        try:
            os.unlink(os.path.join(d, n))
            gone += 1
        except OSError:
            pass
    return gone


# ---------------------------------------------------------------------------
# driving rtl_433
# ---------------------------------------------------------------------------

def analyzer_cmd(mhz=DEFAULT_MHZ, secs=20, raw_dir=None, gain=None):
    """The argv for a pulse-analyzer run. `-A` is the analyzer; `-S unknown` keeps the raw samples of signals that
    no decoder claimed, which is what makes a capture re-playable later."""
    mhz = float(mhz)
    # -R 0 disables all 354 decoders, which rtl_433's own help recommends for analyzer-only output: otherwise a
    # frame one of them claims is reported as a decoded device instead of being analysed, and the Remotes screen
    # wants the pulse analysis for everything. The Sensors screen keeps the decoders.
    # -Y autolevel sets the detection floor from the estimated noise and -Y squelch skips frames below it. A live
    # run at 433.92 without them analysed 183 "packages" in a couple of minutes, 129 of them "No clue..." with
    # absurd pulse widths (hundreds of milliseconds) - ambient noise, not remotes. Both are rtl_433's own options.
    cmd = ['rtl_433', '-f', str(int(round(mhz * 1e6))), '-R', '0', '-A', '-Y', 'autolevel', '-Y', 'squelch',
           '-M', 'level', '-M', 'protocol', '-T', str(max(1, min(300, int(secs))))]
    # A wider window than rtl_433's 250 kHz default, at EVERY band. Measured on the kit: at 315 MHz the default
    # caught 0 packages in 8 s where 1024k caught 12 and 2048k caught 34; at 433.92 it was 6 against 46. Cheap
    # remotes drift badly - one capture here showed a +187 kHz offset - and a 250 kHz span only reaches +/-125 kHz,
    # so a drifting fob falls outside the window entirely. 1024k is what the kit already uses elsewhere and keeps
    # the CM4's load sane; 2048k hears more still, at more CPU and more risk of dropped samples skewing the
    # pulse timings the classification depends on.
    cmd[3:3] = ['-s', '1024k']
    if gain not in (None, '', 'auto'):
        cmd += ['-g', str(gain)]
    if raw_dir:
        cmd += ['-S', 'unknown']              # writes g*.cu8 into the working directory
    return cmd


def split_blocks(text):
    """An analyzer run can hold several packages; one record each."""
    parts = re.split(r'(?=^Detected (?:OOK|FSK) package)', str(text or ''), flags=re.M)
    return [p for p in (x.strip() for x in parts) if p and ('Guessing modulation' in p or 'bitbuffer' in p)]


def analyse_text(text, mhz=DEFAULT_MHZ):
    """Every package in a run, assessed. Pure: hand it a run's output, get findings.

    rtl_433 writes the analyzer blocks to STDERR and the sliced frame ("codes : {24}8e1cb4") to STDOUT. Whoever
    captured the run may have interleaved the two (a shared log file, which is what the kit does) or concatenated
    them (subprocess, stdout then stderr) - and in the concatenated case every codes line lands before the first
    "Detected" block, outside any of them.

    So the codes lines are collected from the WHOLE text first. A block that contains its own codes line uses it;
    any block left without one takes the next unclaimed line, in order. That reads both layouts correctly.
    """
    text = str(text or '')
    blocks = split_blocks(text) or ([text] if text else [])
    spare = codes_in(text)
    claimed = set()
    recs = []
    for block in blocks:
        rec = parse_analyzer(block)
        if not rec:
            continue
        for pair in codes_in(block):
            claimed.add(pair)
        recs.append(rec)
    # rtl_433 prints one codes line for each package its analyser could SLICE - exactly the packages whose
    # analysis ends in "Use a flex decoder" - and none for a lone pulse or noise. So when the codes lines are
    # outside the blocks (stdout concatenated before stderr) and there are as many of them as there are such
    # packages without codes, they pair up one to one, in order. Found 3 December 2026: a remote whose words
    # are far enough apart to be separate packages (a unit over about a third of a millisecond, which is most
    # x1527 remotes) heard a lone sync pulse first, and the queue below gave that pulse - which has no timing
    # to rebuild anything from - the remote's code, and the six real packages nothing. Reading a recording
    # (Spectral iqread and txcheck) both read this layout.
    lines = [[(int(m.group(1)), m.group(2).lower()) for m in RE_CODE_ONE.finditer(x.group(1)) if int(m.group(1)) > 0]
             for x in RE_CODES_LINE.finditer(text)]
    owned = [ln for ln in lines if any(p in claimed for p in ln)]
    loose_lines = [ln for ln in lines if ln and ln not in owned]
    needing = [r for r in recs if not r.get('rows') and r.get('flex_spec')]
    if loose_lines and len(loose_lines) == len(needing):
        for rec, ln in zip(needing, loose_lines):
            real = [p for p in ln if p[0] >= MIN_FRAME_BITS] or ln
            rows, seen = [], set()
            for nbits, h in real:
                if (nbits, h) not in seen:
                    seen.add((nbits, h))
                    rows.append({'bits': nbits, 'hex': ' '.join(h[i:i + 2] for i in range(0, len(h), 2)),
                                 'binary': hex_to_bits(h, nbits)})
            rec['rows'], rec['bits'] = rows, max(r['bits'] for r in rows)
            claimed.update(ln)
    loose = [pair for pair in spare if pair not in claimed]
    counts, first = {}, {}
    for i, key in enumerate(loose):
        counts[key] = counts.get(key, 0) + 1
        first.setdefault(key, i)
    # The first frame of a burst is usually clipped - the capture starts mid-frame - so a run reports the real
    # frame several times plus a shorter variant once. A clipped frame is a substring of the full one, so drop any
    # frame contained in a longer one that was reported at least as often, then take the most-repeated first.
    frames = [(k, c, hex_to_bits(k[1], k[0])) for k, c in counts.items()]
    queue = []
    # Most-repeated first; ties keep the order they were reported in, so a run of distinct button presses stays
    # in sequence rather than being sorted by frame length.
    # A long run of identical bits is a preamble read as a frame, not a payload - and in a burst it repeats as
    # often as the payload does, so it has to lose to a frame that actually carries something.
    flat = lambda b: bool(b) and len(set(b)) == 1
    tiny = lambda k: k[0] < MIN_FRAME_BITS
    real = [t for t in frames if not flat(t[2]) and not tiny(t[0])]
    for key, c, bits in sorted(frames, key=lambda t: (tiny(t[0]), flat(t[2]), -t[1], first[t[0]])):
        if real and (flat(bits) or tiny(key)):
            continue                      # a preamble, or the edge of a frame: it does not outvote a payload
        if any(c <= c2 and key[0] < k2[0] and bits and bits in b2 for k2, c2, b2 in frames if k2 != key):
            continue
        queue.append(key)
    out = []
    for rec in recs:
        if not rec.get('rows') and queue:
            nbits, h = queue.pop(0)
            rec['rows'] = [{'bits': nbits, 'hex': ' '.join(h[i:i + 2] for i in range(0, len(h), 2)),
                            'binary': hex_to_bits(h, nbits)}]
            rec['bits'] = nbits
        rec['mhz'] = float(mhz)
        out.append(assess(rec))
    codes = [secplus_record(r, mhz) for r in remotes_rx.read_packages([r['levels'] for r in out])]
    if codes:                                          # the half frames themselves are not separate signals
        out = [r for r in out if not remotes_rx._halves([r['levels']])]
    return out + codes


# ---------------------------------------------------------------------------
# additions for the Ops survey: confidence, presses, decoded fields, report export
# ---------------------------------------------------------------------------

CONFIDENCE_SCORE = {'likely': 0.8, 'possible': 0.55, 'weak': 0.3, 'none': 0.0}
EMPIRICAL_SCORE = 0.95
CONFLICT_SCORE = 0.5                                 # the presses say one thing and a likely timing match another
PRESSES_WANTED = 3
NAMED = ('keeloq', 'secplus1')                       # frames that carry the remote's own number beside the code
REPORT_KIND = 'subghz_survey'
PIN_BITS = {'0': '00', '1': '11', 'F': '01'}         # a PT2262 pin as its two bits (rtl_433: 01 is open)


def pins_of(bits):
    """PT2262 bits as tri-state pins (0, 1, F); a pair that is no pin (10) reads as X."""
    back = {v: k for k, v in PIN_BITS.items()}
    b = str(bits or '')
    return ''.join(back.get(b[i:i + 2], 'X') for i in range(0, len(b) - 1, 2))


def _decoded(rec, binary):
    """Serial / button / pins in words, for showing beside the verdict."""
    key = rec.get('family_key')
    fields = rec.get('fields') or {}
    if key == 'ev1527' and 'id' in fields:
        return {'serial': '%05X' % int(fields['id'], 2),
                'button': '%X' % int(fields['button'], 2) if 'button' in fields else ''}
    if key == 'pt2262':
        b = binary[:24] if len(binary) >= 24 else ''
        if b:
            p = pins_of(_flip(b))                      # rtl_433 slices the inverse of an x1527 chip's bits
            return {'serial': p[:8], 'button': p[8:12], 'pins': p}
    if key == 'keeloq':
        r = remotes_rx.keeloq_from_sliced(binary)
        if r:
            return {'serial': r['serial_hex'], 'button': '%X' % r['button'],
                    'battery_ok': r['battery_ok'], 'keeloq': r, 'note': remotes_rx.KEELOQ_NOTE}
    return {}


def _flip(bits):
    return ''.join('1' if c == '0' else '0' for c in str(bits))


def assess(rec):
    """The finding for one capture: Spectral's assessment plus a numeric confidence and decoded fields."""
    rec = _assess_base(rec)
    rows = rec.get('rows') or []
    binary = (max(rows, key=lambda r: r['bits']).get('binary') if rows else '') or ''
    score = CONFIDENCE_SCORE.get(rec.get('confidence'), 0.0)
    if rec.get('alternatives') and score:
        score -= 0.1                                   # another family shares this shape
    if rec.get('noise'):
        score = 0.0
    rec['confidence_score'] = round(max(0.0, score), 2)
    rec['basis'] = 'timing' if rec.get('family') else 'none'
    rec['decoded'] = _decoded(rec, binary)
    rec['press_codes'] = _press_codes(rec)
    rec['summary'] = summary(rec)
    return rec


def secplus_record(reading, mhz=DEFAULT_MHZ):
    """A Security+ 1.0 reading as a survey record, so it is judged and shown like any other remote."""
    idn = reading['identity']
    once = reading['copies'] == 1
    rec = {'family': 'Security+ 1.0 (Chamberlain / LiftMaster / Craftsman)', 'family_key': 'secplus1',
           'alternatives': [], 'repeats': 'rolling', 'confidence': 'possible' if once else 'likely', 'basis': 'timing',
           'note': remotes_rx.SECPLUS_NOTE, 'bits': 0, 'rows': [], 'levels': [], 'flex': {}, 'fields': {},
           'noise': False, 'mhz': float(mhz), 'secplus': reading, 'code_hex': '',
           'press_codes': [''.join(map(str, reading['symbols']))],
           'decoded': {'serial': str(idn['remote_id']), 'button': idn['button'], 'counter': reading['counter']}}
    rec['confidence_score'] = CONFIDENCE_SCORE[rec['confidence']]
    rec['summary'] = summary(rec)
    return rec


def _press_codes(rec):
    """What to compare between presses: every frame as long as the best one, in the encoder's own bits.

    KeeLoq is compared on its hopping half, since its repeat flag changes while the button is held. A frame of one
    repeated bit is a preamble and is left out."""
    key, out = rec.get('family_key'), set()
    for row in rec.get('rows') or []:
        b = row.get('binary') or ''
        if key == 'keeloq':
            r = remotes_rx.keeloq_from_sliced(b)
            b = r['hop_hex'] if r else ''
        elif key in ('ev1527', 'pt2262'):
            b = x1527_chip_bits(b, rec) or (b if row['bits'] == rec.get('bits') else '')
        elif row['bits'] != rec.get('bits'):
            continue
        if b and (key == 'keeloq' or len(set(b)) > 1):
            out.add(b)
    return sorted(out)


def identity_words(rec):
    """The remote and button to show beside a verdict. A fixed code's ID and button ARE the code, so only the
    end of the ID is shown: enough to tell two remotes apart."""
    d = rec.get('decoded') or {}
    if not d.get('serial'):
        return ''
    if rec.get('family_key') in ('ev1527', 'pt2262'):
        return 'ID ending %s' % d['serial'][-2:]
    words = 'serial %s' % d['serial']
    if d.get('button'):
        words += ', button %s' % d['button']
    if 'counter' in d:
        words += ', counter %d (read only)' % d['counter']
    if 'battery_ok' in d:
        words += ', battery %s' % ('ok' if d['battery_ok'] else 'LOW')
    return words


def summary(rec):
    if rec.get('secplus'):
        return remotes_rx.secplus_words(rec['secplus']) + '. ' + remotes_rx.SECPLUS_NOTE
    s = _summary_base(rec)
    if identity_words(rec):
        s += ' (%s)' % identity_words(rec)
    if rec.get('family_key') == 'keeloq':
        s += '. ' + remotes_rx.KEELOQ_NOTE
    return s


def press_verdict(recs):
    """Several captures of the SAME button: 'fixed' when every sliced code is identical, 'rolling' when they
    differ, None when fewer than two sliced. The KeeLoq hopping half alone may differ while the serial holds,
    which is still rolling."""
    codes = [set((r or {}).get('press_codes') or [(r or {}).get('code_hex')]) - {None, ''} for r in recs or ()]
    codes = [c for c in codes if c]
    if len(codes) < 2:
        return None
    # One damaged frame in a press must not turn a fixed code into a rolling one: any frame common to all will do.
    return 'fixed' if set.intersection(*codes) else 'rolling'


def verdict(recs, label=''):
    """One verdict for a remote from one or more presses. The empirical answer beats the timing guess."""
    recs = [assess(r) if 'family_key' not in (r or {}) else r for r in recs or ()]
    recs = [r for r in recs if not r.get('noise')]
    if not recs:
        return {'label': label, 'repeats': 'unknown', 'confidence': 'none', 'confidence_score': 0.0,
                'basis': 'none', 'presses': 0, 'family': None, 'decoded': {},
                'summary': 'Nothing but noise was heard.'}
    best = max(recs, key=lambda r: r.get('confidence_score') or 0)
    out = {'label': label, 'family': best.get('family'), 'family_key': best.get('family_key'),
           'alternatives': best.get('alternatives') or [], 'repeats': best.get('repeats'),
           'confidence': best.get('confidence'), 'confidence_score': best.get('confidence_score'),
           'basis': 'timing', 'presses': len(recs), 'decoded': best.get('decoded') or {},
           'code_hex': best.get('code_hex'), 'mhz': best.get('mhz'), 'flex_spec': best.get('flex_spec', '')}
    emp = press_verdict(recs)
    if emp:
        timing, sure = out['repeats'], out['confidence'] == 'likely'
        out.update(repeats=emp, basis='presses', confidence_score=EMPIRICAL_SCORE,
                   confidence='confirmed')
        if timing not in (emp, 'unknown'):
            out['conflict'] = 'timing suggested %s, presses showed %s' % (timing, emp)
            if sure:
                out.update(confidence='uncertain', confidence_score=CONFLICT_SCORE)
                if timing == 'rolling':
                    # A known rolling-code frame heard twice alike is one held press, or a remote sending again.
                    out['repeats'] = 'unknown'
    out['replayable'] = out['repeats'] == 'fixed'
    out['finding'] = out['replayable']
    who = identity_words(out)
    out['summary'] = '%s: %s%s: %s' % (label or 'remote', out['family'] or 'unidentified encoder',
                                       ', ' + who if who else '', finding_words(out))
    return out


def finding_words(v):
    """The finding on its own, with nothing in it that names the remote."""
    if v['repeats'] == 'fixed':
        tail = 'FIXED code, the same every press, so it can be replayed (a finding)'
    elif v['repeats'] == 'rolling':
        tail = 'ROLLING code, not replayable from a capture'
    elif v.get('conflict'):
        tail = ('not settled: a rolling-code frame was heard unchanged. Release the button fully between presses '
                'and start again')
    else:
        tail = 'fixed or rolling not yet known, press again'
    tail += '. Confidence %d%%, from %s' % (
        round(v['confidence_score'] * 100),
        '%d presses' % v['presses'] if v['basis'] == 'presses' else 'timing alone')
    if v.get('conflict') and v['repeats'] != 'unknown':
        tail += ' (%s: check it was one remote and one button)' % v['conflict']
    return tail


class Survey:
    """The remotes looked at in one walkthrough, in memory only. One listening window is one press."""

    def __init__(self):
        self.done, self.presses = [], []
        self.heard = collections.deque(maxlen=200)   # every package, for the remotes card to read
        self.untimed = False                         # the last window's packages came with no pulse timing

    def add_window(self, recs):
        """Take one window's packages as a press of the current remote. Returns (counted, message)."""
        self.heard.extend(recs or ())
        self.untimed = bool(recs) and not any(r.get('levels') or r.get('secplus') for r in recs)
        heard = [r for r in recs or () if not r.get('noise') and r.get('press_codes')]
        if not heard:
            return False, 'No remote read. Press the button once, closer to the antenna, and start again.'
        if len(self.presses) == 1 and not self.presses[0].get('family') and any(r.get('family') for r in heard):
            self.presses = []                    # press 1 was a stray signal: this is the first real one
        count = collections.Counter(self._shape(r) for r in heard)
        if self.presses:
            shape = self._shape(self.presses[0])
            heard = [r for r in heard if self._shape(r) == shape]
            if not heard:
                return False, ('Not counted: that was not the same kind of signal as press 1. Press the same button '
                               'again, or choose Next remote.')
            if shape[0] in NAMED:
                heard = [r for r in heard if self._who(r) == self._who(self.presses[0])]
                if not heard:
                    return False, 'Not counted: that was another remote or button. Choose Next remote to judge it.'
        best = max(heard, key=lambda r: (r.get('confidence_score') or 0, count[self._shape(r)]))
        same = [r for r in heard if self._shape(r) == self._shape(best) and
                (best.get('family_key') not in NAMED or self._who(r) == self._who(best))]
        self.presses.append(dict(best, press_codes=sorted({c for r in same for c in r['press_codes']})))
        n = len(self.presses)
        if n < PRESSES_WANTED:
            return True, 'Press %d of %d heard. Release the button, then start again and press it once more.' % (
                n, PRESSES_WANTED)
        return True, 'Press %d heard. Verdict below.' % n

    @staticmethod
    def _shape(rec):
        key = rec.get('family_key')
        # An x1527 word is 24 bits with or without its closing sync pulse; KeeLoq rows carry spare bits.
        return key, 0 if key in ('ev1527', 'pt2262') + NAMED else rec.get('bits')

    @staticmethod
    def _who(rec):
        d = rec.get('decoded') or {}
        return d.get('serial'), d.get('button')

    def current(self):
        return verdict(self.presses, 'Remote %d' % (len(self.done) + 1)) if self.presses else None

    def next_remote(self):
        """Keep this remote's verdict and start on another."""
        v = self.current()
        if v and (v['family'] or v['presses'] > 1):
            self.done.append(v)
        self.presses = []
        return v

    def verdicts(self):
        v = self.current()
        return self.done + ([v] if v else [])


REPORT_FIELDS = ('remote', 'mhz', 'family', 'repeats', 'replayable', 'confidence', 'confidence_score', 'basis',
                 'presses', 'battery', 'finding')


def report_rows(verdicts):
    """The verdicts for a report. No code, serial, button, counter or typed label: a report gets passed on."""
    out = []
    for i, v in enumerate(verdicts or (), 1):
        row = {k: v.get(k) for k in REPORT_FIELDS}
        ok = (v.get('decoded') or {}).get('battery_ok')
        row.update(remote=i, battery='' if ok is None else 'ok' if ok else 'low', finding=finding_words(v))
        out.append(row)
    return out


def save_report(verdicts, when=None):
    """A dated CSV beside the captures, where Files lists it. Returns the path."""
    name = time.strftime('remote-survey-%Y%m%d-%H%M%S.csv', time.localtime(when))
    return export_report(verdicts, os.path.join(CAPDIR, name))


def export_report(verdicts, path, fmt=None):
    """Write the verdicts as JSON or CSV (by fmt, else the extension), atomically. Returns the path."""
    fmt = (fmt or os.path.splitext(path)[1].lstrip('.') or 'json').lower()
    rows = report_rows(verdicts)
    if fmt == 'csv':
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(REPORT_FIELDS))
        w.writeheader()
        for r in rows:
            w.writerow({k: '' if r.get(k) is None else r.get(k) for k in REPORT_FIELDS})
        data = buf.getvalue()
    else:
        data = json.dumps({'generated': time.time(), 'kind': REPORT_KIND, 'remotes': rows},
                          indent=1, sort_keys=True)
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    atomic_write_text(path, data, mode=0o600)
    return path


def run_analyzer(mhz=DEFAULT_MHZ, secs=20, gain=None, runner=None):
    """Run rtl_433 -A for `secs` and return the assessed packages. `runner(argv, timeout)` returns text;
    the default uses subprocess with an argv list (no shell) and joins stdout then stderr, which
    analyse_text pairs correctly."""
    argv = analyzer_cmd(mhz=mhz, secs=secs, gain=gain)
    if runner is None:
        def runner(cmd, timeout):
            p = subprocess.run(dongles.with_device(cmd), capture_output=True, text=True, timeout=timeout)
            return (p.stdout or '') + '\n' + (p.stderr or '')
    try:
        text = runner(argv, int(secs) + 15)
    except (OSError, subprocess.SubprocessError):
        return []
    return analyse_text(text, mhz=mhz)


def run_survey_locked(mhz=DEFAULT_MHZ, secs=20, gain=None, runner=None, lock=None):
    """run_analyzer() over the shared SDR dongle lock (#502). Returns (ok, message, records) and fails closed:
    when the lock cannot be taken nothing is run. RECEIVE ONLY: rtl_433 -A listens and classifies."""
    import fcntl
    from . import sensors433
    if lock is None:
        try:
            fd = os.open(sensors433._lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return False, 'Could not open the dongle lock', []
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False, 'Busy: another screen has the dongle', []
        release = lambda: os.close(fd)
    else:
        if not lock():
            return False, 'Busy: another screen has the dongle', []
        release = lambda: None
    try:
        recs = run_analyzer(mhz=mhz, secs=secs, gain=gain, runner=runner)
    finally:
        release()
    return True, '%d package%s heard on %.2f MHz' % (len(recs), '' if len(recs) == 1 else 's', float(mhz)), recs
