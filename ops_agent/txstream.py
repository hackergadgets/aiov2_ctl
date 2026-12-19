# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# SPDX-License-Identifier: MIT
"""txstream: the HAM card's transmit KEY - a streaming transmission held up while the key is down, not a finished
burst like everything else on the Transmit screen. Push to talk: FM or SSB voice from a USB microphone, or CW
keyed from the card. Ends the instant the key is released, the page goes away, or a time limit is reached.

WHY THIS IS DIFFERENT. Every other transmit tool builds a bounded array and hands it to txlib.send once. A radio
contact is open-ended: you hold the key and talk. So this opens the transmit stream and keeps modulating live audio
into it until something ends it. That "something" is the safety of the whole thing, and there are three of them,
each a line of code below:

  * THE KEY. The page says key-down to start and key-up to stop. Releasing the key stops it at the next block
    of samples (a fraction of a second).
  * THE DEAD-MAN. While the key is held the page sends a heartbeat several times a second. If the heartbeats
    stop - the page was closed, the browser crashed, the network dropped, B or Y was pressed - the stream ends
    itself within DEADMAN seconds. Nothing keeps transmitting because a screen went away.
  * THE TIME-OUT. One press holds the carrier for at most MAX_PTT seconds (the operator sets it on the card, no
    higher), the repeater time-out a real radio has. Then it drops and waits to be keyed again.

Every over - key-down to key-up - is one line in txlib's audit log: the mode, the frequency, how long.

THE BANDS. Amateur allocations only (txlib.check_band), and only those the LimeSDR Micro can actually transmit
on: 30 MHz and up (its TX starts there), so 6 m, 2 m, 1.25 m, 70 cm and higher - not HF. Transmitting on them
needs a licence for the band; that is the operator's, not something this can establish (stephenbuildsstuff chose the ham bands
open with no callsign gate, 1 Dec 2026). The gain ceiling and one-transmission-at-a-time are txlib's.

Nothing goes on the air: there is no transmit-capable radio on this kit until the LimeSDR Micro is fitted. Keying
refuses and says so. What is tested is that each modulator is right (its own demodulator reads the audio back),
and that the key, the dead-man, the time-out, the log and the refusals all behave - with a stand-in radio that
keeps every sample and a microphone that is a function returning audio.
"""
import math
import re
import threading
import time

from . import txguard as txlib

Refused = txlib.Refused

# The fork's callsign gate. Spectral ran the ham bands open with no callsign gate (Stephen Paul's decision);
# this fork keeps every rail he built and adds one more: the ham key will not transmit without a configured
# callsign. This is a tightening, not a loosening. A callsign is one to six letters or digits, optionally with
# an SSID of -0 to -15; the transmit band still needs a licence for it, which stays the operator's business.
CALL_RE = re.compile(r'^[A-Z0-9]{1,6}$')


def check_callsign(call):
    """The configured callsign, or Refused. Raised before any radio is opened, so nothing is held."""
    text = str(call or '').upper().strip()
    if not text:
        raise Refused('the ham key will not transmit without a configured callsign')
    base, _, ssid = text.partition('-')
    if not CALL_RE.match(base):
        raise Refused('%r is not a callsign (one to six letters or digits)' % text[:12])
    if ssid:
        try:
            s = int(ssid)
        except ValueError:
            raise Refused('%r does not end in an SSID number' % text[:16])
        if not 0 <= s <= 15:
            raise Refused('the SSID must be 0 to 15, not %d' % s)
    return text

MIC_RATE = 48000                     # the microphone sample rate (PipeWire/pw-record)
RATE = txlib.DEFAULT_RATE            # the SDR rate for the live stream
BLOCK = 4800                         # audio samples a block: a tenth of a second at 48 kHz
DEADMAN = 1.5                        # seconds without a heartbeat before the stream ends itself
MAX_PTT_CEIL = 180.0                 # the longest one press may hold the carrier (3 min); the card may set it lower
DEFAULT_PTT = 180.0
LIME_TX_FLOOR = 30.0                 # MHz: the LimeSDR Micro's transmit floor (below it there is no TX path)
FM_DEV = 2500.0                      # narrow-FM deviation (2.5 kHz), the 2 m/70 cm voice norm
MODES = ('fm', 'usb', 'lsb', 'cw')
CW_TONE = 700.0                      # the CW offset from the carrier, so it is audible at the far end's BFO
CW_RAMP = 0.005                      # 5 ms raised-cosine key edges: no key clicks


