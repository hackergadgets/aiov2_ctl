"""
Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.

Morse (CW) decoding from demodulated audio, for the SDR tab on USB, LSB and CW.

The chain is

    tone finder (FFT peak) -> mix the tone to zero and low-pass -> envelope at 1 kHz
    -> adaptive threshold (a fast peak follower and a slow noise floor, with hysteresis)
    -> key down and key up durations -> timing classification against a tracked dot length
    -> the ITU alphabet

The dot length is the 20th percentile of the last 18 marks and gaps, so a hand key that speeds up or slows down
keeps decoding; the first runs are held until both short and long elements have been heard. Speed is reported in
words per minute on the PARIS standard (dot = 1.2 / wpm s).

From Spectral's cwrx: nothing is decoded unless the note stands at least 16 dB above the median of the spectrum
(noise alone tops out about 10 to 12 dB by chance), so noise does not turn into letters; the spectrum is looked at
every 0.2 s of audio and a note that moves more than 25 Hz is locked onto afresh; clicks shorter than a quarter of
a dot are dropped, a short break inside a mark is joined up, and silences longer than 10 dots stay out of the
speed estimate. An unknown pattern prints "*", never a guess.

Everything is pure logic on numpy arrays, testable without a screen or a dongle. Receive only: nothing here
transmits.
"""
import collections

import numpy as np

ENV_RATE = 1000.0                  # envelope samples a second
TONE_RANGE = (250.0, 2500.0)       # where a CW note is searched for, Hz
MIN_MARK_S = 0.008                 # shorter marks are clicks, not elements
DEFAULT_WPM = 20.0
MIN_WPM, MAX_WPM = 5.0, 60.0
LEARN_MARKS = 6                    # marks held back to learn the speed before the first character
MIN_SNR = 4.0                      # peak over noise floor needed before anything counts as key down
MIN_SNR_DB = 16.0                  # note over the spectrum median before anything is decoded at all
LOOK_S = 0.2                       # how often the spectrum is looked at, in audio time
FFT_S = 0.17                       # spectrum window: long enough to hold some key down at any speed
TONE_MOVED = 25.0                  # a note this far from the one measured is a new note, not drift
TONE_DRIFT = 3.0                   # smaller moves than this are not followed
SNR_HOLD_S = 5.0                   # once a note stands out, keep decoding this long
DARK_CLEAR_S = 1.0                 # this long after the hold with no note: drop the half made character
QUIET_S = 3.0                      # this long key up: close off whatever is held
DESPIKE = 0.45                     # a mark shorter than this many dots does not move the dot estimate
BLIP = 0.25                        # and shorter than this is a click, not an element
PRIME_RUNS = 4                     # runs needed before the dot is estimated
RUN_MEMORY = 18                    # recent runs the dot estimate is taken from
RUN_PCTL = 0.2                     # the dot is this percentile of them
TRUST_RATIO = 2.5                  # believed once the recent runs span this ratio
TRUST_RUNS = 24                    # or after this many runs, whatever they show
LONG_GAP = 10.0                    # a silence longer than this many dots is not part of the rhythm

ITU = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F", "--.": "G", "....": "H",
    "..": "I", ".---": "J", "-.-": "K", ".-..": "L", "--": "M", "-.": "N", "---": "O", ".--.": "P",
    "--.-": "Q", ".-.": "R", "...": "S", "-": "T", "..-": "U", "...-": "V", ".--": "W", "-..-": "X",
    "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4", ".....": "5", "-....": "6",
    "--...": "7", "---..": "8", "----.": "9",
    ".-.-.-": ".", "--..--": ",", "..--..": "?", ".----.": "'", "-.-.--": "!", "-..-.": "/",
    "-.--.": "(", "-.--.-": ")", ".-...": "&", "---...": ":", "-.-.-.": ";", "-...-": "=",
    ".-.-.": "+", "-....-": "-", "..--.-": "_", ".-..-.": '"', "...-..-": "$", ".--.-.": "@",
    # Prosigns sent as one character. AR and BT are the same as "+" and "=", so they print as those.
    "...-.-": "<SK>", "-.-.-": "<KA>", "........": "<ERR>",
}
UNKNOWN = "*"


def wpm_from_dot(dot_s):
    return 1.2 / dot_s


