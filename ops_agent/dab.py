"""
The DAB and DAB+ radio screen backend: scan the Band III ensembles, list the stations with their service
ids, play one, and show its DLS text and slideshow picture where the broadcaster sends them.

The decoding is done by an external tool. welle-cli is preferred: started with `-c CHANNEL -w PORT` it tunes
one ensemble and serves its state as JSON on http://127.0.0.1:PORT/mux.json (ensemble label and id, each
service with its sid, label, DLS and slideshow), and the slide picture on /slide/SID. A scan steps through the
channel table, gives each channel a short dwell and keeps the ensembles that answered. Playing uses
`welle-cli -c CHANNEL -p NAME`, which decodes the audio itself and sends it to the default ALSA output, so
it follows the same audio path as the rest of the app. dablin (fed by dab2eti) is the fallback when welle-cli
is missing; its log lines are parsed for the service list and the DLS text.

The dongle has a single owner. This shares it the same way the sensor screen does: it will not start while
another known SDR program is running, it reads the tool's stderr through the SDR engine's error rules, and it
holds the same per device lock the CLI uses. Receive only: nothing here transmits.

Everything above DabRunner is pure (the channel table, the command lines, parsing mux.json and the log
lines, the station list), so it can be tested without a screen or a dongle.
"""
import collections
import json
import re
import shutil
import subprocess
import threading
import time
import urllib.request

from . import dongles
from .sensors433 import SDR_CONFLICTS, _lock_path, detect_conflicts

WEB_PORT = 7979                   # local port for welle-cli's web server; bound to localhost by us only
SCAN_DWELL_S = 6.0                # time given to each channel before it counts as empty
SCAN_LOCK_DWELL_S = 4.0           # extra time once an ensemble label appears, so the service list fills
AUDIO_RETRIES = 5                 # stream player (re)starts before playback is given up as failed
POLL_S = 1.0                      # mux.json poll interval
DLS_HISTORY = 20                  # DLS lines kept per station

# Band III channel table (ETSI EN 300 401 annex), centre frequencies in MHz. UK multiplexes sit in 10B to 12D.
BAND_III = collections.OrderedDict((
    ("5A", 174.928), ("5B", 176.640), ("5C", 178.352), ("5D", 180.064),
    ("6A", 181.936), ("6B", 183.648), ("6C", 185.360), ("6D", 187.072),
    ("7A", 188.928), ("7B", 190.640), ("7C", 192.352), ("7D", 194.064),
    ("8A", 195.936), ("8B", 197.648), ("8C", 199.360), ("8D", 201.072),
    ("9A", 202.928), ("9B", 204.640), ("9C", 206.352), ("9D", 208.064),
    ("10A", 209.936), ("10N", 210.096), ("10B", 211.648), ("10C", 213.360), ("10D", 215.072),
    ("11A", 216.928), ("11N", 217.088), ("11B", 218.640), ("11C", 220.352), ("11D", 222.064),
    ("12A", 223.936), ("12N", 224.096), ("12B", 225.648), ("12C", 227.360), ("12D", 229.072),
    ("13A", 230.784), ("13B", 232.496), ("13C", 234.208), ("13D", 235.776), ("13E", 237.488),
    ("13F", 239.200),
))
UK_CHANNELS = ("10B", "10C", "10D", "11A", "11B", "11C", "11D", "12A", "12B", "12C", "12D")


def channel_mhz(name):
    """Centre frequency of a Band III channel name such as '11D' (case ignored), or None."""
    return BAND_III.get(str(name or "").strip().upper())


def nearest_channel(mhz, tolerance_mhz=0.1):
    """Channel name closest to a frequency in MHz, or None if none is within the tolerance."""
    try:
        mhz = float(mhz)
    except (TypeError, ValueError):
        return None
    name, freq = min(BAND_III.items(), key=lambda item: abs(item[1] - mhz))
    return name if abs(freq - mhz) <= tolerance_mhz else None


