"""Headless `--decode` command for aiov2_ctl: receive and classify one radio mode, print the readings.

    aiov2_ctl --decode <kind> [--seconds N] [--json]

This is receive and classify only. It never transmits. Every kind drives an existing, already tested
ops_agent backend rather than re-implementing it: a subprocess receiver with its own store (rtl_433,
AIS-catcher, Direwolf, rtl_fm, dumphfdl, welle.io), an audio decoder fed from a short rtl_fm capture, a
one-shot analyser or on-air check, or a short I/Q recording read back by the backend's own reader.

Qt is never imported. The shared SDR dongle is a single device, so each kind takes the same per-device
lock the GUI uses (through sensors433.Rtl433Runner, which owns that lock) and FAILS CLOSED if it cannot
have it: a busy dongle gives a plain "Busy" line and a non-zero exit, never a half-started capture. A
missing external tool (rtl_433, rtl_fm, rtl_sdr, AIS-catcher, direwolf, dumphfdl, welle-cli, readsb,
rtl_power) is reported as a one-line message, not a stack trace. With --json the readings print as a JSON
list; without it, one reading a line.

The backends are driven through their public API only. The pure parts here (argument parsing and the
text/JSON formatting) are covered by tests with the backend faked; see tests/test_cli_decode.py.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

# A finite, sane default so the command always terminates on its own.
DEFAULT_SECONDS = 20
MIN_SECONDS = 1
MAX_SECONDS = 3600
POLL_S = 0.5

# Exit codes, so a script can tell the cases apart.
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_MISSING_TOOL = 3
EXIT_BUSY = 4
EXIT_ERROR = 5


class DecodeError(Exception):
    """A clean, reportable failure: no stack trace reaches the user."""

    def __init__(self, message, code=EXIT_ERROR):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# argument parsing (pure, tested)
# ---------------------------------------------------------------------------

def parse_args(argv):
    """(kind, seconds, as_json) from the args after --decode. Raises DecodeError(EXIT_USAGE) on bad input."""
    kind = None
    seconds = DEFAULT_SECONDS
    as_json = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--json":
            as_json = True
        elif arg == "--seconds":
            if i + 1 >= len(argv):
                raise DecodeError("--seconds needs a number of seconds", EXIT_USAGE)
            seconds = _parse_seconds(argv[i + 1])
            i += 1
        elif arg.startswith("--seconds="):
            seconds = _parse_seconds(arg.split("=", 1)[1])
        elif arg in ("-h", "--help"):
            raise DecodeError(usage_text(), EXIT_USAGE)
        elif arg.startswith("-"):
            raise DecodeError("unknown option %s" % arg, EXIT_USAGE)
        elif kind is None:
            kind = arg
        else:
            raise DecodeError("unexpected extra argument %r" % arg, EXIT_USAGE)
        i += 1
    if kind is None:
        raise DecodeError("say which kind to decode, e.g. aiov2_ctl --decode ais\n" + usage_text(), EXIT_USAGE)
    if kind not in KINDS:
        raise DecodeError("unknown kind %r; pick one of: %s" % (kind, ", ".join(sorted(KINDS))), EXIT_USAGE)
    return kind, seconds, as_json


def _parse_seconds(text):
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise DecodeError("--seconds must be a whole number of seconds, not %r" % text, EXIT_USAGE)
    if value < MIN_SECONDS or value > MAX_SECONDS:
        raise DecodeError("--seconds must be between %d and %d" % (MIN_SECONDS, MAX_SECONDS), EXIT_USAGE)
    return value


def usage_text():
    lines = ["Usage: aiov2_ctl --decode <kind> [--seconds N] [--json]", "", "Kinds:"]
    for kind in sorted(KINDS):
        lines.append("  %-14s %s" % (kind, KINDS[kind].summary))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# output formatting (pure, tested)
# ---------------------------------------------------------------------------

def format_output(kind, readings, as_json):
    """Readings (a list of dicts) as a JSON list, or one plain line each. Pure: no I/O."""
    if as_json:
        return json.dumps(readings, indent=2, default=str)
    if not readings:
        return "No %s readings heard." % kind
    return "\n".join(_format_reading(r) for r in readings)


def _format_reading(reading):
    if not isinstance(reading, dict):
        return str(reading)
    parts = []
    for key, value in reading.items():
        if value is None or value == "" or value == []:
            continue
        parts.append("%s=%s" % (key, value))
    return "  ".join(parts) if parts else "(empty reading)"


# ---------------------------------------------------------------------------
# the shared dongle lock, borrowed from the GUI's owner so both share one lock
# ---------------------------------------------------------------------------

def _acquire_dongle(run=subprocess.run):
    """Take the shared per-device SDR lock. Returns a helper that holds it; release with helper._drop_lock().

    Raises DecodeError(EXIT_BUSY) if another screen or process already has the dongle: FAIL CLOSED.
    """
    from . import sensors433
    helper = sensors433.Rtl433Runner(tracker=None, run=run)
    conflicts = helper._conflicts()
    if conflicts:
        raise DecodeError("Busy: %s has the SDR dongle" % ", ".join(conflicts[:3]), EXIT_BUSY)
    if not helper._take_lock():
        raise DecodeError("Busy: another SDR screen has the dongle", EXIT_BUSY)
    return helper


def _require_tool(name, hint):
    if shutil.which(name) is None:
        raise DecodeError("%s not found (%s)" % (name, hint), EXIT_MISSING_TOOL)


def _runner_outcome(ok, message):
    """Turn a backend runner's (ok, message) into a DecodeError, classifying busy vs missing tool."""
    if ok:
        return
    low = (message or "").lower()
    if "not found" in low:
        raise DecodeError(message, EXIT_MISSING_TOOL)
    if low.startswith("busy") or "has the dongle" in low:
        raise DecodeError(message, EXIT_BUSY)
    raise DecodeError(message or "the receiver did not start", EXIT_ERROR)