def check_tx_band(mhz):
    """An amateur allocation the Lime can transmit on (30 MHz and up), else Refused. Returns the float."""
    mhz = txlib.check_band(mhz)                       # ham allocations and ISM centres; raises for anything else
    name = txlib.band_of(mhz)
    if not (name or '').startswith('amateur'):
        raise Refused('%.4f MHz is not an amateur band; the HAM key transmits on the ham bands only' % mhz)
    if mhz < LIME_TX_FLOOR:
        raise Refused('%.4f MHz is below the LimeSDR Micro\'s transmit floor (%g MHz): it cannot transmit on the '
                      'HF bands, only 6 m and up' % (mhz, LIME_TX_FLOOR))
    return mhz


def check_ptt_secs(secs):
    try:
        secs = float(secs)
    except (TypeError, ValueError):
        raise Refused('that is not a time-out')
    if not secs > 0:                                    # also catches NaN
        raise Refused('the time-out is a positive number of seconds')
    return min(MAX_PTT_CEIL, secs)


def check_tone(hz):
    """A CTCSS sub-tone in Hz, or 0 for none. Anything that is not a finite number of zero or more is refused: a
    NaN here becomes NaN in every sample handed to the radio (found in review, 9 Dec 2026)."""
    try:
        hz = float(hz or 0.0)
    except (TypeError, ValueError):
        raise Refused('that is not a tone')
    if not math.isfinite(hz) or hz < 0:
        raise Refused('a tone is a frequency in Hz, or 0 for none')
    return hz


# ---------------------------------------------------------------------------
# the modulators: audio in at MIC_RATE, complex samples out at RATE. Each keeps the state it needs to be
# continuous across blocks (FM its phase, SSB its filter tail, CW its key level).
# ---------------------------------------------------------------------------

def _resample(a, n):
    """Linear resample of a 1-D array to n points (mic rate -> SDR rate). Cheap and good enough for voice."""
    np = txlib._np()
    if a.size == 0 or n <= 0:
        return np.zeros(0, dtype=np.float64)
    if a.size == 1:
        return np.full(n, float(a[0]))
    idx = np.linspace(0, a.size - 1, n)
    return np.interp(idx, np.arange(a.size), a)


CTCSS_FRAC = 0.15                    # a CTCSS tone sits at about 15% of peak deviation, under the voice


class FmMod:
    """Narrow-FM: the audio is the instantaneous frequency. Phase carried across blocks so there is no click.
    An optional CTCSS sub-tone (a repeater's access tone) is added under the voice at CTCSS_FRAC of deviation,
    its own phase carried across blocks too."""

    def __init__(self, rate=RATE, mic_rate=MIC_RATE, dev=FM_DEV, amp=0.9, tone=0.0):
        self.rate, self.mic_rate, self.dev, self.amp, self.phase = rate, mic_rate, float(dev), amp, 0.0
        self.tone = float(tone or 0.0)
        self.tphase = 0.0

    def feed(self, audio):
        np = txlib._np()
        a = np.asarray(audio, dtype=np.float64)
        peak = float(np.max(np.abs(a))) if a.size else 0.0
        if peak > 1:
            a = a / peak
        up = _resample(a, int(round(a.size * self.rate / self.mic_rate)))
        if self.tone and up.size:                        # add the CTCSS tone, phase continuous across blocks
            tt = (self.tphase + np.arange(1, up.size + 1)) / self.rate
            self.tphase += up.size
            up = up + CTCSS_FRAC * np.sin(2 * np.pi * self.tone * tt)
        ph = self.phase + np.cumsum(2 * np.pi * self.dev * up / self.rate)
        self.phase = float(ph[-1]) % (2 * np.pi) if ph.size else self.phase
        return (self.amp * np.exp(1j * ph)).astype(np.complex64)


