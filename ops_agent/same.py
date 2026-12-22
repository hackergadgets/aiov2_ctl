# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""same: read SAME (Specific Area Message Encoding) weather and emergency alert headers off receiver audio.
RECEIVE ONLY.

NOAA Weather Radio and United States broadcast stations open an alert with a short AFSK data burst, the
Specific Area Message Encoding of 47 CFR 11.31: who sent it, what it is, which counties (FIPS areas), for how
long, when, and from which station. The receiver here already produces a mono audio stream (48 kHz, 16-bit),
so tuned to a weather channel this reads those bursts and nothing else is needed.

This module DECODES only. It does not synthesise or transmit a SAME or EAS burst: there is no modulator here
and nothing imports ops_agent/txguard.py, because generating a genuine-looking alert tone is out of scope. A
synthetic burst is built only inside the test suite, as a signal to feed the decoder, and is marked there as
a test-only source that must never reach an antenna.

The signal (47 CFR 11.31): 520.83 bits a second, a 1 is 2083.3 Hz and a 0 is 1562.5 Hz, eight bits a
character with the low bit first. A burst is sixteen bytes of 0xAB, then the header in ASCII:

    ZCZC-ORG-EEE-PSSCCC-PSSCCC+TTTT-JJJHHMM-LLLLLLLL-

sent three times a second apart, because there is no checksum: a receiver compares the three. Then the
1050 Hz attention tone, the spoken message, and three bursts of NNNN to end it.

How it works:
  1. Each sample is measured against both tones over one bit's length, and the difference is the soft bit.
  2. Six bit clocks a sixth of a bit apart each slice that into bits, hunt for two 0xAB bytes, and then read
     characters until the header is complete or a character is not one a header may hold.
  3. Clocks that read the same burst agree; their answers are one burst. Bursts within a few seconds are one
     alert: two alike are taken as they are, three unlike are voted bit by bit, and a single burst is used
     only if it is a well-formed header (and marked as heard once).

