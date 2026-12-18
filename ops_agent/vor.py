"""
Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.

VOR bearing from the receiver's own AM sound, ported from Spectral's vorrx.

A VOR beacon (108 to 117.95 MHz, AM) carries two 30 Hz tones that a receiver compares:

  * the variable 30 Hz, the amplitude of the signal rising and falling as the station's pattern rotates, so its
    phase depends on where you are standing;
  * the reference 30 Hz, frequency modulation (plus or minus 480 Hz) of a 9960 Hz subcarrier, the same for
    everyone.

The angle between them is the radial: the magnetic bearing FROM the station TO the receiver.

What it needs: the receiver in AM with a wide filter (the subcarrier sits at 9960 Hz, so a filter narrower than
about 22 kHz removes the reference and no bearing can be worked out), and about a second of sound a reading.

Changes from Spectral: samples live in a numpy ring buffer instead of Python lists, and every per block constant
(the 30 Hz exponential, band masks, the analytic signal mask and the mix down to baseband) is worked out once per
block length, so a CM4 keeps up. Readings overlap: a one second window every quarter second by default, so the
needle moves four times as often without losing accuracy. The station's 1020 Hz Morse ident goes through our own
ops_agent.morse decoder. A true bearing is offered as well as the magnetic one when the magnetic variation is
known.

The sign and offset conventions are those of Spectral's synth and still want checking against a real recording.

Everything is pure logic on numpy arrays. Receive only: nothing here transmits.
"""
import collections
import math
import time

import numpy as np

from ops_agent import morse

RATE = 48000
BLOCK_SECS = 1.0              # 30 Hz needs about a second to measure a phase
HOP_SECS = 0.25               # a fresh reading this often, from overlapping windows
SUBCARRIER = 9960.0
DEVIATION = 480.0
SUB_HALFBAND = 1400.0         # the subcarrier plus its sidebands
TONE = 30.0
IDENT_TONE = 1020.0
MIN_VAR_DB = -60.0            # below this there is no 30 Hz variable worth a phase
MIN_REF_RATIO = 4.0           # the recovered reference must stand this far above the block's own noise
MIN_SUB_FRAC = 0.01           # subcarrier RMS against the whole block's, below this it has been filtered off
HIST = 30                     # bearings kept, for a steadiness reading
BAND_MHZ = (108.0, 117.95)    # the VOR band, for a hint on screen


class Refused(Exception):
    """Not enough signal, or not enough sound, to say anything. No bearing is invented."""


class _Plan:
    """Everything about one block length that does not change from block to block."""

    def __init__(self, n, rate):
        self.n, self.rate = n, float(rate)
        t = np.arange(n) / self.rate
        self.e30 = np.exp(-2j * math.pi * TONE * t)                    # single bin DFT at 30 Hz
        self.e30d = self.e30[:-1]                                       # the same for the differenced FM output
        f = np.fft.rfftfreq(n, 1.0 / self.rate)
        self.var_mask = (f >= 20.0) & (f <= 40.0)
        self.sub_mask = (f >= SUBCARRIER - SUB_HALFBAND) & (f <= SUBCARRIER + SUB_HALFBAND)
        self.mix = np.exp(-2j * math.pi * SUBCARRIER * t)               # subcarrier down to baseband


_PLANS = {}


def _plan(n, rate):
    key = (int(n), float(rate))
    p = _PLANS.get(key)
    if p is None:
        if len(_PLANS) > 8:
            _PLANS.clear()
        p = _PLANS[key] = _Plan(n, rate)
    return p


def _phase(x, e):
    c = np.dot(x, e) * 2.0 / max(1, len(x))
    return float(abs(c)), float(np.angle(c))


