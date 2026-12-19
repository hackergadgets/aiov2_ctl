# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""rdstx: the RDS group encoder for transmit, plus the FM multiplex that carries it, for the bench.

WHAT THIS IS FOR. A tiny unlicensed FM transmitter (the kind sold to play a phone through a car radio) may carry
RDS: the station name and RadioText a car's display shows. This module builds the RDS groups (0A for the name, 2A
for the text, 4A for the time), turns them into the 57 kHz subcarrier's amplitude, and frequency modulates the FM
multiplex onto an 88-108 MHz carrier, for a client's own bench or a demonstration.

WHERE THE GROUP ENCODING COMES FROM. The decode side already lives in ops_agent/rds.py: the generator polynomial,
the offset words, the 10-bit checkword, the RDS character table and the programme-type names. This module IMPORTS
them from there rather than keeping a second copy, so the transmitter and the receiver agree bit for bit. What is
added here is the encode direction: text_bytes (characters to the RDS set), groups_for (a cycle of 0A/2A(/4A)
groups), and group_bits / group_bytes (each 16-bit word with its checkword and offset word, 26 bits a block). This
is ported from Stephen Paul's rdslib.py in Spectral.

THE BAND. 88-108 MHz is otherwise refused by this kit's transmit guard, on purpose, so a mistyped frequency cannot
land in the aviation band just above it. This module has its own check (check_fm_band) and txguard.send is told to
use it for THIS send only: the FM band opens for RDS, not for the generic tone/OOK paths. Nothing adjacent opens.

THE POWER CEILING, SAID HONESTLY. 47 CFR 15.239 (and the UK equivalent) permit unlicensed operation in 88-108 MHz
only at a very low field strength. Field strength depends on the antenna and the transmitter's output, and the
LimeSDR Micro's output is NOT calibrated, so this module CANNOT guarantee the limit in software and does not
pretend to. What it does: a hard gain ceiling far below txguard's general one (MAX_GAIN_DB here is 10, txguard's
is 40), a default of the bottom of the range, and the rule on the screen with the plain statement that staying
within it is the operator's responsibility (a dummy load or a very short antenna on a bench, and a field-strength
meter if it matters).

Nothing is transmitted: there is no transmit-capable radio on this kit until the LimeSDR Micro is fitted, and
every rail still runs through ops_agent/txguard.send (the lock, the time and byte caps, the audit log, the
refuse-before-radio check, the dry run, and the single-target gate). A real send refuses and says so.
"""
import numpy as np

from . import rds
from . import txguard

Refused = txguard.Refused

FM_LO, FM_HI = 88.0, 108.0            # the FM broadcast band; this module only, not the shared band guard
CARRIER_LO, CARRIER_HI = 88.1, 107.9  # the first and last carriers: a channel in from each edge (see check_fm_band)
RATE = 400000                         # the SDR rate: above Carson's ~270 kHz for 75 kHz dev + a 59 kHz multiplex
PILOT_HZ = 19000.0
RDS_HZ = 57000.0                      # three times the pilot, phase-locked
MAX_DEV = 75000.0                     # FM broadcast peak deviation
PILOT_DEV = 6750.0                    # 9% injection, the broadcast norm
RDS_DEV = 2000.0                      # 2.7% injection (the RDS standard allows 1.0-7.5 kHz; 2 kHz is typical)
TONE_DEV = 15000.0                    # a mono test tone, when one is asked for: modest, well inside what is left
MAX_GAIN_DB = 10                      # far below txguard's 40: see the power note above
DEFAULT_SECS = 6.0                    # a bench burst; a real station repeats. Capped by txguard's HARD_MAX_SECS
MAX_SECS = min(20.0, txguard.HARD_MAX_SECS)
SYMRATE = 2375.0                      # the half-bit (biphase) symbol rate: twice the bit rate

# the RDS encode constants, read from the decode side so the two agree bit for bit
BITRATE = rds.BIT_RATE
POLY = rds.POLY
HIGH = rds.HIGH_CHARS
PTY = rds.PTY_NAMES_RBDS
OFFSET = (rds.OFFSETS['A'], rds.OFFSETS['B'], rds.OFFSETS['C'], rds.OFFSETS['D'])
OFFSET_CP = rds.OFFSETS["C'"]

# 47 CFR 15.239, for the screen.
RULE = ('47 CFR 15.239: unlicensed FM (88-108 MHz) may put at most 250 microvolts per metre at 3 metres. '
        'The field strength depends on the antenna and the radio\'s output, and the Lime\'s output is not '
        'calibrated, so this cannot be guaranteed here. Keep within it yourself (a dummy load or a tiny '
        'antenna on a bench; a field-strength meter if it matters). The gain is capped at %d dB.' % MAX_GAIN_DB)


def check_fm_band(mhz):
    """The requested frequency if it is in the FM broadcast band, else Refused. Returns the float, as check_band."""
    try:
        mhz = float(mhz)
    except (TypeError, ValueError):
        raise Refused('that is not a frequency')
    # The CARRIER has to sit a channel in from each edge: this signal is about 270 kHz wide, so a carrier on
    # exactly 108.0 would reach 108.13, into the aviation band this check exists to keep clear. Broadcast
    # channels run 88.1 to 107.9 for the same reason.
    if not CARRIER_LO - 1e-9 <= mhz <= CARRIER_HI + 1e-9:
        raise Refused('%.2f MHz is not an FM broadcast channel. RDS transmits on %.1f to %.1f MHz only (the 88-108 '
                      'MHz band of 47 CFR 15.239, a channel in from each edge); this is the one band this kit '
                      'transmits in outside the ISM centres and the amateur allocations, and it opens for RDS '
                      'alone.' % (mhz, CARRIER_LO, CARRIER_HI))
    return mhz


def check_gain(db):
    """The RDS gain ceiling (10 dB), lower than txguard's. The default (None/'') is the bottom of the range."""
    if db in (None, '', 'default'):
        return 0
    try:
        db = float(db)
    except (TypeError, ValueError):
        raise Refused('that is not a gain in dB')
    if not 0 <= db <= MAX_GAIN_DB:
        raise Refused('for RDS the gain is 0 to %d dB (well below the general ceiling, for the power limit)' % MAX_GAIN_DB)
    return db