# ---------------------------------------------------------------------------
# drivers: each returns a list of reading dicts for `seconds`, cleaning up after itself
# ---------------------------------------------------------------------------

def _collect_window(seconds, poll, sleep=time.sleep, now=time.monotonic):
    """Yield at each poll tick until `seconds` have passed. Lets a driver drain its store as it fills."""
    deadline = now() + seconds
    while now() < deadline:
        remaining = deadline - now()
        sleep(min(poll, max(0.0, remaining)))
        yield


def drive_sensors(seconds, as_json):
    from . import sensors433
    _require_tool("rtl_433", "apt install rtl-433")
    tracker = sensors433.SensorTracker()
    runner = sensors433.Rtl433Runner(tracker)
    ok, message = runner.start()
    _runner_outcome(ok, message)
    try:
        for _ in _collect_window(seconds, POLL_S):
            tracker.age_out()
    finally:
        runner.stop()
    rows = tracker.rows() if hasattr(tracker, "rows") else []
    return [dict(r) if not isinstance(r, dict) else r for r in rows]


def drive_ais(seconds, as_json):
    from . import ais
    _require_tool("AIS-catcher", "install AIS-catcher from github.com/jvde-github/AIS-catcher")
    store = ais.new_store()
    feed = ais.AisFeed(store)
    runner = ais.AisRunner(feed)
    ok, message = runner.start()
    _runner_outcome(ok, message)
    try:
        for _ in _collect_window(seconds, POLL_S):
            feed.tick()
    finally:
        runner.stop()
    return _track_rows(store)


def drive_aprs(seconds, as_json):
    from . import aprs
    _require_tool("direwolf", "apt install direwolf rtl-sdr")
    _require_tool("rtl_fm", "apt install rtl-sdr")
    work_dir = tempfile.mkdtemp(prefix="aprs-")
    store = aprs.new_store()
    runner = aprs.AprsRunner(work_dir)
    log = aprs.AprsLog(store, runner.log_dir)
    ok, message = runner.start()
    _runner_outcome(ok, message)
    try:
        for _ in _collect_window(seconds, POLL_S):
            log.poll()
    finally:
        runner.stop()
    return _track_rows(store)


def drive_navtex(seconds, as_json):
    from . import navtex
    _require_tool("rtl_fm", "apt install rtl-sdr")
    log = navtex.NavtexLog()
    runner = navtex.NavtexRunner(log)
    ok, message = runner.start()
    _runner_outcome(ok, message)
    try:
        for _ in _collect_window(seconds, POLL_S):
            pass
    finally:
        runner.stop()
    out = []
    for station, subjects in log.grouped().items():
        for subject, messages in subjects.items():
            for m in messages:
                out.append({"station": station, "subject": subject, "serial": getattr(m, "serial", None),
                            "errors": getattr(m, "errors", None), "complete": getattr(m, "complete", None),
                            "text": (getattr(m, "text", "") or "").strip()})
    return out


