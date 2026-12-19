# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# SPDX-License-Identifier: MIT
"""txmodes: the transmit modes that are a FRAME on top of an engine txlib already has.

txlib can key OOK, shift FSK, make Bell 202 audio, frequency-modulate audio and key Morse. What it does not do
is know what a protocol wants in front of the bits. That is this module: the framing, and nothing else.

  * **AX.25 / APRS** - the address field, the UI control and PID bytes, the X.25 frame check, HDLC flags, bit
    stuffing and NRZI, then txlib's Bell 202 audio and FM. Checked against **direwolf**, which is on this kit
    already and which we did not write: it has to read back the callsigns, the path and the text exactly.
  * **RTTY** - ITA2 (Baudot) with its letter and figure shifts, one start bit and one and a half stop bits, then
    txlib's FSK. Checked against **minimodem**, another implementation we did not write.
  * **Push-to-talk voice** - FM with a CTCSS tone under it, from the published tone list.

WHAT IS CHECKED HOW, because it is the difference between a frame that works and a frame that looks right:

  - APRS and RTTY are verified by a second implementation reading our samples back. That is the standard set in
    brands.py, and it is met.
  - Voice and CTCSS have no protocol to agree about: there, the check is our own demodulator recovering the
    audio and the tone, plus the tone frequency matching the published list. That is weaker on purpose and
    stated as such - the thing it cannot prove is whether a real radio opens its squelch, which needs a radio.

Nothing here transmits. Every mode returns samples for txlib, which applies the band guard, the time cap, the
burst limit and the audit log - and which has no transmit-capable radio to use until the LimeSDR Micro is
fitted. The ham bands are open on this kit with no callsign gate (stephenbuildsstuff's decision), which makes it the
operator's job to hold a licence for what the ham modes here can do.
"""
import os
import re
import shutil
import subprocess
import tempfile

CALL_RE = re.compile(r'^[A-Z0-9]{1,6}$')

# ----------------------------------------------------------------------------------------------- AX.25 / APRS
FLAG = 0x7E                      # the HDLC flag that opens and closes a frame
UI_CONTROL = 0x03                # an unnumbered information frame
PID_NONE = 0xF0                  # no layer 3 protocol, which is what APRS uses
APRS_MHZ = 144.800               # the UK/IARU Region 1 APRS channel
AFSK_BAUD, AFSK_MARK, AFSK_SPACE = 1200.0, 1200.0, 2200.0
AUDIO_RATE = 48000
# The rate the audio-derived modes are MODULATED at, and why it is not txlib's megasample a second. These are
# audio modes: the widest of them (the waterfall painter) spans 20 kHz, so 48 kS/s carries all of them with
# room over. Built at a megasample a second instead, an SSTV picture is 59 million complex samples - 472 MB
# before the modulation makes its copies - which is what killed the page server on 1 Dec 2026. At this rate
# the same picture is 23 MB. txlib's own guard (check_size) is the backstop.
#
# ONE KNOWN LIMIT, stated rather than discovered later: a long picture is still one array. Scottie DX is four
# and a half minutes, which is 104 MB here and would be gigabytes at a rate a real SDR wants. When there is a
# transmit-capable radio, a frame that long has to be STREAMED to it rather than built whole, and that is not
# written yet.
FM_RATE = 48000
FLAGS_BEFORE, FLAGS_AFTER = 24, 4   # our choice: a receiver needs a moment of flags to lock its clock

# ----------------------------------------------------------------------------------------------- RTTY
RTTY_BAUD, RTTY_SHIFT = 45.45, 170.0
ITA2_LTRS = '\x00E\nA SIU\rDRJNFCKTZLWHYPQOBG\x0eMXV\x0f'
ITA2_FIGS = '\x00\x33\n- \x07\x38\x37\r$4\x27,!:(5")2#6019?&\x0e./;\x0f'
LTRS_CODE, FIGS_CODE = 0x1F, 0x1B

# --------------------------------------------------------------------------------- CTCSS (EIA/TIA standard set)
# The 32 standard tones, as published in every radio's manual. A tone is sent UNDER the voice, a few per cent of
# the deviation, and a receiver set to the same tone opens its squelch for it.
CTCSS = (67.0, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8,
         118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 162.2, 167.9, 173.8, 179.9, 186.2,
         192.8, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1)
CTCSS_FRACTION = 0.15            # of the peak deviation, which is where every manual puts it


class Refused(Exception):
    """The frame cannot be built as asked. Nothing is returned."""


def _np():
    try:
        import numpy as np
    except ImportError:
        raise Refused('numpy is not on this kit')
    return np


# ============================================================================================== AX.25 / APRS
def address(call, ssid=0, last=False, command=False):
    """One AX.25 address: the callsign shifted up a bit, then the SSID byte."""
    c = str(call or '').upper().strip()
    if not CALL_RE.match(c):
        raise Refused('%r is not a callsign (one to six letters or digits)' % str(call)[:12])
    try:
        s = int(ssid)
    except (TypeError, ValueError):
        raise Refused('the SSID must be a number from 0 to 15')
    if not 0 <= s <= 15:
        raise Refused('the SSID must be 0 to 15, not %d' % s)
    out = bytearray((ord(ch) << 1) & 0xFE for ch in c.ljust(6))
    b = 0x60 | (s << 1)                          # the two reserved bits are sent as ones
    if command:
        b |= 0x80
    if last:
        b |= 0x01                                # the end-of-address bit
    out.append(b)
    return bytes(out)


def parse_call(text):
    """'N0CALL-7' -> ('N0CALL', 7)."""
    t = str(text or '').upper().strip()
    if '-' in t:
        c, _, s = t.partition('-')
        try:
            return c, int(s)
        except ValueError:
            raise Refused('%r does not end in an SSID number' % t[:16])
    return t, 0