def check_secs(secs):
    try:
        secs = float(secs)
    except (TypeError, ValueError):
        raise Refused('that is not a length of time')
    if not secs > 0:                     # also catches NaN, which is neither above nor below zero
        raise Refused('a run needs a positive length')
    return min(MAX_SECS, secs)


def text_bytes(s):
    """A string as RDS character codes: ASCII 0x20-0x7E as themselves, the IEC 62106 high set mapped, anything
    outside both becomes a space. The encoder keeps only what it can send."""
    out = []
    for ch in str(s or ''):
        o = ord(ch)
        if 0x20 <= o <= 0x7E:
            out.append(o)
        elif ch in HIGH:
            out.append(0x80 + HIGH.index(ch))
        else:
            out.append(0x20)
    return out


def groups_for(pi, ps, rt, pty=0, tp=False, ct=None, version_b=False, ab=0):
    """A cycle of groups (four 16-bit words each) for a made-up station: the name (0A/0B) and the text (2A/2B)
    interleaved, then the time (4A). Ported from Spectral's rdslib.groups_for."""
    ps = text_bytes((str(ps) + ' ' * 8)[:8])
    rtb = text_bytes(str(rt)[:64])
    if len(rtb) < 64:
        rtb.append(0x0D)
    per = 2 if version_b else 4
    while len(rtb) % per:
        rtb.append(0x20)
    nrt = len(rtb) // per
    head = lambda typ: (typ << 12) | (int(version_b) << 11) | (int(tp) << 10) | (pty << 5)
    out = []
    for i in range(max(4, nrt)):
        seg = i % 4
        c0 = pi if version_b else (0xE0 << 8 | 0xCD)       # 0A: "no other frequencies" with a filler
        out.append((pi, head(0) | 1 << 3 | seg, c0, ps[2 * seg] << 8 | ps[2 * seg + 1]))
        if i < nrt:
            ch = rtb[per * i:per * i + per]
            if version_b:
                out.append((pi, head(2) | ab << 4 | i, pi, ch[0] << 8 | ch[1]))
            else:
                out.append((pi, head(2) | ab << 4 | i, ch[0] << 8 | ch[1], ch[2] << 8 | ch[3]))
    if ct is not None and not version_b:                    # (mjd, hour, minute, offset in half hours)
        mjd, hour, minute, off = ct
        out.append((pi, head(4) | mjd >> 15, (mjd & 0x7FFF) << 1 | hour >> 4,
                    (hour & 0xF) << 12 | minute << 6 | (0x20 if off < 0 else 0) | abs(off)))
    return out