def bearing_from_audio(audio, rate=RATE):
    """The radial (degrees magnetic FROM the station) in one block of AM audio, with what it was measured from.

    Raises Refused when the signal does not support a bearing: a narrow filter that has cut the subcarrier, no
    30 Hz variable, or a reference too noisy to use.
    """
    x = np.asarray(audio, dtype=np.float64)
    if len(x) < int(rate * 0.5):
        raise Refused("not enough sound yet")
    n = len(x)
    p = _plan(n, rate)
    x = x - x.mean()
    rms = float(np.sqrt(np.mean(x * x)))
    X = np.fft.rfft(x)
    var = np.fft.irfft(np.where(p.var_mask, X, 0), n=n)
    var_amp, var_ph = _phase(var, p.e30)
    var_db = 20 * math.log10(max(var_amp, 1e-9))
    if var_db < MIN_VAR_DB:
        raise Refused("no 30 Hz variable tone: is the receiver in AM and on the station?")
    # The analytic subcarrier straight from the one real FFT: keep the positive band, doubled, then inverse.
    full = np.zeros(n, dtype=np.complex128)
    band = np.where(p.sub_mask, X, 0)
    full[:len(band)] = band
    if n % 2 == 0:
        full[n // 2] = 0
    analytic = np.fft.ifft(full) * 2.0
    sub_rms = float(np.sqrt(np.mean(analytic.real ** 2)))
    if sub_rms <= 0 or rms <= 0 or sub_rms / rms < MIN_SUB_FRAC:
        raise Refused("no 9960 Hz subcarrier: widen the receiver filter (the reference tone lives up there)")
    ph = np.unwrap(np.angle(analytic * p.mix))
    dev = np.diff(ph) * (rate / (2 * math.pi))
    ref_amp, ref_ph = _phase(dev, p.e30d)
    noise = float(np.std(dev))
    if ref_amp * MIN_REF_RATIO < noise:
        raise Refused("the 9960 Hz subcarrier is there but its 30 Hz reference is too noisy to use")
    radial = math.degrees(var_ph - ref_ph) % 360.0
    return {"radial": round(radial, 1), "var_db": round(var_db, 1), "ref_dev_hz": round(ref_amp, 1),
            "sub_frac": round(sub_rms / rms, 3), "to": round((radial + 180.0) % 360.0, 1),
            "secs": round(n / float(rate), 2)}


def true_bearing(magnetic_deg, variation_east_deg):
    """Magnetic to true: add the variation, east positive (west of Greenwich in the UK it is a small west value)."""
    if magnetic_deg is None or variation_east_deg is None:
        return None
    return round((float(magnetic_deg) + float(variation_east_deg)) % 360.0, 1)


def radial_point(lat, lon, bearing_true_deg, distance_km):
    """The point distance_km along a true bearing from (lat, lon), for drawing the radial line on the map."""
    r = 6371.0088
    d = float(distance_km) / r
    b = math.radians(float(bearing_true_deg))
    p1, l1 = math.radians(float(lat)), math.radians(float(lon))
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540.0) % 360.0 - 180.0


def _circ(hist):
    a = np.radians(np.asarray(hist, dtype=np.float64))
    return complex(float(np.cos(a).mean()), float(np.sin(a).mean()))


class Decoder:
    """Feed it the receiver's sound; read state() for the bearing, how steady it is and the station's ident."""

    def __init__(self, rate=RATE, block_secs=BLOCK_SECS, hop_secs=HOP_SECS, ident=True, variation_east=None,
                 clock=time.time):
        self.rate = int(rate)
        self.block = int(self.rate * float(block_secs))
        self.hop = max(1, min(self.block, int(self.rate * float(hop_secs))))
        self._ring = np.zeros(self.block, dtype=np.float64)
        self._fill = 0                    # valid samples in the ring, up to block
        self._since = 0                   # samples since the last reading
        self._odd = b""                   # a byte of a split 16-bit sample, held for the next packet
        self.variation_east = variation_east
        self.clock = clock
        self.last = None
        self.err = None
        self.hist = collections.deque(maxlen=HIST)
        self.blocks = 0
        self.t = clock()
        self.ident = morse.MorseDecoder(self.rate, tone_hz=IDENT_TONE) if ident else None

    def _samples(self, pcm):
        if isinstance(pcm, (bytes, bytearray, memoryview)):
            # A packet can split a sample; the odd byte is held for the next one (Spectral dropped it, which
            # put every later sample out of step).
            b = self._odd + bytes(pcm)
            cut = len(b) - (len(b) % 2)
            b, self._odd = b[:cut], b[cut:]
            return np.frombuffer(b, dtype="<i2").astype(np.float64) / 32768.0
        return np.asarray(pcm, dtype=np.float64).ravel()

    def _push(self, x):
        k = len(x)
        if k >= self.block:
            self._ring[:] = x[-self.block:]
        else:
            self._ring[:-k] = self._ring[k:]
            self._ring[-k:] = x
        self._fill = min(self.block, self._fill + k)

    def feed(self, pcm):
        """16-bit little endian mono bytes, or numbers already scaled to plus or minus 1."""
        x = self._samples(pcm)
        if self.ident is not None and len(x):
            self.ident.feed(x)
        i = 0
        while i < len(x):
            # Take only up to the next reading point, so overlapping windows land exactly every hop.
            need = self.hop - self._since if self._fill >= self.block else max(1, self.block - self._fill)
            take = x[i:i + need]
            self._push(take)
            i += len(take)
            self._since += len(take)
            if self._fill >= self.block and self._since >= self.hop:
                self._since = 0
                self._read()
        return self.last

    def _read(self):
        self.blocks += 1
        try:
            r = bearing_from_audio(self._ring, self.rate)
            self.last, self.err = r, None
            self.hist.append(r["radial"])
        except Refused as exc:
            self.err = str(exc)
        self.t = self.clock()

    def spread(self):
        """How much the last few readings disagree, in degrees (circular standard deviation)."""
        if len(self.hist) < 3:
            return None
        r = abs(_circ(self.hist))
        return round(math.degrees(math.sqrt(max(0.0, -2 * math.log(max(r, 1e-9))))), 1)

    def mean(self):
        if not self.hist:
            return None
        c = _circ(self.hist)
        return round(math.degrees(math.atan2(c.imag, c.real)) % 360.0, 1)

    def reset_history(self):
        self.hist.clear()

    def state(self):
        r = self.last or {}
        ident = self.ident.state() if self.ident is not None else {}
        return {"radial": r.get("radial"), "to": r.get("to"), "mean": self.mean(), "spread": self.spread(),
                "true": true_bearing(r.get("radial"), self.variation_east),
                "var_db": r.get("var_db"), "ref_dev_hz": r.get("ref_dev_hz"), "sub_frac": r.get("sub_frac"),
                "blocks": self.blocks, "readings": len(self.hist), "err": self.err,
                "block_secs": round(self.block / float(self.rate), 2),
                "hop_secs": round(self.hop / float(self.rate), 2), "t": round(self.t, 2),
                "ident": ident.get("text", "").strip() or None, "ident_signal": ident.get("signal")}