def fcs(data):
    """The AX.25 frame check: CRC-16/X.25 - reflected, started at all ones, complemented at the end."""
    crc = 0xFFFF
    for byte in bytes(data):
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return (~crc) & 0xFFFF


def ax25_frame(dest, source, info, path=(), command=True):
    """The bytes of a UI frame: addresses, control, PID, the text, and the frame check."""
    d, dssid = parse_call(dest)
    s, sssid = parse_call(source)
    hops = [parse_call(p) for p in (path or []) if str(p).strip()]
    if len(hops) > 8:
        raise Refused('at most eight digipeaters')
    text = info if isinstance(info, (bytes, bytearray)) else str(info or '').encode('ascii', 'replace')
    if not text:
        raise Refused('there is nothing to say in the frame')
    if len(text) > 256:
        raise Refused('an AX.25 information field holds 256 bytes; that is %d' % len(text))
    out = bytearray()
    out += address(d, dssid, last=False, command=command)
    out += address(s, sssid, last=not hops, command=False)
    for i, (c, ss) in enumerate(hops):
        out += address(c, ss, last=(i == len(hops) - 1))
    out.append(UI_CONTROL)
    out.append(PID_NONE)
    out += text
    f = fcs(out)
    out.append(f & 0xFF)                         # the frame check goes out low byte first
    out.append((f >> 8) & 0xFF)
    return bytes(out)


def hdlc_bits(frame, flags_before=FLAGS_BEFORE, flags_after=FLAGS_AFTER):
    """The frame as the bits that actually go on the air: flags, bit-stuffed payload, flags - LSB first.

    Bit stuffing puts a zero after five ones so the payload can never look like a flag; the flags themselves are
    sent unstuffed, which is what makes them findable.
    """
    def byte_bits(b):
        return ''.join('1' if (b >> i) & 1 else '0' for i in range(8))     # LSB first, as HDLC sends
    out = byte_bits(FLAG) * max(1, int(flags_before))
    ones = 0
    for b in bytes(frame):
        for bit in byte_bits(b):
            out += bit
            if bit == '1':
                ones += 1
                if ones == 5:
                    out += '0'
                    ones = 0
            else:
                ones = 0
    return out + byte_bits(FLAG) * max(1, int(flags_after))


def nrzi(bits, start='1'):
    """NRZI, which is what AFSK 1200 keys: a ZERO changes the tone, a ONE keeps it."""
    level = '1' if str(start) == '1' else '0'
    out = []
    for b in str(bits or ''):
        if b == '0':
            level = '0' if level == '1' else '1'
        out.append(level)
    return ''.join(out)


def aprs_audio(dest, source, info, path=(), rate=AUDIO_RATE, lead_secs=0.05):
    """Bell 202 audio for one APRS frame - what a packet radio's microphone input would hear."""
    from . import txguard as txlib
    np = _np()
    frame = ax25_frame(dest, source, info, path)
    tones = nrzi(hdlc_bits(frame))
    audio = txlib.afsk_audio(tones, baud=AFSK_BAUD, mark=AFSK_MARK, space=AFSK_SPACE, rate=rate)
    lead = np.zeros(int(float(rate) * max(0.0, float(lead_secs))), dtype=audio.dtype)
    return np.concatenate([lead, audio, lead])


def aprs_iq(dest, source, info, path=(), mhz=APRS_MHZ, rate=None, dev_hz=3000.0, audio_rate=AUDIO_RATE):
    """The same frame as radio samples: the audio, frequency-modulated, as every packet station does it."""
    from . import txguard as txlib
    a = aprs_audio(dest, source, info, path, rate=audio_rate)
    return txlib.fm_iq(a, audio_rate, rate=(rate or txlib.DEFAULT_RATE), dev_hz=dev_hz)


def aprs_position(lat, lon, symbol='/>', comment=''):
    """An uncompressed APRS position report, in the form the specification sets out."""
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        raise Refused('a position needs two numbers')
    if not -90 <= la <= 90 or not -180 <= lo <= 180:
        raise Refused('that is not a position on this planet')
    sym = str(symbol or '/>')
    if len(sym) != 2:
        raise Refused('a symbol is a table character and a code, two characters in all')
    ns, ew = ('N' if la >= 0 else 'S'), ('E' if lo >= 0 else 'W')
    la, lo = abs(la), abs(lo)
    ladeg, lamin = int(la), (la - int(la)) * 60.0
    lodeg, lomin = int(lo), (lo - int(lo)) * 60.0
    return '!%02d%05.2f%s%s%03d%05.2f%s%s%s' % (ladeg, lamin, ns, sym[0], lodeg, lomin, ew, sym[1],
                                                str(comment or '')[:43])


# ================================================================================================== RTTY
def ita2(text):
    """Text as ITA2 codes, inserting the letter and figure shifts where they are needed."""
    out, shift = [], 'L'
    for ch in str(text or '').upper():
        if ch == '\x00':
            continue
        li = ITA2_LTRS.find(ch)
        fi = ITA2_FIGS.find(ch)
        if li > 0 and (shift == 'L' or fi <= 0):
            if shift != 'L':
                out.append(LTRS_CODE)
                shift = 'L'
            out.append(li)
        elif fi > 0:
            if shift != 'F':
                out.append(FIGS_CODE)
                shift = 'F'
            out.append(fi)
        else:
            continue                             # nothing in ITA2 says this character; it is dropped
    if not out:
        raise Refused('there is nothing in that text ITA2 can send')
    return out


