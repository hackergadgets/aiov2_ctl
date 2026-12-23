"""Headless `--decode` command for aiov2_ctl: receive and classify one radio mode, print the readings.

    aiov2_ctl --decode <kind> [--seconds N] [--mhz MHz] [--json]
    aiov2_ctl --decode --check-tools [KIND] [--json]

This is receive and classify only. It never transmits. Each supported kind drives an existing, already tested
ops_agent backend rather than re-implementing it: a subprocess receiver with its own store (rtl_433,
AIS-catcher, Direwolf, rtl_fm, dumphfdl, welle.io), an audio decoder fed from a short rtl_fm capture, a
one-shot analyser or on-air check, or a short I/Q recording read back by the backend's own reader.

Qt is never imported. The shared SDR dongle is a single device, so each kind takes the same per-device
lock the GUI uses (through sensors433.Rtl433Runner, which owns that lock) and FAILS CLOSED if it cannot
have it: a busy dongle gives a plain "Busy" line and a non-zero exit, never a half-started capture. A
missing external tool (rtl_433, rtl_fm, rtl_sdr, AIS-catcher, direwolf, dumphfdl, welle-cli, readsb,
rtl_power) is reported as a one-line message, not a stack trace. With --json the readings print as a JSON
list; without it, one reading a line.

The pure parts here (argument parsing and the
text/JSON formatting) are covered by tests with the backend faked; see tests/test_cli_decode.py.
"""

import contextlib
import importlib.util
import json
import math

from . import cli_common, dongles
import os
import select
import shlex
import shutil
import signal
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
    error = lambda message: DecodeError(message, EXIT_USAGE)
    as_json, rest = cli_common.take_flag(argv, "--json")
    seconds_text, rest = cli_common.take_seconds(rest, error)
    seconds = _parse_seconds(seconds_text) if seconds_text is not None else DEFAULT_SECONDS
    if not rest:
        raise error("say which kind to decode, e.g. aiov2_ctl --decode ais")
    for arg in rest:
        if arg.startswith("-"):
            raise error("unknown option %s" % arg)
    kind = rest[0]
    if len(rest) > 1:
        raise error("unexpected extra argument %r" % rest[1])
    if kind not in KINDS:
        raise error("unknown kind %r; pick one of: %s" % (kind, ", ".join(sorted(KINDS))))
    return kind, seconds, as_json


def _parse_seconds(text):
    return cli_common.parse_seconds(
        text, DEFAULT_SECONDS, lambda message: DecodeError(message, EXIT_USAGE),
        whole=True, minimum=MIN_SECONDS, maximum=MAX_SECONDS)


def usage_text():
    return cli_common.usage_text(
        "--decode KIND [--seconds N] [--mhz MHz] [--json]",
        "Receive and classify radio readings. Kinds:\n" +
        "\n".join("  %-14s %s" % (kind, KINDS[kind].summary) for kind in sorted(KINDS)),
        [("--check-tools [KIND]", "Check tools and Python libraries without using the receiver."),
         ("--verify-imports", "With --check-tools, load the required NumPy and SciPy functions."),
         ("--seconds N", "Listen for 1 to 3600 whole seconds (default 20)."),
         ("--mhz MHz", "Tune RDS, VOR, fox-hunt, TETRA, DMR, SAME, EPIRB, Morse or the sub-GHz survey."),
         ("--presses N", "subghz-survey: listen N times (2 to 10), one press each, and judge fixed or rolling."),
         ("--report FILE", "With --presses, save the verdict as .csv or .json. No code or serial number is kept.")])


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


def _find_tool(name):
    path = shutil.which(name)
    if not path and name == "AIS-catcher":
        from . import ais_setup
        return ais_setup.local_binary()
    if path or name != "dumphfdl":
        return path
    from . import hfdl_setup
    return hfdl_setup.local_binary()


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
            if not runner.running():
                raise DecodeError(getattr(runner, "status", "receiver stopped"))
            tracker.age_out()
    finally:
        runner.stop()
    return tracker.rows()


def drive_ais(seconds, as_json):
    from . import ais
    if not _find_tool("AIS-catcher"):
        raise DecodeError("AIS-catcher not found (run python3 -m ops_agent.ais_setup)", EXIT_MISSING_TOOL)
    store = ais.new_store()
    feed = ais.AisFeed(store)
    runner = ais.AisRunner(feed)
    ok, message = runner.start()
    _runner_outcome(ok, message)
    try:
        for _ in _collect_window(seconds, POLL_S):
            if not runner.running():
                raise DecodeError(runner.status)
            feed.tick()
    finally:
        runner.stop()
    return _track_rows(store)