_MORSE = {v: k for k, v in morse.ITU.items()}


def ident_keying(text, wpm):
    """(key down, seconds) pairs for a callsign on the PARIS standard, for synth()."""
    dot = 1.2 / float(wpm)
    out = []
    for wi, word in enumerate(str(text).upper().split()):
        if wi:
            out.append((False, 7 * dot))
        for ci, ch in enumerate(word):
            if ch not in _MORSE:
                raise ValueError("no Morse for %r" % ch)
            if ci:
                out.append((False, 3 * dot))
            for ei, el in enumerate(_MORSE[ch]):
                if ei:
                    out.append((False, dot))
                out.append((True, dot if el == "." else 3 * dot))
    return out


def synth(radial_deg, secs=2.0, rate=RATE, var_depth=0.3, sub_depth=0.3, noise=0.0, ident=None, wpm=10,
          sub_hz=SUBCARRIER, ident_lead=0.6, seed=4):
    """VOR audio for a known radial, as an AM receiver would produce it, for testing the decoder.

    A bad ident raises ValueError rather than being silently dropped (Spectral swallowed it).
    """
    n = int(rate * float(secs))
    t = np.arange(n) / float(rate)
    phi = math.radians(float(radial_deg))
    audio = var_depth * np.cos(2 * math.pi * TONE * t + phi)
    ref_phase = (DEVIATION / TONE) * np.sin(2 * math.pi * TONE * t)
    audio = audio + sub_depth * np.cos(2 * math.pi * sub_hz * t + ref_phase)
    if ident:
        keying = ident_keying(ident, wpm)
        env = np.zeros(n)
        i = int(rate * float(ident_lead))
        while i < n:
            for on, s in keying:
                k = int(round(s * rate))
                if on and i < n:
                    env[i:min(n, i + k)] = 1.0
                i += k
            i += int(rate * 1.0)
        e = max(1, int(rate * 0.005))                 # soft keying edges, as a real keyer has
        w = np.hanning(2 * e)
        for j in np.flatnonzero(np.diff(env) > 0):
            env[j:j + e] = np.minimum(env[j:j + e], w[:e][:len(env[j:j + e])])
        for j in np.flatnonzero(np.diff(env) < 0):
            seg = env[max(0, j + 1 - e):j + 1]
            env[max(0, j + 1 - e):j + 1] = np.minimum(seg, w[e:][-len(seg):])
        audio = audio + 0.15 * env * np.cos(2 * math.pi * IDENT_TONE * t)
    if noise:
        audio = audio + np.random.default_rng(seed).normal(0, float(noise), n)
    return np.clip(audio, -1, 1)
