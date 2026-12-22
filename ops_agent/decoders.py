"""
Decoder runners for the airband, radiosondes and pagers: ACARS (acarsdec), VDL Mode 2 (dumpvdl2), radiosondes
(rtl_fm into the rs1729 decoders) and POCSAG and FLEX pagers (rtl_fm into multimon-ng).

Each decoder is a small adapter: an argv builder, a line parser that turns the tool's output into a plain dict
event, and a shared runner that owns the dongle while it runs. Programs are started with argv lists, chained
with pipes in Python where a pipeline is needed, and never through a shell. Every frequency is validated as a
number in its band before it goes anywhere near a command line, which closes the injection hole in Spectral's
digi-sonde (it built a `bash -c` string from the MHz argument).

The dongle has a single owner. The runner refuses while another SDR program is running and holds the same per
device lock as the rtl_433 screen and the CLI (see sensors433.py), released on stop. Receive only: none of these
programs can transmit.

Pagers carry personal data. By default message text is not kept: an event says who was paged, by which
standard, and how long the message was. Text is kept only when the caller opts in, and then capped.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
The decoder choices, rs1729 flags per sonde type and multimon-ng output patterns come from his digi-acars,
digi-vdl2, digi-sonde and signalling.py. acarsdec, dumpvdl2, the rs1729 decoders, multimon-ng, rtl-sdr and sox
are separate programs under their own licences (mostly GPL), installed separately and only run as processes.
"""
import collections
import json
import re
import shutil
import subprocess
import threading
import time

from . import dongles, sensors433

# UK and Europe defaults. ACARS in Europe sits on 131.525 / 131.725 / 131.825 / 131.850 (131.725 is the
# busiest); acarsdec needs its channels within about 2 MHz of each other, which these are.
ACARS_EU_MHZ = (131.525, 131.725, 131.825, 131.850)
ACARS_NA_MHZ = (131.550, 130.025, 130.425, 130.450, 131.125)     # Spectral's North American set
ACARS_REGIONS = {"uk": ACARS_EU_MHZ, "eu": ACARS_EU_MHZ, "na": ACARS_NA_MHZ}
ACARS_BAND = (118.0, 137.0)

# VDL2: 136.975 is the Common Signalling Channel worldwide; 136.725, 136.775 and 136.875 are used in Europe.
VDL2_EU_MHZ = (136.975, 136.875, 136.775, 136.725)
VDL2_BAND = (136.0, 137.0)

SONDE_BAND = (400.0, 406.1)
# type: (decoder program, its flags), from Spectral's digi-sonde
SONDE_TYPES = {
    "rs41": ("rs41mod", ("--ptu", "-vx")),
    "rs92": ("rs92mod", ("--ptu", "-vx")),
    "dfm": ("dfm09mod", ("--ptu", "-vx")),
    "m10": ("m10mod", ("--ptu", "-vv")),
    "mp3h1": ("mp3h1mod", ("--ptu", "-vx")),
    "lms6": ("lms6Xmod", ("--vit2", "-vx")),
}

PAGER_BAND = (24.0, 1000.0)
PAGER_DEMODS = ("POCSAG512", "POCSAG1200", "POCSAG2400")
FLEX_DEMODS = ("FLEX",)
MULTIMON_RATE = 22050             # multimon-ng reads raw audio at exactly this and takes no rate argument
PAGER_TEXT_CAP = 200

DEFAULT_GAIN_DB = 40.0
EVENTS_KEPT = 500
MAX_LINE = 65536


def validate_mhz(value, band):
    """A frequency in MHz as a float inside band (lo, hi), or ValueError. Accepts numbers or numeric strings
    only: anything else (spaces, semicolons, suffixes) is refused, so it can never smuggle in a command."""
    if isinstance(value, bool):
        raise ValueError("not a frequency")
    if isinstance(value, str):
        if not re.fullmatch(r"\d{1,4}(\.\d{1,6})?", value.strip()):
            raise ValueError("not a frequency in MHz: %r" % value[:20])
        value = value.strip()
    try:
        mhz = float(value)
    except (TypeError, ValueError):
        raise ValueError("not a frequency in MHz")
    if not (band[0] <= mhz <= band[1]):
        raise ValueError("%.3f MHz is outside %.1f to %.1f MHz" % (mhz, band[0], band[1]))
    return mhz


def _gain(gain_db):
    g = float(gain_db)
    if not (0.0 <= g <= 60.0):
        raise ValueError("gain must be 0 to 60 dB")
    return g


