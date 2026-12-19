"""
Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.

RDS (Radio Data System) decoding from the WFM baseband, so the SDR tab can show the station name, the radio
text and the programme type of a broadcast FM station.

The input is the composite (MPX) signal straight out of the FM discriminator, before the 15 kHz audio low-pass,
at the WFM channel rate (240 kHz in our chain). RDS sits on a suppressed 57 kHz subcarrier: biphase coded,
differentially coded BPSK at 1187.5 bit/s. The chain here is

    57 kHz downmix -> two stage low-pass and decimation to about 24 kHz -> squaring carrier phase tracker
    -> biphase matched filter with clock recovery -> differential decode -> block sync on the offset words
    -> syndrome check with burst error correction -> group decoding (PI, PTY, PS, RadioText)

Everything is pure logic on numpy arrays, testable without a screen or a dongle. Receive only: nothing here
transmits.
"""
import time

import numpy as np
from scipy.signal import firwin, lfilter, lfilter_zi

SUBCARRIER_HZ = 57000.0
BIT_RATE = 1187.5
DEFAULT_MPX_RATE = 240000.0
TARGET_RATE = 24000.0

# Generator polynomial x^10 + x^8 + x^7 + x^5 + x^4 + x^3 + 1 and the offset words of IEC 62106.
POLY = 0x5B9
OFFSETS = {"A": 0x0FC, "B": 0x198, "C": 0x168, "C'": 0x350, "D": 0x1B4}
NEXT_BLOCK = {"A": "B", "B": "C", "C": "D", "C'": "D", "D": "A"}
BLOCK_INDEX = {"A": 0, "B": 1, "C": 2, "C'": 2, "D": 3}
BLOCK_NAMES = ("A", "B", "C", "D")
SYNC_WINDOW = 50                    # blocks in the sync quality window
SYNC_MAX_BAD = 35                   # more bad blocks than this in a window and sync is dropped
PI_CONFIRM = 2                      # a PI must be seen this many times running before it is believed
MAX_AF = 25                         # alternative frequencies kept (the most a 0A list can carry)
FRESH_S = 10.0                      # a station heard within this many seconds counts as fresh
MAX_BURST = 2                       # longest error burst we correct; longer ones risk wrong corrections

PTY_NAMES = (
    "None", "News", "Current affairs", "Information", "Sport", "Education", "Drama", "Culture",
    "Science", "Varied", "Pop music", "Rock music", "Easy listening", "Light classical",
    "Serious classical", "Other music", "Weather", "Finance", "Children's programmes", "Social affairs",
    "Religion", "Phone-in", "Travel", "Leisure", "Jazz music", "Country music", "National music",
    "Oldies music", "Folk music", "Documentary", "Alarm test", "Alarm",
)

# North American RBDS programme types (NRSC-4-B), used only with region="rbds".
PTY_NAMES_RBDS = (
    "None", "News", "Information", "Sports", "Talk", "Rock", "Classic rock", "Adult hits", "Soft rock",
    "Top 40", "Country", "Oldies", "Soft", "Nostalgia", "Jazz", "Classical", "Rhythm and blues", "Soft R&B",
    "Language", "Religious music", "Religious talk", "Personality", "Public", "College", "Spanish talk",
    "Spanish music", "Hip hop", "", "", "Weather", "Emergency test", "Emergency",
)

# The RDS character table from 0x80 to 0xFF (IEC 62106 annex E).
HIGH_CHARS = ("áàéèíìóòúùÑÇŞβ¡Ĳâäêëîïôöûüñçşğıĳªα©‰Ğěňőπ€£$←↑→↓º¹²³±İńűµ¿÷°¼½¾§"
              "ÁÀÉÈÍÌÓÒÚÙŘČŠŽÐĿÂÄÊËÎÏÔÖÛÜřčšžđŀÃÅÆŒŷÝÕØÞŊŔĆŚŹŦðãåæœŵýõøþŋŕćśźŧ ")


def checkword(data):
    """The 10 bit CRC of a 16 bit information word, before the offset word is added."""
    reg = (data & 0xFFFF) << 10
    for i in range(25, 9, -1):
        if reg & (1 << i):
            reg ^= POLY << (i - 10)
    return reg & 0x3FF


def syndrome(block):
    """Syndrome of a 26 bit block: equals the offset word when the block arrived intact."""
    return checkword(block >> 10) ^ (block & 0x3FF)


