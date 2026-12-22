"""
NAVTEX decoding from receiver audio, so the SDR tab can show marine safety information: navigational and
gale warnings, weather forecasts and search and rescue notices from the coastal stations on 518 kHz
(international, in English) and 490 kHz (national).

NAVTEX is SITOR-B, also called FEC mode: frequency shift keying with 170 Hz shift at 100 baud, carrying the
CCIR 476 seven unit code in which every valid character has exactly four ones and three zeros. Each
character is sent twice for time diversity: once in the DX position and again in the RX position five
character slots (350 ms) later, so a burst of noise rarely takes out both copies. The chain here is

    mark and space mixers -> one bit integrate and dump -> early and late gate clock recovery
    -> character sync on the 4 of 7 check and the DX / RX repeat -> diversity combining
    -> LTRS / FIGS decoding -> message framing ZCZC B1B2B3B4 ... NNNN

B1 is the transmitting station, B2 the subject (A navigational warning, B gale warning, E forecast and so
on) and B3B4 a serial number, 00 meaning a message that must always be printed.

The input is audio from a USB (upper sideband) receiver tuned 1 kHz below the carrier, so the tones sit at
915 and 1085 Hz. The lower tone is B (mark, a one bit). The decoder also accepts the inverted sense, as a
receiver tuned on LSB would give, and picks whichever the 4 of 7 check agrees with.

Both frequencies are below the RTL-SDR's tuning range, so an upconverter is needed. With the Ham It Up
preset (+125 MHz) the dongle is tuned to 125.517 MHz for 518 kHz and 125.489 MHz for 490 kHz;
tuning_for() works this out and says when no upconverter is set.

Everything above NavtexRunner is pure logic on numpy arrays, testable without a screen or a dongle. The
runner shares the dongle the same way ops_agent/sensors433.py does: it will not start while another known
SDR program is running and it holds the same per device lock. Receive only: nothing here transmits.
"""
import collections
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field

import numpy as np
from scipy.signal import lfilter

from . import dongles

BAUD = 100.0
SHIFT_HZ = 170.0
AUDIO_CENTRE_HZ = 1000.0           # USB dial this far below the carrier puts the tones either side of it
DEFAULT_RATE = 12000               # rtl_fm output rate we ask for
FREQUENCIES_KHZ = (518.0, 490.0)

SYNC_SLOTS = 12                    # character slots examined when looking for sync
SYNC_MIN_VALID = 11                # of those, how many must pass the 4 of 7 check
SYNC_MIN_REPEATS = 3               # DX / RX pairs in the window that must agree
LOSS_WINDOW = 20                   # recent characters watched for loss of sync
LOSS_MAX_BAD = 12                  # characters with both copies broken before sync is dropped
MAX_BODY = 8000                    # longer than any real message; closed as incomplete
ERROR_CHAR = "*"

ALPHA, BETA, REP, CHAR32, FIGS, LTRS = 0x0F, 0x33, 0x66, 0x6A, 0x36, 0x5A
CR, LF, SPACE = 0x78, 0x6C, 0x5C

# CCIR 476 letters case, seven bit values with the first bit sent as the least significant.
LETTERS = {
    0x47: "A", 0x72: "B", 0x1D: "C", 0x53: "D", 0x56: "E", 0x1B: "F", 0x35: "G", 0x69: "H", 0x4D: "I",
    0x17: "J", 0x1E: "K", 0x65: "L", 0x39: "M", 0x59: "N", 0x71: "O", 0x2D: "P", 0x2E: "Q", 0x55: "R",
    0x4B: "S", 0x74: "T", 0x4E: "U", 0x3C: "V", 0x27: "W", 0x3A: "X", 0x2B: "Y", 0x63: "Z",
}
# Figures case follows ITA2; the bell (J) is shown as an apostrophe as most NAVTEX receivers do.
_FIGS_OF = {"A": "-", "B": "?", "C": ":", "D": "$", "E": "3", "F": "!", "G": "&", "H": "#", "I": "8",
            "J": "'", "K": "(", "L": ")", "M": ".", "N": ",", "O": "9", "P": "0", "Q": "1", "R": "4",
            "S": "'", "T": "5", "U": "7", "V": "=", "W": "2", "X": "/", "Y": "6", "Z": "+"}