def rtty_bits(text, stop_bits=1.5, idle=16):
    """The bit string for RTTY: idle marks, then each character as start, five data bits and the stop.

    A bit string carries only whole bits, so a 1.5-bit stop cannot live here: int(stop_bits) whole stop bits are
    emitted. The fractional stop is kept by the sample-keyed paths (rtty_audio and rtty_iq, via _rtty_levels),
    which is where the real timing matters.
    """
    codes = ita2(text)
    out = '1' * max(0, int(idle))
    for c in codes:
        out += '0'                               # the start bit is a space
        out += ''.join('1' if (c >> i) & 1 else '0' for i in range(5))     # five data bits, low first
        out += '1' * int(stop_bits)              # the whole part of the stop
    return out + '1' * max(0, int(idle))


RTTY_AUDIO_MARK = 2125.0         # the amateur AFSK-RTTY convention: mark 2125 Hz, space 170 Hz below


def _rtty_levels(text, stop_bits=1.5, idle=16):
    """The RTTY line as (is_mark, length_in_bits) segments: idle marks, then each character as a space start bit,
    five data bits low first, and a mark stop that may be a bit and a half. Fractional bits are kept as-is, so
    the 1.5-bit stop survives into whatever synthesises the samples (audio or IQ) rather than being truncated."""
    codes = ita2(text)
    levels = [(True, float(max(0, int(idle))))]
    for c in codes:
        levels.append((False, 1.0))               # the start bit is a space
        for i in range(5):
            levels.append((bool((c >> i) & 1), 1.0))
        levels.append((True, float(stop_bits)))   # the stop is mark, and may be a bit and a half
    levels.append((True, float(max(0, int(idle)))))
    return levels


def rtty_audio(text, baud=RTTY_BAUD, shift=RTTY_SHIFT, mark=RTTY_AUDIO_MARK, rate=AUDIO_RATE,
               stop_bits=1.5, idle=16):
    """AFSK RTTY as AUDIO, which is how it goes into an SSB transceiver - and what minimodem reads back.

    The half stop bit is why this keys in samples rather than handing a bit string to txlib: a bit string
    cannot carry half a bit.
    """
    np = _np()
    marks = float(mark)
    space = marks - float(shift)
    spb = float(rate) / float(baud)
    levels = _rtty_levels(text, stop_bits=stop_bits, idle=idle)
    phase, out = 0.0, []
    for is_mark, bits in levels:
        n = int(round(bits * spb))
        if n <= 0:
            continue
        f = marks if is_mark else space
        step = 2 * np.pi * f / float(rate)
        ph = phase + step * np.arange(1, n + 1)
        out.append(np.sin(ph))
        phase = float(ph[-1])
    if not out:
        raise Refused('there is nothing to send')
    return np.concatenate(out).astype(np.float32)


def rtty_iq(text, baud=RTTY_BAUD, shift=RTTY_SHIFT, rate=None, amp=0.9, stop_bits=1.5, idle=16):
    """RTTY as radio samples: two-level FSK, the mark above the centre and the space below.

    This keys in SAMPLES, not a bit string, so a 1.5-bit stop is a 1.5-bit stop. It used to hand rtty_bits()
    to txlib.fsk_iq, but a bit string carries only whole bits, so int(1.5) truncated every stop to one bit and
    the mark/space timing was wrong (found in review). The mark sits shift/2 above the centre and the space
    shift/2 below, continuous phase across segments, exactly as fsk_iq does for whole-bit frames.
    """
    from . import txguard as txlib
    np = _np()
    rate = int(rate or txlib.DEFAULT_RATE)
    amp = txlib._check_amp(amp)
    dev = txlib._check_dev(float(shift) / 2.0, rate)
    spb = float(rate) / float(baud)
    levels = _rtty_levels(text, stop_bits=stop_bits, idle=idle)
    total = sum(max(0, int(round(bits * spb))) for _, bits in levels)
    txlib.check_size(total, 'that transmission')
    phase, out = 0.0, []
    for is_mark, bits in levels:
        n = int(round(bits * spb))
        if n <= 0:
            continue
        step = 2 * np.pi * (dev if is_mark else -dev) / float(rate)
        ph = phase + step * np.arange(1, n + 1)
        out.append(np.exp(1j * ph))
        phase = float(ph[-1])
    if not out:
        raise Refused('there is nothing to send')
    return (amp * np.concatenate(out)).astype(np.complex64)


# ================================================================================================== voice
def nearest_ctcss(hz):
    """The standard tone closest to what was asked for - a radio only knows the published ones."""
    try:
        want = float(hz)
    except (TypeError, ValueError):
        raise Refused('a CTCSS tone is a frequency in Hz')
    if not CTCSS[0] - 5 <= want <= CTCSS[-1] + 5:
        raise Refused('%g Hz is not near any standard CTCSS tone (%g to %g Hz)' % (want, CTCSS[0], CTCSS[-1]))
    return min(CTCSS, key=lambda t: abs(t - want))


def voice_audio(audio, rate, ctcss_hz=None, fraction=CTCSS_FRACTION):
    """Voice with a CTCSS tone mixed under it, at the fraction of full deviation the manuals use."""
    np = _np()
    a = np.asarray(audio, dtype=np.float64)
    if a.size == 0:
        raise Refused('there is no audio to send')
    peak = float(np.max(np.abs(a)))
    if peak > 0:
        a = a / peak
    a = a * (1.0 - float(fraction))
    if ctcss_hz is None:
        return a.astype(np.float32)
    tone = nearest_ctcss(ctcss_hz)
    t = np.arange(a.size) / float(rate)
    return (a + float(fraction) * np.sin(2 * np.pi * tone * t)).astype(np.float32)


