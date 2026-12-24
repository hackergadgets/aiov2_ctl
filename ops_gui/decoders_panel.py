"""The Decoders area (#455, #456, #458, #459, #460, #464, #466, #468, #502): one tab that gathers every
receive-only decoder this kit can run, over the already-built ops_agent backends, and says honestly which
are ready and which need a tool installed first.

Each runnable card starts and stops its backend and shows live results (#502). This front end is thin. The heavy lifting - tuning the dongle, running rtl_433, dumphfdl,
welle-cli, OP25 and the rest, and turning their output into readings - lives in ops_agent (sensors433,
ais, aprs, aircraft, satlib, decoders, hfdl, navtex, dab, epirb, police, dmrgate, tetra). Here we only
list each decoder, name the external tool it needs, and show a live "ready" or "not installed" state from
whether that tool is on the PATH. When a decoder is started for real it reuses the one shared SDR dongle
through the app's existing resource arbitration (resources.py), exactly as the SDR and Radio tabs do.

Every colour and font is read live from ops_gui.style.TOKENS for the current theme, which already carries
the Spectral palette when the Spectral skin is on, so the cards look right in both skins and repaint when
the look is switched. British English throughout; receive only, nothing here transmits.
"""
import shutil
import time
from collections import namedtuple

from ops_agent import proven

TAB = "Decoders"

# key:    unique id.
# title:  what it is called on the card.
# purpose: one plain line about what it hears.
# tools:  external binaries it needs; the decoder is "ready" only when every one is on the PATH. An empty
#         tuple means the readiness is decided by `check` instead (a backend that finds its own helper).
# check:  optional name of an ops_agent predicate ("module.function") that returns a truthy path/flag when
#         the decoder's own tool is present; used where the tool is not a plain PATH binary.
# note:   an honesty line shown under the card, or None.
Spec = namedtuple("Spec", "key title purpose tools check note")

DECODERS = (
    Spec("sensors", "433 and 868 MHz sensors",
         "Weather stations, tyre-pressure sensors, doorbells and energy meters.",
         ("rtl_433",), None, "This card listens on 433.92 MHz only."),
    Spec("ais", "AIS ships",
         "Ships and navigation buoys on the marine AIS channels.",
         ("AIS-catcher",), None, None),
    Spec("aprs", "APRS",
         "Amateur-radio position reports, decoded through Direwolf.",
         ("rtl_fm", "direwolf"), None, None),
    Spec("adsb", "ADS-B aircraft",
         "Aircraft positions from Mode S and ADS-B.",
         ("readsb",), None, "Listed here. Also on the Map tab while readsb.service has the dongle."),
    Spec("wxsat", "Weather satellites",
         "Meteor-M LRPT weather-satellite passes.",
         ("satdump", "nice"), None,
         "NOAA APT is no longer sent; Meteor-M LRPT is what works. Choose Fetch Meteor orbits in Satellites for pass times."),
    Spec("acars", "ACARS",
         "Aircraft ACARS messages on the VHF band.",
         ("acarsdec",), None, None),
    Spec("vdl2", "VDL Mode 2",
         "VHF Data Link mode 2 aircraft messages.",
         ("dumpvdl2",), None, None),
    Spec("sonde", "Radiosondes",
         "Weather-balloon radiosondes between 400 and 406 MHz.",
         ("rtl_fm", "sox", "rs41mod"), None, "RS41. Enter the frequency in MHz."),
    Spec("pager", "Pagers",
         "POCSAG and FLEX pager messages.",
         ("rtl_fm", "multimon-ng"), None,
         "Pagers can carry personal data, so message text is not kept by default."),
    Spec("hfdl", "HFDL",
         "HF Data Link aircraft messages on the shortwave bands.",
         ("dumphfdl",), None, None),
    Spec("navtex", "NAVTEX",
         "Marine weather and safety broadcasts. Set the upconverter in SDR and stop before changing channel.",
         ("rtl_fm",), None, None),
    Spec("dab", "DAB radio",
         "DAB and DAB+ stations, with text and slides where broadcast.",
         ("welle-cli",), None, None),
    Spec("epirb", "EPIRB beacons",
         "406 MHz distress-beacon bursts, decoded to a beacon identity.",
         (), None, "Open a saved IQ recording. No live receiver required."),
    Spec("same", "SAME weather alerts",
         "NOAA Weather Radio alert headers on the 162 MHz weather channels.",
         ("rtl_fm",), None, "A United States service: in the UK there is nothing to hear, receive only."),
    Spec("tetra", "TETRA",
         "TETRA network and control metadata from a downlink carrier.",
         (), "tetra.default_decoder",
         "Voice is out of scope: this reads the network side only, receive only."),
    Spec("p25dmr", "Police / P25 and DMR",
         "Nearby licensed sites and P25 / DMR call metadata.",
         (), "_p25dmr_tool",
         "Monitor an existing OP25 receiver. Encrypted calls are skipped."),
)


# Decoder card keys and the optional features reviewed in Settings.
SETUP_FEATURES = {"wxsat": "wxsat", "adsb": "adsb", "dab": "dab", "sensors": "sensors433",
                  "aprs": "aprs", "epirb": "iqfiles", "navtex": "wxalerts", "same": "wxalerts",
                  "pager": "pagers"}

DECODER_IMPORTS = {"epirb": ("numpy",), "same": ("numpy",), "navtex": ("numpy", "scipy.signal")}


def _library_ready(name):
    import importlib
    try:
        module = importlib.import_module(name)
        return callable(getattr(module, "lfilter" if name == "scipy.signal" else "asarray", None))
    except (ImportError, OSError, ValueError, RuntimeError, AttributeError):
        return False


# --- tool lookups -----------------------------------------------------------------------------------------
# Every lookup walks PATH, which is cheap on the Pi but costs tens of milliseconds a name on WSL (the Windows
# directories are on PATH), and entering the tab asks about every tool on every card. So remember each answer
# for a short while, keyed on the PATH it was found against: a changed PATH or an elapsed TTL looks again, and
# clear_tool_cache() forgets everything (after installing a tool, or on a manual rescan).
TOOL_TTL = 30.0
_tool_cache = {}


def clear_tool_cache():
    """Forget every remembered tool lookup, so the next status check walks PATH again."""
    _tool_cache.clear()


def _cached(key, lookup, clock=None):
    import os
    import time
    now = (clock or time.monotonic)()
    path = os.environ.get("PATH", "")
    hit = _tool_cache.get(key)
    if hit is not None and hit[0] == path and now - hit[1] < TOOL_TTL:
        return hit[2]
    found = lookup()
    _tool_cache[key] = (path, now, found)
    return found


def cached_which(name):
    """shutil.which(name), remembered for TOOL_TTL seconds against the current PATH."""
    return _cached(("which", name), lambda: shutil.which(name))


def _p25dmr_tool(which=shutil.which):
    """OP25's trunking receiver is not a single packaged binary, so accept any of the names it ships under."""
    for name in ("op25", "rx.py", "multi_rx.py"):
        found = which(name)
        if found:
            return found
    return None


def _tetra_tool(which=shutil.which):
    try:
        from ops_agent import tetra
    except Exception:
        return None
    if which is cached_which:
        return _cached(("tetra.default_decoder",), tetra.default_decoder)
    return tetra.default_decoder()


_CHECKS = {"tetra.default_decoder": _tetra_tool, "_p25dmr_tool": _p25dmr_tool}


SOURCE_SETUPS = {"hfdl": ("HFDL", "dumphfdl"), "sonde": ("RS41", "rs41mod"),
                 "vdl2": ("VDL Mode 2", "dumpvdl2"), "acars": ("ACARS", "acarsdec"),
                 "ais": ("AIS", "AIS-catcher")}


def _setup_backend(key):
    if key == "ais":
        from ops_agent import ais_setup
        return ais_setup
    if key == "acars":
        from ops_agent import acars_setup
        return acars_setup
    if key == "vdl2":
        from ops_agent import vdl2_setup
        return vdl2_setup
    if key == "sonde":
        from ops_agent import rs41_setup
        return rs41_setup
    if key == "hfdl":
        from ops_agent import hfdl_setup
        return hfdl_setup
    raise ValueError("Unknown decoder setup")


def _local_decoder(key):
    try:
        return _setup_backend(key).local_binary()
    except (ImportError, OSError, ValueError):
        return None


def decoder_status(spec, which=None):
    """(ready, missing) for one decoder. `ready` is True when every tool it needs is present; `missing`
    is the list of tool names that are not, for the card to name. `which` is injected for tests; left out,
    lookups go through cached_which so a refresh asks PATH about each tool at most once per TOOL_TTL."""
    which = which or cached_which
    if spec.check:
        found = _CHECKS[spec.check](which)
        return (bool(found), [] if found else ["OP25" if spec.key == "p25dmr" else
                                              spec.check.split(".")[-1].replace("_", " ").strip()])
    missing = [name for name in spec.tools if not which(name)]
    if spec.key == "wxsat" and "satdump" not in missing:
        from .battery_guard import controller
        ctl = controller()
        if ctl and ctl.meteor_data_missing(which("satdump")):
            missing.append("satdump-data")
    if spec.key in SOURCE_SETUPS and SOURCE_SETUPS[spec.key][1] in missing:
        def lookup():
            return _local_decoder(spec.key)
        local = _cached(("local", spec.key), lookup) if which is cached_which else lookup()
        if local:
            missing.remove(SOURCE_SETUPS[spec.key][1])
    for name in DECODER_IMPORTS.get(spec.key, ()):
        if not _library_ready(name):
            missing.append(name)
    return (not missing, missing)


def status_text(ready, missing):
    """The short state words shown on a card, from decoder_status()."""
    if ready:
        return "Ready"
    if len(missing) == 1:
        return f"Not installed: {missing[0]}"
    return "Not installed: " + ", ".join(missing)


# --- running a decoder (#502) -----------------------------------------------------------------------------
# Each adapter wraps one ops_agent backend behind the same small shape the card drives:
#   start(arg=None) -> (ok, message)   stop()   running() -> bool   lines() -> [str]   positions() -> [...]
# Every radio adapter takes the one shared SDR dongle lock through its backend (sensors433's lock file) and
# fails closed: a busy dongle, a missing tool or any error refuses to start and says why. Nothing transmits.
# positions() yields (key, label, lat, lon) for decoders that hear positions (AIS, APRS, ADS-B, HFDL), so the
# integrator can feed them to the Map and Everything tabs.

RECORDING = frozenset(("tetra", "epirb"))       # read and classify a saved IQ recording, picked by the user
NON_RECEIVERS = RECORDING | {"adsb", "p25dmr", "remotes"}


def holds_receiver(card):
    """Whether a card has the SDR dongle. ADS-B has it only when readsb.service does not, and until it has let go."""
    receiving = getattr(getattr(card, "adapter", None), "receiving", False)
    if card.spec.key == "adsb":
        return receiving is True
    return card.running() and (card.spec.key not in NON_RECEIVERS or receiving)


LET_GO_S = 8.0


def wait_let_go(cards, meanwhile=time.sleep, seconds=LET_GO_S):
    """Wait for an ADS-B card's receiver to be given back. meanwhile(seconds) passes the time between looks."""
    until = time.monotonic() + seconds
    while any(card.spec.key == "adsb" and holds_receiver(card) for card in cards):
        if time.monotonic() >= until:
            return False
        meanwhile(0.02)
    return True


MAX_LINES = 200
AIR_WEATHER = ("acars", "vdl2", "sonde", "pager", "wxsat")
RUNNABLE = AIR_WEATHER + ("sensors", "ais", "aprs", "adsb", "dab", "navtex", "hfdl", "same", "tetra", "epirb", "p25dmr",
                           "subghz", "remotes")