def tone_snr(audio, rate, lo=TONE_RANGE[0], hi=TONE_RANGE[1], at=None):
    """(frequency, dB over the spectrum median) of the strongest note between lo and hi Hz, or of the bin
    nearest at when the tone is fixed. (None, 0.0) when there is too little audio."""
    x = np.asarray(audio, dtype=float)
    if len(x) < 256:
        return None, 0.0
    x = x - x.mean()
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    f = np.fft.rfftfreq(len(x), 1.0 / rate)
    band = (f >= lo) & (f <= hi)
    if not band.any():
        return None, 0.0
    sb, fb = spec[band], f[band]
    k = int(np.abs(fb - at).argmin()) if at else int(np.argmax(sb))
    med = float(np.median(spec)) or 1e-12
    return float(fb[k]), 20.0 * np.log10(max(float(sb[k]), 1e-12) / med)


def find_tone(audio, rate, lo=TONE_RANGE[0], hi=TONE_RANGE[1]):
    """Frequency of the strongest note between lo and hi Hz, or None when nothing stands MIN_SNR_DB out."""
    freq, snr = tone_snr(audio, rate, lo, hi)
    return freq if (freq is not None and snr >= MIN_SNR_DB) else None


class Envelope:
    """Tone envelope at ENV_RATE: complex mix to zero, two one pole low-passes, block averages. Streaming."""

    def __init__(self, rate, tone_hz, bandwidth_hz=120.0):
        self.rate = float(rate)
        self.tone_hz = float(tone_hz)
        self.step = max(1, int(round(self.rate / ENV_RATE)))
        self.alpha = 1.0 - np.exp(-2 * np.pi * bandwidth_hz / self.rate)
        self._n = 0
        self._y1 = 0j
        self._y2 = 0j
        self._rest = np.zeros(0)

    def process(self, audio):
        from scipy.signal import lfilter
        x = np.asarray(audio, dtype=float)
        n = np.arange(len(x)) + self._n
        self._n += len(x)
        z = x * np.exp(-2j * np.pi * self.tone_hz * n / self.rate)
        a = self.alpha
        y1, zf = lfilter([a], [1, a - 1], z, zi=np.array([self._y1 * (1 - a)]))
        self._y1 = y1[-1] if len(y1) else self._y1
        y2, _ = lfilter([a], [1, a - 1], y1, zi=np.array([self._y2 * (1 - a)]))
        self._y2 = y2[-1] if len(y2) else self._y2
        mag = np.concatenate([self._rest, 2.0 * np.abs(y2)])
        full = len(mag) // self.step * self.step
        self._rest = mag[full:]
        return mag[:full].reshape(-1, self.step).mean(axis=1)


class Keyer:
    """Envelope in, (key down?, seconds) runs out, with an adaptive threshold and hysteresis.

    The noise floor is a slow average of the envelope while the key is up; the peak follows key down levels
    with a fast attack and a decay of a fraction of a second, so a station fading from loud to quiet is still
    keyed. Key down needs both the mid point between floor and peak and MIN_SNR times the floor."""

    def __init__(self, peak_tau=0.4, noise_tau=0.3):
        self.peak = 0.0
        self.noise = None
        self.down = False
        self.run = 0                                  # envelope samples in the current state
        self.peak_decay = np.exp(-1.0 / (peak_tau * ENV_RATE))
        self.noise_rate = 1.0 - np.exp(-1.0 / (noise_tau * ENV_RATE))

    def process(self, env):
        runs = []
        env = np.asarray(env, dtype=float)
        if self.noise is None and len(env):
            # Start from the median of the first block, not the first sample: the filters start from zero.
            self.noise = float(np.median(env[: int(0.2 * ENV_RATE)]))
        for e in env:
            e = float(e)
            if not self.down:
                self.noise += self.noise_rate * (min(e, MIN_SNR * self.noise) - self.noise)
            floor = max(self.noise, 1e-9)
            self.peak = max(e if e > MIN_SNR * floor else 0.0, self.peak * self.peak_decay, floor)
            span = self.peak - floor
            mid = floor + 0.5 * span
            if self.down:
                new = e > max(mid - 0.1 * span, 0.5 * MIN_SNR * floor)
            else:
                new = e > max(mid + 0.1 * span, MIN_SNR * floor)
            if new != self.down:
                runs.append((self.down, self.run / ENV_RATE))
                self.down = new
                self.run = 0
            self.run += 1
        return runs

    @property
    def current(self):
        return self.down, self.run / ENV_RATE

    @property
    def threshold(self):
        return self.noise + 0.5 * (self.peak - self.noise) if self.noise is not None else 0.0