def drive_aprs(seconds, as_json):
    from . import aprs
    _require_tool("direwolf", "apt install direwolf rtl-sdr")
    _require_tool("rtl_fm", "apt install rtl-sdr")
    with tempfile.TemporaryDirectory(prefix="aprs-") as work_dir:
        store = aprs.new_store()
        runner = aprs.AprsRunner(work_dir)
        log = aprs.AprsLog(store, runner.log_dir)
        ok, message = runner.start()
        _runner_outcome(ok, message)
        try:
            for _ in _collect_window(seconds, POLL_S):
                if not runner.running():
                    raise DecodeError(runner.status)
                log.poll()
        finally:
            runner.stop()
        log.poll()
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
            if not runner.running():
                raise DecodeError(runner.status)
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
    if not _find_tool("dumphfdl"):
        raise DecodeError("dumphfdl not found", EXIT_MISSING_TOOL)
    tracker = hfdl.HfdlTracker()
    runner = hfdl.HfdlRunner(tracker)
    freqs = _hfdl_default_freqs(hfdl)
    from . import sdr
    offset = sdr.load_upconverter_mhz() * 1000
    ok, message = runner.start(freqs, offset_khz=offset, direct_sampling=not bool(offset))
    _runner_outcome(ok, message)
    try:
        for _ in _collect_window(seconds, POLL_S):
            if not runner.running():
                raise DecodeError(getattr(runner, "status", "receiver stopped"))
            tracker.age_out()
    finally:
        runner.stop()
    return tracker.flight_rows()


def _hfdl_default_freqs(hfdl):
    return list(hfdl.PRESETS[0][1])


def _for_receiver(argv):
    """argv for the chosen receiver, with a plain one-line error when it is not there."""
    try:
        return dongles.with_device(argv)
    except dongles.DongleError as exc:
        raise DecodeError(str(exc)) from exc


def _controller():
    from ops_gui import battery_guard
    return battery_guard.controller()