class SsbMod:
    """Single sideband by the phasing method: the audio and its Hilbert transform. USB adds the quadrature, LSB
    subtracts it. An FIR Hilbert transformer with its tail kept across blocks, so it is continuous."""
    N = 129                                             # Hilbert FIR length (odd)

    def __init__(self, rate=RATE, mic_rate=MIC_RATE, usb=True, amp=0.9):
        np = txlib._np()
        self.rate, self.mic_rate, self.usb, self.amp = rate, mic_rate, bool(usb), amp
        n = self.N
        k = np.arange(n) - (n - 1) // 2
        h = np.zeros(n)
        odd = k % 2 != 0
        h[odd] = 2.0 / (np.pi * k[odd])
        self.h = (h * np.hamming(n)).astype(np.float64)
        self.tail = np.zeros(n - 1, dtype=np.float64)   # audio carried for the filter
        self.delay = (n - 1) // 2

    def feed(self, audio):
        np = txlib._np()
        a = np.asarray(audio, dtype=np.float64)
        peak = float(np.max(np.abs(a))) if a.size else 0.0
        if peak > 1:
            a = a / peak
        x = np.concatenate([self.tail, a])
        self.tail = x[-(self.N - 1):] if x.size >= self.N - 1 else x
        if a.size == 0:
            return np.zeros(0, dtype=np.complex64)
        q = np.convolve(x, self.h, mode='valid')        # Hilbert of the aligned part
        i = x[self.delay:self.delay + q.size]           # the audio, delayed to match
        m = min(i.size, q.size)
        analytic = i[:m] + (1j if self.usb else -1j) * q[:m]
        up_i = _resample(analytic.real, int(round(m * self.rate / self.mic_rate)))
        up_q = _resample(analytic.imag, int(round(m * self.rate / self.mic_rate)))
        return (self.amp * (up_i + 1j * up_q)).astype(np.complex64)


class CwMod:
    """CW: a carrier offset by CW_TONE, keyed on and off with raised-cosine edges so there are no clicks. The key
    level is carried across blocks. `key(True/False)` sets the target; feed(n) emits n SDR samples toward it."""

    def __init__(self, rate=RATE, tone=CW_TONE, amp=0.9, ramp=CW_RAMP):
        self.rate, self.tone, self.amp = rate, float(tone), amp
        self.level, self.target, self.phase = 0.0, 0.0, 0.0
        self.step = 1.0 / max(1, int(ramp * rate))      # per-sample envelope change over the ramp

    def key(self, down):
        self.target = 1.0 if down else 0.0

    def feed(self, n):
        np = txlib._np()
        n = int(n)
        if n <= 0:
            return np.zeros(0, dtype=np.complex64)
        lv, tg, st = self.level, self.target, self.step
        # The envelope ramps toward the target and stays there. The target is 0 or 1 and the level is between
        # them, so a straight ramp clipped to 0..1 is the same thing the sample-by-sample loop computed - and
        # that loop cost a seventh of real time on a desktop, more than the CM4 has to spare.
        ramp = st if lv < tg else -st if lv > tg else 0.0
        env = np.clip(lv + ramp * np.arange(1, n + 1), 0.0, 1.0) if ramp else np.full(n, lv)
        self.level = float(env[-1])
        t = (self.phase + np.arange(1, n + 1)) / self.rate
        self.phase += n
        return (self.amp * env * np.exp(1j * 2 * np.pi * self.tone * t)).astype(np.complex64)