def parse_sid(value):
    """A service id from '0xC221', 'c221', 49697 or similar -> int, or None."""
    if isinstance(value, int):
        return value if value >= 0 else None
    text = str(value or "").strip().lower()
    if not text:
        return None
    try:
        return int(text, 16)
    except ValueError:
        return None


def sid_text(sid):
    """Service id shown the way broadcasters write it: 0xC221 (eight digits for data services)."""
    return f"0x{sid:04X}" if sid is not None and sid <= 0xFFFF else (f"0x{sid:08X}" if sid else "")


def clean_label(text):
    """Strip the padding and control characters DAB labels often carry."""
    text = "".join(ch for ch in str(text or "") if ch >= " " or ch == "\t")
    return " ".join(text.split())


def _label(value):
    if isinstance(value, dict):
        return clean_label(value.get("label") or value.get("shortlabel") or "")
    return clean_label(value)


class Station:
    """One DAB service on one ensemble."""

    def __init__(self, sid, label, channel, ensemble="", codec="", bitrate=None):
        self.sid = sid
        self.label = label
        self.channel = channel
        self.ensemble = ensemble
        self.codec = codec              # "DAB+" or "DAB" (MP2), empty if not yet known
        self.bitrate = bitrate
        self.dls = ""
        self.dls_history = collections.deque(maxlen=DLS_HISTORY)
        self.has_slide = False
        self.slide_changed = 0          # tool timestamp of the last slide change, to refetch only when new

    @property
    def key(self):
        return f"{self.channel}|{sid_text(self.sid)}"

    def set_dls(self, text):
        text = clean_label(text)
        if text and text != self.dls:
            self.dls = text
            self.dls_history.append(text)
            return True
        return False

    def to_dict(self):
        return {"sid": sid_text(self.sid), "label": self.label, "channel": self.channel,
                "mhz": channel_mhz(self.channel), "ensemble": self.ensemble, "codec": self.codec,
                "bitrate": self.bitrate, "dls": self.dls, "has_slide": self.has_slide}


def _codec(components):
    for comp in components or ():
        if not isinstance(comp, dict):
            continue
        asc = str(comp.get("ascty") or comp.get("transportmode") or "")
        if "DAB+" in asc or "HE-AAC" in asc or "AAC" in asc:
            return "DAB+", comp.get("subchannel", {}).get("bitrate") if isinstance(comp.get("subchannel"), dict) else None
        if "DAB" in asc or "MP2" in asc or "MPEG" in asc:
            return "DAB", comp.get("subchannel", {}).get("bitrate") if isinstance(comp.get("subchannel"), dict) else None
    return "", None


def parse_mux_json(data, channel):
    """welle-cli's mux.json (text or already decoded) -> (ensemble label, ensemble id, [Station]).

    Keep a known ensemble identity even before the service list arrives. Unreadable data looks empty.
    Data services with no audio component are left out of the station list.
    """
    if isinstance(data, (bytes, str)):
        try:
            data = json.loads(data)
        except (ValueError, TypeError):
            return "", None, []
    if not isinstance(data, dict):
        return "", None, []
    ens = data.get("ensemble") or {}
    ens_label = _label(ens.get("label")) if isinstance(ens, dict) else ""
    ens_id = parse_sid(ens.get("id")) if isinstance(ens, dict) else None
    stations = []
    services = data.get("services")
    # Before lock welle-cli can report an empty mux with a zero placeholder.
    # Do not adopt that as the expected identity for an older saved station.
    if ens_id == 0 and not ens_label and not services:
        ens_id = None
    if not isinstance(services, list):
        return ens_label, ens_id, []
    for svc in services:
        if not isinstance(svc, dict):
            continue
        sid = parse_sid(svc.get("sid"))
        label = _label(svc.get("label"))
        if sid is None or not label:
            continue
        components = svc.get("components") or []
        if not isinstance(components, list):
            continue
        codec, bitrate = _codec(components)
        if components and not codec:
            continue                    # data only service (EPG, TPEG and so on)
        st = Station(sid, label, channel, ens_label, codec, bitrate)
        dls = svc.get("dls")
        if isinstance(dls, dict):
            st.set_dls(dls.get("label", ""))
        mot = svc.get("mot")
        if isinstance(mot, dict) and mot.get("time"):
            st.has_slide = True
            st.slide_changed = mot.get("lastchange") or mot.get("time") or 0
        stations.append(st)
    stations.sort(key=lambda s: s.label.lower())
    return ens_label, ens_id, stations