def drive_hfdl(seconds, as_json):
    from . import hfdl
    _require_tool("dumphfdl", "build it from github.com/szpajder/dumphfdl")
    tracker = hfdl.HfdlTracker()
    runner = hfdl.HfdlRunner(tracker)
    freqs = _hfdl_default_freqs(hfdl)
    ok, message = runner.start(freqs)
    _runner_outcome(ok, message)
    try:
        for _ in _collect_window(seconds, POLL_S):
            tracker.age_out()
    finally:
        runner.stop()
    return tracker.flight_rows()


def _hfdl_default_freqs(hfdl):
    stations = getattr(hfdl, "GROUND_STATIONS", {})
    for _gid, entry in stations.items():
        if entry and len(entry) > 1 and entry[1]:
            return list(entry[1])[:1]
    return [8927.0]


def drive_adsb(seconds, as_json):
    from . import aircraft
    path = getattr(aircraft, "AIRCRAFT_FILE", "/run/readsb/aircraft.json")
    if not os.path.exists(path):
        raise DecodeError(
            "readsb is not producing %s (start the readsb service, or run aiov2_ctl --install)" % path,
            EXIT_MISSING_TOOL)
    store = aircraft.new_store() if hasattr(aircraft, "new_store") else _simple_store()
    for _ in _collect_window(seconds, POLL_S):
        try:
            aircraft.read_file(store, path)
        except OSError:
            pass
    return _track_rows(store)


def drive_dab(seconds, as_json):
    from . import dab
    _require_tool("welle-cli", "build welle.io's welle-cli (github.com/AlbrechtL/welle.io)")
    runner = dab.DabRunner()  # the runner takes and releases its own copy of the shared dongle lock
    try:
        channels = _dab_channels(dab, seconds)
        result = runner.scan(channels=channels)
        if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], bool):
            _runner_outcome(result[0], result[1])
    finally:
        runner.stop()
    return runner.stations.rows()


def _dab_channels(dab, seconds):
    channels = list(getattr(dab, "UK_CHANNELS", []))
    if not channels:
        return channels
    dwell = max(1.0, getattr(dab, "SCAN_DWELL_S", 4.0))
    keep = max(1, int(seconds / dwell))
    return channels[:keep]


def drive_subghz_survey(seconds, as_json):
    from . import subghz_survey
    _require_tool("rtl_433", "apt install rtl-433")
    helper = _acquire_dongle()
    try:
        mhz = getattr(subghz_survey, "DEFAULT_MHZ", 433.92)
        records = subghz_survey.run_analyzer(mhz=mhz, secs=seconds)
    finally:
        helper._drop_lock()
    out = []
    for rec in records or []:
        out.append(dict(rec) if isinstance(rec, dict) else {"record": rec})
    return out


def drive_p25(seconds, as_json):
    from . import police
    _require_tool("rtl_power", "apt install rtl-sdr")
    kit = police.Police()
    snap = kit.snapshot()
    if not snap.get("installed"):
        raise DecodeError("the P25 site database is not installed on this kit", EXIT_MISSING_TOOL)
    if snap.get("nopos"):
        raise DecodeError("no position fix yet, so the nearby P25 sites are unknown", EXIT_ERROR)
    freqs = _p25_candidate_freqs(snap)
    if not freqs:
        return []
    helper = _acquire_dongle()
    try:
        helper._drop_lock()  # run_check spawns rtl_power, which opens the dongle itself
        levels = police.run_check(freqs)
    except RuntimeError as exc:
        raise DecodeError(str(exc), EXIT_ERROR)
    sites = []
    for site in snap.get("p25", []):
        best = max((levels.get(f) for f in _site_freqs(snap, site) if f in levels), default=None)
        sites.append({"name": site.get("name"), "city": site.get("city"), "mi": site.get("mi"),
                      "kind": site.get("kind"), "heard_db": best})
    return sites


def _p25_candidate_freqs(snap):
    freqs = []
    for site in snap.get("p25", []):
        freqs.extend(_site_freqs(snap, site))
    return sorted(set(f for f in freqs if f))


def _site_freqs(snap, site):
    return list(site.get("freqs") or ())


# ---- audio decoders fed from a short rtl_fm capture (vor, morse, same) --------------------------------