class Timing:
    """Mark and space durations in, text out. Tracks the dot length so the speed can drift.

    The run handling (held runs, percentile dot, trust ratio, despike, blip and long gap rules) is Spectral's
    cwrx, moved from frame counts to seconds. gate is set by the decoder: runs are only turned into text while a
    note stands out of the noise."""

    def __init__(self, wpm=None):
        self.fixed = bool(wpm)
        self.dot = 1.2 / wpm if wpm else 1.2 / DEFAULT_WPM
        self.runs = collections.deque(maxlen=RUN_MEMORY)
        self.pending = []
        self.symbol = ""
        self.text = ""
        self.gate = True
        self.primed = self.fixed
        self._out = ""

    @property
    def wpm(self):
        return wpm_from_dot(self.dot) if self.primed else None

    def clear(self):
        """Drop the half made character and the recent runs (the note went away or moved)."""
        self.symbol, self.pending = "", []
        self.runs.clear()

    def _re_estimate(self):
        srt = sorted(self.runs)
        est = srt[min(len(srt) - 1, int(len(srt) * RUN_PCTL))]
        self.dot = float(np.clip(est, 1.2 / MAX_WPM, 1.2 / MIN_WPM))

    def _trusted(self):
        if self.fixed:
            return True
        if len(self.runs) < PRIME_RUNS:
            return False
        if len(self.runs) >= TRUST_RUNS:
            return True
        srt = sorted(self.runs)
        lo = srt[min(len(srt) - 1, int(len(srt) * RUN_PCTL))]
        hi = srt[min(len(srt) - 1, int(len(srt) * 0.8))]
        return lo > 0 and hi / lo >= TRUST_RATIO

    def _emit(self):
        if self.symbol:
            self._out += ITU.get(self.symbol, UNKNOWN)
            self.symbol = ""

    def _space(self):
        if (self.text + self._out) and not (self.text + self._out).endswith(" "):
            self._out += " "

    def _settle(self, force=False, whole=False):
        if not self.gate or (not force and not self._trusted()):
            return
        self.primed = True
        # Keep the last mark back, and a very short gap after it, so a dropout inside a dash can still be joined
        # up when the rest of the dash arrives (Spectral settled them at once and lost that case).
        keep = 0
        if not (force or whole) and self.pending:
            if self.pending[-1][0]:
                keep = 1
            elif self.pending[-1][1] < self.dot * DESPIKE and len(self.pending) > 1 and self.pending[-2][0]:
                keep = 2
        cut = len(self.pending) - keep
        runs, self.pending = self.pending[:cut], self.pending[cut:]
        for down, dur in runs:
            if down:
                self.symbol += "-" if dur > 2.0 * self.dot else "."
            elif dur > 5.0 * self.dot:
                self._emit()
                self._space()
            elif dur > 2.0 * self.dot:
                self._emit()

    def _take_out(self):
        out, self._out = self._out, ""
        self.text += out
        return out

    def push(self, down, dur):
        """One mark (down) or gap has finished after dur seconds; returns any new text."""
        if dur <= 0:
            return ""
        dot = self.dot
        if down:
            if self.pending and not self.pending[-1][0] and self.pending[-1][1] < dot * DESPIKE:
                gap = self.pending.pop()               # a blip of silence inside a mark: join them up
                prev = self.pending.pop() if self.pending and self.pending[-1][0] else (True, 0.0)
                dur += gap[1] + prev[1]
            elif dur < max(dot * BLIP, MIN_MARK_S):
                return ""                              # a click, not a dit
            if dur >= dot * DESPIKE:
                self.runs.append(dur)
        elif self.runs and dur <= dot * LONG_GAP:
            # Gaps count only once a mark has been heard: the silence before the first is not rhythm.
            self.runs.append(dur)
        if len(self.runs) >= PRIME_RUNS:
            self._re_estimate()
        self.pending.append((bool(down), dur))
        self._settle()
        return self._take_out()

    def idle(self, dur):
        """Called with the current key up time so a character finishes without waiting for the next mark."""
        if not self.gate:
            return ""
        if self.pending and dur > 2.0 * self.dot:
            self._settle(force=dur >= QUIET_S, whole=True)
        if not self.pending:
            if dur > 2.0 * self.dot:
                self._emit()
            if dur > 5.0 * self.dot and self.primed:
                self._space()
        return self._take_out()

    def flush(self):
        """End the character in hand, as when the stream stops."""
        gate, self.gate = self.gate, True
        self._settle(force=True)
        self._emit()
        self.gate = gate
        return self._take_out()