def _dev(device):
    d = int(device)
    if d < 0 or d > 16:
        raise ValueError("bad device index")
    return d


# ------------------------------------------------------------------------------------------- argv builders

def acars_command(channels_mhz=None, region="uk", gain_db=DEFAULT_GAIN_DB, device=0):
    chans = [validate_mhz(c, ACARS_BAND) for c in (channels_mhz or ACARS_REGIONS.get(region, ACARS_EU_MHZ))]
    if not chans or len(chans) > 8:
        raise ValueError("ACARS takes 1 to 8 channels")
    if max(chans) - min(chans) > 2.0:
        raise ValueError("ACARS channels must sit within 2 MHz of each other")
    return [["acarsdec", "-o", "4", "-g", "%g" % _gain(gain_db), "-r", str(_dev(device))]
            + ["%.3f" % c for c in chans]]


def vdl2_command(channels_mhz=VDL2_EU_MHZ, gain_db=DEFAULT_GAIN_DB, device=0):
    chans = [validate_mhz(c, VDL2_BAND) for c in channels_mhz]
    if not chans or len(chans) > 8:
        raise ValueError("VDL2 takes 1 to 8 channels")
    # dumpvdl2 takes Hz, not MHz
    return [["dumpvdl2", "--rtlsdr", str(_dev(device)), "--gain", "%g" % _gain(gain_db),
             "--output", "decoded:json:file:path=-"] + [str(int(round(c * 1e6))) for c in chans]]


def _rtl_fm(mhz, rate, gain_db, device, ppm=0):
    argv = ["rtl_fm", "-d", str(_dev(device)), "-f", "%.4fM" % mhz, "-M", "fm", "-s", str(int(rate)),
            "-g", "%g" % _gain(gain_db)]
    if ppm:
        argv += ["-p", str(int(ppm))]
    return argv + ["-"]


def sonde_command(mhz, sonde_type="rs41", gain_db=DEFAULT_GAIN_DB, device=0, ppm=0):
    """rtl_fm | sox (adds the WAV header) | rs1729 decoder, as three argv lists."""
    mhz = validate_mhz(mhz, SONDE_BAND)
    if sonde_type not in SONDE_TYPES:
        raise ValueError("unknown sonde type; the types are %s" % ", ".join(SONDE_TYPES))
    dec, flags = SONDE_TYPES[sonde_type]
    return [_rtl_fm(mhz, 48000, gain_db, device, ppm),
            ["sox", "-t", "raw", "-r", "48k", "-e", "signed", "-b", "16", "-c", "1", "-", "-t", "wav", "-"],
            [dec] + list(flags)]


def pager_command(mhz, flex=False, gain_db=DEFAULT_GAIN_DB, device=0, ppm=0):
    """rtl_fm at multimon-ng's exact 22050 rate | multimon-ng with the POCSAG (and optionally FLEX) demods."""
    mhz = validate_mhz(mhz, PAGER_BAND)
    mm = ["multimon-ng", "-t", "raw", "-q", "-c"]
    for d in PAGER_DEMODS + (FLEX_DEMODS if flex else ()):
        mm += ["-a", d]
    return [_rtl_fm(mhz, MULTIMON_RATE, gain_db, device, ppm), mm + ["-"]]


# ----------------------------------------------------------------------------------------------- parsers

def parse_acars(line):
    """An acarsdec -o 4 JSON line as an event, or None."""
    try:
        d = json.loads(line)
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    return {"kind": "acars", "time": d.get("timestamp"), "freq_mhz": d.get("freq"),
            "flight": (d.get("flight") or "").strip(), "reg": (d.get("tail") or "").strip(".").strip(),
            "label": d.get("label"), "text": (d.get("text") or "")[:500], "level": d.get("level")}


def parse_vdl2(line):
    """A dumpvdl2 decoded:json line as an event, or None."""
    try:
        d = json.loads(line)
    except ValueError:
        return None
    v = d.get("vdl2") if isinstance(d, dict) else None
    if not isinstance(v, dict):
        return None
    avlc = v.get("avlc") or {}
    src = (avlc.get("src") or {})
    acars = avlc.get("acars") or {}
    t = v.get("t") or {}
    return {"kind": "vdl2", "time": t.get("sec"), "freq_mhz": (v.get("freq") or 0) / 1e6,
            "src": src.get("addr"), "src_type": src.get("type"),
            "dst": (avlc.get("dst") or {}).get("addr"),
            "flight": (acars.get("flight") or "").strip(), "reg": (acars.get("reg") or "").strip(".").strip(),
            "label": acars.get("label"), "text": (acars.get("msg_text") or "")[:500],
            "sig_db": v.get("sig_level")}


