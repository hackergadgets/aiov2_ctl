"""
The HFDL screen backend: aircraft datalink on HF (2 to 22 MHz) decoded by dumphfdl, grouped into
flights with their last position, a capped message history and per ground station counts.

It runs dumphfdl with decoded JSON on stdout and reads one JSON object per line. Each frame carries the
channel frequency, signal level and a source and destination (an aircraft or a ground station). Frames
from aircraft are grouped by ICAO address when known, otherwise by flight id or HFDL aircraft id. Ground
station squitters (SPDUs) advertise which frequencies each station is using, so the frequency table below
is only a starting point and is updated from what is actually heard.

The upconverter note: a plain RTL-SDR cannot tune below about 24 MHz. HF needs either direct sampling
(direct_samp=2 on an RTL-SDR Blog V3 or V4 through SoapySDR) or an upconverter such as a 125 MHz Ham It
Up. With an upconverter set UPCONVERTER_OFFSET_KHZ via start(offset_khz=...): every tuned frequency is
shifted up by the offset and the receiver frequency in decoded frames is shifted back down, so the screen always
shows true HF frequencies.

The dongle has a single owner, shared exactly as sensors433.py does: the same conflict list, the same
per device lock and the SDR engine's error rules. Receive only: HFDL ground stations and aircraft
transmit, this only listens.

Everything above HfdlRunner is pure (parsing, grouping, counting), so it can be tested without a screen
or a dongle.
"""
import collections
import json
import os
import shutil
import subprocess
import threading
import time

from . import dongles, sensors433

HISTORY_LEN = 50                  # messages kept per flight
MAX_FLIGHTS = 300                 # flights beyond this are dropped, oldest first
MAX_MESSAGES = 500                # global message log
AGE_OUT_S = 60 * 60               # a flight heard nothing for this long is forgotten
MAX_LINE = 65536
SAMPLE_RATE = 256000              # dumphfdl's usual choice for a handful of nearby channels
SPAN_KHZ = 230                    # channels in one run must fit inside the sample rate, with margin
DIRECT_SAMPLING = "direct_samp=2"

# Ground stations: id -> (name, commonly published frequencies in kHz). A starting point only; frequencies
# advertised in squitters replace these as soon as one is heard.
GROUND_STATIONS = {
    1: ("San Francisco, USA", (2947, 4669, 6565, 8912, 10093, 11348, 13312, 17919, 21934)),
    2: ("Molokai, Hawaii", (3404, 5583, 8843, 10081, 11312, 13321, 17934, 21937)),
    3: ("Reykjavik, Iceland", (3116, 3494, 5720, 8977, 11184, 13315, 15025, 17985)),
    4: ("Riverhead, USA", (3455, 5527, 6646, 8936, 10096, 11387, 13276, 15025, 17901)),
    5: ("Auckland, New Zealand", (2878, 5583, 8885, 10081, 13324, 15025, 17916)),
    6: ("Hat Yai, Thailand", (3434, 6535, 8825, 11285, 13342, 17964, 21931)),
    7: ("Shannon, Ireland", (2998, 3455, 5547, 8942, 10081, 11384, 13321, 15025, 17901)),
    8: ("Johannesburg, South Africa", (3016, 4681, 6529, 8834, 11321, 13303, 17922, 21949)),
    9: ("Barrow, Alaska", (4672, 6559, 8891, 11294, 13330, 17985, 21928)),
    10: ("Muan, South Korea", (2941, 4687, 6535, 8828, 11327, 13300, 17928, 21931)),
    11: ("Albrook, Panama", (2986, 4654, 6550, 8909, 11309, 13315, 17958)),
    13: ("Santa Cruz, Bolivia", (2992, 4687, 6649, 8957, 11303, 13321, 17928, 21997)),
    14: ("Krasnoyarsk, Russia", (3007, 4693, 6641, 8970, 10066, 11360, 13351, 17949, 21982)),
    15: ("Al Muharraq, Bahrain", (2944, 4660, 6638, 8951, 11354, 13324, 17967, 21946)),
    16: ("Agana, Guam", (3034, 4690, 6646, 8927, 10087, 11318, 13312, 17919, 21928)),
    17: ("Canarias, Spain", (3007, 4693, 6556, 8957, 10063, 11348, 13336, 17940, 21952)),
}

# Presets for a UK listener: (label, kHz tuple), each fitting inside SPAN_KHZ.
PRESETS = (
    ("8 MHz band (Shannon, Reykjavik, Canarias)", (8942, 8957, 8977)),
    ("11 MHz band (Shannon, Canarias, Reykjavik)", (11184, 11348, 11384)),
    ("13 MHz band (Shannon, Reykjavik, Canarias)", (13315, 13321, 13336)),
    ("5 MHz band (Shannon, Reykjavik)", (5547, 5720)),
)