# Log lines from welle-cli's player mode and from dablin. Formats differ a little between versions, so the
# patterns are loose and anything unmatched is ignored.
_RE_DLS = re.compile(r"^\s*(?:DLS|Dynamic ?label|Radiotext)\s*[:=]\s*(?P<text>.+?)\s*$", re.I)
_RE_ENSEMBLE = re.compile(r"Ensemble(?: label)?\s*[:=]?\s*'?(?P<label>[^'(]+?)'?\s*\((?:0x)?(?P<eid>[0-9A-Fa-f]{4})\)",
                          re.I)
_RE_SERVICE = re.compile(r"SId\s*(?:0x)?(?P<sid>[0-9A-Fa-f]{4,8})\s*[:,]?\s*(?:label\s*)?'(?P<label>[^']+)'", re.I)
_RE_SERVICE_ALT = re.compile(r"Service\s*'(?P<label>[^']+)'\s*\((?:0x)?(?P<sid>[0-9A-Fa-f]{4,8})\)", re.I)
_RE_SNR = re.compile(r"\bSNR\s*[:=]?\s*(?P<snr>-?\d+(?:\.\d+)?)", re.I)
_RE_CODEC = re.compile(r"\b(?P<codec>DAB\+|HE-AAC(?:v2)?|AAC|MP2)\b")


def parse_log_line(line):
    """One welle-cli or dablin log line -> (kind, value) or None.

    kinds: dls (text), ensemble ((label, id)), service ((sid, label)), snr (float), codec ('DAB+' or 'DAB')
    """
    line = (line or "").rstrip("\r\n")
    if not line.strip():
        return None
    m = _RE_DLS.match(line)
    if m:
        return "dls", clean_label(m.group("text"))
    m = _RE_ENSEMBLE.search(line)
    if m:
        return "ensemble", (clean_label(m.group("label")), int(m.group("eid"), 16))
    m = _RE_SERVICE.search(line) or _RE_SERVICE_ALT.search(line)
    if m:
        return "service", (int(m.group("sid"), 16), clean_label(m.group("label")))
    m = _RE_SNR.search(line)
    if m:
        return "snr", float(m.group("snr"))
    m = _RE_CODEC.search(line)
    if m:
        return "codec", "DAB" if m.group("codec") == "MP2" else "DAB+"
    return None


def welle_scan_command(channel, port=WEB_PORT, gain_db=None):
    """argv for welle-cli tuned to one channel with its JSON web server on the given port."""
    argv = ["welle-cli", "-c", str(channel).upper(), "-w", str(int(port))]
    if gain_db is not None:
        argv += ["-g", f"{float(gain_db):.1f}"]
    return argv


def slide_url(port, sid):
    """URL of a station's current slideshow picture on welle-cli's web server."""
    return f"http://127.0.0.1:{int(port)}/slide/{sid_text(sid).lower()}"


def welle_play_command(channel, station_label, gain_db=None):
    """argv for welle-cli decoding one station's audio to the default ALSA output. No web server, so no
    slideshow: welle-cli ignores -p once -w is given, which is why web playback uses audio_url instead."""
    argv = ["welle-cli", "-c", str(channel).upper(), "-p", station_label]
    if gain_db is not None:
        argv += ["-g", f"{float(gain_db):.1f}"]
    return argv