_SONDE_SERIAL = re.compile(r"\(([A-Z0-9\-]{4,16})\)")
_SONDE_NUM = {k: re.compile(r"\b%s\s*[:=]\s*(-?\d+(?:\.\d+)?)" % k)
              for k in ("lat", "lon", "alt", "vH", "vV", "D", "T", "RH")}


def parse_sonde(line):
    """An rs1729 decoder line (text, or its --json line) as an event with serial, lat, lon, alt, temp_c,
    humidity; None when it has no position."""
    line = line.strip()
    if line.startswith("{"):
        try:
            d = json.loads(line)
        except ValueError:
            return None
        if "lat" not in d or "lon" not in d:
            return None
        return {"kind": "sonde", "serial": d.get("id"), "frame": d.get("frame"), "time": d.get("datetime"),
                "lat": d.get("lat"), "lon": d.get("lon"), "alt": d.get("alt"), "climb": d.get("vel_v"),
                "speed": d.get("vel_h"), "heading": d.get("heading"), "temp_c": d.get("temp"),
                "humidity": d.get("humidity"), "type": d.get("type")}
    vals = {}
    for k, rx in _SONDE_NUM.items():
        m = rx.search(line)
        if m:
            vals[k] = float(m.group(1))
    if "lat" not in vals or "lon" not in vals:
        return None
    m = _SONDE_SERIAL.search(line)
    return {"kind": "sonde", "serial": m.group(1) if m else None, "lat": vals["lat"], "lon": vals["lon"],
            "alt": vals.get("alt"), "climb": vals.get("vV"), "speed": vals.get("vH"),
            "heading": vals.get("D"), "temp_c": vals.get("T"), "humidity": vals.get("RH")}


# from Spectral's signalling.py
RE_POCSAG = re.compile(r"^(POCSAG\d+):\s*Address:\s*(\d+)\s*Function:\s*(\d+)(?:\s*(Alpha|Numeric):\s*(.*))?$")
RE_FLEX = re.compile(r"^(FLEX(?:_NEXT)?):\s*(.*?)\[(\d+)\]\s*(\S+)?\s*(.*)$")
_PREFIX = re.compile(r"(?=(?:%s):)" % "|".join(PAGER_DEMODS + ("FLEX_NEXT", "FLEX")))


def split_multimon(text):
    """multimon-ng's demodulators share one stream and do not always end a line, so split on each decoder's
    own prefix rather than on newlines (Spectral's fix)."""
    return [p.strip() for p in _PREFIX.split(text) if p.strip()]


def parse_pager(line, keep_text=False):
    """A multimon-ng POCSAG or FLEX line as an event, or None. Without keep_text the message text is dropped
    and only its length kept."""
    m = RE_POCSAG.match(line.strip())
    if m:
        ev = {"kind": "pager", "standard": m.group(1), "address": int(m.group(2)),
              "function": int(m.group(3)), "type": (m.group(4) or "tone").lower()}
        msg = (m.group(5) or "").strip()
    else:
        m = RE_FLEX.match(line.strip())
        if not m:
            return None
        ev = {"kind": "pager", "standard": m.group(1), "address": int(m.group(3)), "function": None,
              "type": (m.group(4) or "").strip().lower()}
        msg = (m.group(5) or "").strip()
    ev["length"] = len(msg)
    if keep_text:
        ev["text"] = msg[:PAGER_TEXT_CAP]
    return ev


# ------------------------------------------------------------------------------------------------ decoders

class Decoder:
    """name, the programs it needs, its argv pipeline and its parser."""

    def __init__(self, name, pipeline, parser, split=None):
        self.name = name
        self.pipeline = pipeline
        self.parser = parser
        self.split = split

    def needs(self):
        return [argv[0] for argv in self.pipeline]

    def resolve_pipeline(self, which=shutil.which):
        """Resolve an optional local decoder build for this run only. Keep the original commands reusable."""
        pipeline, missing = [], []
        for argv in self.pipeline:
            name = argv[0]
            if not which(name):
                local = None
                if name == "rs41mod":
                    from . import rs41_setup
                    local = rs41_setup.local_binary()
                elif name == "dumpvdl2":
                    from . import vdl2_setup
                    local = vdl2_setup.local_binary()
                elif name == "acarsdec":
                    from . import acars_setup
                    local = acars_setup.local_binary()
                if local:
                    argv = [local, *argv[1:]]
                else:
                    missing.append(name)
            pipeline.append(argv)
        return pipeline, missing

    def missing(self, which=shutil.which):
        return self.resolve_pipeline(which)[1]

    def parse(self, line):
        parts = self.split(line) if self.split else [line]
        return [ev for ev in (self.parser(p) for p in parts) if ev]