def _rtl_fm_capture(seconds, mode, freq_hz, rate, feed, helper_run=subprocess.run):
    """Run rtl_fm for `seconds`, piping raw 16-bit mono PCM into `feed(bytes)`. Takes the shared lock first.

    FAILS CLOSED on a busy dongle and reports a missing rtl_fm plainly.
    """
    _require_tool("rtl_fm", "apt install rtl-sdr")
    from . import sdr
    helper = _acquire_dongle(run=helper_run)
    gain_mode, gain_db = sdr.load_rf_gain()
    argv = ["rtl_fm", "-M", mode, "-f", str(int(freq_hz)), "-s", str(int(rate)),
            "-p", str(int(sdr.load_ppm()))]
    if gain_mode != "auto":
        argv += ["-g", "%g" % gain_db]
    argv += ["-"]
    try:
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise DecodeError("rtl_fm not found (apt install rtl-sdr)", EXIT_MISSING_TOOL)
        except OSError as exc:
            raise DecodeError("could not start rtl_fm: %s" % exc, EXIT_ERROR)
        deadline = time.monotonic() + seconds
        try:
            while time.monotonic() < deadline:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                feed(chunk)
        finally:
            sdr.terminate_process(proc)
    finally:
        helper._drop_lock()


def drive_vor(seconds, as_json):
    from . import vor
    rate = getattr(vor, "RATE", 48000)
    decoder = vor.Decoder(rate=rate)
    _rtl_fm_capture(seconds, "am", _default_freq_hz("vor"), rate, decoder.feed)
    state = decoder.state()
    return [state] if state and state.get("radial") is not None else []