class Stream:
    """One push-to-talk session. The page keys it; a worker thread modulates and writes until it ends.

    `mic` is a function returning the next audio block (a float array at MIC_RATE) or None - the kit's microphone;
    tests pass their own. `send` writes one IQ block to the radio; `open_radio`/`close_radio` acquire it. The
    defaults open the real SoapySDR radio (there is none until the Lime, so start() refuses).
    """

    def __init__(self, mic=None, clock=time.time, open_radio=None, send=None, close_radio=None, on_end=None,
                 unblock=None):
        self.mic = mic
        self.clock = clock
        self._open = open_radio or self._soapy_open
        # The real sender is the default, as the real open and close are. It was not: `send` was stored as given,
        # the page server gives none, and the first block died on "'NoneType' object is not callable" with the
        # radio open and the page told "on air". The tests always passed their own sender, so none saw it.
        self._send = send or self._soapy_send
        self._close = close_radio or self._soapy_close
        self._on_end = on_end                            # called once however the over ends (e.g. to stop the mic)
        self._unblock = unblock                          # makes a waiting mic() return (see _watch)
        self.lock = threading.Lock()
        self._reset()

    def _reset(self):
        self.on = False
        self.mode = None
        self.mhz = None
        self.callsign = None
        self.t0 = 0.0
        self.last_beat = 0.0
        self.max_ptt = DEFAULT_PTT
        self.mod = None
        self.cw = None
        self.thread = None
        self.dev = None
        self.stream = None
        self.why = ''
        self.blocks = 0

    # -- the real radio (none until the Lime; opening it is what refuses) -------------------------------------
    def _soapy_open(self, mhz, gain, rate):
        devs = txlib.tx_devices()
        if not devs:
            raise Refused('no radio with a transmit channel is on this kit. The LimeSDR Micro has not arrived, so '
                          'the HAM key cannot transmit yet.')
        import SoapySDR
        dev = SoapySDR.Device(devs[0]['args'])
        dev.setSampleRate(SoapySDR.SOAPY_SDR_TX, 0, float(rate))
        dev.setFrequency(SoapySDR.SOAPY_SDR_TX, 0, float(mhz) * 1e6)
        dev.setGain(SoapySDR.SOAPY_SDR_TX, 0, float(gain))
        st = dev.setupStream(SoapySDR.SOAPY_SDR_TX, SoapySDR.SOAPY_SDR_CF32, [0])
        dev.activateStream(st)
        self.dev, self.stream = dev, st
        return devs[0]['label']

    def _soapy_send(self, iq):
        import SoapySDR
        i = 0
        while i < len(iq):
            part = iq[i:i + 16384]
            r = self.dev.writeStream(self.stream, [part], len(part), timeoutUs=int(2e6))
            got = getattr(r, 'ret', r)
            if not isinstance(got, int) or got <= 0:
                raise Refused('the radio stopped accepting samples')
            i += got

    def _soapy_close(self):
        try:
            if self.dev and self.stream:
                self.dev.deactivateStream(self.stream)
                self.dev.closeStream(self.stream)
        finally:
            self.dev, self.stream = None, None

    # -- the key ---------------------------------------------------------------------------------------------
    def start(self, mhz, mode='fm', gain=None, max_ptt=None, usb=None, tone=0.0, callsign=None):
        with self.lock:
            if self.on:
                raise Refused('the key is already down')
            if txlib._busy[0]:                           # the cheap look first; claim() below is the one that counts
                raise Refused('a transmission is already running')
            mode = str(mode or 'fm').lower()
            if mode not in MODES:
                raise Refused('the modes are %s' % ', '.join(MODES))
            mhz = check_tx_band(mhz)
            # The callsign gate. check_tx_band has already established this is an amateur frequency (the HAM key
            # transmits on nothing else), and the safety rule is that an amateur transmission needs a configured
            # callsign - so the key will not go down without one, the fork's own rail the module docstring promised.
            callsign = check_callsign(callsign)
            gain = txlib.check_gain(gain)
            max_ptt = check_ptt_secs(max_ptt if max_ptt is not None else DEFAULT_PTT)
            tone = check_tone(tone)
            # The modulator is built BEFORE the radio is opened, so whatever can fail in it fails with nothing
            # held. It used to be built after, and a bad tone left the radio open and every transmit tool locked
            # out ("a transmission is already running") until the page server was restarted.
            mod = cw = None
            if mode == 'cw':
                cw = CwMod(RATE)
                cw.key(True)
            elif mode in ('usb', 'lsb'):
                mod = SsbMod(RATE, usb=(mode == 'usb'))
            else:
                mod = FmMod(RATE, tone=tone)             # CTCSS, when the card has a tone set, for repeater access
            # Claim the transmitter BEFORE the radio is opened, the same order txguard.send uses: the lock is what
            # guarantees one transmission at a time, so nothing may open a radio until it holds the lock. Opening
            # first (as this used to) left a window where two keys could each open the radio before either claimed.
            if not txlib.claim():
                raise Refused('a transmission is already running')
            try:
                label = self._open(mhz, gain, RATE)      # refuses here when there is no radio - nothing is set yet
            except BaseException:                        # no radio, or it would not open: give the lock straight back
                txlib.release()
                raise
            try:
                self.max_ptt, self.mod, self.cw = max_ptt, mod, cw
                self.on, self.mode, self.mhz, self.callsign = True, mode, mhz, callsign
                self.t0 = self.last_beat = self.clock()
                self.blocks, self.why = 0, ''
                self.thread = threading.Thread(target=self._run, args=(label,), daemon=True)
                self.thread.start()
                threading.Thread(target=self._watch, args=(self.thread,), daemon=True).start()
            except BaseException:                        # no worker to close the radio: do it here, hold nothing
                self.on = False
                self._close_quietly()
                txlib.release()
                raise
            return {'on': True, 'mode': mode, 'mhz': mhz, 'radio': label, 'max_ptt': self.max_ptt}

    def _close_quietly(self):
        try:
            self._close()
        except Exception:
            pass

    def _watch(self, worker):
        """The dead-man and the time-out on a clock of their own.

        The worker checks both between blocks - but it WAITS on the microphone for each block, and a capture that
        is alive and silent (a USB microphone pulled out mid-over) never returns. Then nothing checked anything:
        measured in review, no heartbeats and a 3 s time-out, and the key was still down 8 s later. This thread
        watches the same two limits. When one trips it marks the over ended and calls `unblock`, which makes the
        worker's wait return; the worker then closes the radio and writes the log line exactly as it always did.
        """
        while worker.is_alive():
            time.sleep(0.1)
            with self.lock:
                if not self.on or self.thread is not worker:
                    return
                now = self.clock()
                why = ('lost the page' if now - self.last_beat > DEADMAN else
                       'time-out' if now - self.t0 > self.max_ptt else '')
                if why:
                    self.why, self.on = why, False
            if why:
                if self._unblock:
                    try:
                        self._unblock()
                    except Exception:
                        pass
                return

    def beat(self):
        with self.lock:
            if self.on:
                self.last_beat = self.clock()
        return self.on

    def cw_key(self, down):
        """CW straight-keying from the card: carrier on while held (within one over)."""
        with self.lock:
            if self.on and self.cw is not None:
                self.cw.key(bool(down))

    def stop(self, why='key up'):
        with self.lock:
            if not self.on:
                return False
            self.why = why
            self.on = False
        return True

    def _run(self, label):
        """The worker: modulate and write, block by block, until stopped, the dead-man trips or the time-out does."""
        np = txlib._np()
        try:
            while True:
                with self.lock:
                    on, mode, t0, last, cap = self.on, self.mode, self.t0, self.last_beat, self.max_ptt
                now = self.clock()
                if not on:
                    break
                if now - last > DEADMAN:
                    with self.lock:
                        self.why, self.on = 'lost the page', False
                    break
                if now - t0 > cap:
                    with self.lock:
                        self.why, self.on = 'time-out', False
                    break
                if mode == 'cw':
                    iq = self.cw.feed(int(RATE * BLOCK / MIC_RATE))
                else:
                    audio = self.mic() if self.mic else None
                    if not self.on:                      # the key came up, or a limit tripped, while this waited for
                        continue                         # audio: send nothing more (the top of the loop ends it)
                    if audio is None:
                        audio = np.zeros(BLOCK, dtype=np.float64)   # silence when the mic has nothing yet
                    iq = self.mod.feed(audio)
                if len(iq):
                    self._send(iq)
                    self.blocks += 1
        except Exception as exc:
            with self.lock:
                self.why, self.on = 'error: %s' % str(exc)[:60], False
        finally:
            secs = max(0.0, self.clock() - self.t0)
            try:
                self._close()
            finally:
                txlib.release()
                txlib.log('ham:' + (self.mode or '?'), self.mhz, 'PTT (%s)' % (self.why or 'key up'), secs,
                          callsign=self.callsign)
                if self._on_end:
                    try:
                        self._on_end()
                    except Exception:
                        pass
                with self.lock:
                    done = {'secs': round(secs, 2), 'why': self.why or 'key up', 'blocks': self.blocks}
                    self._reset()
                    self.done = done

    def state(self):
        with self.lock:
            if not self.on:
                return {'on': False, 'last': getattr(self, 'done', None)}
            return {'on': True, 'mode': self.mode, 'mhz': self.mhz,
                    'held_s': round(self.clock() - self.t0, 1), 'left_s': round(self.max_ptt - (self.clock() - self.t0), 1)}