Nothing is guessed: a header that does not fit the form is dropped. Nothing is transmitted.
"""
import calendar
import re
import time

import numpy as np

from . import dongles

BAUD = 520.0 + 5.0 / 6.0
MARK, SPACE = 2083.0 + 1.0 / 3.0, 1562.5
TONE = 1050.0                                   # the attention tone of NOAA Weather Radio
PHASES = 6
MAX_CHARS = 268                                 # the longest header: 31 areas
HEADER = re.compile(
    r"^ZCZC-([A-Z]{3})-([A-Z?]{3})-(\d{6}(?:-\d{6}){0,30})\+(\d{4})-(\d{7})-([A-Z0-9/ ]{8})-$")
OK_CHARS = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-+/ ?")

ORGS = {"WXR": "National Weather Service", "CIV": "Civil authorities", "EAS": "Broadcast station",
        "PEP": "National warning system"}
EVENTS = {
    "TOR": "Tornado Warning", "TOA": "Tornado Watch", "SVR": "Severe Thunderstorm Warning",
    "SVA": "Severe Thunderstorm Watch", "SVS": "Severe Weather Statement", "SPS": "Special Weather Statement",
    "FFW": "Flash Flood Warning", "FFA": "Flash Flood Watch", "FFS": "Flash Flood Statement",
    "FLW": "Flood Warning", "FLA": "Flood Watch", "FLS": "Flood Statement", "CFW": "Coastal Flood Warning",
    "CFA": "Coastal Flood Watch", "HUW": "Hurricane Warning", "HUA": "Hurricane Watch",
    "HLS": "Hurricane Statement", "TRW": "Tropical Storm Warning", "TRA": "Tropical Storm Watch",
    "SSW": "Storm Surge Warning", "SSA": "Storm Surge Watch", "EWW": "Extreme Wind Warning",
    "WSW": "Winter Storm Warning", "WSA": "Winter Storm Watch", "BZW": "Blizzard Warning",
    "SQW": "Snow Squall Warning", "FZW": "Freeze Warning", "HWW": "High Wind Warning", "HWA": "High Wind Watch",
    "DSW": "Dust Storm Warning", "SMW": "Special Marine Warning", "TSW": "Tsunami Warning",
    "TSA": "Tsunami Watch", "EQW": "Earthquake Warning", "VOW": "Volcano Warning", "AVW": "Avalanche Warning",
    "AVA": "Avalanche Watch", "FRW": "Fire Warning", "CEM": "Civil Emergency Message",
    "CDW": "Civil Danger Warning", "EVI": "Evacuate Immediately", "SPW": "Shelter in Place Warning",
    "LAE": "Local Area Emergency", "LEW": "Law Enforcement Warning", "HMW": "Hazardous Materials Warning",
    "NUW": "Nuclear Power Plant Warning", "RHW": "Radiological Hazard Warning",
    "CAE": "Child Abduction Emergency", "BLU": "Blue Alert", "TOE": "911 Telephone Outage",
    "EAN": "National Emergency Message", "NIC": "National Information Center",
    "ADR": "Administrative Message", "NPT": "National Periodic Test", "RMT": "Required Monthly Test",
    "RWT": "Required Weekly Test", "DMO": "Practice or Demonstration", "NMN": "Network Message Notification"}
TESTS = frozenset(("NPT", "RMT", "RWT", "DMO", "NMN", "ADR"))
STATES = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE", "11": "DC",
    "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL", "18": "IN", "19": "IA", "20": "KS", "21": "KY",
    "22": "LA", "23": "ME", "24": "MD", "25": "MA", "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT",
    "31": "NE", "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND", "39": "OH",
    "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD", "47": "TN", "48": "TX", "49": "UT",
    "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI", "56": "WY", "60": "AS", "66": "GU", "69": "MP",
    "72": "PR", "78": "VI"}


def kind_of(event):
    """How loud an event is: 'test', 'warning' (act now), 'watch' (be ready), 'statement', or 'other'."""
    if event in TESTS:
        return "test"
    name = EVENTS.get(event, "")
    if name:
        if name.endswith("Watch"):
            return "watch"
        if name.endswith("Statement"):
            return "statement"
        return "other" if event in ("NIC", "TOE") else "warning"
    return {"W": "warning", "E": "warning", "A": "watch", "S": "statement"}.get(event[2:], "other")


def parse(text, now=None, conf="voted"):
    """A header as a dict, or None when it is not a well-formed one. Times are seconds since 1970 (UTC)."""
    m = HEADER.match(text or "")
    if not m:
        return None
    org, event, areas, dur, when, station = m.groups()
    now = time.time() if now is None else now
    jjj, hh, mm = int(when[:3]), int(when[3:5]), int(when[5:7])
    if not (1 <= jjj <= 366 and hh < 24 and mm < 60 and int(dur[2:]) < 60):
        return None
    year = time.gmtime(now).tm_year
    issued = None
    for y in (year, year - 1, year + 1):                        # the header has no year: the one nearest now
        t = calendar.timegm((y, 1, 1, hh, mm, 0)) + (jjj - 1) * 86400
        if issued is None or abs(t - now) < abs(issued - now):
            issued = t
    lasts = int(dur[:2]) * 3600 + int(dur[2:]) * 60
    areas = areas.split("-")
    return {"raw": text, "org": org, "org_name": ORGS.get(org, org), "event": event,
            "event_name": EVENTS.get(event, "Alert (%s)" % event), "kind": kind_of(event), "areas": areas,
            "states": sorted({STATES.get(a[1:3], a[1:3]) for a in areas}), "issued": issued,
            "expires": issued + lasts, "station": station.strip(), "conf": conf}


def vote(texts):
    """One header from the bursts of an alert, and how sure: ('voted' | 'once', text), or (None, None)."""
    texts = [t for t in texts if t]
    for t in texts:
        if texts.count(t) >= 2 and HEADER.match(t):
            return "voted", t
    if len(texts) >= 3:
        a, b, c = (t.encode("latin-1", "replace") for t in texts[:3])
        if len(a) == len(b) == len(c):
            out = bytes((x & y) | (y & z) | (x & z) for x, y, z in zip(a, b, c)).decode("latin-1")
            if HEADER.match(out):
                return "voted", out
    for t in texts:
        if HEADER.match(t):
            return "once", t
    return None, None


class _Clock:
    """One bit clock: slices soft bits at its own phase and reads bursts."""

    def __init__(self, t0, step):
        self.t, self.step = t0, step
        self.reset()

    def reset(self):
        self.reg, self.state, self.nbit, self.byte, self.chars, self.bad = 0, "hunt", 0, 0, bytearray(), 0

    def bit(self, b, emit, when):
        if self.state == "hunt":
            self.reg = ((self.reg >> 1) | (b << 15)) & 0xFFFF
            if self.reg == 0xABAB:
                self.state, self.nbit, self.byte, self.chars = "read", 0, 0, bytearray()
            return
        self.byte |= b << self.nbit
        self.nbit += 1
        if self.nbit < 8:
            return
        ch, self.nbit, self.byte = self.byte, 0, 0
        if ch == 0xAB and not self.chars:
            return                                              # the rest of the preamble
        self.chars.append(ch)
        n = len(self.chars)
        if n <= 4:
            if not (b"ZCZC".startswith(bytes(self.chars)) or b"NNNN".startswith(bytes(self.chars))):
                self.reset()
            elif bytes(self.chars) == b"NNNN":
                emit(when, "NNNN")
                self.reset()
            return
        # A wrong bit must not lose the burst (the vote mends it), so any character is kept; three in a row
        # that a header cannot hold mean the burst is over.
        self.bad = self.bad + 1 if ch not in OK_CHARS else 0
        if self.bad >= 3:
            if n - 3 >= 38:
                emit(when, self.chars[:-3].decode("latin-1"))
            self.reset()
            return
        plus = self.chars.find(b"+")
        if plus > 0 and self.chars.count(b"-", plus) == 3:      # +TTTT- JJJHHMM- LLLLLLLL-
            emit(when, self.chars.decode("latin-1"))
            self.reset()
        elif n >= MAX_CHARS:
            self.reset()


class Decoder:
    """Feed it the receiver's sound; it collects alerts. `on_alert(dict)` is called for each new one.
    Receive only: this class reads audio, it never produces any."""

    def __init__(self, rate=48000, on_alert=None, clock=time.time):
        self.rate = int(rate)
        self.on_alert, self.clock = on_alert, clock
        self.L = self.rate / BAUD                               # samples a bit
        self.win = int(round(self.L))
        self.n = 0                                              # samples seen
        self.tail = np.zeros((2, self.win - 1), dtype=np.complex128)
        self.clocks = [_Clock(self.win + k * self.L / PHASES, self.L) for k in range(PHASES)]
        self.found = []                                         # (sample time, text) from the clocks, this burst
        self.bursts = []                                        # (sample time, text): one per burst, this alert
        self.alerts = []                                        # parsed, newest last
        self.eom_at = None
        self.tone_run, self.tone_at = 0.0, None
        self.tbuf = np.zeros(0)
        self.level = 0.0
        self.tone_ref = np.exp(-2j * np.pi * TONE / self.rate * np.arange(self.rate // 5))
        self.mix, self.mixn = None, 0                           # exp(-jw.k) for mark and space, grown as needed

    # -- the bits
    def feed(self, pcm):
        """`pcm`: bytes of 16-bit little-endian mono, or an array of numbers already scaled -1..1."""
        if isinstance(pcm, (bytes, bytearray, memoryview)):
            n = len(pcm) - (len(pcm) % 2)
            x = np.frombuffer(bytes(pcm[:n]), dtype="<i2").astype(np.float64) / 32768.0
        else:
            x = np.asarray(pcm, dtype=np.float64)
        if not len(x):
            return
        if not x.any():                                         # the squelch is shut: silence holds no burst
            self.n += len(x)
            for c in self.clocks:
                if c.state != "hunt" or c.reg:
                    c.reset()
                c.t += self.L * np.ceil(max(0.0, self.n - c.t) / self.L)
            self.tail[:] = 0
            self.tone_run, self.level = 0.0, 0.9 * self.level
            self._collect()
            return
        self.level = 0.9 * self.level + 0.1 * float(np.sqrt(np.mean(x * x)))
        self._tone(x)
        if self.mixn < len(x):                                  # grown once, then reused for every block
            kk = np.arange(len(x))
            self.mix = np.stack([np.exp(-2j * np.pi * f / self.rate * kk) for f in (MARK, SPACE)])
            self.mixn = len(x)
        soft = None
        for k, f in enumerate((MARK, SPACE)):
            here = x * self.mix[k][:len(x)]
            here *= np.exp(-2j * np.pi * f / self.rate * self.n)
            mixed = np.concatenate((self.tail[k], here))
            self.tail[k] = mixed[-(self.win - 1):]
            cs = np.cumsum(np.concatenate(([0], mixed)))
            mag = np.abs(cs[self.win:] - cs[:-self.win])        # one value per new sample: the window ending on it
            soft = mag if soft is None else soft - mag
        end = self.n + len(x)
        for c in self.clocks:
            while c.t < end:
                i = int(c.t) - self.n
                if i >= 0:
                    c.bit(1 if soft[i] > 0 else 0, self._emit, c.t)
                c.t += c.step
        self.n = end
        self._collect()

    def _emit(self, when, text):
        self.found.append((when, text))

    def _collect(self):
        """Clocks' answers -> bursts -> alerts, by the sound's own time."""
        now = self.n
        if self.found and now - self.found[0][0] > 0.25 * self.rate:    # every clock has spoken on this burst
            texts = [t for _w, t in self.found]
            best = max(set(texts), key=lambda t: (texts.count(t), bool(HEADER.match(t))))
            when = self.found[0][0]
            self.found = []
            if best == "NNNN":
                self.eom_at = self.clock()
            else:
                self.bursts.append((when, best))
        texts = [t for _w, t in self.bursts]
        alike = any(texts.count(t) >= 2 and HEADER.match(t) for t in texts)
        # a long header takes five seconds to send, and one of the three may be lost: wait for the next
        if self.bursts and (alike or len(self.bursts) >= 3 or now - self.bursts[-1][0] > 14.0 * self.rate):
            conf, text = vote(texts)
            self.bursts = []
            a = parse(text, self.clock(), conf) if text else None
            if a and not any(o["raw"] == a["raw"] for o in self.alerts[-8:]):
                a["heard"] = self.clock()
                self.alerts.append(a)
                del self.alerts[:-40]
                if self.on_alert:
                    self.on_alert(a)

    # -- the attention tone
    def _tone(self, x):
        self.tbuf = np.concatenate((self.tbuf, x))
        blk = self.rate // 5                                    # a fifth of a second
        while len(self.tbuf) >= blk:
            b, self.tbuf = self.tbuf[:blk], self.tbuf[blk:]
            power = float(np.dot(b, b))
            at = np.abs(np.dot(b, self.tone_ref)) ** 2 * 2 / blk
            if power > 1e-4 * blk and at > 0.6 * power:         # most of the sound is that one note
                self.tone_run += 0.2
                if self.tone_run >= 3.0:
                    self.tone_at = self.clock()
            else:
                self.tone_run = 0.0

    def active(self, now=None):
        """The alerts still in force, loudest kind first."""
        now = self.clock() if now is None else now
        rank = {"warning": 0, "watch": 1, "statement": 2, "other": 3, "test": 4}
        return sorted((a for a in self.alerts if a["expires"] > now),
                      key=lambda a: (rank[a["kind"]], -a["issued"]))


# -- a live receiver run (#502): rtl_fm on a weather channel, its audio fed to a Decoder. RECEIVE ONLY.
WX_CHANNELS_MHZ = (162.400, 162.425, 162.450, 162.475, 162.500, 162.525, 162.550)
SAME_RATE = 48000


def rtl_fm_command(freq_mhz=162.550, rate=SAME_RATE, ppm=0, gain_db=None):
    """rtl_fm in narrow FM on one NOAA weather channel, 16-bit mono at `rate` on stdout."""
    argv = ["rtl_fm", "-M", "fm", "-f", str(int(round(float(freq_mhz) * 1e6))), "-s", str(int(rate)),
            "-p", str(int(ppm or 0))]
    if gain_db is not None:
        argv += ["-g", str(gain_db)]
    return argv + ["-"]


class SameRunner:
    """Runs rtl_fm over the shared dongle lock and feeds a Decoder from a reader thread. start() returns
    (ok, message) and fails closed: a busy dongle, a missing rtl_fm or any lock error refuses to start."""

    def __init__(self, popen=None, run=None, decoder=None):
        import subprocess
        self.popen = popen or subprocess.Popen
        self.run = run or subprocess.run
        self.decoder = decoder or Decoder(SAME_RATE)
        self.proc = self.thread = self.lock_fd = None
        self.status = "Stopped"

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, freq_mhz=162.550, ppm=0, gain_db=None):
        import subprocess
        import threading
        if self.running():
            return True, self.status
        from . import sensors433
        helper = sensors433.Rtl433Runner(None, popen=self.popen, run=self.run)
        try:
            conflicts = helper._conflicts()
        except Exception:
            conflicts = []
        if conflicts:
            self.status = "Busy: %s has the dongle" % ", ".join(conflicts[:3])
            return False, self.status
        if not helper._take_lock():
            self.status = "Busy: another screen has the dongle"
            return False, self.status
        self.lock_fd, helper.lock_fd = helper.lock_fd, None
        try:
            self.proc = self.popen(dongles.with_device(rtl_fm_command(freq_mhz, ppm=ppm, gain_db=gain_db)),
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            self._drop_lock()
            self.status = "rtl_fm not found (apt install rtl-sdr)"
            return False, self.status
        except OSError as exc:
            self._drop_lock()
            self.status = "Could not start rtl_fm: %s" % exc
            return False, self.status
        self.status = "Listening on %.3f MHz" % float(freq_mhz)
        self.thread = threading.Thread(target=self._read, args=(self.proc,), daemon=True)
        self.thread.start()
        return True, self.status

    def _read(self, proc):
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                self.decoder.feed(chunk)
        except (OSError, ValueError):
            pass
        finally:
            from . import sdr
            sdr.terminate_process(proc)
            self._drop_lock()

    def _drop_lock(self):
        if self.lock_fd is not None:
            import os
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            from . import sdr
            sdr.terminate_process(proc)
        if self.thread is not None:
            self.thread.join(timeout=2)
        self.thread = None
        self._drop_lock()
        self.status = "Stopped"