def audio_url(port, sid):
    """URL of a station's audio stream (MP3) on welle-cli's web server."""
    return f"http://127.0.0.1:{int(port)}/mp3/{sid_text(sid).lower()}"


# Players that can take welle-cli's /mp3/SID stream to the default audio output, in order of preference.
AUDIO_PLAYERS = (
    ("mpg123", ["mpg123", "-q"]),
    ("ffplay", ["ffplay", "-nodisp", "-loglevel", "quiet"]),
    ("mpv", ["mpv", "--no-video", "--really-quiet"]),
)


def pick_audio_player(which=shutil.which):
    """argv prefix of the first installed stream player, or None."""
    for name, argv in AUDIO_PLAYERS:
        if which(name):
            return list(argv)
    return None


def dablin_play_command(channel, sid, gain_db=None):
    """argv for dablin fed by dab2eti, playing one service id on one channel."""
    argv = ["dablin", "-d", "dab2eti", "-c", str(channel).upper(), "-s", sid_text(sid)]
    if gain_db is not None:
        argv += ["-g", str(int(round(float(gain_db))))]
    return argv


def pick_tool(which=shutil.which):
    """'welle-cli', 'dablin' or None, in order of preference."""
    if which("welle-cli"):
        return "welle-cli"
    if which("dablin") and which("dab2eti"):
        return "dablin"
    return None


class StationList:
    """Stations found by scans, keyed by channel and service id. Thread safe."""

    def __init__(self):
        self.lock = threading.Lock()
        self.stations = collections.OrderedDict()
        self.ensembles = {}             # channel -> (label, id)

    def merge(self, channel, ens_label, ens_id, stations):
        """Fold one ensemble's stations in; keeps DLS history for stations already known."""
        with self.lock:
            if ens_label:
                # A channel can carry a different ensemble after moving. Its
                # services can reuse IDs without sharing text or pictures.
                previous = self.ensembles.get(channel, ("", None))[1]
                if previous is not None and ens_id is not None and previous != ens_id:
                    self._clear_channel_locked(channel)
                self.ensembles[channel] = (ens_label, previous if ens_id is None else ens_id)
            for st in stations:
                old = self.stations.get(st.key)
                if old is None:
                    self.stations[st.key] = st
                    continue
                old.label, old.ensemble = st.label, st.ensemble or old.ensemble
                old.codec, old.bitrate = st.codec or old.codec, st.bitrate or old.bitrate
                if st.dls:
                    old.set_dls(st.dls)
                if st.has_slide:
                    old.has_slide, old.slide_changed = True, st.slide_changed

    def clear_channel(self, channel):
        with self.lock:
            self._clear_channel_locked(channel)

    def _clear_channel_locked(self, channel):
        for key in [k for k, s in self.stations.items() if s.channel == channel]:
            del self.stations[key]
        self.ensembles.pop(channel, None)

    def ensemble_id(self, channel):
        with self.lock:
            return self.ensembles.get(channel, ("", None))[1]

    def get(self, key):
        with self.lock:
            return self.stations.get(key)

    def rows(self):
        """Stations sorted by name, as plain dicts for the screen."""
        with self.lock:
            items = sorted(self.stations.values(), key=lambda s: (s.label.lower(), s.channel))
            return [dict(s.to_dict(), key=s.key) for s in items]

    def to_json(self):
        with self.lock:
            return json.dumps({"ensembles": {c: [l, i] for c, (l, i) in self.ensembles.items()},
                               "stations": [s.to_dict() for s in self.stations.values()]})

    def load_json(self, text):
        """Restore a saved list (from to_json). Bad input is ignored."""
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return
        for row in data.get("stations") or ():
            sid = parse_sid(row.get("sid"))
            if sid is None or not row.get("channel"):
                continue
            st = Station(sid, clean_label(row.get("label")), row["channel"], row.get("ensemble", ""),
                         row.get("codec", ""), row.get("bitrate"))
            self.merge(st.channel, "", None, [st])
        for ch, pair in (data.get("ensembles") or {}).items():
            if isinstance(pair, list) and len(pair) == 2:
                self.ensembles[ch] = (pair[0], pair[1])