def acars(**kw):
    return Decoder("ACARS", acars_command(**kw), parse_acars)


def vdl2(**kw):
    return Decoder("VDL2", vdl2_command(**kw), parse_vdl2)


def sonde(mhz, **kw):
    return Decoder("Radiosonde", sonde_command(mhz, **kw), parse_sonde)


def pager(mhz, keep_text=False, **kw):
    return Decoder("Pager", pager_command(mhz, **kw), lambda ln: parse_pager(ln, keep_text), split_multimon)


class DecoderRunner:
    """Runs one decoder pipeline behind the SDR lock, parses its output in a reader thread and keeps a capped
    list of events. start() returns (ok, message); stop() ends every process and releases the lock."""

    def __init__(self, decoder, on_event=None, popen=subprocess.Popen, run=subprocess.run,
                 which=shutil.which, clock=time.time, events_kept=EVENTS_KEPT):
        self.decoder = decoder
        self.on_event = on_event
        self.popen = popen
        self.run = run
        self.which = which
        self.clock = clock
        self.events = collections.deque(maxlen=events_kept)
        self.procs = []
        self.thread = None
        self.lock_fd = None
        self.status = "Stopped"
        self._mutex = threading.Lock()

    def running(self):
        return bool(self.procs) and self.procs[-1].poll() is None

    def _conflicts(self):
        try:
            out = self.run(["ps", "-eo", "comm="], capture_output=True, text=True, timeout=1).stdout
        except Exception:
            return []
        return sensors433.detect_conflicts(out)

    def _take_lock(self):
        import fcntl
        import os
        try:
            fd = os.open(sensors433._lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return False          # cannot open the lock file: refuse rather than assume the dongle is free
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return False          # held by another screen, or the lock call failed: refuse either way
        self.lock_fd = fd
        return True

    def _drop_lock(self):
        import os
        if self.lock_fd is not None:
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None

    def start(self):
        if self.running():
            return True, self.status
        pipeline, missing = self.decoder.resolve_pipeline(self.which)
        if missing:
            self.status = "Not installed: %s" % ", ".join(missing)
            return False, self.status
        busy = self._conflicts()
        if busy:
            self.status = "Busy: %s has the dongle" % ", ".join(busy[:3])
            return False, self.status
        if not self._take_lock():
            self.status = "Busy: another screen has the dongle"
            return False, self.status
        try:
            prev = None
            for i, argv in enumerate(pipeline):
                last = i == len(pipeline) - 1
                p = self.popen(dongles.with_device(argv), stdin=prev.stdout if prev else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=last, bufsize=1 if last else -1)
                if prev is not None and prev.stdout is not None:
                    prev.stdout.close()          # the next process owns the pipe now
                self.procs.append(p)
                prev = p
        except OSError as exc:
            self.stop()
            self.status = "Could not start %s: %s" % (self.decoder.name, exc)
            return False, self.status
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.status = "Listening: %s" % self.decoder.name
        self.thread.start()
        return True, self.status

    def _read(self):
        proc = self.procs[-1] if self.procs else None
        try:
            out = proc.stdout if proc is not None else None
            for line in out or ():
                if len(line) > MAX_LINE:
                    continue
                self.feed(line)
        except (OSError, ValueError):
            pass
        # Once the final stage has exited, tear the whole pipeline down and release the lock,
        # clean exit or not, or a restart would fail against our own held lock.
        if proc is not None and proc.poll() is not None and self.procs and self.procs[-1] is proc:
            self.stop()

    def feed(self, line):
        for ev in self.decoder.parse(line):
            ev.setdefault("seen", self.clock())
            with self._mutex:
                self.events.append(ev)
            if self.on_event:
                self.on_event(ev)

    def recent(self, n=50):
        with self._mutex:
            return list(self.events)[-n:]

    def stop(self):
        for p in reversed(self.procs):
            try:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        try:
                            p.wait(timeout=2)   # confirm the process is reaped before the lock is freed
                        except subprocess.TimeoutExpired:
                            pass
            except Exception:
                pass
        self.procs = []
        self._drop_lock()
        self.status = "Stopped"