class _Adapter:
    """The common shape. `busy` is set while a background job (a scan, a recording read) is going."""

    def __init__(self):
        import collections
        import threading
        self._lines = collections.deque(maxlen=MAX_LINES)
        self._lock = threading.Lock()
        self.busy = False
        self.status = "Stopped"
        self.on_event = None

    def heard(self, kind, fields=None, text=""):
        if self.on_event is not None:
            self.on_event({"kind": kind, "fields": fields or {}, "text": text or ""})

    def add(self, text, *, fields=None):
        text = (text or "").strip()
        if text:
            with self._lock:
                self._lines.append(text)
            self.heard("message", fields, text)

    def lines(self):
        with self._lock:
            return list(self._lines)

    def positions(self):
        return []

    def running(self):
        return self.busy

    def stop(self):
        self.busy = False
        self.status = "Stopped"

    def _background(self, job):
        """Run job() on a daemon thread; its (ok, message) becomes the status."""
        import threading
        self.busy = True
        self._job_token = token = object()

        def go():
            try:
                ok, msg = job()
            except Exception as exc:            # fail closed and say so, never crash the window
                ok, msg = False, "Stopped: %s" % str(exc)[:120]
            if self._job_token is token:
                self.status = msg
                self.busy = False
        threading.Thread(target=go, daemon=True).start()
        return True, "Working"


class RunnerAdapter(_Adapter):
    """A backend runner with start()/stop()/running()/status, whose results come back through on_line."""

    def __init__(self, runner, start_args=(), fmt=None):
        super().__init__()
        self.runner, self.start_args, self.fmt = runner, start_args, fmt

    def on_line(self, line):
        out = self.fmt(line) if self.fmt else line
        if out:
            self.add(out)

    def start(self, arg=None):
        try:
            ok, msg = self.runner.start(*self.start_args)
        except Exception as exc:
            ok, msg = False, "Could not start: %s" % str(exc)[:120]
        self.status = msg
        return ok, msg

    def stop(self):
        try:
            self.runner.stop()
        finally:
            self.status = "Stopped"

    def running(self):
        try:
            return bool(self.runner.running())
        except Exception:
            return False


def sensor_line(line):
    """One rtl_433 JSON line in plain words, or None."""
    from ops_agent import sensors433
    r = sensors433.parse_line(line)
    if not r:
        return None
    return _sensor_text(r)


def _sensor_text(r):
    skip = {"time", "model", "id", "mic", "mod", "freq", "rssi", "snr", "noise"}
    bits = ", ".join("%s %s" % (k.replace("_", " "), v) for k, v in r.items() if k not in skip)[:140]
    return "%s %s: %s" % (r.get("model", "?"), r.get("id", ""), bits or "heard")


def _nmea(line):
    line = (line or "").strip()
    return line if line.startswith(("!AIVDM", "!AIVDO")) else None


_SENSOR_TRACKER = None


def sensor_tracker():
    """The one SensorTracker every sensors run feeds, so devices, names and pins outlive a Stop/Start."""
    global _SENSOR_TRACKER
    if _SENSOR_TRACKER is None:
        from ops_agent import sensors433
        _SENSOR_TRACKER = sensors433.SensorTracker(store=sensors433.SensorStore())
    return _SENSOR_TRACKER


def make_sensors(popen=None, run=None, tracker=None):
    from ops_agent import ais, sdr, sensors433
    tracker = tracker if tracker is not None else sensor_tracker()

    class R(ais.SdrRunner):
        program = "rtl_433"
        install_hint = "apt install rtl-433"

        def commands(self):
            return [sensors433.rtl433_command(ppm=sdr.load_ppm())]

        def listening_text(self):
            return "Listening on 433.92 MHz"
    a = RunnerAdapter(None, fmt=sensor_line)

    def on_line(line):
        reading = sensors433.parse_line(line)
        if reading:
            tracker.add_reading(reading)
            a.add(_sensor_text(reading), fields=reading)

    a.tracker = tracker
    a.runner = R(on_line, **_kw(popen, run))
    return a


def make_ais(popen=None, run=None, feed=None):
    """AIS-catcher's NMEA lines. A shared AisFeed (ais.py) may be passed to also put the ships on the map."""
    from ops_agent import ais
    a = RunnerAdapter(None)
    assembler = ais.Assembler()

    class Feed:
        def add_line(self, line):
            nmea = _nmea(line)
            if nmea:
                with a._lock:
                    a._lines.append(nmea)
            message = feed.add_line(line) if feed is not None else assembler.line(line)
            if message is not None:
                a.heard("message", dict(message, mmsi="%09d" % message["mmsi"]))
    a.runner = ais.AisRunner(Feed(), **_kw(popen, run))
    return a


def make_aprs(work_dir, popen=None, run=None):
    from ops_agent import aprs
    a = RunnerAdapter(None)
    runner = aprs.AprsRunner(work_dir, **_kw(popen, run))
    inner = runner.on_line

    def tap(line):
        inner(line)
        m = aprs.TNC2.match((line or "").strip())
        if m:
            packet = m.group(1)
            header = packet.partition(":")[0]
            sender, _, destination = header.partition(">")
            a.add(packet, fields={"from_call": sender, "to_call": destination.split(",")[0]})
    runner.on_line = tap
    a.runner = runner
    return a


def _kw(popen, run):
    kw = {}
    if popen is not None:
        kw["popen"] = popen
    if run is not None:
        kw["run"] = run
    return kw


class AdsbRun:
    """A receiver of our own (cli_decode.AdsbReceiver), started, watched and ended on its own thread."""

    def __init__(self, make):
        import threading
        self.make, self.path, self.from_service, self.error, self.done = make, None, False, "", False
        self.end = threading.Event()
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def _work(self):
        receiver = None
        try:
            receiver = self.make()
            receiver.start()
            self.from_service, self.path = receiver.from_service, receiver.path
            while not self.end.wait(0.5):
                receiver.check()
        except Exception as exc:                # said on the card
            self.error = str(exc)[:200] or "The receiver stopped."
        finally:
            try:
                if receiver is not None:
                    receiver.stop()
            except Exception as exc:
                self.error = self.error or str(exc)[:200]
            self.done = True


class AdsbAdapter(_Adapter):
    """Reads the aircraft.json of readsb.service. When there is none it listens with a readsb of its own, if one is
    installed, and fails closed rather than claiming anything is heard."""

    def __init__(self, path=None, read=None, live=None):
        super().__init__()
        self.live, self.run = live, None
        from ops_agent import aircraft
        self.path = path or aircraft.AIRCRAFT_FILE
        self.read = read or (lambda p: open(p).read())
        self.on = False
        self._aircraft = []

    @property
    def receiving(self):
        """Whether this card, not the service, has the dongle or is taking it or letting it go."""
        return self.run is not None and not self.run.done and not self.run.from_service

    def start(self, arg=None, request=None):
        if self.run is not None and not self.run.done:
            return (True, self.status) if self.on else (False, "Still letting go of the receiver. Try again in a moment.")
        self.run, self.on, self._aircraft = None, True, []
        ok, words = self.poll()
        if ok or not (self.live or shutil.which("readsb")):
            return ok, words
        reason = request() if request is not None else ""
        if reason:
            self.status = reason
            return False, reason
        from ops_agent import cli_decode
        self.run, self.on, self.status = AdsbRun(self.live or cli_decode.AdsbReceiver), True, "Starting"
        return True, self.status

    def poll(self):
        from ops_agent import aircraft
        if not self.on:
            return False, "Stopped"
        run = self.run
        if run is not None and run.done:
            self.on, self.status = False, run.error or "Stopped"
            return False, self.status
        try:
            got = aircraft.parse(self.read(run.path or "" if run else self.path))
        except OSError:
            got = None
        if got is None and run is not None:
            return True, self.status            # still starting, or caught between two writes
        if got is None:
            self.on = False
            self.status = "readsb is not running (no %s)" % self.path
            return False, self.status
        self._aircraft = got
        with self._lock:
            self._lines.clear()
            for a in got[:MAX_LINES]:
                self._lines.append("%s %s alt %s" % (a.get("hex"), (a.get("flight") or "").strip(),
                                                      a.get("alt_baro", "?")))
        for row in got:
            if not isinstance(row.get("seen"), (int, float)) or row["seen"] < aircraft.HEARD_S:
                self.heard("position", row)
        ours = run is not None and not run.from_service
        self.status = "%d aircraft, %s" % (len(got), "heard by this card" if ours else "from readsb.service")
        return True, self.status

    def running(self):
        return self.on

    def stop(self):
        self.on = False
        if self.run is not None:
            self.run.end.set()                  # it lets go on its own thread
        self.status = "Stopped"

    def positions(self):
        return [(a["hex"], (a.get("flight") or a["hex"]).strip(), a["lat"], a["lon"]) for a in self._aircraft
                if isinstance(a.get("lat"), (int, float)) and isinstance(a.get("lon"), (int, float))]


NAVTEX_FREQS = (518.0, 490.0)       # international English first, then the national channel


def navtex_tuning_note(freq_khz, upconverter_mhz=None):
    """Which upconverter preset or offset freq_khz needs, in plain words (the saved offset by default)."""
    from ops_agent import navtex, sdr
    if upconverter_mhz is None:
        upconverter_mhz = sdr.load_upconverter_mhz()
    return navtex.tuning_for(freq_khz, upconverter_mhz)[1]


class NavtexAdapter(_Adapter):
    def __init__(self, runner=None, upconverter_mhz=None):
        super().__init__()
        from ops_agent import navtex
        adapter = self

        class Log(navtex.NavtexLog):
            def add(self, msg):
                stored = super().add(msg)
                adapter.heard("message", {"station_name": msg.station_name, "freq_khz": msg.freq_khz,
                                          "complete": msg.complete,
                                          "subject": msg.subject_name, "ident": msg.ident}, msg.text)
                return stored

        self.log = Log()
        self.runner = runner or navtex.NavtexRunner(self.log)
        self.upconverter_mhz = upconverter_mhz      # None: read the saved preset each time
        self.freq_khz = NAVTEX_FREQS[0]

    def upconverter(self):
        if self.upconverter_mhz is not None:
            return float(self.upconverter_mhz)
        from ops_agent import sdr
        return sdr.load_upconverter_mhz()

    def tuning_note(self, freq_khz=None):
        return navtex_tuning_note(freq_khz or self.freq_khz, self.upconverter())

    def start(self, arg=None, *, request=None):
        from ops_agent import navtex

        if self.running():
            return True, self.status
        try:
            freq = float(arg) if arg is not None else NAVTEX_FREQS[0]
        except (TypeError, ValueError):
            freq = NAVTEX_FREQS[0]
        freq = freq if freq in NAVTEX_FREQS else NAVTEX_FREQS[0]
        upconverter = self.upconverter()
        # Check the actual USB tuning point before asking another session to release the receiver.
        tuned, note = navtex.tuning_for(freq, upconverter)
        if tuned is None:
            self.status = note
            return False, note
        if request is not None:
            reason = request()
            if reason:
                self.status = reason
                return False, reason
        self.freq_khz = freq
        ok, msg = self.runner.start(freq, upconverter)
        self.status = msg if note in msg else "%s. %s" % (msg, note)
        return ok, self.status

    def stop(self):
        self.runner.stop()
        self.status = "Stopped"

    def running(self):
        return self.runner.running()

    def lines(self):
        """Messages grouped by station, then subject, newest first within each subject.

        Only the newest messages that fit in MAX_LINES are grouped, so a long history drops the
        oldest messages rather than hiding recent ones below the cut.
        """
        newest = sorted(list(self.log.messages), key=lambda m: m.received, reverse=True)
        kept, used, seen, stations = [], 0, set(), set()
        for m in newest:
            cost = 1 + (m.station_name not in stations) + ((m.station_name, m.subject_name) not in seen)
            if used + cost > MAX_LINES:
                break
            kept.append(m)
            stations.add(m.station_name)
            seen.add((m.station_name, m.subject_name))
            used += cost
        groups = {}
        for m in kept:
            groups.setdefault(m.station_name, {}).setdefault(m.subject_name, []).append(m)
        out = []
        mixed = len({m.freq_khz for m in kept}) > 1
        for station, subjects in groups.items():
            out.append("%s:" % station)
            for subject, messages in subjects.items():
                out.append("  %s" % subject)
                for m in messages:
                    flag = "" if m.complete else " (part)"
                    channel = " [%g kHz]" % m.freq_khz if mixed else ""
                    out.append("    %s%s%s: %s" % (m.ident, channel, flag, " ".join(m.text.split())))
        return out