FIGURES = {code: _FIGS_OF[ch] for code, ch in LETTERS.items()}
CONTROL = {ALPHA, BETA, REP, CHAR32, FIGS, LTRS, CR, LF, SPACE}
VALID = frozenset(LETTERS) | CONTROL

SUBJECTS = {
    "A": "Navigational warning", "B": "Meteorological warning", "C": "Ice report",
    "D": "Search and rescue or piracy", "E": "Weather forecast", "F": "Pilot service",
    "G": "AIS", "H": "LORAN", "I": "Not used", "J": "Satellite navigation",
    "K": "Other navaid", "L": "Navigational warning (extra)", "T": "Test", "V": "Notice to fishermen",
    "W": "Environmental", "X": "Special service trial", "Y": "Special service allocation",
    "Z": "No message on hand",
}

# Stations heard around the British Isles (NAVAREA I). Letters are reused in other NAVAREAs, so a name is a
# best guess from the frequency; check the current Admiralty List of Radio Signals before relying on it.
STATIONS = {
    518.0: {"G": "Cullercoats", "E": "Niton", "K": "Niton (French coast)", "O": "Portpatrick",
            "W": "Valentia", "Q": "Malin Head", "P": "Netherlands Coastguard", "M": "Oostende"},
    490.0: {"U": "Cullercoats", "I": "Niton", "C": "Portpatrick"},
}


def is_valid(code):
    """True when a seven bit word passes the CCIR 476 4 of 7 check."""
    return code in VALID


def station_name(letter, freq_khz=518.0):
    return STATIONS.get(float(freq_khz), {}).get(letter, f"Station {letter}")


def subject_name(letter):
    return SUBJECTS.get(letter, f"Subject {letter}")


def tuning_for(freq_khz, upconverter_mhz, audio_centre_hz=AUDIO_CENTRE_HZ):
    """(dongle frequency in Hz, note) for a USB receiver hearing freq_khz; the frequency is None when the
    configured upconverter cannot put the USB tuning point within the receiver range."""
    from .sdr import MIN_TUNE_MHZ, MAX_TUNE_MHZ

    if upconverter_mhz <= 0:
        return None, (f"{freq_khz:g} kHz is below the dongle's range: choose the Ham It Up (+125 MHz) "
                      "upconverter preset")
    tuned = freq_khz * 1000.0 - audio_centre_hz + upconverter_mhz * 1e6
    if not MIN_TUNE_MHZ * 1e6 <= tuned <= MAX_TUNE_MHZ * 1e6:
        return None, (f"{freq_khz:g} kHz is out of range with this offset. "
                      "Choose the Ham It Up (+125 MHz) upconverter preset.")
    return int(round(tuned)), (f"{freq_khz:g} kHz via the +{upconverter_mhz:g} MHz upconverter: dongle on "
                               f"{tuned / 1e6:.3f} MHz, USB")