def _burst_table(max_burst=MAX_BURST):
    """Syndrome of every error burst up to max_burst bits long, mapped to its 26 bit error pattern."""
    table = {}
    for length in range(1, max_burst + 1):
        if length == 1:
            shapes = [1]
        else:
            inner = length - 2
            shapes = [(1 << (length - 1)) | (m << 1) | 1 for m in range(1 << inner)]
        for shape in shapes:
            for shift in range(0, 27 - length):
                e = shape << shift
                table.setdefault(syndrome(e), e)
    return table


BURSTS = _burst_table()


def correct_block(block, offset_name):
    """(16 bit data, corrected) for a block expected to carry offset_name, or (None, False) if beyond repair."""
    s = syndrome(block) ^ OFFSETS[offset_name]
    if s == 0:
        return block >> 10, False
    e = BURSTS.get(s)
    if e is None:
        return None, False
    return (block ^ e) >> 10, True


def rds_char(code):
    """A displayable character for an RDS character code. The basic set matches ASCII from 0x20 to 0x7D."""
    if 0x20 <= code <= 0x7D:
        return chr(code)
    if 0x80 <= code <= 0xFF:
        return HIGH_CHARS[code - 0x80]
    return " " if code in (0x00, 0x0D) else "?"


def call_sign(pi):
    """The call letters a North American station's PI code stands for (RBDS), or None."""
    if pi >> 8 == 0xAF:
        pi = (pi & 0xFF) << 8
    elif pi >> 12 == 0xA:
        pi = ((pi & 0x0F00) << 4) | (pi & 0xFF)
    if 0x1000 <= pi <= 0x54A7:
        n, first = pi - 0x1000, "K"
    elif 0x54A8 <= pi <= 0x994F:
        n, first = pi - 0x54A8, "W"
    else:
        return None
    return first + chr(65 + n // 676) + chr(65 + n % 676 // 26) + chr(65 + n % 26)


def mjd_date(mjd):
    """A Modified Julian Day as (year, month, day), by the formula in the RDS standard."""
    yp = int((mjd - 15078.2) / 365.25)
    mp = int((mjd - 14956.1 - int(yp * 365.25)) / 30.6001)
    day = mjd - 14956 - int(yp * 365.25) - int(mp * 30.6001)
    k = 1 if mp in (14, 15) else 0
    return 1900 + yp + k, mp - 1 - k * 12, day


class _FirDecimator:
    """Streaming FIR low-pass followed by keeping every factor-th sample, phase carried across calls."""

    def __init__(self, taps, factor):
        self.taps = np.asarray(taps, dtype=float)
        self.factor = int(factor)
        self.zi = None
        self.phase = 0

    def process(self, x):
        if self.zi is None:
            self.zi = lfilter_zi(self.taps, 1.0).astype(complex) * 0.0
        y, self.zi = lfilter(self.taps, 1.0, x, zi=self.zi)
        out = y[self.phase::self.factor]
        self.phase = (self.phase - len(x)) % self.factor
        return out


class RdsDemodulator:
    """MPX samples in, raw (differentially decoded) RDS data bits out. Keeps all state across calls."""

    def __init__(self, rate=DEFAULT_MPX_RATE):
        self.rate = float(rate)
        d1 = max(1, int(self.rate // (2 * TARGET_RATE)))
        r1 = self.rate / d1
        d2 = max(1, int(round(r1 / TARGET_RATE)))
        self.out_rate = r1 / d2
        self._stage1 = _FirDecimator(firwin(63, min(10000.0, 0.4 * r1), fs=self.rate), d1)
        self._stage2 = _FirDecimator(firwin(161, 2600.0, fs=r1), d2)
        self._n = 0                                   # input samples seen, for NCO phase continuity
        self._phase_prev = None                       # last doubled carrier angle, for unwrapping
        self._sq_tail = np.zeros(0, dtype=complex)
        self.tb = self.out_rate / BIT_RATE            # samples per bit at the decimated rate
        self._half = max(1, int(round(self.tb / 2)))
        self._buf = np.zeros(0)
        self._t = None                                # position of the next bit start in _buf
        self._last_raw = 0
        self.locked = False
        self.level = 0.0                              # mean matched filter magnitude, a rough signal level

    def _baseband(self, mpx):
        n = np.arange(len(mpx)) + self._n
        self._n += len(mpx)
        lo = np.exp(-2j * np.pi * SUBCARRIER_HZ * n / self.rate)
        return self._stage2.process(self._stage1.process(np.asarray(mpx, dtype=float) * lo))

    def _derotate(self, bb):
        """Remove the carrier phase: squaring strips the BPSK data, a 10 ms average smooths the doubled angle."""
        win = max(8, int(self.out_rate * 0.01))
        sq = np.concatenate([self._sq_tail, bb * bb])
        c = np.cumsum(np.concatenate([[0], sq]))
        ma = np.empty(len(bb), dtype=complex)
        off = len(self._sq_tail)
        for_idx = np.arange(len(bb)) + off
        lo = np.maximum(0, for_idx - win + 1)
        ma[:] = (c[for_idx + 1] - c[lo]) / (for_idx + 1 - lo)
        self._sq_tail = sq[-(win - 1):] if win > 1 else sq[:0]
        ang = np.angle(ma)
        if self._phase_prev is not None:
            ang = np.unwrap(np.concatenate([[self._phase_prev], ang]))[1:]
        else:
            ang = np.unwrap(ang)
        if len(ang):
            self._phase_prev = ang[-1]
        return np.real(bb * np.exp(-0.5j * ang))

    def _matched(self, r):
        """Biphase matched filter: first half bit minus second half bit, for every start index."""
        h = self._half
        c = np.concatenate([[0.0], np.cumsum(r)])
        n = len(r) - 2 * h + 1
        if n <= 0:
            return np.zeros(0)
        i = np.arange(n)
        return (c[i + h] - c[i]) - (c[i + 2 * h] - c[i + h])

    def feed(self, mpx):
        """Demodulate a block of MPX samples and return the new data bits as a list of 0 and 1."""
        if len(mpx) == 0:
            return []
        r = self._derotate(self._baseband(mpx))
        self._buf = np.concatenate([self._buf, r])
        y = self._matched(self._buf)
        tb = self.tb
        if self._t is None:
            if len(y) < tb * 64:
                return []
            best, best_score = 0.0, -1.0
            for k in range(int(tb * 4)):
                off = k / 4.0
                idx = np.round(off + np.arange(int((len(y) - tb - 1) / tb)) * tb).astype(int)
                score = float(np.mean(np.abs(y[idx])))
                if score > best_score:
                    best, best_score = off, score
            self._t = best
            self.locked = True
        bits = []
        d = max(1, int(round(tb / 8)))
        mags = []
        while self._t + d + 1 < len(y):
            i = int(round(self._t))
            v = y[i]
            mags.append(abs(v))
            raw = 1 if v > 0 else 0
            bits.append(raw ^ self._last_raw)
            self._last_raw = raw
            # Early and late gate: drift towards the side with the larger matched filter output.
            if i - d >= 0:
                err = abs(y[i + d]) - abs(y[i - d])
                norm = abs(v) + 1e-12
                self._t += 0.5 * d * float(np.clip(err / norm, -0.5, 0.5))
            self._t += tb
        if mags:
            self.level = 0.9 * self.level + 0.1 * float(np.mean(mags))
        keep_from = max(0, int(self._t) - 4 * self._half)
        self._buf = self._buf[keep_from:]
        self._t -= keep_from
        return bits


class RdsDecoder:
    """Data bits in, station details out: block sync, error correction and group decoding.

    The sync rules, PI confirmation, forgetting on a station change and the 4A, 10A, AF and DI decoding follow
    Spectral's rdslib. region is "eu" (RDS, the default for the UK and Europe) or "rbds" (North America), which
    picks the programme type names and whether a PI is read as American call letters.
    """

    def __init__(self, region="eu", clock=time.monotonic):
        self.region = "rbds" if str(region).lower() in ("rbds", "us", "na") else "eu"
        self._clock = clock
        self.reset()

    def reset(self):
        """Another station, or none: everything starts again. Call this when the receiver retunes."""
        self.pi = None
        self._pi_seen = None
        self._pi_count = 0
        self.groups = 0
        self.blocks_ok = 0
        self.blocks_corrected = 0
        self.blocks_bad = 0
        self.heard_at = None
        self._reg = 0
        self._nbits = 0
        self._synced = False
        self._blk = 0                                  # index (0 to 3) of the block just taken
        self._count = 0
        self._cands = []                               # unsynchronised: (bit number, block index) of whole blocks
        self._recent = []                              # the last SYNC_WINDOW blocks while in sync: True = good
        self._group = [None] * 4
        self._group_c_prime = False
        self.forget()

    def forget(self):
        """Drop what the station said, keeping the sync: used when the confirmed PI changes."""
        self.pty = None
        self.tp = False
        self.ta = False
        self.music = None
        self.ps_chars = [" "] * 8
        self.ps_seen = set()
        self.rt_chars = [" "] * 64
        self.rt_seen = set()
        self.rt_ab = None
        self.rt_len = 64
        self.ptyn_chars = [" "] * 8
        self.ptyn_seen = set()
        self.ptyn_ab = None
        self.af = set()                                # alternative frequencies, in 100 kHz units
        self.clock_time = None
        self.di = 0

    @property
    def synced(self):
        return self._synced

    @property
    def ps(self):
        """Programme Service name, 8 characters; trailing spaces trimmed."""
        return "".join(self.ps_chars).rstrip() if self.ps_seen else ""

    @property
    def ps_complete(self):
        return len(self.ps_seen) == 4

    @property
    def radiotext(self):
        return "".join(self.rt_chars[:self.rt_len]).rstrip() if self.rt_seen else ""

    @property
    def ptyn(self):
        """Programme type name (group 10A), shown only once both halves have arrived."""
        return "".join(self.ptyn_chars).strip() if len(self.ptyn_seen) == 2 else ""

    @property
    def pty_name(self):
        table = PTY_NAMES_RBDS if self.region == "rbds" else PTY_NAMES
        return table[self.pty] if self.pty is not None else ""

    @property
    def quality(self):
        """Percentage of good blocks in the current sync window, or None when not synced."""
        if not self._synced or not self._recent:
            return None
        return round(100.0 * self._recent.count(True) / len(self._recent))

    def state(self):
        """A plain dict for the app: what to show in the SDR tab on WFM."""
        total = self.blocks_ok + self.blocks_bad
        fresh = self.heard_at is not None and self._clock() - self.heard_at < FRESH_S
        return {
            "synced": self._synced, "pi": f"{self.pi:04X}" if self.pi is not None else "",
            "call": call_sign(self.pi) if (self.region == "rbds" and self.pi is not None) else None,
            "ps": self.ps, "ps_complete": self.ps_complete, "ps_full": self.ps_complete,
            "radiotext": self.radiotext,
            "pty": self.pty, "pty_name": self.pty_name, "ptyn": self.ptyn, "tp": self.tp, "ta": self.ta,
            "music": self.music, "stereo": bool(self.di & 1) if self.ps_complete else None,
            "af": [f"{x / 10.0:.1f}" for x in sorted(self.af)][:MAX_AF], "clock_time": self.clock_time,
            "groups": self.groups, "block_error_rate": (self.blocks_bad / total) if total else 0.0,
            "quality": self.quality, "fresh": fresh, "region": self.region,
        }

    def push_bits(self, bits):
        for b in bits:
            self.push_bit(b)

    def push_bit(self, bit):
        self._reg = ((self._reg << 1) | (bit & 1)) & 0x3FFFFFF
        self._nbits += 1
        if not self._synced:
            self._hunt()
            return
        self._count += 1
        if self._count < 26:
            return
        self._count = 0
        self._blk = (self._blk + 1) % 4
        names = ("C", "C'") if self._blk == 2 else (BLOCK_NAMES[self._blk],)
        prev_good = bool(self._recent) and self._recent[-1]
        data, fixed, name = None, False, names[0]
        for n in names:
            if syndrome(self._reg) == OFFSETS[n]:
                data, name = self._reg >> 10, n
                break
        if data is None and prev_good:
            # Only put a block right after a good one: straight after a bad block, noise would "correct" into
            # plausible looking but wrong data.
            for n in names:
                d, f = correct_block(self._reg, n)
                if d is not None:
                    data, fixed, name = d, f, n
                    break
        self._take(name, data, fixed)

    def _hunt(self):
        """Look for two whole blocks a whole number of blocks apart, in the right order, within 6 blocks."""
        if self._nbits < 26:
            return
        s = syndrome(self._reg)
        name = next((n for n, off in OFFSETS.items() if off == s), None)
        if name is None:
            return
        blk = BLOCK_INDEX[name]
        for n, k in self._cands:
            d = self._nbits - n
            if d % 26 == 0 and 0 < d // 26 <= 6 and (k + d // 26) % 4 == blk:
                self._synced = True
                self._count = 0
                self._recent = []
                self._group = [None] * 4
                self._group_c_prime = False
                self._blk = blk
                self._take(name, self._reg >> 10, False)
                return
        self._cands = [(n, k) for n, k in self._cands if self._nbits - n <= 6 * 26] + [(self._nbits, blk)]

    def _take(self, name, data, fixed):
        idx = BLOCK_INDEX[name]
        ok = data is not None
        self._recent.append(ok)
        if ok:
            self.blocks_ok += 1
            self.blocks_corrected += int(fixed)
        else:
            self.blocks_bad += 1
        if len(self._recent) >= SYNC_WINDOW:
            if self._recent.count(False) > SYNC_MAX_BAD:
                self._synced = False                   # lost: hunt for the blocks again
                self._cands = []
                self._nbits = 0
            self._recent = []
        if idx == 0:
            self._group = [None] * 4
            self._group_c_prime = False
        self._group[idx] = data
        if name == "C'":
            self._group_c_prime = True
        if idx == 0 and ok and not fixed:
            self._confirm_pi(data)
        if idx == 3:
            self._decode_group(self._group, self._group_c_prime)

    def _confirm_pi(self, pi):
        """A PI counts once seen twice running; a new confirmed PI is a new station, so forget the old one."""
        if pi == self._pi_seen:
            self._pi_count += 1
        else:
            self._pi_seen, self._pi_count = pi, 1
        if self._pi_count >= PI_CONFIRM and pi != self.pi:
            if self.pi is not None:
                self.forget()
            self.pi = pi

    def _decode_group(self, g, c_prime):
        a, b, c, d = g
        if b is None or self.pi is None:
            return
        version_b = bool(b & 0x800)
        # Reject groups from another station (or misread): block A, or C' in a version B group, must be the PI.
        if a is not None and a != self.pi:
            return
        if version_b and c is not None and c != self.pi:
            return
        self.groups += 1
        self.heard_at = self._clock()
        gtype = (b >> 12) & 0xF
        self.tp = bool(b & 0x400)
        self.pty = (b >> 5) & 0x1F
        if gtype == 0:
            self.ta = bool(b & 0x10)
            self.music = bool(b & 0x8)
            seg = b & 0x3
            if b & 0x4:
                self.di |= 1 << (3 - seg)
            else:
                self.di &= ~(1 << (3 - seg))
            if d is not None:
                self.ps_chars[2 * seg] = rds_char(d >> 8)
                self.ps_chars[2 * seg + 1] = rds_char(d & 0xFF)
                self.ps_seen.add(seg)
            if not version_b and c is not None:
                for code in (c >> 8, c & 0xFF):
                    if 1 <= code <= 204 and len(self.af) < MAX_AF:
                        self.af.add(875 + code)
        elif gtype == 2:
            ab = bool(b & 0x10)
            if ab != self.rt_ab:                       # the A/B flag changed: a new text
                self.rt_chars = [" "] * 64
                self.rt_seen = set()
                self.rt_len = 64
                self.rt_ab = ab
            seg = b & 0xF
            if version_b:
                codes = [d >> 8, d & 0xFF] if d is not None else None
            else:
                codes = [c >> 8, c & 0xFF, d >> 8, d & 0xFF] if (c is not None and d is not None) else None
            if codes is not None:
                at = seg * len(codes)
                for i, code in enumerate(codes):
                    if code == 0x0D:                   # the end of a text shorter than the room for it
                        self.rt_len = min(self.rt_len, at + i)
                        break
                    if at + i < 64:
                        self.rt_chars[at + i] = rds_char(code)
                self.rt_seen.add(seg)
        elif gtype == 4 and not version_b and c is not None and d is not None:
            mjd = ((b & 3) << 15) | (c >> 1)
            hour, minute = ((c & 1) << 4) | (d >> 12), (d >> 6) & 0x3F
            off = (d & 0x1F) * (-30 if d & 0x20 else 30)
            if mjd > 15079 and hour < 24 and minute < 60:
                local = hour * 60 + minute + off
                y, m, dd = mjd_date(mjd + local // 1440)
                t = local % 1440
                self.clock_time = f"{y:04d}-{m:02d}-{dd:02d} {t // 60:02d}:{t % 60:02d}"
        elif gtype == 10 and not version_b and c is not None and d is not None:
            ab = bool(b & 0x10)
            if ab != self.ptyn_ab:
                self.ptyn_chars = [" "] * 8
                self.ptyn_seen = set()
                self.ptyn_ab = ab
            seg = b & 1
            for i, code in enumerate((c >> 8, c & 0xFF, d >> 8, d & 0xFF)):
                self.ptyn_chars[4 * seg + i] = rds_char(code)
            self.ptyn_seen.add(seg)


class RdsReceiver:
    """The whole chain in one object: feed MPX blocks, read state(). Call reset() when the receiver retunes."""

    def __init__(self, rate=DEFAULT_MPX_RATE, region="eu"):
        self.rate = rate
        self.demod = RdsDemodulator(rate)
        self.decoder = RdsDecoder(region)

    def reset(self):
        self.demod = RdsDemodulator(self.rate)
        self.decoder.reset()

    def feed(self, mpx):
        self.decoder.push_bits(self.demod.feed(mpx))
        return self.decoder.state()

    def state(self):
        return self.decoder.state()