def station_name(gs_id, learned=None):
    if learned and gs_id in learned and learned[gs_id].get("name"):
        return learned[gs_id]["name"]
    entry = GROUND_STATIONS.get(gs_id)
    return entry[0] if entry else f"Ground station {gs_id}"


def fits_span(freqs_khz, span_khz=SPAN_KHZ):
    return bool(freqs_khz) and max(freqs_khz) - min(freqs_khz) <= span_khz


def centre_khz(freqs_khz):
    return (max(freqs_khz) + min(freqs_khz)) / 2.0


def dumphfdl_command(freqs_khz, ppm=0, gain_db=None, offset_khz=0, direct_sampling=False,
                     device="driver=rtlsdr"):
    """argv for dumphfdl. Frequencies are true HF kHz; the offset is added for an upconverter."""
    freqs = sorted(int(round(float(f))) for f in freqs_khz)
    tuned = [f + int(offset_khz) for f in freqs]
    argv = ["dumphfdl", "--soapysdr", device, "--sample-rate", str(SAMPLE_RATE),
            "--centerfreq", f"{centre_khz(tuned):g}", "--freq-correction", str(int(ppm))]
    if gain_db is not None:
        argv += ["--gain", f"{float(gain_db):g}"]
    if direct_sampling:
        argv += ["--device-settings", DIRECT_SAMPLING]
    argv += ["--output", "decoded:json:file:path=-"]
    argv += [str(f) for f in tuned]
    return argv


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _find(obj, key):
    """First value for key anywhere in nested dicts and lists (dumphfdl nests by protocol layer)."""
    stack = [obj]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, dict):
            if key in cur:
                return cur[key]
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


def parse_line(line, offset_khz=0):
    """One dumphfdl JSON line -> a flat frame dict, or None."""
    if not line or len(line) > MAX_LINE:
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    hf = obj.get("hfdl") if isinstance(obj, dict) else None
    if not isinstance(hf, dict):
        return None
    t = hf.get("t") or {}
    ts = _num(t.get("sec")) if isinstance(t, dict) else None
    freq = _num(hf.get("freq"))
    freq_khz = None if freq is None else freq / 1000.0 - offset_khz
    frame = {"time": ts, "freq_khz": freq_khz, "sig": _num(hf.get("sig_level")),
             "noise": _num(hf.get("noise_level")), "kind": None, "src": None, "dst": None,
             "gs_id": None, "flight": None, "reg": None, "icao": None, "ac_id": None,
             "lat": None, "lon": None, "text": None, "label": None, "msg_type": None,
             "gs_freqs": {}}
    pdu = hf.get("spdu") if isinstance(hf.get("spdu"), dict) else hf.get("lpdu")
    if isinstance(hf.get("spdu"), dict):
        frame["kind"] = "squitter"
    elif isinstance(hf.get("lpdu"), dict):
        frame["kind"] = "lpdu"
    else:
        return frame
    src = pdu.get("src") or {}
    dst = pdu.get("dst") or {}
    frame["src"], frame["dst"] = src.get("type"), dst.get("type")
    for end in (src, dst):
        if str(end.get("type", "")).lower().startswith("ground") and frame["gs_id"] is None:
            frame["gs_id"] = end.get("id")
        if str(end.get("type", "")).lower().startswith("aircraft") and frame["ac_id"] is None:
            frame["ac_id"] = end.get("id")
    if frame["kind"] == "squitter":
        for gs in pdu.get("gs_status") or []:
            gid = (gs.get("gs") or {}).get("id") if isinstance(gs.get("gs"), dict) else gs.get("id")
            fl = gs.get("freqs") or []
            khz = []
            for f in fl:
                v = _num(f.get("freq") if isinstance(f, dict) else f)
                if v is not None:
                    khz.append(v)  # Advertised channels are already on-air frequencies.
            if gid is not None:
                frame["gs_freqs"][gid] = {"name": (gs.get("gs") or {}).get("name")
                                          if isinstance(gs.get("gs"), dict) else None,
                                          "freqs": sorted(khz)}
        return frame
    ac_info = _find(pdu, "ac_info")
    if isinstance(ac_info, dict):
        frame["icao"] = ac_info.get("icao")
    flight = _find(pdu, "flight_id")
    acars = _find(pdu, "acars")
    if isinstance(acars, dict):
        frame["reg"] = (acars.get("reg") or "").lstrip(".") or None
        flight = flight or acars.get("flight")
        frame["text"] = acars.get("msg_text")
        frame["label"] = acars.get("label")
    frame["flight"] = flight.strip() if isinstance(flight, str) and flight.strip() else None
    pos = _find(pdu, "pos")
    if isinstance(pos, dict):
        lat, lon = _num(pos.get("lat")), _num(pos.get("lon"))
        if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
            frame["lat"], frame["lon"] = lat, lon
    hfn = pdu.get("hfnpdu")
    if isinstance(hfn, dict) and isinstance(hfn.get("type"), dict):
        frame["msg_type"] = hfn["type"].get("name")
    elif isinstance(pdu.get("type"), dict):
        frame["msg_type"] = pdu["type"].get("name")
    return frame