def drive_morse(seconds, as_json):
    import numpy as np
    from . import morse
    rate = 12000
    decoder = morse.MorseDecoder(rate)

    def feed(chunk):
        samples = np.frombuffer(chunk[:len(chunk) // 2 * 2], dtype="<i2").astype(float) / 32768.0
        decoder.feed(samples)

    _rtl_fm_capture(seconds, "usb", _default_freq_hz("morse"), rate, feed)
    decoder.flush()
    state = decoder.state()
    text = (state.get("text") or "").strip()
    return [state] if text else []


def drive_same(seconds, as_json):
    from . import same
    rate = 48000
    alerts = []
    decoder = same.Decoder(rate=rate, on_alert=lambda a: alerts.append(dict(a) if isinstance(a, dict) else a))
    _rtl_fm_capture(seconds, "fm", _default_freq_hz("same"), rate, decoder.feed)
    return alerts


# ---- I/Q recording decoders read back by the backend's own reader (tetra, epirb, rds, dmr) -----------

def _rtl_sdr_record(seconds, freq_hz, rate, suffix=".iq"):
    """Capture raw I/Q with rtl_sdr for `seconds` into a scratch file. Takes the shared lock, fails closed.

    Returns (path, cleanup). rtl_sdr writes unsigned 8-bit I/Q (cu8).
    """
    _require_tool("rtl_sdr", "apt install rtl-sdr")
    from . import sdr
    helper = _acquire_dongle()
    fd, path = tempfile.mkstemp(prefix="decode-", suffix=suffix)
    os.close(fd)
    argv = ["rtl_sdr", "-f", str(int(freq_hz)), "-s", str(int(rate)), "-p", str(int(sdr.load_ppm())), path]
    try:
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise DecodeError("rtl_sdr not found (apt install rtl-sdr)", EXIT_MISSING_TOOL)
        except OSError as exc:
            raise DecodeError("could not start rtl_sdr: %s" % exc, EXIT_ERROR)
        try:
            time.sleep(seconds)
        finally:
            sdr.terminate_process(proc)
    finally:
        helper._drop_lock()

    def cleanup():
        try:
            os.unlink(path)
        except OSError:
            pass
    return path, cleanup


def drive_epirb(seconds, as_json):
    from . import epirb
    rate = 1000000
    path, cleanup = _rtl_sdr_record(seconds, _default_freq_hz("epirb"), rate, suffix=".cu8")
    try:
        try:
            beacons = epirb.beacons_in(path, sample_rate=rate)
        except epirb.Refused as exc:
            raise DecodeError(str(exc), EXIT_ERROR)
    finally:
        cleanup()
    out = []
    for b in beacons or []:
        out.append(dict(b) if isinstance(b, dict) else {"beacon": b})
    return out


def drive_tetra(seconds, as_json):
    from . import tetra
    # tetra.read_recording wants a two-channel 16-bit I/Q WAV, which the kit's recorder writes; a lean CLI
    # capture does not produce that, so point the operator at the recording path rather than guess.
    raise DecodeError(
        "tetra decode reads a saved I/Q recording: capture one on the SDR screen, then read it there",
        EXIT_ERROR)


def drive_rds(seconds, as_json):
    import numpy as np
    from . import rds, sdr
    _require_tool("rtl_sdr", "apt install rtl-sdr")
    mpx_rate = int(getattr(rds, "DEFAULT_MPX_RATE", 240000.0))
    receiver = rds.RdsReceiver(mpx_rate)
    path, cleanup = _rtl_sdr_record(seconds, _default_freq_hz("rds"), mpx_rate, suffix=".cu8")
    try:
        with open(path, "rb") as fh:
            prev = None
            while True:
                raw = fh.read(1 << 18)
                if not raw:
                    break
                iq = (np.frombuffer(raw[:len(raw) // 2 * 2], dtype=np.uint8).astype(np.float32) - 127.5) / 127.5
                iq = iq[0::2] + 1j * iq[1::2]
                if prev is not None and len(iq):
                    iq = np.concatenate([[prev], iq])
                if len(iq) > 1:
                    mpx = np.angle(iq[1:] * np.conj(iq[:-1]))
                    receiver.feed(mpx)
                if len(iq):
                    prev = iq[-1]
    finally:
        cleanup()
    state = receiver.state() if hasattr(receiver, "state") else {}
    return [state] if state and (state.get("pi") or state.get("ps") or state.get("rt")) else []


def drive_dmr(seconds, as_json):
    raise DecodeError(
        "DMR decode reads a saved I/Q recording: capture one on the SDR screen, then read it there",
        EXIT_ERROR)


def drive_fox_hunt(seconds, as_json):
    raise DecodeError(
        "fox-hunt is an interactive bearing aid driven live on the SDR screen; it has no batch decode",
        EXIT_ERROR)


# ---------------------------------------------------------------------------
# small shared helpers
# ---------------------------------------------------------------------------

def _track_rows(store):
    for name in ("rows", "snapshot", "entries", "all", "tracks"):
        fn = getattr(store, name, None)
        if callable(fn):
            try:
                rows = fn()
            except TypeError:
                continue
            return [dict(r) if not isinstance(r, dict) else r for r in (rows or [])]
    return []


def _simple_store():
    class _S:
        def __init__(self):
            self._rows = []
    return _S()


_DEFAULT_FREQ_HZ = {
    "vor": 112_500_000,        # a VOR navigation beacon in the 108-117 MHz band
    "morse": 14_050_000,       # the 20 m CW calling area
    "same": 162_400_000,       # NOAA weather radio SAME/EAS
    "epirb": 406_025_000,      # Cospas-Sarsat distress beacons
    "rds": 98_000_000,         # mid FM broadcast band
}


def _default_freq_hz(kind):
    return _DEFAULT_FREQ_HZ[kind]


# ---------------------------------------------------------------------------
# the kind registry
# ---------------------------------------------------------------------------

class Kind:
    def __init__(self, summary, driver):
        self.summary = summary
        self.driver = driver


KINDS = {
    "sensors": Kind("433 MHz sensors via rtl_433", drive_sensors),
    "ais": Kind("AIS ship positions via AIS-catcher", drive_ais),
    "aprs": Kind("APRS packets via rtl_fm and Direwolf", drive_aprs),
    "adsb": Kind("ADS-B aircraft from readsb", drive_adsb),
    "rds": Kind("FM RDS station data", drive_rds),
    "vor": Kind("VOR navigation bearing", drive_vor),
    "fox-hunt": Kind("fox-hunt bearing aid (interactive only)", drive_fox_hunt),
    "navtex": Kind("NAVTEX maritime safety messages", drive_navtex),
    "hfdl": Kind("HFDL aircraft messages via dumphfdl", drive_hfdl),
    "dab": Kind("DAB station scan via welle-cli", drive_dab),
    "tetra": Kind("TETRA network metadata from a recording", drive_tetra),
    "same": Kind("SAME/EAS weather alerts", drive_same),
    "epirb": Kind("406 MHz distress beacons", drive_epirb),
    "morse": Kind("CW/Morse decode", drive_morse),
    "p25": Kind("nearby P25 sites, on-air check", drive_p25),
    "dmr": Kind("DMR bursts from a recording", drive_dmr),
    "subghz-survey": Kind("sub-GHz survey via rtl_433 -A", drive_subghz_survey),
}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def main(argv):
    try:
        kind, seconds, as_json = parse_args(argv)
    except DecodeError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    try:
        readings = KINDS[kind].driver(seconds, as_json)
    except DecodeError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return EXIT_ERROR
    print(format_output(kind, readings, as_json))
    return EXIT_OK