class FskDemod:
    """Audio samples to a soft decision per bit: positive for the lower (mark) tone. Keeps its phase and
    filter state between calls, so audio can be fed in any sized pieces."""

    def __init__(self, rate=DEFAULT_RATE, centre_hz=AUDIO_CENTRE_HZ, shift_hz=SHIFT_HZ, baud=BAUD):
        self.rate = float(rate)
        self.sps = self.rate / baud
        self.freqs = (centre_hz - shift_hz / 2, centre_hz + shift_hz / 2)
        self.phase = [0.0, 0.0]
        n = int(round(self.sps))
        self.taps = np.ones(n) / n
        self.zi = [np.zeros(n - 1, complex), np.zeros(n - 1, complex)]
        self.y = np.zeros(0)
        self.pos = self.sps                        # where the next bit is read, in self.y
        self.gain = 0.08

    def _filtered(self, x):
        n = np.arange(len(x))
        mags = []
        for i, f in enumerate(self.freqs):
            step = 2 * np.pi * f / self.rate
            lo = np.exp(-1j * (self.phase[i] + step * n))
            self.phase[i] = (self.phase[i] + step * len(x)) % (2 * np.pi)
            out, self.zi[i] = lfilter(self.taps, 1.0, x * lo, zi=self.zi[i])
            mags.append(np.abs(out))
        mark, space = mags
        return (mark - space) / (mark + space + 1e-12)

    def feed(self, samples):
        """Soft bits (floats) completed by these samples."""
        x = np.asarray(samples, dtype=float)
        if x.size == 0:
            return []
        self.y = np.concatenate((self.y, self._filtered(x)))
        out = []
        q = self.sps / 4
        while self.pos + q + 1 < len(self.y):
            out.append(float(self.y[int(round(self.pos))]))
            early = abs(self.y[int(round(self.pos - q))])
            late = abs(self.y[int(round(self.pos + q))])
            # The integrate and dump output peaks at the end of a bit: lean towards the stronger side.
            self.pos += self.sps + self.gain * (late - early) * self.sps
        keep = int(self.pos - self.sps)
        if keep > 0:
            self.y = self.y[keep:]
            self.pos -= keep
        return out


class FecDecoder:
    """Bits to text: finds character sync, combines the DX and RX copies and applies LTRS / FIGS."""

    def __init__(self):
        self.bits = collections.deque(maxlen=7 * SYNC_SLOTS)
        self.synced = False
        self.invert = 0
        self.slots = []                  # codes since sync; even indices are DX
        self.pending = []
        self.figs = False
        self.recent = collections.deque(maxlen=LOSS_WINDOW)
        self.errors = 0

    @staticmethod
    def _words(bits):
        return [sum(b << i for i, b in enumerate(bits[j:j + 7])) for j in range(0, len(bits) - 6, 7)]

    def _try_sync(self):
        bits = list(self.bits)
        for invert in (0, 1):
            words = self._words([b ^ invert for b in bits])
            if sum(is_valid(w) for w in words) < SYNC_MIN_VALID:
                continue
            for parity in (0, 1):
                dx = range(parity, len(words), 2)
                agree = sum(1 for j in dx if j + 5 < len(words) and words[j] == words[j + 5]
                            and is_valid(words[j]))
                alphas = sum(1 for j in dx if words[j] == ALPHA)
                reps = sum(1 for j in range(1 - parity, len(words), 2) if words[j] == REP)
                if agree >= SYNC_MIN_REPEATS or (alphas >= 3 and reps >= 3):
                    self.synced, self.invert, self.figs = True, invert, False
                    self.slots = words[parity:]
                    self.recent.clear()
                    for d in range(0, len(self.slots) - 5, 2):
                        self._resolve(self.slots[d], self.slots[d + 5])
                    self.bits = collections.deque()
                    return

    def _resolve(self, dx, rx):
        code = dx if is_valid(dx) else rx if is_valid(rx) else None
        self.recent.append(code is not None)
        if code is None:
            self.errors += 1
            self.pending.append(ERROR_CHAR)
        elif code == LTRS:
            self.figs = False
        elif code == FIGS:
            self.figs = True
        elif code == SPACE:
            self.pending.append(" ")
        elif code == LF:
            self.pending.append("\n")
        elif code in LETTERS:
            self.pending.append((FIGURES if self.figs else LETTERS)[code])
        # Alpha, beta, rep, CR and the unused code print nothing.

    def feed_bits(self, bits):
        """Decoded characters (a string) completed by these hard bits."""
        for b in bits:
            b = int(b) & 1
            if not self.synced:
                self.bits.append(b)
                if len(self.bits) == self.bits.maxlen:
                    self._try_sync()
                continue
            self.bits.append(b ^ self.invert)
            if len(self.bits) < 7:
                continue
            word = self._words(list(self.bits))[0]
            self.bits.clear()
            self.slots.append(word)
            i = len(self.slots) - 1
            if i >= 5 and (i - 5) % 2 == 0:
                self._resolve(self.slots[i - 5], word)
                if len(self.recent) == LOSS_WINDOW and self.recent.count(False) >= LOSS_MAX_BAD:
                    self.synced = False
                    self.bits = collections.deque(maxlen=7 * SYNC_SLOTS)
            if len(self.slots) > 64:
                self.slots = self.slots[48:]       # an even number, so DX stays on even indices
        out, self.pending = "".join(self.pending), []
        return out