def _http_get(url, timeout=1.0):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.read()


class DabRunner:
    """Owns the dongle for scans and playback. Each public call returns (ok, message).

    popen, run, fetch, sleep, clock and which are injectable so tests can run without a dongle.
    """

    def __init__(self, stations=None, popen=subprocess.Popen, run=subprocess.run, fetch=_http_get,
                 sleep=time.sleep, clock=time.monotonic, which=shutil.which, port=WEB_PORT):
        self.stations = stations or StationList()
        self.popen, self.run, self.fetch = popen, run, fetch
        self.sleep, self.clock, self.which = sleep, clock, which
        self.port = port
        self.proc = None
        self.lock_fd = None
        self.playing = None             # station key
        self.status = "Stopped"
        self.error_kind = None
        self.snr = None
        self._stderr_tail = collections.deque(maxlen=20)
        self._cancel = threading.Event()
        self._io_lock = threading.RLock()   # serialises spawn against cancel/kill/release
        self._op_lock = threading.Lock()    # one scan or play start owns the dongle at a time
        self._gen = 0                       # bumped by every play/scan request; a stale scan gives way
        self.tool = None                    # tool of the running player
        self.web = False                    # True while welle-cli plays in web mode (slideshow available)
        self._metadata_blocked = False
        self._metadata_epoch = 0
        self.audio_proc = None              # stream player fed from welle-cli's /mp3/SID in web mode

    @property
    def metadata_epoch(self):
        """Changed when an ensemble conflict invalidates any cached programme information."""
        return self._metadata_epoch

    # dongle ownership, shared with the sensor screen and the CLI
    def _conflicts(self):
        try:
            out = self.run(["ps", "-eo", "comm="], capture_output=True, text=True, timeout=1).stdout
        except Exception:
            return []
        return [n for n in detect_conflicts(out) if n in SDR_CONFLICTS]

    def _take_lock(self):
        import fcntl
        import os
        try:
            fd = os.open(_lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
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
        if self.lock_fd is not None:
            import os
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None

    def _claim(self):
        conflicts = self._conflicts()
        if conflicts:
            self.status = f"Busy: {', '.join(conflicts[:3])} has the dongle"
            return False
        if not self._take_lock():
            self.status = "Busy: another SDR screen has the dongle"
            return False
        return True

    def _gain(self):
        try:
            from . import sdr
            mode, db = sdr.load_rf_gain()
            return None if mode == "auto" else db
        except Exception:
            return None

    def _spawn(self, argv, tool):
        with self._io_lock:
            if self._cancel.is_set():
                self.status = "Stopped"
                return False      # a stop() landed before us: never spawn after the lock is being released
            try:
                self.proc = self.popen(dongles.with_device(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                       errors="replace", bufsize=1)
            except FileNotFoundError:
                self.status = f"{tool} not found (apt install welle.io, or dablin)"
                return False
            except OSError as exc:
                self.status = f"Could not start {tool}: {exc}"
                return False
            self.snr = None
            self._stderr_tail = collections.deque(maxlen=20)
            threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True).start()
            return True

    def _kill(self, only=None):
        """Stop the running tool; with only=, stop it only if it is still that process."""
        with self._io_lock:
            if only is not None and self.proc is not only:
                return
            proc, self.proc = self.proc, None
            audio, self.audio_proc = self.audio_proc, None
            self.web = False
        self._terminate(audio)
        self._terminate(proc)

    @staticmethod
    def _terminate(proc):
        if proc is not None:
            try:
                from . import sdr
                sdr.terminate_process(proc)
            except Exception:
                try:
                    proc.kill()
                except (OSError, AttributeError):
                    pass

    def _read_stderr(self, proc):
        # The final error may arrive while the exit handler owns _io_lock.
        # Each spawn gets a new deque, so a late append stays with its session.
        tail = self._stderr_tail
        if self.proc is not proc:
            return
        try:
            for line in proc.stderr:
                tail.append(line.rstrip())
                with self._io_lock:
                    if self.proc is not proc:
                        return
                    self._take_log(line)
        except (OSError, ValueError, AttributeError, TypeError):
            pass

    def _take_log(self, line):
        parsed = parse_log_line(line)
        if not parsed:
            return
        kind, value = parsed
        if kind == "snr":
            self.snr = value
        elif kind == "dls" and self.playing and not self._metadata_blocked:
            st = self.stations.get(self.playing)
            if st is not None:
                st.set_dls(value)

    def _explain(self, tool, code):
        try:
            from . import sdr
            kind, message = sdr.classify_rtl_error("\n".join(self._stderr_tail), sdr.dvb_driver_loaded())
        except Exception:
            kind, message = None, None
        self.error_kind = kind
        return message or f"{tool} exited (code {code})"

    # scanning
    def scan_channel(self, channel, dwell_s=SCAN_DWELL_S, end_at=None):
        """Tune one channel with welle-cli's web server and read its mux.json. Caller holds the dongle."""
        argv = welle_scan_command(channel, self.port, gain_db=self._gain())
        if not self._spawn(argv, "welle-cli"):
            return False, self.status
        mine = self.proc
        url = f"http://127.0.0.1:{self.port}/mux.json"
        found, deadline, extended = None, self.clock() + dwell_s, False
        responded = False
        services = {}
        if end_at is not None:
            deadline = min(deadline, end_at)
        try:
            while self.clock() < deadline and not self._cancel.is_set():
                if self.proc is not mine:
                    break         # stopped, or a player took over: leave its process alone
                if mine.poll() is not None:
                    return False, self._explain("welle-cli", mine.poll())
                self.sleep(min(POLL_S, max(0, deadline - self.clock())))
                try:
                    snapshot = self.fetch(url)
                    if isinstance(snapshot, (bytes, str)):
                        snapshot = json.loads(snapshot)
                    # An empty object is a valid initial response while tuning.
                    if not isinstance(snapshot, dict) or (snapshot and not isinstance(snapshot.get("services"), list)):
                        continue
                    label, eid, stations = parse_mux_json(snapshot, channel)
                    responded = True
                except Exception:
                    continue
                if label and not extended:
                    deadline, extended = max(deadline, self.clock() + SCAN_LOCK_DWELL_S), True
                    if end_at is not None:
                        deadline = min(deadline, end_at)
                if label:
                    # Successive mux snapshots can contain different subsets
                    # while the decoder acquires the service information.
                    if found and found[1] is not None:
                        if eid is None:
                            eid = found[1]
                        elif found[1] != eid:
                            services.clear()
                    services.update((st.key, st) for st in stations)
                    found = (label, eid)
        finally:
            self._kill(only=mine)
        with self._io_lock:
            if self._cancel.is_set():
                return False, "Scan cancelled"
            if not responded:
                return False, f"{channel}: no usable station list from welle-cli. Check the decoder and retry."
            if not found:
                return True, f"{channel}: nothing heard"
            self.stations.merge(channel, *found, list(services.values()))
        return True, f"{channel}: {found[0]}, {len(services)} stations"

    def scan(self, channels=UK_CHANNELS, progress=None, dwell_s=SCAN_DWELL_S, max_seconds=None):
        """Scan a list of channels in turn. progress(index, total, message) is called after each."""
        if self.which("welle-cli") is None:
            self.status = "Scanning needs welle-cli (apt install welle.io)"
            return False, self.status
        with self._io_lock:
            self._gen += 1
            gen = self._gen
        with self._op_lock:
            if gen != self._gen:
                return False, "Scan cancelled"
            return self._scan_locked(channels, progress, dwell_s, gen, max_seconds)

    def _scan_locked(self, channels, progress, dwell_s, gen, max_seconds):
        self._halt()
        if not self._claim():
            return False, self.status
        self._cancel.clear()
        heard = 0
        end_at = self.clock() + max_seconds if max_seconds is not None else None
        try:
            for index, channel in enumerate(channels):
                if self._cancel.is_set() or gen != self._gen or (end_at is not None and self.clock() >= end_at):
                    break
                self.status = f"Scanning {channel} ({channel_mhz(channel):.3f} MHz)"
                ok, message = self.scan_channel(channel, dwell_s) if end_at is None else self.scan_channel(channel, dwell_s, end_at)
                if not ok:
                    self.status = message
                    return False, message
                heard += 0 if message.endswith("nothing heard") else 1
                if progress:
                    progress(index + 1, len(channels), message)
        finally:
            self._drop_lock()
        if self._cancel.is_set() or gen != self._gen:
            self.status = "Scan cancelled"
            return False, self.status
        self.status = f"Scan done: {heard} ensembles, {len(self.stations.rows())} stations"
        return True, self.status

    def fetch_slide(self, key):
        """Bytes of a station's slideshow picture while welle-cli's web server is up, or None."""
        st = self.stations.get(key)
        with self._io_lock:
            if st is None or not st.has_slide or self.playing != key or not self.running() or not self.web:
                return None
            proc = self.proc
            epoch, stamp = self._metadata_epoch, st.slide_changed
        try:
            data = self.fetch(slide_url(self.port, st.sid))
        except Exception:
            return None
        # The same service ID can be playing again by the time the request finishes.
        with self._io_lock:
            if self.proc is not proc or self.playing != key or proc.poll() is not None or self._cancel.is_set():
                return None
            if self._metadata_epoch != epoch or not st.has_slide or st.slide_changed != stamp:
                return None
            return data or None

    def cancel_scan(self):
        with self._io_lock:
            self._gen += 1
            self._cancel.set()
            return self._gen

    # playback
    def begin_play(self):
        """Cancel any scan and return a ticket for play(); a Stop after this point voids the ticket.
        Callers that run play() on a worker thread take the ticket on the GUI thread first."""
        return self.cancel_scan()

    def play(self, key, ticket=None):
        """Play a station from the list by its key. Stops anything already running."""
        gen = self.begin_play() if ticket is None else ticket
        st = self.stations.get(key)
        if st is None:
            return False, "Unknown station"
        with self._op_lock:         # wait for that scan to finish its own cleanup before we take over
            if gen != self._gen:    # stopped (or superseded) while we waited: never reclaim the dongle
                return False, "Stopped"
            return self._play_locked(key, st, gen)

    def _play_locked(self, key, st, gen):
        self._halt()
        tool = pick_tool(self.which)
        if tool is None:
            self.status = "No DAB decoder found (apt install welle.io)"
            return False, self.status
        if not self._claim():
            return False, self.status
        with self._io_lock:
            if gen != self._gen:    # a Stop landed while we were claiming: give the dongle straight back
                self._drop_lock()
                self.status = "Stopped"
                return False, self.status
            self._cancel.clear()    # _halt() set it above; clear before spawning so playback is allowed
        gain = self._gain()
        player = pick_audio_player(self.which) if tool == "welle-cli" else None
        if player:
            argv = welle_scan_command(st.channel, self.port, gain_db=gain)   # web mode: audio, DLS, slides
        elif tool == "welle-cli":
            argv = welle_play_command(st.channel, st.label, gain)           # no stream player: audio only
        else:
            argv = dablin_play_command(st.channel, st.sid, gain_db=gain)
        with self._io_lock:
            if not self._spawn(argv, tool):
                self._drop_lock()
                return False, self.status
            proc = self.proc
            # Station identity survives rescans and retunes. Programme text and
            # slideshow announcements belong to this decoder session alone.
            self._metadata_blocked = False
            st.dls = ""
            st.dls_history.clear()
            st.has_slide, st.slide_changed = False, 0
            self.playing = key
            self.tool = tool
            self.web = bool(player)
            self._audio_starts = 0
            self.error_kind = None
            msg = self.status = f"Playing {st.label} ({st.channel}, {sid_text(st.sid)})"
        threading.Thread(target=self._read_stdout, args=(proc, tool), daemon=True).start()
        if player:
            threading.Thread(target=self._watch, args=(proc, key, player), daemon=True).start()
        return True, msg

    def _watch(self, proc, key, player):
        """Web mode: keep the stream player fed and refresh DLS and slideshow stamps from mux.json."""
        st = self.stations.get(key)
        if st is None:
            return
        url = f"http://127.0.0.1:{self.port}/mux.json"
        expected = self.stations.ensemble_id(st.channel)
        while self.proc is proc and proc.poll() is None and not self._cancel.is_set():
            try:
                _, identity, found = parse_mux_json(self.fetch(url), st.channel)
            except Exception:
                identity, found = None, []
            with self._io_lock:
                if self.proc is not proc or proc.poll() is not None or self._cancel.is_set():
                    return
                # A different ensemble can reuse the same service ID. After a
                # conflict, a partial response cannot prove we are back.
                if identity is not None:
                    if expected is None:
                        expected = identity
                    if identity != expected and not self._metadata_blocked:
                        self.status = "Waiting for the selected DAB ensemble."
                        self._metadata_epoch += 1
                        st.dls = ""
                        st.dls_history.clear()
                        st.has_slide, st.slide_changed = False, 0
                    elif identity == expected and self._metadata_blocked:
                        self.status = f"Playing {st.label} ({st.channel}, {sid_text(st.sid)})"
                    self._metadata_blocked = identity != expected
                for fresh in found:
                    if not self._metadata_blocked and fresh.sid == st.sid:
                        if fresh.dls:
                            st.set_dls(fresh.dls)
                        st.has_slide, st.slide_changed = fresh.has_slide, fresh.slide_changed
            if not self._ensure_audio(proc, player, st.sid):
                return
            self.sleep(POLL_S)

    def _ensure_audio(self, proc, player, sid):
        """Start the stream player if it is not running. False once it has failed too often to keep trying."""
        with self._io_lock:
            if self.proc is not proc or proc.poll() is not None or self._cancel.is_set():
                return False
            if self._metadata_blocked:
                # The audio URL uses only the service ID. Keep polling the mux
                # without playing a different station or spending a retry.
                audio, self.audio_proc = self.audio_proc, None
                if audio is not None and audio.poll() is None:
                    self._audio_starts = max(0, self._audio_starts - 1)
                    self._terminate(audio)
                return True
            if self.audio_proc is not None and self.audio_proc.poll() is None:
                return True
            if self._audio_starts >= AUDIO_RETRIES:
                self._kill(only=proc)
                self._drop_lock()
                self.status = f"{player[0]} could not play the DAB stream (check the audio output)"
                self.playing = None
                return False
            self._audio_starts += 1
            try:
                self.audio_proc = self.popen(player + [audio_url(self.port, sid)], stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                self.audio_proc = None      # server not up yet or player missing: retried next poll
            return True

    def _read_stdout(self, proc, tool):
        try:
            for line in proc.stdout:
                with self._io_lock:
                    if self.proc is not proc:
                        return
                    self._take_log(line)
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        code = proc.poll()
        with self._io_lock:
            if self.proc is not proc:
                return
            self._kill(only=proc)
            self._drop_lock()
            self.status = self._explain(tool, code) if code not in (0, None, -15) else "Stopped"
            self.playing = None

    def running(self):
        proc = self.proc
        return proc is not None and proc.poll() is None

    def stop(self):
        """Public stop: also cancels any play or scan still waiting for the dongle."""
        with self._io_lock:
            self._gen += 1
            self._halt()

    def _halt(self):
        self._cancel.set()
        self._kill()
        self._drop_lock()
        self.status = "Stopped"
        self.playing = None