def block_words(groups):
    """Every group's four blocks as whole 26-bit words: the 16-bit information word, its 10-bit checkword and the
    block's offset word XORed in. The offset for block 3 of a version-B group is C', not C."""
    out = []
    for g in groups:
        version_b = g[1] >> 11 & 1
        row = []
        for k, w in enumerate(g):
            off = OFFSET_CP if (k == 2 and version_b) else OFFSET[k]
            row.append((w & 0xFFFF) << 10 | (rds.checkword(w) ^ off))
        out.append(tuple(row))
    return out


def group_bits(groups):
    """The groups as a flat list of bits: each 26-bit block, most significant bit first."""
    bits = []
    for row in block_words(groups):
        for word in row:
            bits.extend((word >> (25 - i)) & 1 for i in range(26))
    return bits


def group_bytes(groups):
    """The groups packed into bytes, most significant bit first. A group is 104 bits (four 26-bit blocks), so each
    group is 13 whole bytes and the whole cycle packs without padding."""
    bits = group_bits(groups)
    out = bytearray()
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i:i + 8]:
            byte = (byte << 1) | b
        if len(bits) - i < 8:
            byte <<= 8 - (len(bits) - i)
        out.append(byte)
    return bytes(out)


def groups(pi, ps, rt, pty=0, tp=False, ct=None):
    """The station's groups, with the fields checked. pi is 16 bits; ps up to 8 chars; rt up to 64."""
    try:
        pi = int(pi)
    except (TypeError, ValueError):
        raise Refused('the PI code is a 16-bit number (hex like 0x1234; a call sign is not converted here)')
    if not 0 <= pi <= 0xFFFF:
        raise Refused('the PI code is 16 bits: 0 to 0xFFFF')
    try:
        pty = int(pty)
    except (TypeError, ValueError):
        raise Refused('the programme type is 0 to 31')
    if not 0 <= pty <= 31:
        raise Refused('the programme type is 0 to 31')
    ps = str(ps or '')[:8]
    rt = str(rt or '')[:64]
    if not ps.strip():
        raise Refused('give the station a name (up to 8 characters)')
    return groups_for(pi, ps, rt, pty=pty, tp=bool(tp), ct=ct)


def baseband(gs, rate, start=0):
    """One cycle of the station's data as the 57 kHz carrier's amplitude, at `rate` samples a second (so it
    repeats without a seam): differential code, biphase, root-raised-cosine shaping, as the RDS standard's
    transmitter. Peak amplitude 1. Ported from Spectral's rdslib.baseband."""
    bits = group_bits(gs)
    enc, e = [], start
    for b in bits:
        e ^= b
        enc.append(e)
    if e != start:                                  # the code would not meet itself at the seam: send it twice
        for b in bits:
            e ^= b
            enc.append(e)
    n = len(enc)
    g = 16                                          # samples per half-bit while shaping (38 kHz)
    imp = np.zeros(n * 2 * g)
    v = np.array(enc, dtype=float) * 2 - 1
    imp[0::2 * g] = v
    imp[g::2 * g] = -v
    fs = SYMRATE * g
    spec = np.fft.rfft(imp)
    f = np.arange(len(spec)) * fs / len(imp)
    h = np.where(f <= SYMRATE, np.cos(np.pi * f / (2 * SYMRATE)), 0.0)
    m = int(round(len(imp) * rate / fs))
    out = np.fft.irfft(spec * h, n=m) * (m / len(imp))
    return (out / np.max(np.abs(out))).astype(np.float32)


def mpx(gs, secs=DEFAULT_SECS, rate=RATE, tone_hz=None):
    """The FM multiplex as an instantaneous-frequency array in Hz: pilot + 57 kHz RDS (+ an optional mono tone).

    The RDS envelope is baseband()'s own (biphase, differential, RRC). It is tiled to the length asked for; the
    pilot and the 57 kHz carrier are generated continuously across the whole length and the carrier is exactly
    three times the pilot's phase, so it is phase-locked. The array's values are deviations in Hz; the peak is
    checked against the 75 kHz broadcast limit before it is returned.
    """
    secs = check_secs(secs)
    n = int(round(secs * rate))
    txguard.check_size(n, 'the RDS multiplex')
    env1 = baseband(gs, rate)                              # one cycle of the 57 kHz envelope, peak 1
    if env1.size == 0:
        raise Refused('the station has no data to send')
    reps = int(np.ceil(n / env1.size))
    env = np.tile(env1, reps)[:n].astype(np.float64)
    t = np.arange(n, dtype=np.float64) / rate
    phase_p = 2 * np.pi * PILOT_HZ * t
    f = PILOT_DEV * np.cos(phase_p) + RDS_DEV * env * np.cos(3 * phase_p)
    if tone_hz:
        f = f + TONE_DEV * np.sin(2 * np.pi * float(tone_hz) * t)
    peak = float(np.max(np.abs(f)))
    if peak > MAX_DEV:
        raise Refused('the multiplex would deviate %.0f kHz, over the %.0f kHz broadcast limit'
                      % (peak / 1e3, MAX_DEV / 1e3))
    return f