@dataclass
class NavtexMessage:
    station: str
    subject: str
    serial: str
    freq_khz: float = 518.0
    text: str = ""
    complete: bool = False
    received: float = field(default_factory=time.time)

    @property
    def ident(self):
        return f"{self.station}{self.subject}{self.serial}"

    @property
    def station_name(self):
        return station_name(self.station, self.freq_khz)

    @property
    def subject_name(self):
        return subject_name(self.subject)

    @property
    def errors(self):
        return self.text.count(ERROR_CHAR)


HEADER = re.compile(r"ZCZC ?([A-Z])([A-Z])([0-9]{2})")


class MessageFramer:
    """Text to messages: opens on ZCZC B1B2B3B4, closes on NNNN. A new header before NNNN closes the
    previous message as incomplete."""

    def __init__(self, freq_khz=518.0, clock=time.time):
        self.freq_khz = freq_khz
        self.clock = clock
        self.tail = ""
        self.current = None

    def feed(self, text):
        """Messages closed by this text, complete or not."""
        done = []
        for ch in text:
            self.tail = (self.tail + ch)[-12:]
            m = HEADER.search(self.tail)
            if m:
                if self.current is not None:
                    self.current.text = self.current.text[:-(len(m.group(0)) - 1)].strip()
                    done.append(self.current)
                self.current = NavtexMessage(m.group(1), m.group(2), m.group(3), self.freq_khz,
                                             received=self.clock())
                self.tail = ""
                continue
            if self.current is None:
                continue
            self.current.text += ch
            if self.current.text.endswith("NNNN"):
                self.current.text = self.current.text[:-4].strip()
                self.current.complete = True
                done.append(self.current)
                self.current = None
            elif len(self.current.text) > MAX_BODY:
                done.append(self.current)
                self.current = None
        return done


class NavtexLog:
    """Messages grouped by station and subject. A repeat of a numbered message replaces the earlier copy
    when it arrives complete or with fewer errors; serial 00 messages are always kept."""

    def __init__(self, limit=300):
        self.limit = limit
        self.messages = []

    def add(self, msg):
        """True when the message was stored."""
        if msg.serial != "00":
            for i, old in enumerate(self.messages):
                if old.ident == msg.ident and old.freq_khz == msg.freq_khz:
                    better = (msg.complete, -msg.errors) > (old.complete, -old.errors)
                    if better:
                        # Keep eviction in arrival order when a better copy comes in.
                        self.messages.pop(i)
                        self.messages.append(msg)
                    return better
        self.messages.append(msg)
        del self.messages[:-self.limit]
        return True

    def grouped(self):
        """{station name: {subject name: [messages, newest first]}}."""
        out = {}
        for m in sorted(self.messages, key=lambda m: m.received, reverse=True):
            out.setdefault(m.station_name, {}).setdefault(m.subject_name, []).append(m)
        return out