class AdsbReceiver:
    """Aircraft for one listener until stop(): the ones readsb.service hears when it has the dongle, else a readsb of
    our own. One built without RTL-SDR support, as Debian 13's is, is fed by the controller's --adsb-feed. No root."""

    STALE_S = 15            # aircraft.json is written about once a second

    def __init__(self, controller=_controller):
        self.controller = controller
        self.path = None
        self.from_service = self.feeding = False
        self._helper = self._folder = self._proc = None

    def _service_has_dongle(self, ctl, path):
        if ctl is None or not os.access(path, os.R_OK):
            return False
        state = ctl.sdr_owner_state()
        return state["readable"] and any(h["id"] == "readsb.service" for h in state["holders"])

    def start(self):
        from . import aircraft
        _require_tool("readsb", "install readsb")
        ctl = self.controller()
        if self._service_has_dongle(ctl, aircraft.AIRCRAFT_FILE):
            self.path, self.from_service = aircraft.AIRCRAFT_FILE, True
            return
        self.feeding = ctl is not None and not ctl.readsb_reads_rtlsdr()
        if self.feeding:
            _require_tool("rtl_sdr", "apt install rtl-sdr")
        self._helper = _acquire_dongle()
        try:
            self._folder = tempfile.TemporaryDirectory(prefix="adsb-")
            self.path = os.path.join(self._folder.name, "aircraft.json")
            argv = _for_receiver(["readsb", "--quiet", "--device-type", "rtlsdr"])
            if self.feeding:
                env = {**os.environ, "RECEIVER_OPTIONS": shlex.join(argv[1:]), "DECODER_OPTIONS": "", "NET_OPTIONS": "",
                       "JSON_OPTIONS": "", ctl.ADSB_PRIVATE_ENV: self._folder.name,
                       ctl.ADSB_STARTER_ENV: str(os.getpid())}
                self._proc = subprocess.Popen([sys.executable, "-B", ctl.__file__, "--adsb-feed"], env=env, text=True,
                                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                              stderr=subprocess.STDOUT)
            else:
                self._proc = subprocess.Popen(
                    argv + ["--write-json", self._folder.name, "--write-json-every", "1"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except BaseException:
            self.stop()
            raise

    def check(self):
        """Raise DecodeError when it is no longer listening."""
        if self.from_service:
            try:
                fresh = time.time() - os.stat(self.path).st_mtime < self.STALE_S
            except OSError:
                fresh = False
            if not fresh:
                raise DecodeError("readsb.service stopped listing aircraft before the capture finished")
        elif self._proc.poll() is not None:
            # The feed ends with one line saying why, then what the program itself said, indented.
            said = self._proc.stdout.read().splitlines() if self.feeding else []
            why = [line for line in said if line and not line.startswith(" ")]
            raise DecodeError(why[-1] if why else "readsb exited before the capture finished. Check that the dongle is "
                              "plugged in and has power")

    def wait_ready(self, seconds=15.0):
        """Give the programs time to start, so a short capture is not spent on that."""
        until = time.monotonic() + seconds
        while time.monotonic() < until and not os.path.exists(self.path):
            self.check()
            time.sleep(0.1)

    def stop(self):
        """Safe to call twice. The feed needs a moment to let go of the dongle and end its own programs."""
        from . import sdr
        proc, self._proc = self._proc, None
        folder, self._folder = self._folder, None
        helper, self._helper = self._helper, None
        try:
            sdr.terminate_process(proc, 12 if self.feeding else 0.5)
        finally:
            try:
                if folder is not None:
                    folder.cleanup()
            finally:
                if helper is not None:
                    helper._drop_lock()


def _set_signals(handler, *numbers):
    """Set a handler for signals that are not being ignored, and return the old ones. Nothing off the main thread."""
    old = {}
    for number in numbers:
        if signal.getsignal(number) != signal.SIG_IGN:
            with contextlib.suppress(ValueError):
                old[number] = signal.signal(number, handler)
    return old


def _interrupted(*_):
    raise KeyboardInterrupt


def drive_adsb(seconds, as_json, make=AdsbReceiver):
    from . import aircraft, maplayer
    store = maplayer.TrackStore()
    receiver = make()
    before = _set_signals(_interrupted, signal.SIGTERM, signal.SIGHUP)
    try:
        receiver.start()
        if receiver.from_service:
            print("readsb.service has the dongle, so these are the aircraft it hears.", file=sys.stderr, flush=True)
        receiver.wait_ready()
        for _ in _collect_window(seconds, POLL_S):
            receiver.check()
            aircraft.read_file(store, receiver.path)
        if not os.path.exists(receiver.path):
            raise DecodeError("readsb did not produce aircraft.json during capture")
    finally:
        ignored = _set_signals(signal.SIG_IGN, signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        try:
            receiver.stop()
        finally:
            for number, handler in {**ignored, **before}.items():
                signal.signal(number, handler)
    rows = _track_rows(store)
    return [{**row, "heard_by": "readsb.service"} for row in rows] if receiver.from_service else rows


def drive_dab(seconds, as_json):
    from . import dab
    _require_tool("welle-cli", "provided by welle.io")
    runner = dab.DabRunner()  # the runner takes and releases its own copy of the shared dongle lock
    try:
        channels = _dab_channels(dab, seconds)
        result = runner.scan(channels=channels, dwell_s=min(seconds, dab.SCAN_DWELL_S), max_seconds=seconds)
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


def drive_subghz_survey(seconds, as_json, mhz=None, presses=None, report=None):
    """One window's classifications, or with `presses` one verdict judged over that many windows."""
    from . import subghz_survey
    _require_tool("rtl_433", "apt install rtl-433")
    session = subghz_survey.Survey()
    helper = _acquire_dongle()
    try:
        mhz = mhz or subghz_survey.DEFAULT_MHZ
        def run(argv, timeout):
            try:
                result = subprocess.run(dongles.with_device(argv), timeout=timeout, capture_output=True, text=True)
            except (OSError, subprocess.SubprocessError) as exc:
                raise DecodeError(str(exc)) from exc
            if result.returncode:
                raise DecodeError("rtl_433 analyser exited with status %d" % result.returncode)
            return result.stdout + "\n" + result.stderr

        for n in range(1, (presses or 0) + 1):
            print("Press %d of %d: press the button once now, then release it. Listening for %d s."
                  % (n, presses, seconds), file=sys.stderr, flush=True)
            counted, words = session.add_window(subghz_survey.run_analyzer(mhz=mhz, secs=seconds, runner=run))
            print("Heard." if counted else words, file=sys.stderr, flush=True)
        if not presses:
            records = subghz_survey.run_analyzer(mhz=mhz, secs=seconds, runner=run)
    finally:
        helper._drop_lock()
    if presses:
        verdicts = session.verdicts()
        if report:
            if not verdicts:
                raise DecodeError("No remote was read, so no report was written")
            subghz_survey.export_report(verdicts, report)
            print("Report saved to %s" % report, file=sys.stderr)
        return subghz_survey.report_rows(verdicts)
    # A survey reports the signal classification without the raw frame or identifiers.
    public = ("mhz", "modulation", "family", "confidence", "bits", "pulses", "rssi", "snr")
    return [{key: rec[key] for key in public if key in rec} for rec in records]


def drive_p25(seconds, as_json):
    from . import police
    _require_tool("rtl_power", "apt install rtl-sdr")
    kit = police.Police()
    snap = kit.snapshot()
    if not snap.get("installed"):
        raise DecodeError("the P25 site database is not installed on this kit", EXIT_MISSING_TOOL)
    if snap.get("nopos"):
        raise DecodeError("no position fix yet, so the nearby P25 sites are unknown", EXIT_ERROR)
    freqs = sorted({f for site in snap["p25"] for f in (kit.site(site["key"])[0] or [])})
    if not freqs:
        return []
    helper = _acquire_dongle()
    try:
        levels = {}
        deadline = time.monotonic() + seconds
        with tempfile.TemporaryDirectory(prefix="p25-") as directory:
            def run(argv, timeout):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                return subprocess.run(_for_receiver(argv), timeout=min(timeout, remaining), capture_output=True, text=True)

            for span in police.power_spans(freqs):
                if time.monotonic() >= deadline:
                    break
                try:
                    levels.update(police.run_check(span, run=run, scratch=directory))
                except subprocess.TimeoutExpired:
                    break
    except RuntimeError as exc:
        raise DecodeError(str(exc), EXIT_ERROR)
    finally:
        helper._drop_lock()
    if not levels:
        raise DecodeError("No P25 sweep completed within the capture window")
    sites = []
    for site in snap.get("p25", []):
        best = max((levels[f] for f in (kit.site(site["key"])[0] or []) if f in levels), default=None)
        sites.append({"name": site.get("name"), "city": site.get("city"), "mi": site.get("mi"),
                      "kind": site.get("kind"), "heard_db": best,
                      "position_source": snap.get("src"), "position_age_s": snap.get("age")})
    return sites


# ---- audio decoders fed from a short rtl_fm capture (vor, morse, same) --------------------------------

def _rtl_fm_capture(seconds, mode, freq_hz, rate, feed, helper_run=subprocess.run):
    """Run rtl_fm for `seconds`, piping raw 16-bit mono PCM into `feed(bytes)`. Takes the shared lock first.

    FAILS CLOSED on a busy dongle and reports a missing rtl_fm plainly.
    """
    _require_tool("rtl_fm", "apt install rtl-sdr")
    from . import sdr
    helper = _acquire_dongle(run=helper_run)
    try:
        gain_mode, gain_db = sdr.load_rf_gain()
        tuned_hz = freq_hz + sdr.load_upconverter_mhz() * 1e6
        if not 24e6 <= tuned_hz <= 1766e6:
            raise DecodeError("This frequency needs an SDR upconverter")
        argv = ["rtl_fm", "-M", mode, "-f", str(int(tuned_hz)), "-s", str(int(rate)),
                "-p", str(int(sdr.load_ppm()))]
        if gain_mode != "auto":
            argv += ["-g", "%g" % gain_db]
        argv += ["-"]
        try:
            proc = subprocess.Popen(_for_receiver(argv), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise DecodeError("rtl_fm not found (apt install rtl-sdr)", EXIT_MISSING_TOOL)
        except OSError as exc:
            raise DecodeError("could not start rtl_fm: %s" % exc, EXIT_ERROR)
        deadline = time.monotonic() + seconds
        carry = b""
        try:
            while time.monotonic() < deadline:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([proc.stdout], [], [], remaining)[0]:
                    break
                chunk = os.read(proc.stdout.fileno(), 4096)
                if not chunk:
                    raise DecodeError("rtl_fm exited before the capture finished")
                chunk = carry + chunk
                complete = len(chunk) // 2 * 2
                feed(chunk[:complete])
                carry = chunk[complete:]
        finally:
            sdr.terminate_process(proc)
    finally:
        helper._drop_lock()


def drive_vor(seconds, as_json, mhz=None):
    from . import vor
    rate = vor.RATE
    decoder = vor.Decoder(rate=rate)
    _rtl_fm_capture(seconds, "am", _default_freq_hz("vor", mhz), rate, decoder.feed)
    state = decoder.state()
    return [state] if state and state.get("radial") is not None else []


def drive_morse(seconds, as_json, mhz=None):
    import numpy as np
    from . import morse
    rate = 12000
    decoder = morse.MorseDecoder(rate)

    def feed(chunk):
        samples = np.frombuffer(chunk[:len(chunk) // 2 * 2], dtype="<i2").astype(float) / 32768.0
        decoder.feed(samples)

    _rtl_fm_capture(seconds, "usb", _default_freq_hz("morse", mhz), rate, feed)
    decoder.flush()
    state = decoder.state()
    text = (state.get("text") or "").strip()
    return [state] if text else []


def drive_same(seconds, as_json, mhz=None):
    from . import same
    rate = 48000
    alerts = []
    decoder = same.Decoder(rate=rate, on_alert=lambda a: alerts.append(dict(a) if isinstance(a, dict) else a))
    _rtl_fm_capture(seconds, "fm", _default_freq_hz("same", mhz), rate, decoder.feed)
    return alerts


# ---- I/Q recording decoders read back by the backend's own reader (tetra, epirb, rds, dmr) -----------

def _rtl_sdr_record(seconds, freq_hz, rate, suffix=".iq"):
    """Capture raw I/Q with rtl_sdr for `seconds` into a scratch file. Takes the shared lock, fails closed.

    Returns (path, cleanup). rtl_sdr writes unsigned 8-bit I/Q (cu8).
    """
    _require_tool("rtl_sdr", "apt install rtl-sdr")
    from . import sdr
    helper = _acquire_dongle()
    path = None
    try:
        fd, path = tempfile.mkstemp(prefix="decode-", suffix=suffix)
        os.close(fd)
        tuned_hz = freq_hz + sdr.load_upconverter_mhz() * 1e6
        if not 24e6 <= tuned_hz <= 1766e6:
            raise DecodeError("Frequency is outside the SDR tuning range")
        argv = ["rtl_sdr", "-f", str(int(tuned_hz)), "-s", str(int(rate)),
                "-p", str(int(sdr.load_ppm())), "-n", str(int(rate * seconds)), path]
        gain_mode, gain_db = sdr.load_rf_gain()
        if gain_mode != "auto":
            argv[1:1] = ["-g", "%g" % gain_db]
        result = subprocess.run(_for_receiver(argv), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=seconds + 10)
        if result.returncode:
            raise DecodeError("rtl_sdr capture failed")
        if os.path.getsize(path) != 2 * rate * seconds:
            raise DecodeError("rtl_sdr returned an incomplete I/Q recording")
    except BaseException:
        if path is not None:
            os.unlink(path)
        raise
    finally:
        helper._drop_lock()

    def cleanup():
        os.unlink(path)

    return path, cleanup


def drive_epirb(seconds, as_json, mhz=None):
    from . import epirb
    if seconds > epirb.MAX_SECS:
        raise DecodeError("EPIRB capture is limited to %d seconds" % epirb.MAX_SECS, EXIT_USAGE)
    rate = 240000
    path, cleanup = _rtl_sdr_record(seconds, _default_freq_hz("epirb", mhz), rate, suffix=".cu8")
    try:
        try:
            result = epirb.beacons_in(path, sample_rate=rate)
            beacons = result["beacons"]
        except epirb.Refused as exc:
            raise DecodeError(str(exc), EXIT_ERROR)
    finally:
        cleanup()
    out = []
    for b in beacons or []:
        out.append(dict(b) if isinstance(b, dict) else {"beacon": b})
    return out


def drive_tetra(seconds, as_json, mhz=None):
    from . import tetra
    import wave
    import numpy as np
    if not tetra.have_decoder():
        raise DecodeError("TETRA decoder is not installed", EXIT_MISSING_TOOL)
    if seconds > tetra.MAX_SECS:
        raise DecodeError("TETRA capture is limited to %d seconds" % tetra.MAX_SECS, EXIT_USAGE)
    rate = 240000
    path, cleanup = _rtl_sdr_record(seconds, _default_freq_hz("tetra", mhz), rate, suffix=".cu8")
    try:
        with tempfile.TemporaryDirectory(prefix="tetra-") as directory:
            wav = os.path.join(directory, "rx.wav")
            with open(path, "rb") as raw, wave.open(wav, "wb") as out:
                out.setparams((2, 2, rate, 0, "NONE", "not compressed"))
                while chunk := raw.read(1 << 18):
                    samples = np.frombuffer(chunk, dtype=np.uint8).astype(np.int16)
                    out.writeframes(((samples - 128) * 256).astype("<i2").tobytes())
            try:
                result = tetra.read_recording(wav, out_dir=directory, max_secs=seconds)
            except tetra.Refused as exc:
                raise DecodeError(str(exc)) from exc
            if not result["decoder"] or result["decoder"].get("err"):
                raise DecodeError("TETRA decoder failed")
            return [{k: row[k] for k in ("channel", "tn", "fn", "mn") if k in row} for row in result["rows"]]
    finally:
        cleanup()


def drive_rds(seconds, as_json, mhz=None):
    import numpy as np
    from . import rds
    _require_tool("rtl_sdr", "apt install rtl-sdr")
    mpx_rate = int(getattr(rds, "DEFAULT_MPX_RATE", 240000.0))
    receiver = rds.RdsReceiver(mpx_rate)
    path, cleanup = _rtl_sdr_record(seconds, _default_freq_hz("rds", mhz), mpx_rate, suffix=".cu8")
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
    state = receiver.state()
    return [state] if state and (state.get("pi") or state.get("ps") or state.get("radiotext")) else []


def drive_dmr(seconds, as_json, mhz=None):
    """Count public sync words only. Do not recover payload, speech or identifiers."""
    import numpy as np
    from . import dmrgate

    rate = 48000
    samples = rate // 4800
    length = (dmrgate.MIDDLE_BITS // 2) * samples
    # Sync uses only the two outer 4FSK deviations (dibits 01 and 11).
    # Correlate at every sample offset to handle arbitrary capture timing.
    templates = []
    for word in dmrgate.SYNC_PATTERNS:
        bits = format(int(word, 16), "048b")
        signs = np.repeat([1.0 if bit == "0" else -1.0 for bit in bits[::2]], samples)
        signs -= signs.mean()
        templates.append((dmrgate.classify_sync(bits), signs / np.linalg.norm(signs)))
    counts = {}
    tail = np.empty(0)
    seen = 0
    last = -length

    def feed(chunk):
        nonlocal tail, seen, last
        data = np.concatenate((tail, np.frombuffer(chunk, dtype="<i2")))
        base = seen - len(tail)
        seen += len(chunk) // 2
        tail = data[-(length - 1):]
        if len(data) < length:
            return
        sums = np.r_[0., np.cumsum(data)]
        squares = np.r_[0., np.cumsum(data * data)]
        power = squares[length:] - squares[:-length] - (sums[length:] - sums[:-length]) ** 2 / length
        norm = np.sqrt(np.maximum(power, 1.0))
        matches = []
        for kind, template in templates:
            score = np.correlate(data, template, mode="valid") / norm
            for pos in np.flatnonzero(score >= 0.85):
                matches.append((base + int(pos), kind))
        for pos, kind in sorted(matches):
            if pos - last >= length:
                counts[kind] = counts.get(kind, 0) + 1
                last = pos

    _rtl_fm_capture(seconds, "fm", _default_freq_hz("dmr", mhz), rate, feed)
    return [{"source": source, "sync": kind, "slot": slot, "count": count}
            for (source, kind, slot), count in counts.items()]


def drive_fox_hunt(seconds, as_json, mhz=None):
    import numpy as np
    from . import foxhunt, sdr
    rate = 240000
    path, cleanup = _rtl_sdr_record(seconds, _default_freq_hz("fox-hunt", mhz), rate, suffix=".cu8")
    hunt = foxhunt.FoxHunt()
    try:
        with open(path, "rb") as raw:
            while chunk := raw.read(rate // 5 * 2):
                samples = (np.frombuffer(chunk, dtype=np.uint8).astype(np.float32) - 127.5) / 127.5
                iq = samples[0::2] + 1j * samples[1::2]
                level = sdr.channel_snr_db(iq, rate, 12500)
                if level is not None:
                    hunt.feed(level)
        return [hunt.state()] if hunt.level is not None else []
    finally:
        cleanup()


# ---------------------------------------------------------------------------
# small shared helpers
# ---------------------------------------------------------------------------

def _track_rows(store):
    return store.records(with_unplaced=True)


_DEFAULT_FREQ_HZ = {
    "tetra": 390_000_000,
    "dmr": 433_450_000,
    "fox-hunt": 433_920_000,
    "vor": 112_500_000,        # a VOR navigation beacon in the 108-117 MHz band
    "morse": 14_050_000,       # the 20 m CW calling area
    "same": 162_400_000,       # NOAA weather radio SAME/EAS
    "epirb": 406_025_000,      # Cospas-Sarsat distress beacons
    "rds": 98_000_000,         # mid FM broadcast band
    "subghz-survey": 433_920_000,
}


def _default_freq_hz(kind, mhz=None):
    return _DEFAULT_FREQ_HZ[kind] if mhz is None else round(mhz * 1e6)


# ---------------------------------------------------------------------------
# the kind registry
# ---------------------------------------------------------------------------

class Kind:
    def __init__(self, summary, driver, *tools):
        self.summary = summary
        self.driver = driver
        self.tools = tools


KINDS = {
    "sensors": Kind("433 MHz sensors via rtl_433", drive_sensors, "rtl_433"),
    "ais": Kind("AIS ship positions via AIS-catcher", drive_ais, "AIS-catcher"),
    "aprs": Kind("APRS packets via rtl_fm and Direwolf", drive_aprs, "rtl_fm", "direwolf"),
    "adsb": Kind("ADS-B aircraft from readsb", drive_adsb, "readsb"),
    "rds": Kind("FM RDS station data", drive_rds, "rtl_sdr"),
    "vor": Kind("VOR navigation bearing", drive_vor, "rtl_fm"),
    "fox-hunt": Kind("fox-hunt signal strength and trend", drive_fox_hunt, "rtl_sdr"),
    "navtex": Kind("NAVTEX maritime safety messages", drive_navtex, "rtl_fm"),
    "hfdl": Kind("HFDL aircraft messages via dumphfdl", drive_hfdl, "dumphfdl"),
    "dab": Kind("DAB station scan via welle-cli", drive_dab, "welle-cli"),
    "tetra": Kind("TETRA network metadata", drive_tetra, "rtl_sdr", "tetra-decoder|tetra-rx"),
    "same": Kind("SAME/EAS weather alerts", drive_same, "rtl_fm"),
    "epirb": Kind("406 MHz distress beacons", drive_epirb, "rtl_sdr"),
    "morse": Kind("CW/Morse decode", drive_morse, "rtl_fm"),
    "p25": Kind("nearby P25 sites, on-air check (signal levels only)", drive_p25, "rtl_power"),
    "dmr": Kind("DMR public sync classifications only, no voice (default 433.45 MHz)", drive_dmr, "rtl_fm"),
    "subghz-survey": Kind("sub-GHz survey via rtl_433 -A", drive_subghz_survey, "rtl_433"),
}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

# Keep tool checks read-only. The controller resolves prerequisites at preview time.
_SETUP_FEATURE = {"sensors": "sensors433", "aprs": "aprs", "adsb": "adsb", "dab": "dab",
                  "navtex": "wxalerts", "same": "wxalerts"}


def _setup_hint(kind, missing=()):
    if kind == "epirb":
        # The GUI reads recordings with NumPy. Live CLI decoding also needs
        # rtl_sdr, which belongs to a separate optional feature.
        return "\n  ".join(f"Preview setup with aiov2_ctl --features preview add {feature}"
                            for tool, feature in (("rtl_sdr", "sdr"), ("python3-numpy", "iqfiles"))
                            if tool in missing)
    if kind == "ais":
        return "Run python3 -m ops_agent.ais_setup or choose Decoders > AIS > Set up."
    if kind == "hfdl":
        return "Run python3 -m ops_agent.hfdl_setup or choose Decoders > HFDL > Set up."
    feature = _SETUP_FEATURE.get(kind)
    return f"Preview setup with aiov2_ctl --features preview add {feature}" if feature else ""


# These libraries are imported by the decoder or by the first processing
# step. Discover top-level packages without loading a scientific stack.
_ARRAY_KINDS = {"rds", "vor", "fox-hunt", "navtex", "tetra", "same", "epirb", "morse", "dmr"}
_SIGNAL_KINDS = {"navtex", "rds", "morse"}


def _libraries(kind):
    if kind in _SIGNAL_KINDS:
        return ("numpy", "scipy")
    return ("numpy",) if kind in _ARRAY_KINDS else ()


def _library_usable(kind, name):
    # A discoverable package may still lack its compiled extensions.
    if name == "numpy":
        return callable(getattr(importlib.import_module(name), "asarray", None))
    signal = importlib.import_module("scipy.signal")
    required = ("lfilter", "firwin", "lfilter_zi") if kind == "rds" else ("lfilter",)
    return all(callable(getattr(signal, fn, None)) for fn in required)


def _missing_libraries(kind, *, load=False):
    missing = []
    for name in _libraries(kind):
        try:
            present = importlib.util.find_spec(name) is not None
            if present and load:
                present = _library_usable(kind, name)
        except (ImportError, ValueError, OSError, RuntimeError, AttributeError, SyntaxError):
            present = False
        if not present:
            missing.append("python3-" + name)
    return missing


def missing_tools(kind, *, load=False):
    """The programs and Python packages this kind needs and cannot find. Looks only, starts nothing."""
    # A pipe separates interchangeable executable names in one requirement.
    tools = [tool for tool in KINDS[kind].tools if not any(_find_tool(name) for name in tool.split("|"))]
    return tools + _missing_libraries(kind, load=load)


def check_tools(argv):
    """Check PATH and the local HFDL installation. No drivers, subprocesses, imports of backends or device locks."""
    as_json, args = cli_common.take_flag(argv, "--json")
    verify, args = cli_common.take_flag(args, "--verify-imports")
    if args.count("--check-tools") != 1 or argv.count("--json") > 1 or argv.count("--verify-imports") > 1:
        raise DecodeError("duplicate option in tool check", EXIT_USAGE)
    args.remove("--check-tools")
    if len(args) > 1 or (args and args[0] not in KINDS):
        raise DecodeError("--check-tools accepts an optional decoder kind, --verify-imports and --json", EXIT_USAGE)
    rows = []
    for kind in args or sorted(KINDS):
        tools = KINDS[kind].tools
        tools = (*tools, *("python3-" + name for name in _libraries(kind)))
        rows.append({"kind": kind, "tools": tools, "missing": missing_tools(kind, load=verify)})
    if as_json:
        print(json.dumps(rows, indent=2))
    else:
        scope = "Python imports checked." if verify else "Python libraries are checked by name only."
        print("Checking PATH and local AIS/HFDL setup.", scope, "No receiver or decoder was started.")
        for row in rows:
            status = "missing" if row["missing"] else "found"
            names = ", ".join(row["missing"] or row["tools"]).replace("|", " or ")
            print(f"{row['kind']:<14} {status}: {names}")
            if row["missing"]:
                hint = _setup_hint(row["kind"], row["missing"])
                if hint:
                    print("  " + hint)
    return EXIT_MISSING_TOOL if any(row["missing"] for row in rows) else EXIT_OK


def _survey_options(rest):
    """(remaining args, {"presses": N, "report": FILE}) with only what was given."""
    found = {}
    for name in ("presses", "report"):
        flag = "--" + name
        for index, arg in enumerate(rest):
            if arg == flag or arg.startswith(flag + "="):
                split = arg != flag
                value = arg.split("=", 1)[1] if split else "".join(rest[index + 1:index + 2])
                if not value or (not split and value.startswith("--")):
                    raise DecodeError(flag + " needs a value", EXIT_USAGE)
                del rest[index:index + (1 if split else 2)]
                found[name] = value
                break
    if "presses" in found:
        if not found["presses"].isdecimal() or not 2 <= int(found["presses"]) <= 10:
            raise DecodeError("--presses must be a whole number from 2 to 10", EXIT_USAGE)
        found["presses"] = int(found["presses"])
    elif "report" in found:
        raise DecodeError("--report needs --presses", EXIT_USAGE)
    if not found.get("report", ".csv").lower().endswith((".csv", ".json")):
        raise DecodeError("--report must end in .csv or .json", EXIT_USAGE)
    return rest, found


def main(argv):
    if any(arg in cli_common.HELP_FLAGS for arg in argv):
        print(usage_text())
        return EXIT_OK
    try:
        if "--check-tools" in argv:
            return check_tools(list(argv))
        rest, extra = _survey_options(list(argv))
        mhz = None
        for index, arg in enumerate(rest):
            if arg == "--mhz" or arg.startswith("--mhz="):
                if arg == "--mhz":
                    if index + 1 >= len(rest):
                        raise DecodeError("--mhz needs a value", EXIT_USAGE)
                    value = rest[index + 1]
                    del rest[index:index + 2]
                else:
                    value = arg.split("=", 1)[1]
                    del rest[index]
                try:
                    mhz = float(value)
                except ValueError:
                    raise DecodeError("--mhz must be a number", EXIT_USAGE)
                if not math.isfinite(mhz) or not 0.01 <= mhz <= 1766:
                    raise DecodeError("--mhz out of range", EXIT_USAGE)
                break
        kind, seconds, as_json = parse_args(rest)
        if mhz is not None and kind not in _DEFAULT_FREQ_HZ:
            raise DecodeError("--mhz is unavailable for " + kind, EXIT_USAGE)
        if extra and kind != "subghz-survey":
            raise DecodeError("--presses and --report are for subghz-survey", EXIT_USAGE)
        if mhz is not None:
            extra["mhz"] = mhz
    except DecodeError as exc:
        return cli_common.argument_error(exc, lambda message: print(message, file=sys.stderr))
    try:
        absent = _missing_libraries(kind, load=True)
        if absent:
            raise DecodeError("Missing or unusable Python packages: " + ", ".join(absent), EXIT_MISSING_TOOL)
        readings = KINDS[kind].driver(seconds, as_json, **extra)
    except DecodeError as exc:
        print(str(exc), file=sys.stderr)
        if exc.code == EXIT_MISSING_TOOL:
            hint = _setup_hint(kind, absent or KINDS[kind].tools)
            if hint:
                print(hint, file=sys.stderr)
        return exc.code
    except ImportError as exc:
        module = (exc.name or "").split(".")[0]
        if module not in ("numpy", "scipy"):
            print(str(exc), file=sys.stderr)
            return EXIT_ERROR
        print(f"Cannot load python3-{module}.", file=sys.stderr)
        hint = _setup_hint(kind, ("python3-" + module,))
        if hint:
            print(hint, file=sys.stderr)
        return EXIT_MISSING_TOOL
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return EXIT_ERROR
    print(format_output(kind, readings, as_json))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