def voice_iq(audio, rate, mhz=None, ctcss_hz=None, dev_hz=2500.0, out_rate=None, fraction=CTCSS_FRACTION):
    """Push-to-talk voice: narrow FM, with the CTCSS tone under it when one is asked for."""
    from . import txguard as txlib
    a = voice_audio(audio, rate, ctcss_hz=ctcss_hz, fraction=fraction)
    return txlib.fm_iq(a, rate, rate=(out_rate or txlib.DEFAULT_RATE), dev_hz=dev_hz)


# =============================================================== painting the waterfall (Spectrum Painter)
# No protocol at all: a waterfall is a spectrogram, so putting energy at chosen frequencies at chosen moments
# draws a picture on anyone's screen. That makes it the one mode here that can be checked completely - take the
# spectrogram of our own samples and the picture has to be in it - and the one with no receiver to agree with.
FONT = {
    ' ': ('00000',) * 7,
    'A': ('01110', '10001', '10001', '11111', '10001', '10001', '10001'),
    'B': ('11110', '10001', '10001', '11110', '10001', '10001', '11110'),
    'C': ('01110', '10001', '10000', '10000', '10000', '10001', '01110'),
    'D': ('11110', '10001', '10001', '10001', '10001', '10001', '11110'),
    'E': ('11111', '10000', '10000', '11110', '10000', '10000', '11111'),
    'F': ('11111', '10000', '10000', '11110', '10000', '10000', '10000'),
    'G': ('01110', '10001', '10000', '10111', '10001', '10001', '01110'),
    'H': ('10001', '10001', '10001', '11111', '10001', '10001', '10001'),
    'I': ('11111', '00100', '00100', '00100', '00100', '00100', '11111'),
    'J': ('00111', '00010', '00010', '00010', '00010', '10010', '01100'),
    'K': ('10001', '10010', '10100', '11000', '10100', '10010', '10001'),
    'L': ('10000', '10000', '10000', '10000', '10000', '10000', '11111'),
    'M': ('10001', '11011', '10101', '10101', '10001', '10001', '10001'),
    'N': ('10001', '11001', '10101', '10011', '10001', '10001', '10001'),
    'O': ('01110', '10001', '10001', '10001', '10001', '10001', '01110'),
    'P': ('11110', '10001', '10001', '11110', '10000', '10000', '10000'),
    'Q': ('01110', '10001', '10001', '10001', '10101', '10011', '01111'),
    'R': ('11110', '10001', '10001', '11110', '10100', '10010', '10001'),
    'S': ('01111', '10000', '10000', '01110', '00001', '00001', '11110'),
    'T': ('11111', '00100', '00100', '00100', '00100', '00100', '00100'),
    'U': ('10001', '10001', '10001', '10001', '10001', '10001', '01110'),
    'V': ('10001', '10001', '10001', '10001', '10001', '01010', '00100'),
    'W': ('10001', '10001', '10001', '10101', '10101', '11011', '10001'),
    'X': ('10001', '10001', '01010', '00100', '01010', '10001', '10001'),
    'Y': ('10001', '10001', '01010', '00100', '00100', '00100', '00100'),
    'Z': ('11111', '00001', '00010', '00100', '01000', '10000', '11111'),
    '0': ('01110', '10001', '10011', '10101', '11001', '10001', '01110'),
    '1': ('00100', '01100', '00100', '00100', '00100', '00100', '01110'),
    '2': ('01110', '10001', '00001', '00110', '01000', '10000', '11111'),
    '3': ('11110', '00001', '00001', '01110', '00001', '00001', '11110'),
    '4': ('00010', '00110', '01010', '10010', '11111', '00010', '00010'),
    '5': ('11111', '10000', '11110', '00001', '00001', '10001', '01110'),
    '6': ('00110', '01000', '10000', '11110', '10001', '10001', '01110'),
    '7': ('11111', '00001', '00010', '00100', '01000', '01000', '01000'),
    '8': ('01110', '10001', '10001', '01110', '10001', '10001', '01110'),
    '9': ('01110', '10001', '10001', '01111', '00001', '00010', '01100'),
    '-': ('00000', '00000', '00000', '11111', '00000', '00000', '00000'),
    '.': ('00000', '00000', '00000', '00000', '00000', '01100', '01100'),
    '/': ('00001', '00010', '00010', '00100', '01000', '01000', '10000'),
}
PAINT_SPAN_HZ = 20000.0          # how wide on the waterfall the picture is drawn
PAINT_SECS = 4.0


def rows_for(text, gap=1):
    """Text as rows of 0s and 1s - the picture, seven rows tall, in the module's own small font."""
    t = str(text or '').upper()
    chars = [FONT[c] for c in t if c in FONT]
    if not chars:
        raise Refused('there is nothing in that text this font can draw (A-Z, 0-9, space, - . /)')
    rows = []
    for r in range(7):
        line = ''
        for i, ch in enumerate(chars):
            line += ch[r] + ('0' * gap if i < len(chars) - 1 else '')
        rows.append(line)
    if len(rows[0]) > 400:
        raise Refused('that is too wide to draw (%d columns); use fewer characters' % len(rows[0]))
    return rows