class NavtexDecoder:
    """Audio in, messages out: FskDemod, FecDecoder and MessageFramer joined up."""

    def __init__(self, rate=DEFAULT_RATE, freq_khz=518.0, centre_hz=AUDIO_CENTRE_HZ, clock=time.time):
        self.demod = FskDemod(rate, centre_hz)
        self.fec = FecDecoder()
        self.framer = MessageFramer(freq_khz, clock)
        self.text = ""                   # recent raw text, for a live view

    def feed(self, samples):
        soft = self.demod.feed(samples)
        chars = self.fec.feed_bits([1 if s > 0 else 0 for s in soft])
        self.text = (self.text + chars)[-4000:]
        return self.framer.feed(chars)


def rtl_fm_command(tuned_hz, rate=DEFAULT_RATE, ppm=0, gain_db=None):
    argv = ["rtl_fm", "-M", "usb", "-f", str(int(tuned_hz)), "-s", str(int(rate)), "-p", str(int(ppm))]
    if gain_db is not None:
        argv += ["-g", f"{gain_db:g}"]
    return argv + ["-"]


class NavtexRunner:
    """Runs rtl_fm in USB mode in a reader thread and feeds a NavtexDecoder and a NavtexLog. start()
    returns (ok, message)."""

    def __init__(self, log, popen=subprocess.Popen, run=subprocess.run):
        self.log = log
        self.popen = popen
        self.run = run
        self.proc = None
        self.thread = None
        self.lock_fd = None
        self.decoder = None
        self.status = "Stopped"

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, freq_khz=518.0, upconverter_mhz=None, ppm=None, gain_db=None):
        if self.running():
            return True, self.status
        from . import sdr, sensors433
        if upconverter_mhz is None:
            upconverter_mhz = sdr.load_upconverter_mhz()
        tuned, note = tuning_for(freq_khz, upconverter_mhz)
        if tuned is None:
            self.status = note
            return False, note
        # Borrow the rtl_433 runner's conflict check and lock so both screens share one dongle lock.
        helper = sensors433.Rtl433Runner(None, popen=self.popen, run=self.run)
        conflicts = helper._conflicts()
        if conflicts:
            self.status = f"Busy: {', '.join(conflicts[:3])} has the dongle"
            return False, self.status
        if not helper._take_lock():
            self.status = "Busy: another screen has the dongle"
            return False, self.status
        self.lock_fd, helper.lock_fd = helper.lock_fd, None
        argv = rtl_fm_command(tuned, ppm=sdr.load_ppm() if ppm is None else ppm, gain_db=gain_db)
        try:
            self.proc = self.popen(dongles.with_device(argv), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            self._drop_lock()
            self.status = "rtl_fm not found (apt install rtl-sdr)"
            return False, self.status
        except OSError as exc:
            self._drop_lock()     # a permission or other spawn error must release the dongle too
            self.status = f"Could not start rtl_fm: {exc}"
            return False, self.status
        self.decoder = NavtexDecoder(DEFAULT_RATE, freq_khz)
        self.status = note
        self.thread = threading.Thread(target=self._read, args=(self.proc, self.decoder), daemon=True)
        self.thread.start()
        return True, self.status

    def _read(self, proc, decoder):
        tail = b""
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                chunk = tail + chunk
                whole = len(chunk) // 2 * 2
                tail = chunk[whole:]
                samples = np.frombuffer(chunk[:whole], dtype="<i2")
                for msg in decoder.feed(samples):
                    self.log.add(msg)
        finally:
            # Reap rtl_fm, then release the dongle. Releasing while rtl_fm still holds the device would let
            # another screen race it, so the lock comes off only once the child is confirmed reaped.
            from . import sdr
            sdr.terminate_process(proc)
            self._drop_lock()

    def _drop_lock(self):
        if self.lock_fd is not None:
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.thread is not None:
            self.thread.join(timeout=2)
        self.proc = self.thread = None
        self._drop_lock()
        self.status = "Stopped"