class MorseDecoder:
    """The whole chain: feed audio blocks, get decoded text back. Finds the tone itself unless told."""

    def __init__(self, rate, tone_hz=None, wpm=None):
        self.rate = float(rate)
        self.locked = tone_hz is not None             # a tone the operator set is measured, never searched for
        self.tone_hz = float(tone_hz) if tone_hz else None
        self.envelope = Envelope(rate, tone_hz) if tone_hz else None
        self.keyer = Keyer()
        self.timing = Timing(wpm)
        self.timing.gate = False
        self.fft_n = 1 << int(np.ceil(np.log2(max(256, FFT_S * self.rate))))
        self._look_n = max(1, int(LOOK_S * self.rate))
        self._recent = np.zeros(0)                    # the last fft_n samples, for the spectrum
        self._pending = np.zeros(0)                   # audio held before the first lock, replayed once locked
        self._t = 0.0                                 # audio seconds processed
        self._hold_until = -1.0
        self._dark_cleared = True
        self.snr = 0.0
        self.text = ""

    def set_tone(self, tone_hz):
        self.tone_hz = float(tone_hz)
        self.envelope = Envelope(self.rate, self.tone_hz)
        self.keyer = Keyer()

    def _look(self):
        if len(self._recent) < self.fft_n:
            return
        freq, snr = tone_snr(self._recent, self.rate, at=self.tone_hz if self.locked else None)
        self.snr = round(snr, 1)
        if freq is None or snr < MIN_SNR_DB:
            return
        self._hold_until = self._t + SNR_HOLD_S
        self._dark_cleared = False
        if self.locked:
            return
        if self.tone_hz is None or abs(freq - self.tone_hz) > TONE_MOVED:
            # A new note: what was measured so far was at the wrong frequency, so start clean.
            self.set_tone(freq)
            self.timing.clear()
        elif abs(freq - self.tone_hz) > TONE_DRIFT:
            self.tone_hz = freq
            self.envelope.tone_hz = freq

    def _chunk(self, audio):
        self._recent = np.concatenate([self._recent, audio])[-self.fft_n:]
        self._t += len(audio) / self.rate
        had_tone = self.envelope is not None
        self._look()
        if self.envelope is None:
            self._pending = np.concatenate([self._pending, audio])[-int(self.rate * 0.5):]
            return ""
        if not had_tone:
            audio, self._pending = np.concatenate([self._pending, audio]), np.zeros(0)
        self.timing.gate = self._t < self._hold_until
        if not self.timing.gate and not self._dark_cleared and self._t - self._hold_until >= DARK_CLEAR_S:
            self.timing.clear()                       # nothing out there: drop whatever was half received
            self._dark_cleared = True
        out = ""
        for down, dur in self.keyer.process(self.envelope.process(audio)):
            out += self.timing.push(down, dur)
        down, dur = self.keyer.current
        if not down:
            out += self.timing.idle(dur)
        return out

    def feed(self, audio):
        audio = np.asarray(audio, dtype=float)
        out = ""
        for i in range(0, len(audio), self._look_n):
            out += self._chunk(audio[i:i + self._look_n])
        self.text += out
        return out

    def flush(self):
        out = self.timing.flush()
        self.text += out
        return out

    def state(self):
        """A plain dict for the app: what to show under the SDR waterfall in CW, USB and LSB."""
        return {"text": self.text, "wpm": round(self.timing.wpm, 1) if self.timing.wpm else None,
                "tone_hz": self.tone_hz, "key_down": self.keyer.down, "snr_db": self.snr,
                "signal": self.timing.gate, "locked": self.locked}