def flight_key(frame):
    if frame.get("icao"):
        return "icao:" + str(frame["icao"]).upper()
    if frame.get("flight"):
        return "flt:" + frame["flight"].upper()
    if frame.get("ac_id") is not None and frame.get("gs_id") is not None:
        return f"ac:{frame['gs_id']}:{frame['ac_id']}"
    return None


class Flight:
    def __init__(self, key, history_len=HISTORY_LEN):
        self.key = key
        self.flight = self.reg = self.icao = None
        self.lat = self.lon = None
        self.pos_time = None
        self.first = self.last = None
        self.count = 0
        self.gs_id = None
        self.freq_khz = None
        self.sig = None
        self.messages = collections.deque(maxlen=history_len)
        self.track = collections.deque(maxlen=history_len)

    def add(self, frame, now):
        self.first = self.first or now
        self.last = now
        self.count += 1
        for attr in ("flight", "reg", "icao", "gs_id", "freq_khz", "sig"):
            if frame.get(attr) is not None:
                setattr(self, attr, frame[attr])
        if frame.get("lat") is not None:
            self.lat, self.lon, self.pos_time = frame["lat"], frame["lon"], now
            self.track.append((now, frame["lat"], frame["lon"]))
        if frame.get("text") or frame.get("msg_type"):
            self.messages.append({"time": now, "type": frame.get("msg_type"), "label": frame.get("label"),
                                  "text": frame.get("text")})