def paint_iq(rows, span_hz=PAINT_SPAN_HZ, secs=PAINT_SECS, rate=None, amp=0.7):
    """Samples whose waterfall shows the picture: one time slice a column, one tone a set pixel.

    The top row of the picture is drawn at the TOP of the span, which is how a waterfall is read.
    """
    from . import txguard as txlib
    np = _np()
    rows = [str(r) for r in (rows or [])]
    if not rows or not rows[0]:
        raise Refused('there is no picture to draw')
    h, w = len(rows), len(rows[0])
    if any(len(r) != w for r in rows):
        raise Refused('every row of the picture must be the same width')
    rate = int(rate or txlib.DEFAULT_RATE)
    span = float(span_hz)
    if span <= 0 or span > rate * 0.8:
        raise Refused('a span of %g Hz does not fit in a %g Hz window' % (span, rate))
    # Both of txlib's limits, BEFORE anything is built: the time one run may last and the memory the kit can hold.
    # This used to check the sample count alone, and a long request built 480 MB (peaking over 1 GB) and was only
    # then refused for its length - the same way an SSTV picture once took the page server down.
    try:
        total = int(round(txlib.check_secs(secs) * rate))
        txlib.check_size(total, 'that picture')
    except txlib.Refused as exc:
        raise Refused(str(exc))
    per = max(1, total // w)
    offsets = [span / 2.0 - span * (r + 0.5) / h for r in range(h)]       # row 0 at the top of the span
    out = np.zeros(per * w, dtype=np.complex64)
    t = np.arange(per) / float(rate)
    for c in range(w):
        lit = [offsets[r] for r in range(h) if rows[r][c] == '1']
        if not lit:
            continue
        col = np.zeros(per, dtype=np.complex128)
        for f in lit:
            col += np.exp(2j * np.pi * f * t)
        col *= amp / max(1.0, float(len(lit)))
        out[c * per:(c + 1) * per] = col.astype(np.complex64)
    return out


def paint_text_iq(text, span_hz=PAINT_SPAN_HZ, secs=PAINT_SECS, rate=None, amp=0.7):
    return paint_iq(rows_for(text), span_hz=span_hz, secs=secs, rate=rate, amp=amp)


DIREWOLF = os.environ.get('DIGI_DIREWOLF', 'direwolf')
DW_CONF = ('ADEVICE stdin null\nACHANNELS 1\nCHANNEL 0\nMYCALL NOCALL\nMODEM 1200\n'
           'AGWPORT 0\nKISSPORT 0\n')


def have_direwolf():
    return shutil.which(DIREWOLF) is not None


def check_aprs(audio, rate=AUDIO_RATE, timeout=90):
    """Hand our own APRS samples to direwolf - on the kit, not just in the cloud - and report what it read.

    This is the same idea as txcheck's use of rtl_433: the frame is written out and an implementation we did not
    write says what it makes of it. direwolf is already on this kit, serving the APRS screen, so the check costs
    one subprocess and no radio.

    Returns {'ran', 'heard': [lines], 'err'}. It refuses to run as root, which is its own decision, so a run as
    root is reported as not run rather than as a failure to decode.
    """
    np = _np()
    if not have_direwolf():
        return {'ran': False, 'heard': [], 'err': 'direwolf is not on this kit'}
    d = tempfile.mkdtemp(prefix='digi-aprscheck-')
    try:
        conf = os.path.join(d, 'direwolf.conf')
        with open(conf, 'w') as fh:
            fh.write(DW_CONF)
        raw = os.path.join(d, 'a.raw')
        np.clip(np.asarray(audio) * 8000, -32768, 32767).astype('<i2').tofile(raw)
        try:
            with open(raw, 'rb') as fh:
                r = subprocess.run([DIREWOLF, '-c', conf, '-t', '0', '-r', str(int(rate)), '-B', '1200',
                                    '-n', '1', '-'], stdin=fh, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            return {'ran': False, 'heard': [], 'err': 'direwolf did not run: %s' % str(exc)[:60]}
        out = (r.stdout or '') + (r.stderr or '')
        if 'unnecessary security risk' in out and 'Decoded' not in out and '>' not in out:
            return {'ran': False, 'heard': [], 'err': 'direwolf will not run as root, so it could not check'}
        heard = [ln.strip() for ln in out.splitlines()
                 if '>' in ln and ':' in ln and 'http' not in ln and 'Dire Wolf' not in ln]
        return {'ran': True, 'heard': heard, 'err': '' if heard else 'direwolf read nothing back'}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def aprs_words(r):
    """What the check found, in a line for the screen."""
    if not r or not r.get('ran'):
        return (r or {}).get('err') or 'not checked'
    if not r.get('heard'):
        return 'direwolf read nothing back - the frame would not have been decoded'
    return 'direwolf read it back: ' + '; '.join(r['heard'][:2])


MAX_WAV_BYTES = 64 * 2 ** 20           # two minutes of 48 kHz stereo sound is 23 MB; megasamples of I/Q are not sound


def wav_audio(path, max_secs=120.0):
    """A sound recording as audio for the voice path: 16-bit WAV, one channel taken if it has two."""
    import wave
    np = _np()
    try:
        with wave.open(str(path), 'rb') as w:
            ch, sw, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            if sw != 2:
                raise Refused('this reads 16-bit WAV recordings; that one is %d-bit' % (sw * 8))
            if n / float(rate or 1) > float(max_secs):
                raise Refused('that recording is %.0f s; this sends up to %.0f s' % (n / float(rate), max_secs))
            if n * ch * sw > MAX_WAV_BYTES:               # length alone let a raw I/Q recording through: two minutes
                raise Refused('that recording holds %d MB of samples: it looks like a raw I/Q recording, not '
                              'sound. The voice path reads sound recordings (up to %d MB).'
                              % (n * ch * sw // 2 ** 20, MAX_WAV_BYTES // 2 ** 20))
            raw = w.readframes(n)
    except Refused:
        raise
    except Exception as exc:
        raise Refused('that is not a WAV recording this can read (%s)' % str(exc)[:50])
    a = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
    if ch > 1:
        a = a[::ch]                                   # the first channel; the others are the same voice
    if a.size == 0:
        raise Refused('that recording has no audio in it')
    return a, int(rate)


def modes():
    """What this module offers, for the screen - each with how it is checked, which the operator should see."""
    return [
        {'key': 'aprs', 'name': 'APRS position or message', 'mhz': APRS_MHZ, 'band': 'ham (2 m)',
         'what': 'An AX.25 UI frame as Bell 202 audio, frequency-modulated: the same thing a packet station '
                 'sends. A position report or a plain message.',
         'checked': 'direwolf - which is on this kit and which we did not write - reads our own samples back. '
                    '"Check it" runs it here and shows you what it heard, so the frame is proved on the kit '
                    'and not only in the test suite.'},
        {'key': 'rtty', 'name': 'RTTY', 'mhz': None, 'band': 'ham (HF)',
         'what': 'Radio teletype: ITA2 at 45.45 baud with a 170 Hz shift, which is the amateur standard. As '
                 'audio for an SSB radio (mark 2125 Hz) or as FSK straight out of the radio.',
         'checked': 'minimodem - another implementation we did not write - read the text back out of our '
                    'samples before this shipped. It is not on the kit, so "Check it" here rebuilds the bits '
                    'and compares them with what you asked for, which is the weaker of the two.'},
        {'key': 'paint', 'name': 'Paint the waterfall', 'mhz': None, 'band': 'ham, or a band you may use',
         'what': 'Writes text across a waterfall: a tone for every lit pixel, a time slice for every column. '
                 'No protocol and no receiver to agree with - it is a picture on somebody else\u2019s screen.',
         'checked': 'completely, and this is the one mode where that is possible: the spectrogram of our own '
                    'samples must contain the picture, lit pixels bright and unlit ones dark.'},
        {'key': 'voice', 'name': 'Push-to-talk voice', 'mhz': None, 'band': 'ham, or a licensed channel',
         'what': 'Narrow FM with a CTCSS tone under it, from the published tone list - what a handheld sends. '
                 'The audio comes from a recording in Files for now; live microphone is for when there is a '
                 'radio to hear whether a squelch opens.',
         'checked': 'OUR OWN demodulator recovers the audio and measures the tone: there is no protocol to '
                    'agree about. What that cannot prove is whether a real radio opens its squelch, which '
                    'needs a radio on the air.'},
        {'key': 'sstv', 'name': 'Slow-scan television', 'mhz': None, 'band': 'ham',
         'what': 'A picture, line by line: a test card with colour bars and your text on it, in Martin or '
                 'Scottie. 1500 Hz is black and 2300 Hz white, and a frame takes between one and four and a '
                 'half minutes depending on the mode - the menu says which.',
         'checked': 'TWICE. pysstv, a separate implementation, builds the same picture and our tone plan has '
                    'to match its plan segment for segment - all 247,000 of them, frequency and duration - '
                    'which is what proves the timings and the VIS header; that half is in the test suite, because '
                    'pysstv is not on the kit. Then our own measurement reads the picture back out of our own '
                    'samples and it has to be the picture we sent - here on the kit that runs over the first '
                    'EIGHT lines, which proves the same thing at a thirtieth of the work; a whole picture at '
                    'a megasample a second is 472 MB and took the page server down with it on 1 Dec 2026.',
         'submodes': [{'key': k, 'name': SSTV_NAMES[k],
                       'size': '%dx%d' % (SSTV_MODES[k][1], SSTV_MODES[k][2]),
                       'secs': sstv_secs(k)} for k in ('martin1', 'martin2', 'scottie1', 'scottie2',
                                                       'scottiedx')]},
    ]


# ---------------------------------------------------------------------------------------------------------
# slow-scan television
# ---------------------------------------------------------------------------------------------------------
# WHY THIS SHIPS NOW. It was the one mode held back in job 400: "its line timings and VIS header are a
# published table this kit does not have, and there is no SSTV decoder here to check an encoder against -
# QSSTV on the kit is a GUI, not something a test can drive". Both halves of that are now answered.
#
#   * the timings. The published numbers are below, one line per mode. They are not taken on trust: the cloud
#     test builds the same picture with PYSSTV, a separate implementation, and requires our tone plan to match
#     its tone plan segment for segment - frequency and duration - for every mode here. A wrong porch or a
#     wrong VIS bit fails there.
#   * the decoder. Ours, and for this mode that is enough to be the strong check rather than the weak one:
#     SSTV carries a picture and nothing else, so the test demodulates our own samples, reads the picture back
#     out of them, and requires it to be the picture we sent. That runs on the kit, where pysstv is not.
#
# The picture is a test card this module draws itself - text in the 5x7 font over colour bars - so nothing
# needs an image library or a file. What SSTV is for here is proving a link end to end, and a card with a
# callsign and the colour bars on it is exactly what that wants.
SSTV_BLACK, SSTV_WHITE = 1500.0, 2300.0      # the published grey scale: 1500 Hz black, 2300 Hz white
SSTV_SYNC_HZ = 1200.0
SSTV_VIS_HZ = 1900.0
SSTV_VIS_ONE, SSTV_VIS_ZERO = 1100.0, 1300.0
SSTV_VIS_START_MS, SSTV_VIS_SYNC_MS, SSTV_VIS_BIT_MS = 300.0, 10.0, 30.0
# key: (VIS code, width, height, sync ms, scan ms per channel, gap ms, channel order, scottie sync placement)
SSTV_MODES = {
    'martin1': (0x2C, 320, 256, 4.862, 146.432, 0.572, 'GBR', False),
    'martin2': (0x28, 160, 256, 4.862, 73.216, 0.572, 'GBR', False),
    'scottie1': (0x3C, 320, 256, 9.0, 138.24 - 1.5, 1.5, 'GBR', True),
    'scottie2': (0x38, 320, 256, 9.0, 86.564, 1.5, 'GBR', True),
    'scottiedx': (0x4C, 320, 256, 9.0, 344.1, 1.5, 'GBR', True),
}
SSTV_NAMES = {'martin1': 'Martin M1', 'martin2': 'Martin M2', 'scottie1': 'Scottie S1',
              'scottie2': 'Scottie S2', 'scottiedx': 'Scottie DX'}


def sstv_level(value):
    """A byte as its tone, on the published 1500-2300 Hz scale."""
    return SSTV_BLACK + (SSTV_WHITE - SSTV_BLACK) * (int(value) & 0xFF) / 255.0


def sstv_vis(code):
    """The header every mode shares: the leader, the break, the start bit, seven bits and even parity."""
    out = [(SSTV_VIS_HZ, SSTV_VIS_START_MS), (SSTV_SYNC_HZ, SSTV_VIS_SYNC_MS),
           (SSTV_VIS_HZ, SSTV_VIS_START_MS), (SSTV_SYNC_HZ, SSTV_VIS_BIT_MS)]
    v = int(code)
    for _ in range(7):
        out.append((SSTV_VIS_ONE if v & 1 else SSTV_VIS_ZERO, SSTV_VIS_BIT_MS))
        v >>= 1
    ones = bin(int(code) & 0x7F).count('1')
    out.append((SSTV_VIS_ONE if ones % 2 else SSTV_VIS_ZERO, SSTV_VIS_BIT_MS))
    out.append((SSTV_SYNC_HZ, SSTV_VIS_BIT_MS))
    return out


def sstv_segments(mode, lines=None):
    """Every segment of a picture in order, as (control hertz or None, what it carries, milliseconds).

    `lines` keeps the header and only the segments belonging to (first, last) image lines, so a check can
    build and measure eight lines instead of 256 - which is what makes it affordable on the kit.

    `what` is None for a control tone and (y, x, channel) for a pixel. Both the encoder and the measurement
    read this one list, which is the fix for the first thing that went wrong here: the measurement worked out
    which segments were pixels by looking at their FREQUENCY, and 1500 Hz is both the separator tone and a
    black pixel - so every black pixel was skipped, the rest slid along by one, and nothing came back.

    The two families differ in where the sync pulse goes and in how many separators a line carries: Martin
    puts the sync at the start of the line and a separator after each channel, Scottie has no line-start sync
    at all - it puts the sync before the RED channel - and carries a separator both BEFORE and after every
    channel. That last one is a whole separator per channel per line, 768 in a picture, and the comparison
    against pysstv caught it at segment 335 of 247,000.
    """
    code, w, h, sync_ms, scan_ms, gap_ms, order, scottie = SSTV_MODES[str(mode)]
    per = scan_ms / float(w)
    idx = {'R': 0, 'G': 1, 'B': 2}
    lo, hi = (0, h) if not lines else (max(0, int(lines[0])), min(h, int(lines[1])))
    out = [(hz, None, ms) for hz, ms in sstv_vis(code)]
    for y in range(lo, hi):
        if not scottie:
            out.append((SSTV_SYNC_HZ, None, sync_ms))
        for ch in order:
            if scottie and ch == 'R':
                out.append((SSTV_SYNC_HZ, None, sync_ms))
            if scottie or ch == order[0]:
                out.append((SSTV_BLACK, None, gap_ms))
            for x in range(w):
                out.append((None, (y, x, idx[ch]), per))
            out.append((SSTV_BLACK, None, gap_ms))
    return out


def sstv_plan(mode, pixels, lines=None):
    """[(hertz, milliseconds), ...] for a picture: the VIS header and then every line (or only `lines`)."""
    code, w, h, sync_ms, scan_ms, gap_ms, order, scottie = SSTV_MODES[str(mode)]
    if len(pixels) != h or any(len(r) != w for r in pixels):
        raise Refused('%s is %d by %d pixels' % (SSTV_NAMES[mode], w, h))
    out = []
    for hz, what, ms in sstv_segments(mode, lines):
        out.append((hz if what is None else sstv_level(pixels[what[0]][what[1]][what[2]]), ms))
    return out


def plan_audio(plan, rate=AUDIO_RATE, amp=0.8):
    """A tone plan as sound, with the phase carried across every segment so there are no clicks.

    The segment boundaries come from a FLOAT running position, rounded once per boundary - not from rounding
    each segment's length on its own. That was the second thing to go wrong here and it was invisible in the
    sound: a picture is a quarter of a million segments of about ten samples each, so rounding each one
    separately drifts by hundreds of samples over a frame, and the measurement that reads the picture back
    (which walks the same plan) ends up looking at the wrong samples. Pixels came back uncorrelated with what
    was sent. sstv_read uses the same arithmetic, so the two cannot drift apart.
    """
    np = _np()
    total = int(round(sum(ms for _, ms in plan) / 1000.0 * rate))
    out = np.zeros(max(total, 1), dtype=np.float32)
    at, phase, end = 0.0, 0.0, 0
    for hz, ms in plan:
        a0 = int(round(at))
        at += float(ms) / 1000.0 * rate
        a1 = min(int(round(at)), len(out))
        n = a1 - a0
        if n <= 0:
            continue
        t = np.arange(n) / float(rate)
        out[a0:a1] = amp * np.sin(2 * np.pi * float(hz) * t + phase)
        phase = (phase + 2 * np.pi * float(hz) * n / float(rate)) % (2 * np.pi)
        end = a1
    return out[:end]


def sstv_card(mode, text='SPECTRAL', bars=True):
    """The test card this sends: colour bars with text over them, at the mode's own size."""
    _, w, h, _, _, _, _, _ = SSTV_MODES[str(mode)]
    BARS = ((255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0),
            (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0))
    rows = [[(0, 0, 0)] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            rows[y][x] = BARS[(x * len(BARS)) // w] if bars else (0, 0, 0)
    glyphs = rows_for(str(text).upper()) if text else []
    if glyphs:
        gh, gw = len(glyphs), len(glyphs[0])
        sc = max(1, min((w - 4) // max(gw, 1), (h // 3) // max(gh, 1)))
        x0, y0 = (w - gw * sc) // 2, (h - gh * sc) // 2
        for gy in range(gh):
            for gx in range(gw):
                if not glyphs[gy][gx]:
                    continue
                for dy in range(gh and sc):
                    for dx in range(sc):
                        yy, xx = y0 + gy * sc + dy, x0 + gx * sc + dx
                        if 0 <= yy < h and 0 <= xx < w:
                            rows[yy][xx] = (255, 255, 255) if sum(rows[yy][xx]) < 384 else (0, 0, 0)
    return rows


def sstv_audio(mode, text='SPECTRAL', rate=AUDIO_RATE, pixels=None, bars=True, lines=None):
    if str(mode) not in SSTV_MODES:
        raise Refused('the modes are %s' % ', '.join(sorted(SSTV_MODES)))
    return plan_audio(sstv_plan(str(mode), pixels or sstv_card(str(mode), text, bars), lines), rate=rate)


def sstv_iq(mode, text='SPECTRAL', rate=None, dev_hz=3000.0, amp=0.9, pixels=None, bars=True):
    from . import txguard as txlib
    au = sstv_audio(mode, text, pixels=pixels, bars=bars)
    r = int(rate or FM_RATE)
    txlib.check_size(int(sstv_secs(mode) * r) + r, 'an SSTV picture at %d samples a second' % r)
    return txlib.fm_iq(au, AUDIO_RATE, rate=r, dev_hz=dev_hz, amp=amp)


def sstv_secs(mode):
    """How long a picture takes - worth showing, because Scottie DX is nearly five minutes."""
    code, w, h, sync_ms, scan_ms, gap_ms, order, scottie = SSTV_MODES[str(mode)]
    # Martin carries one separator before the first channel and one after each: four a line. Scottie carries
    # one before AND one after every channel: six.
    gaps = (2 * len(order)) if scottie else (len(order) + 1)
    per_line = sync_ms + len(order) * scan_ms + gaps * gap_ms
    return round((sum(ms for _, ms in sstv_vis(code)) + h * per_line) / 1000.0, 1)


def sstv_read(audio, mode, rate=AUDIO_RATE, lines=None):
    """Our own measurement: the picture back out of our own samples, for the check that runs on the kit.

    It knows where every segment is because it shares the segment list with the encoder, so this is not a
    receiver - it is the measurement that says the tones carry the picture. A real receiver has to find the
    sync for itself.

    `lines` limits it to (first, last) image lines, and only those samples are transformed. That is how the
    check runs on the kit: eight lines prove the tones carry the picture as well as 256 do, at a thirtieth of
    the work, and the whole-picture read stays in the cloud test where there is room for it. Lines outside
    the range come back black, so compare the same range.
    """
    np = _np()
    code, w, h, _, _, _, _, _ = SSTV_MODES[str(mode)]
    lo, hi = (0, h) if not lines else (max(0, int(lines[0])), min(h, int(lines[1])))
    segs = sstv_segments(mode, lines)
    # where in the samples those lines are, so the transform runs over them and nothing else
    at, first, last = 0.0, None, 0
    spans = []
    for hz, what, ms in segs:
        a0 = int(round(at))
        at += float(ms) / 1000.0 * rate
        a1 = int(round(at))
        keep = what is not None and lo <= what[0] < hi
        spans.append((a0, a1, what) if keep else (a0, a1, None))
        if keep:
            first = a0 if first is None else first
            last = a1
    if first is None:
        return [[(0, 0, 0)] * w for _ in range(h)]
    pad = int(0.01 * rate)
    s0, s1 = max(0, first - pad), min(len(audio), last + pad)
    a = np.asarray(audio[s0:s1], dtype=np.float64)
    inst = np.diff(np.unwrap(np.angle(_hilbert(a)))) * rate / (2 * np.pi)
    out = [[[0, 0, 0] for _ in range(w)] for _ in range(h)]
    for a0, a1, what in spans:
        if what is None:
            continue
        n = a1 - a0
        if n <= 0:
            continue
        b0, b1 = a0 - s0 + n // 4, a0 - s0 + max(1, 3 * n // 4)
        mid = inst[max(0, b0):min(len(inst), b1)]
        if len(mid):
            v = (float(np.median(mid)) - SSTV_BLACK) / (SSTV_WHITE - SSTV_BLACK) * 255.0
            out[what[0]][what[1]][what[2]] = int(max(0, min(255, round(v))))
    return [[tuple(p) for p in row] for row in out]


def _hilbert(a):
    """The analytic signal, so the instantaneous frequency can be measured without a quadrature receiver."""
    np = _np()
    n = len(a)
    f = np.fft.fft(a)
    h = np.zeros(n)
    if n % 2 == 0:
        h[0] = h[n // 2] = 1
        h[1:n // 2] = 2
    else:
        h[0] = 1
        h[1:(n + 1) // 2] = 2
    return np.fft.ifft(f * h)