class HfdlAdapter(_Adapter):
    def __init__(self, runner=None):
        super().__init__()
        from ops_agent import hfdl
        adapter = self

        class Tracker(hfdl.HfdlTracker):
            def add_frame(self, frame, now=None):
                super().add_frame(frame, now)
                adapter.heard(frame.get("kind") or "message", frame, frame.get("text"))

        self.tracker = Tracker()
        self.runner = runner or hfdl.HfdlRunner(self.tracker)
        self.presets = hfdl.PRESETS
        self.preset = 0
        self.freqs = self.presets[0][1]

    def pick_preset(self, arg):
        """Choose a band from a preset index or label; anything else keeps the current one."""
        if isinstance(arg, bool):
            return
        if isinstance(arg, int):
            if 0 <= arg < len(self.presets):
                self.preset = arg
        elif isinstance(arg, str):
            for i, (label, _) in enumerate(self.presets):
                if arg == label:
                    self.preset = i
                    break
        self.freqs = self.presets[self.preset][1]

    def tuning(self):
        """(offset_khz, direct_sampling): through the saved upconverter, else the dongle's HF direct sampling."""
        from ops_agent import sdr
        try:
            mhz = float(sdr.load_upconverter_mhz() or 0.0)
        except (TypeError, ValueError):
            mhz = 0.0
        if mhz > 0:
            return int(round(mhz * 1000)), False
        return 0, True

    def start(self, arg=None):
        self.pick_preset(arg)
        offset_khz, direct = self.tuning()
        try:
            ok, msg = self.runner.start(self.freqs, offset_khz=offset_khz, direct_sampling=direct)
        except Exception as exc:
            ok, msg = False, "Could not start: %s" % str(exc)[:120]
        if ok and direct:
            msg = "%s (direct sampling; set an upconverter in SDR settings if nothing is heard)" % msg
        elif ok:
            msg = "%s (upconverter +%g MHz)" % (msg, offset_khz / 1000.0)
        self.status = msg
        return ok, msg

    def stop(self):
        self.runner.stop()
        self.status = "Stopped"

    def running(self):
        return self.runner.running()

    def lines(self):
        self.tracker.age_out()
        flights = ["%s %s via %s" % (r["flight"] or r["reg"] or r["icao"] or r["key"],
                                  "at %.2f, %.2f" % (r["lat"], r["lon"]) if r["lat"] is not None else "",
                                  r["gs"] or "?") for r in self.tracker.flight_rows()[:MAX_LINES // 2]]
        with self.tracker.lock:
            messages = list(self.tracker.messages)[-(MAX_LINES - len(flights)):]
        return flights + ["%s: %s" % (m["flight"] or m["reg"] or m["key"],
                                      " ".join(str(m["text"] or m["type"]).split())[:500])
                          for m in messages]

    def positions(self):
        return self.tracker.positions()


class DabAdapter(_Adapter):
    def __init__(self, runner=None):
        super().__init__()
        from ops_agent import dab
        adapter = self

        class Stations(dab.StationList):
            def merge(self, channel, ens_label, ens_id, stations):
                super().merge(channel, ens_label, ens_id, stations)
                for station in stations:
                    adapter.heard("station", station.to_dict())

        self.runner = runner or dab.DabRunner(stations=Stations())

        self.slide = None               # bytes of the playing station's last slideshow picture
        self.slide_version = 0          # bumped whenever self.slide changes, so the card reloads only then
        self._slide_seen = None         # (key, slide_changed, metadata_epoch) last fetched
        self._slide_fetching = False
        self._slide_session = 0
        self._slide_retried = None

    def _clear_slide(self):
        with self._lock:
            self._slide_session += 1
            self._slide_retried = None
            self._slide_seen = None
            self._set_slide(None)

    def start(self, arg=None):
        """Scan the UK Band III channels for ensembles and their stations."""
        return self._background(lambda: self.runner.scan())

    def play(self, key):
        """Play one scanned station by key on a background thread (the tool start can take a moment)."""
        begin = getattr(self.runner, "begin_play", None)
        if begin is None:
            self.runner.cancel_scan()
            return self._start_play(lambda: self.runner.play(key))
        ticket = begin()                # on this thread, so a Stop pressed before the worker runs still wins
        return self._start_play(lambda: self.runner.play(key, ticket))

    def _start_play(self, job):
        self._clear_slide()
        return self._background(job)

    def stop_play(self):
        """Stop the playing station but keep the scanned list."""
        self.runner.stop()
        self._clear_slide()
        self.status = "Stopped"

    def stop(self):
        try:
            self.runner.cancel_scan()
            self.runner.stop()
        finally:
            self._clear_slide()
            super().stop()

    def running(self):
        return bool(self.busy or self.runner.running())

    @property
    def status(self):
        """The card status; a stale "Playing ..." gives way to the runner's own once the decoder has exited."""
        own = self.__dict__.get("_status", "Stopped")
        runner_status = str(getattr(self.runner, "status", "") or "")
        if not self.busy and str(own).startswith("Playing") and (
                getattr(self.runner, "playing", None) is None or not runner_status.startswith("Playing")):
            return getattr(self.runner, "status", None) or "Stopped"
        return own

    @status.setter
    def status(self, value):
        self.__dict__["_status"] = value

    def rows(self):
        return self.runner.stations.rows()

    def playing_station(self):
        key = getattr(self.runner, "playing", None)
        return self.runner.stations.get(key) if key else None

    def lines(self):
        out = ["%s (%s, %s)" % (r["label"], r["channel"], r["ensemble"] or "?") for r in self.rows()]
        st = self.playing_station()
        if st is not None:
            out.append("Now playing: %s" % st.label)
            out.extend("  " + text for text in st.dls_history)
        return out

    def _set_slide(self, data):
        if data != self.slide:
            self.slide = data
            self.slide_version += 1

    def retry_unreadable_slide(self, version):
        """An incomplete picture can arrive before the full slide at the same stamp."""
        with self._lock:
            if version == self.slide_version and self._slide_seen != self._slide_retried:
                self._slide_retried = self._slide_seen
                self._slide_seen = None
                self._set_slide(None)

    def poll_slide(self, fetch_now=False):
        """Refetch the playing station's picture when its slide_changed stamp moves. Never blocks the GUI
        unless fetch_now (tests); the HTTP fetch runs on a daemon thread."""
        st = self.playing_station()
        if st is None or not st.has_slide:
            if self.slide is not None or self._slide_fetching:
                self._clear_slide()
            return False
        seen = (st.key, st.slide_changed, getattr(self.runner, "metadata_epoch", 0))
        with self._lock:
            # A different ensemble may appear and disappear between two UI ticks.
            # Its timestamps are not comparable, even when the service ID matches.
            if self._slide_seen is not None and seen[2] != self._slide_seen[2]:
                self._slide_seen = None
                self._set_slide(None)
            if self.busy or seen == self._slide_seen or self._slide_fetching:
                return False
            session = self._slide_session
            self._slide_fetching = True
        key = st.key

        def go():
            try:
                data = self.runner.fetch_slide(key)
            except Exception:
                data = None
            with self._lock:
                self._slide_fetching = False
                if (data and session == self._slide_session and self.playing_station() is st
                        and st.has_slide and st.slide_changed == seen[1]
                        and getattr(self.runner, "metadata_epoch", 0) == seen[2]):
                    self._slide_seen = seen     # failed or superseded requests can retry next tick
                    self._set_slide(bytes(data))

        if fetch_now:
            go()
        else:
            import threading
            threading.Thread(target=go, daemon=True).start()
        return True


class SameAdapter(_Adapter):
    def __init__(self, runner=None):
        super().__init__()
        from ops_agent import same
        self.runner = runner or same.SameRunner()
        previous = self.runner.decoder.on_alert

        def on_alert(alert):
            if previous is not None:
                previous(alert)
            self.heard("alert", alert, ", ".join(alert.get("states", [])))

        self.runner.decoder.on_alert = on_alert
        self.seen_alerts = {(a["raw"], a["issued"]) for a in self.runner.decoder.alerts}

    def start(self, arg=None):
        ok, self.status = self.runner.start()
        return ok, self.status

    def stop(self):
        self.runner.stop()
        self.status = "Stopped"

    def running(self):
        return self.runner.running()

    def new_alerts(self):
        """New alerts in severity order, even if the receiver has since stopped."""
        fresh = []
        for alert in self.runner.decoder.active():
            key = (alert["raw"], alert["issued"])
            if key not in self.seen_alerts:
                self.seen_alerts.add(key)
                fresh.append(alert)
        return fresh

    def lines(self):
        return ["%s from %s: %s" % (a["event_name"], a["org_name"], ", ".join(a["states"]))
                for a in list(self.runner.decoder.alerts)[-MAX_LINES:]]


class RecordingAdapter(_Adapter):
    """TETRA and EPIRB read a saved IQ recording (from the SDR tab's recorder): receive and classify only."""

    def __init__(self, key, read=None):
        super().__init__()
        self.key, self.read = key, read
        self._reading = None

    def stop(self):
        self._reading = self._job_token = None
        super().stop()

    def show(self, text):
        """Put a line on screen WITHOUT raising a decoder event: a beacon reaches the watch list only through
        epirb.event(), which drops self-tests and readings whose error correction failed."""
        text = (text or "").strip()
        if text:
            with self._lock:
                self._lines.append(text)

    def _default(self, path, token):
        if self.key == "tetra":
            from ops_agent import tetra
            return [tetra.read_recording(path)["summary"]]
        from ops_agent import epirb
        result = epirb.beacons_in(path)
        return self.epirb_lines(result, token) if token is self._reading else []

    def epirb_lines(self, result, token=None):
        """Summary, then each beacon's banner and reading. Each beacon goes to the watch list as an event,
        and a clean, non-test reading carries a notification with the recording context and UK emergency guidance."""
        from ops_agent import epirb
        out = [result["summary"]]
        for m in result.get("beacons", []):
            if token is not None and token is not self._reading:
                break
            level, text = m.get("banner") or epirb.banner(m)
            if text:
                out.append(("!! " if level == "alert" else "") + text)
            ev = epirb.event(m)
            if ev is not None:
                note = epirb.notification(m)
                if note is not None:
                    ev["notify"] = note
                if self.on_event is not None:
                    self.on_event(ev)
            out.append(m.get("words") or epirb.words(m))
        return out

    def start(self, arg=None):
        if not arg:
            self.status = "Pick a recording first"
            return False, self.status
        if self.busy:
            return False, "A recording is already being read"
        self._reading = token = object()
        with self._lock:
            self._lines.clear()

        def job():
            lines = self.read(arg) if self.read else self._default(arg, token)
            for line in lines:
                if token is not self._reading:
                    return False, "Stopped"
                if self.key == "epirb":
                    self.show(line)
                else:
                    self.add(line)
            return True, "Read %s" % str(arg).rsplit("/", 1)[-1]
        return self._background(job)


class PoliceAdapter(_Adapter):
    """Monitor an existing local OP25 receiver and its DMR gate without taking over its dongle."""

    def __init__(self, nearby=None, calls=None, dv=None):
        super().__init__()
        from ops_agent import police
        self.nearby = nearby if nearby is not None else police.Police()
        self.calls = calls if calls is not None else police.P25Calls()
        self.dv = dv if dv is not None else police.Dv(self.nearby.scratch)
        self.sites = None
        self.p25 = {}
        self.dmr = {}
        self.on = False
        self.control_message = ""

    def running(self):
        return self.on

    def start(self, arg=None):
        if self.busy:
            return False, "Wait for the previous request to finish"
        self.calls.reset()
        self.control_message = ""
        self.p25 = self.dmr = {}
        self.on = True
        self.status = "Monitoring local OP25"
        return True, self.status

    def stop(self):
        self.on = False
        self.status = "Stopped"

    def poll(self, kit):
        if self.busy:
            return
        monitoring = self.on

        def job():
            self.sites = self.nearby.snapshot(kit)
            if monitoring and self.on:
                self.calls.poll()
                self.p25 = self.calls.snapshot()
                self.dmr = self.dv.snapshot()
                if self.on and not self.p25.get("err") and self.encrypted_call():
                    self.control_message = self.calls.command("skip")
                if self.on:
                    cur = self.p25.get("cur") or {}
                    if not self.p25.get("err") and cur.get("tgid"):
                        self.heard("P25 call", cur, "TG %s %s" % (cur["tgid"], cur.get("tag", "")))
                    if self.dmr.get("ok"):
                        for slot in self.dmr.get("slots", []):
                            if slot.get("state") == "clear":
                                self.heard("DMR call", slot, "TG %s" % slot.get("tg", ""))
                    return True, self.p25.get("err") or "Monitoring local OP25"
            return True, "Stopped"
        self._background(job)

    def encrypted_call(self):
        cur = self.p25.get("cur") or {}
        recent = self.p25.get("calls") or []
        return bool(cur.get("tgid") and (cur.get("enc") or (
            recent and recent[0].get("tgid") == cur["tgid"] and not recent[0].get("end") and recent[0].get("enc"))))

    def can_command(self, what):
        if not self.on or self.busy or self.p25.get("err") or self.calls.chan is None:
            return False
        cur = self.p25.get("cur") or {}
        if what == "hold":
            return bool(cur.get("tgid") and not self.encrypted_call())
        if what == "release":
            return bool(cur.get("hold"))
        return what == "skip" and bool(cur.get("tgid"))

    def command(self, what):
        if not self.can_command(what):
            return False, "Control unavailable"

        def job():
            self.control_message = self.calls.command(what)
            return True, "Monitoring local OP25"
        return self._background(job)

    def lines(self):
        sites = self.sites
        lines = ["Nearby licensed P25 sites"]
        if sites is None:
            lines.append("Checking nearby licences")
        elif not sites.get("installed"):
            lines.append("Public safety licence database unavailable")
        elif sites.get("nopos"):
            lines.append("Waiting for a GPS fix")
        else:
            lines.append("%s | %s" % (sites.get("place") or "Nearby", "GPS fix" if sites.get("src") == "gps"
                                      else "Last GPS fix"))
            if sites.get("source"):
                lines.append(sites["source"])
            lines.extend("%s, %s | %.1f mi | %s | %s frequencies" %
                         (s["name"], s["city"], s["mi"], s["kind"], s["n"]) for s in sites.get("p25", []))
            if not sites.get("p25"):
                lines.append("No nearby licensed P25 sites found")
        lines.append("\nP25 current call")
        cur = self.p25.get("cur") or {}
        if not self.on:
            lines.append("Monitoring stopped")
        elif self.p25.get("err"):
            lines.append(self.p25["err"])
        elif cur.get("tgid"):
            lines.append("TG %s %s | %s" % (cur["tgid"], cur.get("tag", ""),
                                           "Encrypted (skipped)" if self.encrypted_call() else "Clear"))
        else:
            lines.append("Waiting for a call")
        if self.on and cur.get("hold") and not self.p25.get("err"):
            lines.append("Holding TG %s" % cur["hold"])
        if self.on and self.control_message:
            lines.append(self.control_message)
        lines.append("\nRecent P25 calls")
        lines.extend("TG %s %s | %s | %s s" % (c["tgid"], c.get("tag", ""),
                     "Encrypted (skipped)" if c.get("enc") else "Clear", c.get("dur", 0))
                     for c in self.p25.get("calls", []))
        lines.append("\nP25 talkgroups")
        lines.extend("TG %s %s | %s clear | %s encrypted (skipped)" %
                     (g["tgid"], g.get("tag", ""), g["clear"], g["enc"]) for g in self.p25.get("groups", []))
        lines.append("\nDMR timeslots")
        dmr = self.dmr
        slots = {s["slot"]: s for s in dmr.get("slots", [])} if self.on and dmr.get("ok") else {}
        if self.on and not dmr.get("ok"):
            lines.append(dmr.get("err") or "Waiting for DMR gate")
        for n in (1, 2):
            slot = slots.get(n, {})
            state = slot.get("state", "waiting")
            label = "Encrypted (skipped)" if state == "encrypted" else state.capitalize()
            tg = " | TG %s" % slot["tg"] if slot.get("tg") is not None else ""
            lines.append("Timeslot %s: %s%s" % (n, label, tg))
        return lines


class SubghzAdapter(_Adapter):
    def __init__(self, survey=None):
        super().__init__()
        from ops_agent import subghz_survey
        self.mhz = subghz_survey.DEFAULT_MHZ
        self.session = subghz_survey.Survey()
        self.survey = survey or (lambda: subghz_survey.run_survey_locked(mhz=self.mhz))

    def start(self, arg=None):
        """One listening window, judged as one press. arg is an index into the survey's bands."""
        from ops_agent import subghz_survey
        if type(arg) is int and 0 <= arg < len(subghz_survey.BANDS):
            self.mhz = subghz_survey.BANDS[arg]

        def job():
            ok, msg, recs = self.survey()
            if not ok or msg == "Stopped":
                return ok, msg
            for text in dict.fromkeys(subghz_survey.summary(r) for r in recs if not r.get("noise")):
                self.add(text)
            counted, words = self.session.add_window(recs)
            if self.session.untimed:
                self.add("No usable pulse timing came with these signals, so Security+ was not checked.")
            return True, words if counted else "%s. %s" % (msg, words)
        self.status = "Listening on %g MHz for 20 seconds. Press the button once now." % self.mhz
        return self._background(job)[0], self.status

    def lines(self):
        """The verdicts first, this remote's at the top: they are the answer, the packages below the evidence."""
        out = [v["summary"] for v in reversed(self.session.verdicts())]
        return out + ([""] if out else []) + super().lines()

    def next_remote(self):
        v = None if self.busy else self.session.next_remote()
        if v:
            self.clear()
            self.status = "Verdict kept. Start, then press a button on the next remote."
        return v

    def clear(self):
        with self._lock:
            self._lines.clear()

    def save_report(self):
        """Write the report away from the window's thread."""
        from ops_agent import subghz_survey
        verdicts = self.session.verdicts()
        if self.busy or not verdicts:
            return False, "Nothing to report yet"

        def job():
            path = subghz_survey.save_report(verdicts)
            return True, "Report saved in Files as %s. It holds no codes or serial numbers." % (
                path.rsplit("/", 1)[-1])
        self.status = "Saving the report"
        return self._background(job)


class RemotesAdapter(_Adapter):
    """Names the remotes the sub-GHz survey has heard since Ops opened, and any older saved captures. No radio."""

    def __init__(self, listing=None, read=None):
        super().__init__()
        self.listing, self.read = listing, read
        self.survey_heard = lambda: ()           # build_panel points this at the survey card

    def start(self, arg=None):
        from ops_agent import remotes_rx, subghz_survey
        rows = [dict(r, file="Survey") for r in self.survey_heard()]
        rows += (self.listing or subghz_survey.list_captures)()
        got = remotes_rx.readings_from_captures(rows, read=self.read or subghz_survey.read_capture)
        with self._lock:
            self._lines.clear()
        for text in dict.fromkeys("%s: %s" % pair for pair in got):
            self.add(text)
        if not rows:
            self.status = "Nothing to read yet. Run the sub-GHz survey first."
        else:
            self.status = "%d of %d signal%s named" % (len(got), len(rows), "" if len(rows) == 1 else "s")
        return True, self.status


EXTRAS = (
    Spec("subghz", "Sub-GHz survey",
         "Tells a fixed-code remote from a rolling one. Press one button once for each Start, three times over.",
         ("rtl_433",), None, "Receive and classify only. Nothing here replays or transmits, and codes are not saved."),
    Spec("remotes", "Garage and gate remotes",
         "Names the KeeLoq and Security+ 1.0 remotes the sub-GHz survey has heard. For remotes you own or look after.",
         (), "_always", "KeeLoq cannot be replayed or opened. A Security+ counter is shown as evidence only. "
                        "Security+ 2.0 and other makes are not read."),
)
_CHECKS["_always"] = lambda which=None: True


def _weather_sample(event):
    """A numeric weather snapshot only. Never persist a serial, position or raw line."""
    import time
    fields = []
    for key, unit, low, high in (("alt", "m", -500, 60000), ("temp_c", "°C", -150, 100),
                                 ("humidity", "% RH", 0, 100)):
        value = event.get(key)
        if type(value) in (int, float) and low <= value <= high:
            fields.append(f"{value:g} {unit}")
    if fields:
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()) + "  " + "  ".join(fields)


def save_weather_note(key, rows=(), omitted=0):
    """Keep the current weather results using the same private writer as Files > Notes."""
    import re
    from datetime import datetime, timezone
    from . import files_panel
    store = files_panel.FilesStore()
    if key == "wxsat":
        title = "Meteor-M"
        rows = [f"{g['name']}  Image files: {len(g['pictures'])}"
                + ("  (recently updated, count may change)" if g.get("recording") else "")
                for g in files_panel.picture_groups(store)
                if re.fullmatch(r"Meteor-[a-z0-9_]{8}", g["name"]) and g["pictures"]]
        omitted = max(0, len(rows) - MAX_LINES)
        rows = rows[:MAX_LINES]
        if not rows:
            return "No Meteor-M pass folders with image files yet."
        header = "Meteor-M pass index. Open Satellites to inspect the pictures."
    elif key == "sonde":
        if not rows:
            return "No radiosonde weather readings yet."
        title = "Radiosonde"
        header = "Radiosonde readings by reception time. Missing measurements are omitted."
    else:
        raise ValueError("Unknown weather result")
    now = datetime.now(timezone.utc)
    if omitted:
        header += f" Latest {len(rows)} shown. Older entries omitted: {omitted}."
    name = title + now.strftime("-%Y%m%d-%H%M%S-%f")
    body = header + now.strftime("\nSaved %Y-%m-%d %H:%M:%S UTC\n\n") + "\n".join(rows) + "\n"
    ok, message, saved = files_panel.save_note(store, name, body)
    return f"Saved in Files > Notes as {saved}" if ok else f"Could not save weather results: {message}"


class WeatherAirAdapter(_Adapter):
    """Reuse the locked pipelines. Only selected fields go to the event history."""

    def __init__(self, key):
        super().__init__()
        self.key = key
        self.runner = None
        if key == "sonde":
            from collections import deque
            self.weather = deque(maxlen=MAX_LINES)
            self.omitted = 0

    def weather_rows(self):
        return self.weather_snapshot()[0]

    def weather_snapshot(self):
        with self._lock:
            return tuple(self.weather), self.omitted

    def event(self, event):
        if self.key == "sonde":
            sample = _weather_sample(event)
            if sample:
                with self._lock:
                    if len(self.weather) == self.weather.maxlen:
                        self.omitted += 1
                    self.weather.append(sample)
        keys = {"acars": ("flight", "freq_mhz", "label"),
                "vdl2": ("freq_mhz", "flight"),
                "sonde": ("type", "lat", "lon", "alt", "temp_c"),
                "pager": ("standard",)}[self.key]
        fields = {k: event[k] for k in keys if event.get(k) is not None}
        self.add(self.key.upper() + " " + " ".join("%s=%s" % (k, str(v)[:40])
                                                   for k, v in fields.items()), fields=fields)

    def start(self, arg=None):
        from ops_agent import decoders
        if self.running():
            return True, self.status
        self.stop()
        folder = None
        try:
            if self.key == "wxsat":
                import tempfile
                from pathlib import Path
                from ops_agent import satlib
                from .files_panel import SAT_KEY, store_roots
                root = Path(store_roots()[SAT_KEY][0])
                if root.is_symlink():
                    raise ValueError("Satellite folder is a link")
                root.mkdir(mode=0o700, parents=True, exist_ok=True)
                folder = Path(tempfile.mkdtemp(prefix="Meteor-", dir=root))
                command = satlib.satdump_command("meteor_m2-x_lrpt", folder)
                decoder = decoders.Decoder("Meteor-M LRPT", [command], lambda line: None)
            elif self.key == "sonde":
                decoder = decoders.sonde(arg)
            elif self.key == "pager":
                decoder = decoders.pager(arg, flex=True, keep_text=False)
            else:
                decoder = {"acars": decoders.acars, "vdl2": decoders.vdl2}[self.key]()
            self.runner = decoders.DecoderRunner(decoder, on_event=self.event)
            ok, self.status = self.runner.start()
        except (OSError, TypeError, ValueError, RuntimeError) as exc:
            self.stop()
            ok, self.status = False, "Could not start: %s" % str(exc)[:120]
        if folder is not None:
            if ok:
                self.add("Satellite passes / " + folder.name)
            else:
                try:
                    folder.rmdir()
                except OSError:
                    pass
        return ok, self.status

    def running(self):
        return self.runner is not None and self.runner.running()

    def stop(self):
        if self.runner is not None:
            self.runner.stop()
            self.runner = None
        super().stop()


def make_adapter(key, work_dir=None):
    """A fresh adapter for one card, or None if the key has no runner."""
    import os
    import tempfile
    if key in AIR_WEATHER:
        return WeatherAirAdapter(key)
    if key == "sensors":
        return make_sensors()
    if key == "ais":
        return make_ais()
    if key == "aprs":
        return make_aprs(work_dir or os.path.join(tempfile.gettempdir(), "ops-aprs"))
    return {"adsb": AdsbAdapter, "navtex": NavtexAdapter, "hfdl": HfdlAdapter, "dab": DabAdapter,
            "same": SameAdapter, "p25dmr": PoliceAdapter, "subghz": SubghzAdapter, "remotes": RemotesAdapter,
            "tetra": lambda: RecordingAdapter("tetra"),
            "epirb": lambda: RecordingAdapter("epirb")}.get(key, lambda: None)()


def start_decoder(adapter, spec, arg=None, which=shutil.which, *, request=None):
    """Start one decoder, failing closed when its tool is missing. Returns (ok, message)."""
    ready, missing = decoder_status(spec, which)
    if not ready:
        return False, status_text(ready, missing)
    if adapter is None:
        return False, "No runner for this decoder"
    if isinstance(adapter, (NavtexAdapter, AdsbAdapter)):
        return adapter.start(arg, request=request)
    if request is not None and spec.key not in NON_RECEIVERS:
        reason = request()
        if reason:
            adapter.status = reason
            return False, reason
    return adapter.start(arg)


def hfdl_track_reports(rows, now):
    """Translate the decoder's flight snapshot into timestamped TrackStore reports."""
    from ops_agent.maplayer import valid_position

    return [("hfdl:" + row["key"],
             {"source": "hfdl", "kind": "aircraft",
              "label": row["flight"] or row["reg"] or row["icao"] or row["key"],
              "lat": row["lat"], "lon": row["lon"]}, row.get("position_time", now - row["age"]))
            for row in rows if valid_position(row["lat"], row["lon"])]


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    A responsive grid of decoder cards; each runnable card has a Start/Stop button and a live results box.
    activate() re-reads which tools are present and resumes the results timer; deactivate() stops the timer
    and every running decoder, so the dongle is released when the tab is left. Qt is imported here so the
    pure helpers above load on a dev box with no screen.
    """
    from PyQt6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap, QPolygonF
    from PyQt6.QtWidgets import (QApplication, QComboBox, QFileDialog, QGridLayout, QHBoxLayout,
                                 QLabel, QListWidget, QListWidgetItem, QPlainTextEdit,
                                 QPushButton, QScrollArea,
                                 QVBoxLayout, QWidget)

    from . import dialogs, resources, style
    from .sdr_panel import chamfer_points

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    confirming = False

    def request_radio(card):
        nonlocal confirming
        if confirming:
            return "A radio take-over is already being confirmed."
        offer = getattr(win, "offer_rail", None)
        if callable(offer):
            # The SDR rail is known to be off: ask the usual question in place of a start that would only fail.
            # A no carries on as before, for a receiver that is not powered from this rail.
            confirming = True
            try:
                note = offer(card.spec.title, "SDR", required=False)
            finally:
                confirming = False
            if note:
                return note
        panel = getattr(win, "pages", {}).get("SDR")
        current_name = getattr(win, "current_name", lambda: TAB)
        tab = current_name()

        def owners():
            active = {other.spec.title: other.adapter for other in cards
                      if other is not card and holds_receiver(other)}
            if panel is not None:
                engine = panel.sdr
                if engine is not None or panel.starting or panel.bias_busy:
                    active[getattr(win, "res_held", {}).get("sdr", "SDR")] = engine if engine is not None else panel
            return active

        def pump(seconds):
            QApplication.processEvents()
            time.sleep(seconds)

        confirming = True
        try:
            # One that was stopped a moment ago is not something to take over from.
            wait_let_go([other for other in cards if other is not card and not other.running()], pump)
        finally:
            confirming = False
        if getattr(win, "_closing", False) is True or current_name() != tab:
            return "Take-over cancelled."
        before = owners()
        if not before:
            return ""

        def confirm(text):
            return (dialogs.confirm(card, text, "Take over radio", yes="Take over", default="no")
                    and not getattr(win, "_closing", False) and current_name() == tab
                    and not (panel is not None and (panel.starting or panel.bias_busy)))

        def stop(holder):
            for other in cards:
                if other.adapter is before[holder]:
                    other.stop()
                    wait_let_go([other], pump)
                    return
            # The shared SDR lifecycle also stops its audio, scan and recordings.
            win.sdr_off()
            if panel.sdr is None:
                getattr(win, "res_held", {}).pop("sdr", None)

        def released():
            # Use the same dongle lock and process conflict check as the decoder backends.
            # A cancelled background job may still be reaping its child.
            from ops_agent.ais import SdrRunner
            probe = SdrRunner(lambda _: None)
            if probe._conflicts() or not probe._take_lock():
                return False
            probe._drop_lock()
            return True

        # An SDR start or Bias-T operation owns a worker until its completion callback.
        # Wait for that operation before attempting a handover.
        if panel is not None and (panel.starting or panel.bias_busy):
            return "The SDR is changing state. Try again when it is ready."
        confirming = True
        try:
            return resources.release_for(card.spec.title, owners, confirm, stop,
                                         resource="sdr", released=released)
        finally:
            confirming = False

    class CardHeader(QWidget):
        """Give the status a line of its own when it would displace the title."""
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere)

        def __init__(self, title):
            super().__init__()
            self.title = title
            self.status = ""
            self.colour = tok()["muted"]
            policy = self.sizePolicy()
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)

        def set_status(self, text, colour):
            if (text, colour) == (self.status, self.colour):
                return
            self.status, self.colour = text, colour
            self.setAccessibleName(f"{self.title}: {text}")
            self.updateGeometry()
            self.update()

        def parts(self, width):
            title_font = QFont(self.font().family(), 13, QFont.Weight.Bold)
            status_font = QFont(self.font().family(), 10, QFont.Weight.Bold)
            tm, sm = QFontMetrics(title_font), QFontMetrics(status_font)
            # Use the same wrapping flags here and in paintEvent, including for long tool names.
            title_width = tm.horizontalAdvance(self.title) + 2
            status_width = sm.horizontalAdvance(self.status) + 2
            stacked = title_width + 12 + 14 + status_width > width
            title = QRect(0, 0, width if stacked else title_width, tm.height())
            title.setHeight(tm.boundingRect(title, self.flags, self.title).height())
            x = 14 if stacked else width - status_width
            y = title.height() + 2 if stacked else max(0, (title.height() - sm.height()) // 2)
            status = QRect(x, y, max(1, width - x), sm.height())
            status.setHeight(sm.boundingRect(status, self.flags, self.status).height())
            led = QRect(x - 14, y + (sm.height() - 8) // 2, 8, 8)
            return title, status, led, title_font, status_font

        def heightForWidth(self, width):
            title, status, *_ = self.parts(width)
            return max(title.bottom(), status.bottom()) + 1

        def sizeHint(self):
            return self.fontMetrics().size(0, self.title)

        def paintEvent(self, _):
            title, status, led, title_font, status_font = self.parts(self.width())
            p = QPainter(self)
            p.setFont(title_font)
            p.setPen(QColor(tok()["text"]))
            p.drawText(title, self.flags, self.title)
            p.setFont(status_font)
            p.setPen(QColor(self.colour))
            p.drawText(status, self.flags, self.status)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.colour))
            p.drawRect(led)
            p.end()

    class CardState(QLabel):
        """Keep an unbroken filename or diagnostic from widening the whole catalogue."""
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter |
                    Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere)

        def minimumSizeHint(self):
            return self.fontMetrics().size(0, "Stopped")

        def sizeHint(self):
            size = self.minimumSizeHint()
            size.setHeight(self.heightForWidth(200))
            return size

        def heightForWidth(self, width):
            metrics = self.fontMetrics()
            return max(metrics.height(), metrics.boundingRect(QRect(0, 0, max(1, width), 1),
                                                              self.flags, self.text()).height())

        def paintEvent(self, _):
            painter = QPainter(self)
            painter.setPen(self.palette().windowText().color())
            painter.drawText(self.rect(), self.flags, self.text())
            painter.end()

    class Card(QWidget):
        decoder_event = pyqtSignal(dict)
        weather_saved = pyqtSignal(str)

        def __init__(self, spec, runnable):
            super().__init__()
            self.spec = spec
            self.ready = False
            self.missing = []
            self._adapter = None
            self.setup_busy = False
            self.review_cancelled = False
            self.decoder_event.connect(self.check_watchlist, Qt.ConnectionType.QueuedConnection)
            self.message = ""
            lay = QVBoxLayout(self)
            lay.setContentsMargins(12, 6, 12, 6)
            lay.setSpacing(3)
            self.setAccessibleName(spec.title)
            self.header = CardHeader(spec.title)
            lay.addWidget(self.header)
            self.details = []
            for text in (f"{proven.mark(spec.key)}. {spec.purpose}", spec.note):     # whether it has been seen working
                if text:
                    label = QLabel(text)
                    label.setWordWrap(True)
                    self.details.append(label)
                    lay.addWidget(label)
            self.btn = self.box = self.repair = None
            self.band = None
            if runnable:
                if spec.key in ("sonde", "pager"):
                    from PyQt6.QtWidgets import QDoubleSpinBox
                    from ops_agent.decoders import SONDE_BAND, PAGER_BAND
                    self.mhz = QDoubleSpinBox()
                    self.mhz.setAccessibleName(spec.title + " frequency in MHz")
                    self.mhz.setDecimals(4)
                    self.mhz.setRange(*(SONDE_BAND if spec.key == "sonde" else PAGER_BAND))
                    self.mhz.setValue(403 if spec.key == "sonde" else 153.35)
                    self.mhz.setSingleStep(0.0125)
                    self.mhz.setSuffix(" MHz")
                    lay.addWidget(self.mhz)
                if spec.key == "hfdl":
                    from ops_agent.hfdl import PRESETS
                    self.band = QComboBox()
                    self.band.setAccessibleName("HFDL band")
                    self.band.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                    self.band.addItems([label for label, _ in PRESETS])
                    lay.addWidget(self.band)
                if spec.key == "subghz":
                    from ops_agent.subghz_survey import BANDS, DEFAULT_MHZ
                    self.band = QComboBox()
                    self.band.setAccessibleName("Survey frequency")
                    self.band.addItems(["%g MHz" % mhz for mhz in BANDS])
                    self.band.setCurrentIndex(BANDS.index(DEFAULT_MHZ))
                    lay.addWidget(self.band)
                lay.addStretch(1)
                row = QHBoxLayout()
                actions = QHBoxLayout()
                actions.setProperty("aceCassette", True)
                row.addLayout(actions)
                row.setAlignment(actions, Qt.AlignmentFlag.AlignVCenter)
                self.btn = QPushButton("Start")
                self.btn.setProperty("aceCompact", True)
                self.btn.setMinimumWidth(86)
                self.btn.setMaximumHeight(40)
                self.btn.clicked.connect(self.toggle)
                actions.addWidget(self.btn)
                if spec.key in ("hfdl", "ais", "acars", "vdl2"):
                    self.repair = QPushButton("Repair")
                    self.repair.setProperty("aceCompact", True)
                    self.repair.setMaximumHeight(40)
                    self.repair.setToolTip("Review and rebuild the local decoder using the version supplied by Ops")
                    self.repair.clicked.connect(lambda: self.setup_decoder(repair=True))
                    actions.addWidget(self.repair)
                    self.repair.hide()
                if spec.key in ("sonde", "wxsat"):
                    self.save_weather = QPushButton("Save readings" if spec.key == "sonde" else "Save pass list")
                    self.save_weather.setProperty("aceCompact", True)
                    self.save_weather.setMaximumHeight(40)
                    self.save_weather.clicked.connect(self.save_results)
                    self.weather_saved.connect(self.saved_results, Qt.ConnectionType.QueuedConnection)
                    actions.addWidget(self.save_weather)
                self.survey_keys = ()
                survey_row = QHBoxLayout()
                if spec.key == "subghz":
                    self.next_btn, self.report_btn = QPushButton("Next remote"), QPushButton("Save report")
                    self.next_btn.clicked.connect(lambda: self.survey_action("next_remote"))
                    self.report_btn.clicked.connect(lambda: self.survey_action("save_report"))
                    self.survey_keys = (self.next_btn, self.report_btn)
                    for button in self.survey_keys:
                        button.setProperty("aceCompact", True)
                        button.setMaximumHeight(40)
                        button.setEnabled(False)
                        survey_row.addWidget(button)
                self.freq_btn = None
                self.navtex_freq = NAVTEX_FREQS[0]
                if spec.key == "navtex":
                    # A button, not a combo: one press on the trackball steps between the two channels.
                    self.freq_btn = QPushButton()
                    self.freq_btn.setProperty("aceCompact", True)
                    self.freq_btn.setMaximumHeight(40)
                    self.freq_btn.clicked.connect(self.next_freq)
                    actions.addWidget(self.freq_btn)
                    self.show_freq()
                self.state = CardState("Stopped")
                self.state.setTextFormat(Qt.TextFormat.PlainText)
                self.state.setWordWrap(True)
                row.addWidget(self.state, 1)
                lay.addLayout(row)
                if self.survey_keys:
                    survey_row.addStretch(1)
                    lay.addLayout(survey_row)
                self.box = QPlainTextEdit()
                self.box.setReadOnly(True)
                self.box.setMaximumHeight(120)
                self.box.hide()
                lay.addWidget(self.box)
            if not runnable:
                lay.addStretch(1)
            self.sensors = None
            if runnable and spec.key == "sensors":
                from .sensors_view import SensorsView   # the device table replaces the text log here
                self.sensors = SensorsView(sensor_tracker(), theme)
                self.sensors.setMinimumHeight(240)
                self.sensors.setMaximumHeight(300)
                self.sensors.hide()
                lay.addWidget(self.sensors)
            # A floor, not a fixed minimum: a fixed minimum would override the layout's own and let
            # taller (depth) buttons be squeezed on top of each other.
            self.floor = 96
            self.chip_full = self.chip_shown = ""

        @property
        def adapter(self):
            return self._adapter

        @adapter.setter
        def adapter(self, adapter):
            if self._adapter is not None:
                self._adapter.on_event = None
            self._adapter = adapter
            if adapter is not None:
                adapter.on_event = self.decoder_event.emit

        def survey_action(self, name):
            if self.adapter is not None:
                getattr(self.adapter, name)()
                self.tick()

        def save_results(self):
            import threading
            key = self.spec.key
            rows, omitted = self.adapter.weather_snapshot() if key == "sonde" and self.adapter else ((), 0)
            self.save_weather.setEnabled(False)

            def write():
                try:
                    message = save_weather_note(key, rows, omitted)
                except (OSError, ValueError):
                    message = "Could not read or save weather results."
                try:
                    self.weather_saved.emit(message)
                except RuntimeError:
                    pass  # the card was closed while writing

            threading.Thread(target=write, daemon=True).start()

        def saved_results(self, message):
            self.save_weather.setEnabled(True)
            win.say(message)

        def check_watchlist(self, event):
            note = event.get("notify")
            watch = getattr(win, "alert_watch", None)
            taken = watch is not None and watch.decoder_event(self.spec.key, event)
            if note and not taken and hasattr(win, "notify_user"):
                win.notify_user(**note)
            watchlist = getattr(win, "watchlist", None)
            if watchlist is not None:
                for hit in watchlist.check(dict(event, source=self.spec.key)):
                    win.notify_user(**hit)

        def minimumSizeHint(self):
            size = super().minimumSizeHint()
            size.setHeight(max(size.height(), self.floor))
            return size

        def sizeHint(self):
            size = super().sizeHint()
            size.setHeight(max(size.height(), self.minimumSizeHint().height()))
            return size

        def chip(self):
            """Keep the complete status text available to the header and accessibility tools."""
            if self.running():
                chip, colour = "Running", tok()["toast_info"]
            else:
                chip = ("Tool ready" if self.ready and self.btn is None
                        else status_text(self.ready, self.missing))
                colour = style.good_colour(theme()) if self.ready else tok()["toast_warn"]
            self.header.set_status(chip, colour)
            self.chip_full = self.chip_shown = chip
            font = QFont(self.font().family(), 10, QFont.Weight.Bold)
            return chip, chip, QFontMetrics(font).horizontalAdvance(chip), colour, font

        def setup_decoder(self, *, repair=False):
            from PyQt6 import sip
            from .media import in_background

            title, tool = SOURCE_SETUPS[self.spec.key]

            def repair_target():
                return not self.running() and not shutil.which(tool) and _local_decoder(self.spec.key)

            if self.setup_busy or self.running():
                return
            target = repair_target() if repair else None
            # Set up must not become an implicit repair if another installer
            # fills a missing dependency while the card or review is open.
            missing = list(self.missing)

            def changed():
                if repair:
                    return not target or repair_target() != target
                ready, current = decoder_status(self.spec, which=shutil.which)
                return ready or current != missing

            if changed():
                rescan()
                return

            def closed():
                return sip.isdeleted(self) or getattr(win, "_closing", False) is True

            def progress(text):
                self.state.setTextFormat(Qt.TextFormat.PlainText)
                self.message = text
                self.state.setText(text)
                if self.adapter is not None:
                    self.adapter.status = text

            def finish(message):
                if closed():
                    return
                self.setup_busy = False
                rescan()
                progress(message or (f"{title} ready. Choose Start to listen." if self.ready else
                                     f"Setup finished. Tools not found: {', '.join(self.missing)}."))

            def installed(result):
                finish(f"{title} setup failed. {result}" if isinstance(result, Exception) else "")

            def reviewed(result):
                if closed():
                    return
                if self.review_cancelled:
                    finish("Setup cancelled.")
                    return
                if isinstance(result, Exception):
                    finish(f"Could not review {title} setup. {result}")
                    return
                details, command = result
                question = "Set up Radiosondes?" if self.spec.key == "sonde" else f"Download and build {tool}?"
                if repair:
                    question = f"Repair or update the local {tool} by downloading and rebuilding this version?"
                text = (details + f"\n\n{question} Keep Ops open. "
                        "This can take several minutes. Reception stays off.")
                approved = dialogs.confirm(self, text, f"Review {title} setup", yes="Repair" if repair else "Set up",
                                           default="no", scroll_text=True)
                if closed():
                    return
                if approved is not True or self.review_cancelled:
                    finish("Setup cancelled.")
                    return
                if changed():
                    finish("Decoder changed. Review setup again.")
                    return
                progress(f"Setting up {title}… Keep Ops open.")
                in_background(lambda: backend.install(command), installed)

            try:
                backend = _setup_backend(self.spec.key)
            except ImportError:
                progress(f"{title} setup unavailable. Update Ops and try again.")
                return
            self.setup_busy = True
            self.review_cancelled = False
            self.btn.setEnabled(False)
            if self.repair is not None:
                self.repair.hide()
            progress(f"Checking {title} requirements…")
            in_background(backend.preview, reviewed)

        def setup_available(self):
            if self.spec.key in SOURCE_SETUPS:
                return not self.ready
            return (self.spec.key in SETUP_FEATURES and not self.ready
                    and callable(getattr(win, "show_decoder_feature", None)))

        def action_caption(self):
            return "Stop" if self.running() else "Set up" if self.setup_available() else "Start"

        def refresh(self):
            self.ready, self.missing = decoder_status(self.spec)
            if self.btn is not None and str(self.message or "").startswith("Not installed:") and not self.running():
                message = "Stopped" if self.ready else status_text(False, self.missing)
                if self.adapter is not None and self.adapter.status == self.message:
                    self.adapter.status = message
                self.message = message
                self.state.setText(message)
            if self.repair is not None:
                self.local_ready = self.ready and not cached_which(SOURCE_SETUPS[self.spec.key][1])
                self.repair.setVisible(self.local_ready and not self.setup_busy and not self.running())
            if self.btn is not None:
                self.btn.setEnabled(not self.setup_busy and (self.ready or self.running() or self.setup_available()))
                if self.spec.key in SOURCE_SETUPS:
                    self.btn.setText(self.action_caption())
                    self.btn.setToolTip("Review packages and source downloads" if self.setup_available() else "")
                elif self.spec.key in SETUP_FEATURES:
                    self.btn.setText(self.action_caption())
                    self.btn.setToolTip("Review this decoder in Settings > Features"
                                        if self.setup_available() and not self.running() else "")
                if self.freq_btn is not None and not self.running():
                    self.update_tuning_note()
            self.chip()
            self.update()

        def running(self):
            return bool(self.adapter is not None and self.adapter.running())

        def sync_freq(self):
            """Keep the channel button truthful: while running it shows the tuned channel and is locked."""
            if getattr(self, "freq_btn", None) is None:
                return
            on = self.running()
            if on:
                tuned = getattr(self.adapter, "freq_khz", None)
                if tuned in NAVTEX_FREQS:
                    self.navtex_freq = tuned
            self.show_freq()
            self.freq_btn.setEnabled(not on)

        def show_freq(self):
            self.freq_btn.setText("%g kHz" % self.navtex_freq)
            self.freq_btn.setToolTip("NAVTEX channel: press to switch between 518 and 490 kHz")

        def next_freq(self):
            if self.running():
                # The radio stays on its channel until stopped; the button is disabled meanwhile.
                self.sync_freq()
                return
            i = NAVTEX_FREQS.index(self.navtex_freq) if self.navtex_freq in NAVTEX_FREQS else -1
            self.navtex_freq = NAVTEX_FREQS[(i + 1) % len(NAVTEX_FREQS)]
            self.show_freq()
            self.update_tuning_note()
            self.update()

        def update_tuning_note(self):
            try:
                self.message = (self.adapter.tuning_note(self.navtex_freq) if self.adapter is not None
                                else navtex_tuning_note(self.navtex_freq))
            except (ImportError, OSError, ValueError, RuntimeError, AttributeError):
                self.message = "NAVTEX needs NumPy and SciPy."
            if self.adapter is not None:
                self.adapter.status = self.message  # keep the chosen channel visible on the next tick
            self.state.setText(self.message)

        def toggle(self, _checked=False, *, recording=None):
            if self.setup_busy:
                return
            if self.setup_available() and not self.running():
                if self.spec.key in SOURCE_SETUPS:
                    self.setup_decoder()
                    return
                # Leaving this page stops receivers. Keep a live recording in place.
                if any(card.running() for card in cards):
                    win.say("Stop the running decoder before opening setup.", 6)
                    return
                win.show_decoder_feature(SETUP_FEATURES[self.spec.key])
                return
            if self.running():
                self.adapter.stop()
                self.message = "Stopped"
            else:
                arg = self.band.currentIndex() if self.band is not None else None
                if self.spec.key == "navtex":
                    arg = self.navtex_freq
                if self.spec.key in ("sonde", "pager"):
                    arg = self.mhz.value()
                if self.spec.key in RECORDING:
                    arg = recording or QFileDialog.getOpenFileName(self, "Pick an IQ recording")[0]
                    if not arg:
                        return
                if self.adapter is None:
                    try:
                        self.adapter = make_adapter(self.spec.key, getattr(win, "work_dir", None))
                    except Exception as exc:
                        self.adapter, self.message = None, "Unavailable: %s" % str(exc)[:100]
                        self.state.setText(self.message)
                        self.update()
                        return
                if isinstance(self.adapter, RemotesAdapter):
                    self.adapter.survey_heard = survey_heard
                _, self.message = start_decoder(self.adapter, self.spec, arg,
                                                request=lambda: request_radio(self))
                if str(self.message or "").startswith("Not installed"):
                    # Keep the next tick from replacing the failure with an old status.
                    self.adapter.status = self.message
                    rescan()  # refresh shared tools and the visible and accessible totals
                if self.sensors is not None:
                    if self.running():
                        self.sensors.show()
                        self.sensors.start()
                elif self.box is not None:
                    self.box.show()
            self.tick()

        def tick(self):
            a = self.adapter
            if a is None:
                return
            if isinstance(a, WeatherAirAdapter):
                if hasattr(self, "mhz"):
                    self.mhz.setEnabled(not a.running())
                if a.runner is not None and not a.running() and a.status.startswith("Listening"):
                    a.stop()
                    a.status = "Decoder exited. Check the tool and receiver."
            if isinstance(a, AdsbAdapter) and a.running():
                a.poll()
            if self.band is not None:
                self.band.setEnabled(not self.running())
                if not self.running() and getattr(getattr(a, "runner", None), "error_kind", None):
                    a.status = a.runner.status
            if a.status and a.status != "Working":
                self.message = a.status
            if self.sensors is not None and self.sensors.timer.isActive() and not self.running():
                self.sensors.stop()
            text = "\n".join(a.lines()[-MAX_LINES:]) if self.sensors is None else ""
            if self.box is not None and self.box.toPlainText() != text:
                self.box.setPlainText(text)
                bar = self.box.verticalScrollBar()
                if self.spec.key == "navtex":
                    bar.setValue(bar.minimum())          # newest first: the latest is at the top
                elif self.spec.key == "subghz":
                    bar.setValue(bar.minimum())          # the verdict is at the top
                elif self.spec.key != "p25dmr":
                    bar.setValue(bar.maximum())
            self.sync_freq()
            if self.btn is not None:
                for button in self.survey_keys:
                    button.setEnabled(bool(not self.running() and a.session.presses or
                                           button is self.report_btn and not self.running() and a.session.done))
                self.btn.setText(self.action_caption())
                self.state.setText(self.message)
                if self.repair is not None:
                    self.repair.setVisible(self.local_ready and not self.setup_busy and not self.running())
            self.chip()
            self.update()

        def stop(self):
            if self.running():
                self.adapter.stop()
            if self.sensors is not None:
                self.sensors.stop()
            self.tick()

        def recolour(self):
            t = tok()
            for label in self.details:
                label.setStyleSheet("color:%s; font-size:14px;" % t["muted"])
            if self.btn is not None:
                self.state.setStyleSheet("color:%s; font-size:14px;" % t["text"])
                self.btn.setStyleSheet("" if style.DEPTH_CONTROLS else
                                       "QPushButton{background:%s;color:%s;border:1px solid %s;padding:4px 14px;}"
                                       "QPushButton:disabled{color:%s;}" % (t["btn"], t["text"], t["border"],
                                                                            t["muted"]))
                for button in self.survey_keys:
                    button.setStyleSheet(self.btn.styleSheet())
                if self.freq_btn is not None:
                    self.freq_btn.setStyleSheet(self.btn.styleSheet())
                if self.repair is not None:
                    self.repair.setStyleSheet(self.btn.styleSheet())
                self.box.setStyleSheet("QPlainTextEdit{background:%s;color:%s;border:1px solid %s;}"
                                       % (t["field"], t["text"], t["border"]))
            if self.sensors is not None:
                self.sensors.recolour()
            self.chip()
            self.update()

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            focus = QApplication.focusWidget()
            focused = focus is not None and self.isAncestorOf(focus)
            p.setPen(QPen(QColor(t["accent"]), 2) if focused else QColor(t["border"]))
            p.setBrush(QColor(t["card"]))
            frame = chamfer_points(1, 1, self.width() - 2, self.height() - 2)   # the app's cut-corner card, not a radius
            p.drawPolygon(QPolygonF([QPointF(px, py) for px, py in frame]))
            p.end()

    class DabCard(Card):
        """DAB: Start scans for ensembles; the station list plays the highlighted station with Enter (trackball
        to move), Esc stops it. The playing station's slideshow picture shows beside the list."""

        def __init__(self, spec):
            super().__init__(spec, True)
            card = self

            class Stations(QListWidget):
                def event(self, event):
                    # Take Escape before the window's own does, but only while there is a station to stop.
                    if event.type() == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape and card.on_air():
                        event.accept()
                        return True
                    return super().event(event)

                def keyPressEvent(self, event):
                    if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                        card.play_current()
                        return
                    if event.key() == Qt.Key.Key_Escape and card.on_air():
                        card.stop_play()
                        return
                    super().keyPressEvent(event)

            row = QHBoxLayout()
            self.stations = Stations()
            self.stations.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.stations.setMaximumHeight(140)
            self.stations.setToolTip("Enter plays the highlighted station, Esc stops it")
            self.stations.itemActivated.connect(lambda _item: self.play_current())
            self.stations.hide()
            row.addWidget(self.stations, 1)
            self.slide = QLabel()
            self.slide.setAccessibleName("DAB slideshow")
            self.slide.setToolTip("Current broadcast slide. This may be artwork or a station logo.")
            self.slide.setFixedSize(128, 96)
            self.slide.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.slide.hide()
            row.addWidget(self.slide)
            self.station_row = row
            self.layout().insertLayout(self.layout().count() - 1, row)
            self._keys = []
            self._slide_version = None

        def _ensure_adapter(self):
            if self.adapter is None:
                self.adapter = make_adapter(self.spec.key, getattr(win, "work_dir", None))
            return self.adapter

        def play_current(self):
            item = self.stations.currentItem()
            if item is None:
                return False
            key = item.data(Qt.ItemDataRole.UserRole)
            a = self._ensure_adapter()
            if not a.running():
                ready, missing = decoder_status(self.spec)
                reason = "" if ready else status_text(ready, missing)
                reason = reason or request_radio(self)      # take the dongle over only with consent
                if reason:
                    self.message = a.status = reason
                    self.state.setText(reason)
                    return False
            _, self.message = a.play(key)
            self.box.show()
            self.tick()
            return True

        def on_air(self):
            return self.adapter is not None and (self.adapter.running() or self.adapter.playing_station() is not None)

        def stop_play(self):
            if self.on_air():
                self.adapter.stop_play()
                self.message = "Stopped"
                self.tick()

        def tick(self):
            super().tick()
            a = self.adapter
            if a is None:
                return
            rows = a.rows()
            keys = [(r["key"], r["label"], r["channel"], r["codec"]) for r in rows]   # rescan updates show
            if keys != self._keys:
                current = self.stations.currentItem()
                keep = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
                self.stations.clear()
                for r in rows:
                    item = QListWidgetItem("%s  %s %s" % (r["label"], r["channel"], r["codec"] or ""))
                    item.setData(Qt.ItemDataRole.UserRole, r["key"])
                    self.stations.addItem(item)
                    if r["key"] == keep:
                        self.stations.setCurrentItem(item)
                if self.stations.currentItem() is None and rows:
                    self.stations.setCurrentRow(0)
                self._keys = keys
            self.stations.setVisible(bool(rows))
            a.poll_slide()
            if a.slide_version != self._slide_version:
                self._slide_version = a.slide_version
                pix = QPixmap()
                data = a.slide
                if data and pix.loadFromData(data):
                    self.slide.setPixmap(pix.scaled(self.slide.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                    Qt.TransformationMode.SmoothTransformation))
                    self.slide.show()
                else:
                    if data:
                        a.retry_unreadable_slide(self._slide_version)
                    self.slide.clear()
                    self.slide.hide()

        def recolour(self):
            super().recolour()
            t = tok()
            self.stations.setStyleSheet(
                "QListWidget{background:%s;color:%s;border:1px solid %s;}"
                "QListWidget::item:selected{background:%s;color:%s;}"
                "QListWidget:focus{border:1px solid %s;}"
                % (t["field"], t["text"], t["border"], t["accent"], t["bg"], t["accent"]))
            self.slide.setStyleSheet("QLabel{background:%s;border:1px solid %s;}" % (t["field"], t["border"]))

    class PoliceCard(Card):
        def __init__(self, spec):
            super().__init__(spec, True)
            self.adapter = make_adapter(spec.key)
            self.box.setMaximumHeight(480)
            self.box.setMinimumHeight(150)
            self.box.show()
            self.box.setPlainText("\n".join(self.adapter.lines()))
            self.btn.setText("Monitor")
            self.btn.setToolTip("Monitor an already running local OP25 receiver with encrypted calls skipped")
            self.box.setToolTip("Connect to OP25 on localhost:8080 and the existing DMR gate state")
            row = QHBoxLayout()
            self.controls = {}
            for key, label in (("hold", "Hold call"), ("release", "Release hold"), ("skip", "Skip call")):
                button = QPushButton(label)
                button.setProperty("aceCompact", True)
                button.setMaximumHeight(40)
                button.clicked.connect(lambda checked=False, key=key: self.command(key))
                button.setEnabled(False)
                row.addWidget(button)
                self.controls[key] = button
            self.call_row = row
            self.layout().insertLayout(self.layout().count() - 1, row)

        def command(self, key):
            _, self.message = self.adapter.command(key)
            for name, button in self.controls.items():
                button.setEnabled(self.adapter.can_command(name))
            self.state.setText(self.message)
            self.update()

        def tick(self):
            from . import position
            bar = self.box.verticalScrollBar()
            scroll_position = bar.value()
            super().tick()
            bar.setValue(scroll_position)
            self.btn.setText("Stop monitoring" if self.running() else "Monitor")
            for key, button in self.controls.items():
                button.setEnabled(self.adapter.can_command(key))
            self.adapter.poll({"gps": position.current(win), "rails": (getattr(win, "snap", None) or {}).get("rails", {})})

        def stop(self):
            self.adapter.stop()
            for button in self.controls.values():
                button.setEnabled(False)
            self.btn.setText("Monitor")
            self.box.setPlainText("\n".join(self.adapter.lines()))
            self.state.setText("Stopped")

        def recolour(self):
            super().recolour()
            self.call_row.setSpacing(0 if style.DEPTH_CONTROLS else 4)
            for button, shoulder in zip(self.controls.values(), ("first", "middle", "last")):
                button.setStyleSheet(self.btn.styleSheet())
                button._ace_shoulder = shoulder if style.DEPTH_CONTROLS else None
                button.update()

    body = QWidget()
    grid = QGridLayout(body)
    grid.setContentsMargins(12, 12, 12, 12)
    grid.setSpacing(6)

    class Intro(QWidget):
        """Section marker and compact receiver summary, using the current skin."""
        def __init__(self, text, number=0):
            super().__init__()
            self.text = text
            self.number = number
            self.ready_count = 0
            self.setAccessibleName(text)
            self.setFixedHeight(30 if number else 36)

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            font = style.pixel_font(16)
            font.setPixelSize(16)
            p.setFont(font)
            metrics = p.fontMetrics()
            marker = f"{self.number:02d}" if self.number else "RX"
            w = metrics.horizontalAdvance(marker) + 18
            y = (self.height() - 22) // 2
            if not self.number:
                p.fillRect(self.rect(), QColor(t["panel"]))
            p.fillRect(0, y, w, 22, QColor(t["accent"]))
            p.setPen(QColor(style.readable_text(t["accent"])))
            p.drawText(QRectF(0, y, w, 22), Qt.AlignmentFlag.AlignCenter, marker)
            x = w + 10
            right = self.width() - 8
            if not self.number:
                count = f"{self.ready_count} READY"
                size = metrics.horizontalAdvance(count)
                p.setPen(QColor(t["text"]))
                p.drawText(QRectF(right - size, 0, size, self.height()), Qt.AlignmentFlag.AlignCenter, count)
                right -= size + 12
            title = self.text.upper()
            if not self.number and metrics.horizontalAdvance(title) > right - x:
                title = "RECEIVE ONLY"
            p.setPen(QColor(t["text"]))
            p.drawText(QRectF(x, 0, right - x, self.height()), Qt.AlignmentFlag.AlignVCenter,
                       metrics.elidedText(title, Qt.TextElideMode.ElideRight, max(0, right - x)))
            line = x + metrics.horizontalAdvance(title) + 14
            if line < right:
                p.fillRect(line, self.height() // 2, right - line, 2, QColor(t["border"]))
            p.end()

    intro = Intro("Receive only  /  One decoder per SDR")
    cards = [PoliceCard(spec) if spec.key == "p25dmr" else DabCard(spec) if spec.key == "dab"
             else Card(spec, spec.key in RUNNABLE)
             for spec in DECODERS + EXTRAS]
    groups = (
        ("Local signals and amateur radio", ("sensors", "aprs", "pager", "subghz", "remotes")),
        ("Marine and aviation", ("ais", "adsb", "acars", "vdl2", "hfdl", "navtex", "epirb")),
        ("Weather and broadcast", ("wxsat", "sonde", "same", "dab")),
        ("Digital voice and networks", ("tetra", "p25dmr")),
    )
    def survey_heard():
        adapter = by_key["subghz"].adapter
        session = getattr(adapter, "session", None)
        return list(session.heard) if session is not None else []

    headings = []
    more = QPushButton()
    more.setMinimumHeight(40)
    by_key = {card.spec.key: card for card in cards}
    for title, _ in groups:
        heading = Intro(title, len(headings) + 1)
        headings.append(heading)

    def card_live(card):
        """Usable now, or busy: such a card is always on screen."""
        return bool(card.ready or card.running() or card.setup_busy)

    class Catalogue(QScrollArea):
        columns = 0
        shown = None
        offered = -1
        expanded = False        # whether decoders that still need setting up are listed too

        def addable(self):
            """Cards that cannot run yet but have a setup this app can review. A decoder whose tool is missing
            with no setup on offer is never listed: there is nothing to do with it here."""
            return [card for card in cards if not card_live(card) and card.setup_available()]

        def wanted(self):
            extra = {card.spec.key for card in self.addable()} if self.expanded else set()
            return tuple(card.spec.key for card in cards if card_live(card) or card.spec.key in extra)

        def toggle_more(self):
            self.expanded = not self.expanded
            self.reflow()
            if self.expanded and self.addable():
                self.ensureWidgetVisible(self.addable()[0], 0, 8)

        def reflow(self):
            # Use the viewport after the scrollbar has taken its share. Large
            # fonts or wider controls can lower the number of columns.
            minimum = max(390, max(card.minimumSizeHint().width() for card in cards))
            gap = grid.horizontalSpacing()
            margins = grid.contentsMargins()
            width = self.viewport().width() - margins.left() - margins.right()
            count = max(1, min(3, (width + gap) // (minimum + gap)))
            shown, offered = self.wanted(), len(self.addable())
            if (count, shown, offered) == (self.columns, self.shown, self.offered):
                return
            self.columns, self.shown, self.offered = count, shown, offered
            while grid.count():
                grid.takeAt(0)
            for i in range(3):
                grid.setColumnStretch(i, int(i < count))
            grid.addWidget(intro, 0, 0, 1, count)
            # A card that is not listed still belongs to the page, so closing
            # the page deletes it and it never opens as a window of its own.
            holder = grid.parentWidget()
            for widget in (*cards, *headings, more):
                if holder is not None and widget.parent() is None:
                    widget.setParent(holder)
            for card in cards:
                card.setVisible(card.spec.key in shown)
            row = 1
            for heading, (_, group) in zip(headings, groups):
                keys = [key for key in group if key in shown]
                heading.setVisible(bool(keys))
                if not keys:
                    continue
                grid.addWidget(heading, row, 0, 1, count)
                row += 1
                for i, key in enumerate(keys):
                    y, x = divmod(i, count)
                    span = count - x if i == len(keys) - 1 else 1
                    grid.addWidget(by_key[key], row + y, x, 1, span)
                row += (len(keys) + count - 1) // count
            more.setVisible(bool(offered))
            if offered:
                more.setText("Hide decoders that are not set up" if self.expanded else
                             f"Add decoders: {offered} more can be set up")
                more.setAccessibleDescription("Lists the decoders whose programs are not installed yet, "
                                              "each with its own Set up button.")
                grid.addWidget(more, row, 0, 1, count)
            grid.invalidate()
            body.updateGeometry()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.reflow()

        def showEvent(self, event):
            super().showEvent(event)
            # A popup on the preceding tab can leave the hidden grid sized for
            # its old width. Reconcile it after the scroll area has settled.
            QTimer.singleShot(0, self.sync_grid)

        def sync_grid(self):
            if self.isVisible() and grid.geometry() != body.rect():
                grid.invalidate()
                grid.activate()

        def focus_changed(self, old, new):
            for widget in (old, new):
                if widget is not None and body.isAncestorOf(widget):
                    while widget.parentWidget() is not body:
                        widget = widget.parentWidget()
                    widget.update()

    scroll = Catalogue()
    more.clicked.connect(scroll.toggle_more)
    scroll.reflow()
    QApplication.instance().focusChanged.connect(scroll.focus_changed)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidget(body)

    timer = QTimer(scroll)
    timer.setInterval(1000)
    timer.timeout.connect(lambda: [c.tick() for c in cards])

    def refresh():
        for card in cards:
            card.refresh()
        scroll.reflow()                          # a decoder that became ready, or stopped being, joins or leaves
        intro.ready_count = sum(bool(card.ready) for card in cards)
        intro.setAccessibleDescription(f"{intro.ready_count} of {len(cards)} decoders ready")
        intro.update()

    def rescan():
        """Forget the remembered tool lookups and re-read every card, e.g. after a decoder is installed."""
        import importlib
        importlib.invalidate_caches()
        clear_tool_cache()
        refresh()

    def recolour():
        palette = body.palette()
        palette.setColor(body.backgroundRole(), QColor(tok()["bg"]))
        body.setPalette(palette)
        body.setAutoFillBackground(True)
        intro.update()
        for heading in headings:
            heading.update()
        for card in cards:
            card.recolour()
        scroll.reflow()

    def activate():
        refresh()
        recolour()
        timer.start()

    def deactivate():
        for key in SOURCE_SETUPS:
            by_key[key].review_cancelled = True
        timer.stop()
        watch = getattr(win, "alert_watch", None)
        for card in cards:
            if watch is not None and watch.keeps(card.spec.key):
                continue                         # the alert watch is on: SAME and NAVTEX carry on listening
            card.stop()                          # leaving the tab frees the dongle

    def positions():
        """{decoder key: [(key, label, lat, lon)]} for the Map and Everything tabs to draw."""
        return {c.spec.key: c.adapter.positions() for c in cards if c.adapter is not None and c.running()}

    def track_reports(now):
        """HFDL fixes with their original report times, including recently stopped receivers.

        ADS-B, AIS and APRS already feed the map's store directly.
        """
        return [report for card in cards if isinstance(card.adapter, HfdlAdapter)
                for report in hfdl_track_reports(card.adapter.tracker.flight_rows(now), now)]

    def same_alerts():
        """Read the existing SAME receiver's new alerts independently of the card's display timer."""
        return [alert for card in cards if isinstance(card.adapter, SameAdapter)
                for alert in card.adapter.new_alerts()]

    def focus_decoder(key):
        card = by_key.get(key)
        if card is None:
            return False
        if key not in (scroll.shown or ()):
            if card not in scroll.addable():
                return False                     # not installed and nothing here can install it
            scroll.expanded = True
            scroll.reflow()
        scroll.ensureWidgetVisible(card, 0, 8)
        if card.btn is not None and card.btn.isEnabled():
            card.btn.setFocus()
        return True

    def read_beacon_recording(path):
        card = by_key["epirb"]
        if card.running():
            win.say("A recording is already being read.", 6)
            return
        card.refresh()
        if not card.ready and not card.setup_available():
            win.say(status_text(False, card.missing), 6)
            return
        card.toggle(recording=path)

    scroll.read_beacon_recording = read_beacon_recording
    scroll.focus_decoder = focus_decoder
    scroll.recolour = recolour
    scroll.rescan = rescan
    scroll.positions = positions
    scroll.track_reports = track_reports
    scroll.same_alerts = same_alerts
    scroll.cards = cards
    refresh()
    recolour()
    return scroll, activate, deactivate