class HfdlTracker:
    """Thread safe store of flights, ground station counts, learned frequencies and a message log."""

    def __init__(self, history_len=HISTORY_LEN, max_flights=MAX_FLIGHTS, age_out_s=AGE_OUT_S,
                 max_messages=MAX_MESSAGES, clock=time.time):
        self.history_len, self.max_flights, self.age_out_s = history_len, max_flights, age_out_s
        self.clock = clock
        self.offset_khz = 0
        self.flights = collections.OrderedDict()
        self.messages = collections.deque(maxlen=max_messages)
        self.gs_counts = collections.Counter()
        self.freq_counts = collections.Counter()
        self.learned = {}
        self.frames = 0
        self.lock = threading.Lock()

    def add_line(self, line, now=None):
        frame = parse_line(line, self.offset_khz)
        if frame is not None:
            self.add_frame(frame, now)
        return frame

    def add_frame(self, frame, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            self.frames += 1
            if frame.get("gs_id") is not None:
                self.gs_counts[frame["gs_id"]] += 1
            if frame.get("freq_khz") is not None:
                self.freq_counts[round(frame["freq_khz"])] += 1
            for gid, info in frame.get("gs_freqs", {}).items():
                self.learned[gid] = info
            key = flight_key(frame) if frame.get("kind") == "lpdu" else None
            if key is None:
                return
            fl = self.flights.pop(key, None) or Flight(key, self.history_len)
            fl.add(frame, now)
            self.flights[key] = fl
            if frame.get("text") or frame.get("msg_type"):
                self.messages.append({"time": now, "key": key, "flight": fl.flight, "reg": fl.reg,
                                      "gs_id": frame.get("gs_id"), "freq_khz": frame.get("freq_khz"),
                                      "type": frame.get("msg_type"), "text": frame.get("text")})
            while len(self.flights) > self.max_flights:
                self.flights.popitem(last=False)

    def age_out(self, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            for key in [k for k, f in self.flights.items() if now - f.last > self.age_out_s]:
                del self.flights[key]

    def station_frequencies(self, gs_id):
        with self.lock:
            if gs_id in self.learned and self.learned[gs_id].get("freqs"):
                return tuple(self.learned[gs_id]["freqs"])
        entry = GROUND_STATIONS.get(gs_id)
        return entry[1] if entry else ()

    def station_rows(self):
        """[(gs_id, name, frames heard)] busiest first, including known stations not yet heard."""
        with self.lock:
            ids = set(GROUND_STATIONS) | set(self.gs_counts) | set(self.learned)
            rows = [(g, station_name(g, self.learned), self.gs_counts.get(g, 0)) for g in ids]
        return sorted(rows, key=lambda r: (-r[2], r[0]))

    def flight_rows(self, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            rows = [{"key": f.key, "flight": f.flight, "reg": f.reg, "icao": f.icao, "lat": f.lat,
                     "lon": f.lon, "gs": station_name(f.gs_id, self.learned) if f.gs_id is not None else None,
                     "freq_khz": f.freq_khz, "sig": f.sig, "count": f.count, "age": now - f.last,
                     "position_time": f.pos_time, "messages": len(f.messages)} for f in self.flights.values()]
        return sorted(rows, key=lambda r: r["age"])

    def positions(self):
        with self.lock:
            return [(f.key, f.flight or f.reg or f.icao, f.lat, f.lon) for f in self.flights.values()
                    if f.lat is not None]


class HfdlRunner:
    """Runs dumphfdl in a reader thread and feeds an HfdlTracker. start() returns (ok, message)."""

    def __init__(self, tracker, popen=subprocess.Popen, run=subprocess.run):
        self.tracker = tracker
        self.popen, self.run = popen, run
        self.proc = None
        self.thread = None
        self.stderr_thread = None
        self.lock_fd = None
        self.status = "Stopped"
        self.error_kind = None
        self._stderr_tail = collections.deque(maxlen=20)
        # The dongle lock and conflict check are sensors433's, so both screens share one owner.
        self._helper = sensors433.Rtl433Runner(tracker=None, run=run)

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, freqs_khz, offset_khz=0, direct_sampling=False):
        if self.running():
            return True, self.status
        if not fits_span(freqs_khz):
            self.status = f"Pick channels within {SPAN_KHZ} kHz of each other"
            return False, self.status
        conflicts = self._helper._conflicts()
        if conflicts:
            self.status = f"Busy: {', '.join(conflicts[:3])} has the dongle"
            return False, self.status
        binary = shutil.which("dumphfdl")
        if not binary:
            from . import hfdl_setup
            binary = hfdl_setup.local_binary()
        if not binary:
            self.status = "dumphfdl not found"
            return False, self.status
        if not self._helper._take_lock():
            self.status = "Busy: another SDR screen has the dongle"
            return False, self.status
        from . import sdr
        mode, db = sdr.load_rf_gain()
        argv = dumphfdl_command(freqs_khz, ppm=sdr.load_ppm(), gain_db=None if mode == "auto" else db,
                                offset_khz=offset_khz, direct_sampling=direct_sampling)
        argv[0] = binary
        self.tracker.offset_khz = offset_khz
        try:
            self.proc = self.popen(dongles.with_device(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   errors="replace", bufsize=1)
        except FileNotFoundError:
            self._helper._drop_lock()
            self.status = "dumphfdl not found"
            return False, self.status
        except OSError as exc:
            self._helper._drop_lock()
            self.status = f"Could not start dumphfdl: {exc}"
            return False, self.status
        self.status = "Listening on " + ", ".join(f"{float(f):g} kHz" for f in sorted(freqs_khz))
        self.error_kind = None
        self.thread = threading.Thread(target=self._read, args=(self.proc,), daemon=True)
        self.thread.start()
        self.stderr_thread = threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True)
        self.stderr_thread.start()
        return True, self.status

    def _read(self, proc=None):
        proc = proc if proc is not None else self.proc
        try:
            for line in proc.stdout:
                self.tracker.add_line(line)
        except (OSError, ValueError):
            pass
        code = proc.poll()
        if code is None:
            try:
                code = proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                return
        if self.proc is proc and code not in (0, None, -15):
            from . import sdr
            kind, message = sdr.classify_rtl_error("\n".join(self._stderr_tail), sdr.dvb_driver_loaded())
            self.error_kind = kind
            self.status = message or f"dumphfdl exited (code {code})"
            self._helper._drop_lock()
        elif self.proc is proc:
            self._helper._drop_lock()     # clean exit still releases the dongle so a restart can relock

    def _read_stderr(self, proc):
        try:
            for line in proc.stderr:
                self._stderr_tail.append(line.rstrip())
        except (OSError, ValueError, AttributeError):
            pass

    def stop(self):
        proc, self.proc = self.proc, None
        thread, stderr_thread = self.thread, self.stderr_thread
        self.thread = self.stderr_thread = None
        if proc is not None:
            from . import sdr
            sdr.terminate_process(proc)
        # Join the reader threads so a delayed reader cannot attach to a replacement process on restart.
        for t in (thread, stderr_thread):
            if t is not None and t is not threading.current_thread():
                t.join(timeout=2)
        self._helper._drop_lock()
        self.status = "Stopped"