def iq(gs, secs=DEFAULT_SECS, rate=RATE, tone_hz=None, amp=0.9):
    """The FM station as complex samples at `rate`: the multiplex, frequency-modulated. The carrier is the radio's
    own centre, so this is the baseband FM signal."""
    f = mpx(gs, secs=secs, rate=rate, tone_hz=tone_hz)
    phase = np.cumsum(2 * np.pi * f / rate)
    return (amp * np.exp(1j * phase)).astype(np.complex64)


def plan(pi, ps, rt, pty=0, tp=False, mhz=98.1, tone_hz=None, secs=DEFAULT_SECS):
    """The sums and the station, for the screen. Builds nothing and sends nothing."""
    mhz = check_fm_band(mhz)
    gs = groups(pi, ps, rt, pty=pty, tp=tp)
    secs = check_secs(secs)
    cycle = len(gs) * 104 / BITRATE
    words = ('A made-up station on %.2f MHz: PI %04X, name %r, %d group%s a cycle (%.1f s), repeated for %.0f s. '
             'Pilot %.1f kHz at %.1f%% and RDS at 57 kHz at %.1f%% injection.%s'
             % (mhz, int(pi), str(ps).strip(), len(gs), '' if len(gs) == 1 else 's', cycle, secs,
                PILOT_HZ / 1e3, 100 * PILOT_DEV / MAX_DEV, 100 * RDS_DEV / MAX_DEV,
                ' A test tone is mixed in.' if tone_hz else ' No audio (a silent carrier with RDS).'))
    return {'mhz': mhz, 'pi': int(pi), 'ps': str(ps).strip(), 'rt': rt, 'pty': int(pty), 'tp': bool(tp),
            'ptyn': PTY[int(pty)] if 0 <= int(pty) < len(PTY) else '', 'groups': len(gs),
            'cycle_s': round(cycle, 2), 'secs': secs, 'rate': RATE, 'tone_hz': tone_hz,
            'pilot_pct': round(100 * PILOT_DEV / MAX_DEV, 1), 'rds_pct': round(100 * RDS_DEV / MAX_DEV, 1),
            'max_gain_db': MAX_GAIN_DB, 'rule': RULE, 'words': words}


def send(pi, ps, rt, pty=0, tp=False, mhz=98.1, tone_hz=None, secs=DEFAULT_SECS, gain=None, dry_run=False):
    """Put the station on the air (or a dry run). Every txguard rail applies; the band gate is this module's own
    (check_fm_band), so only RDS reaches the FM band.

    An RDS station is a BROADCAST: it addresses every receiver in range, not one named recipient, so it is sent
    through txguard's one audited broadcast exception (allow_broadcast=True) rather than disguised as a single
    target. That exception is deliberately narrow: txguard refuses a broadcast outright on any amateur frequency,
    and check_fm_band keeps this to the 88-108 MHz FM band, so the only broadcast this kit will emit is an FM
    RDS station on the FM band. The audited target is the station's own PI identity (RDSxxxx), which is what a
    report needs to say which station it was; the broadcast nature is recorded by the kind ('rds') and the
    explicit exception, not hidden behind a target that merely happens to pass the single-target test. ham is
    left to txguard, which derives it from the real frequency (the FM band is not amateur, so no callsign). There
    is no transmit-capable radio yet, so a real send refuses and says so."""
    mhz = check_fm_band(mhz)
    gain = check_gain(gain)
    gs = groups(pi, ps, rt, pty=pty, tp=tp)
    samples = iq(gs, secs=secs, tone_hz=tone_hz)
    detail = 'RDS %04X %r pty %d %.2f MHz%s' % (int(pi), str(ps).strip(), int(pty), mhz, ' + tone' if tone_hz else '')
    return txguard.send(samples, mhz, rate=RATE, gain=gain, kind='rds', detail=detail, dry_run=dry_run,
                        target='RDS%04X' % int(pi), band_ok=check_fm_band, allow_broadcast=True)
