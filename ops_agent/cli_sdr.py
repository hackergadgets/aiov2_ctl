"""Headless SDR commands for the aiov2_ctl CLI: record, calibrate and FM listen (#512).

This is receive only. It holds no DSP and opens no dongle of its own; it drives the already tested
ops_agent backends:

* ops_agent.sdr.Sdr, the shared receiver engine, which owns the per device dongle lock (the same lock
  the sensor, AIS, DAB, NAVTEX, HFDL and decoder screens take). Every command here starts the engine,
  tunes it, and pumps its reader for a fixed span; if the engine cannot take the dongle it fails closed
  and says so, rather than racing a contended device.
* ops_agent.recorder, the I/Q and audio writers, through the engine's own start_iq_recording and
  start_audio_recording, so recordings land in exactly the same store the Media tab lists.
* ops_agent.ppm, the oscillator correction, measured from a short FM capture (the 19 kHz stereo pilot)
  and remembered per dongle, so --calibrate prints the old and new ppm.
* ops_agent.fmradio.FmRadio, the plain FM radio coordinator, for --fm.

No Qt is imported anywhere on this path. External tools (rtl_sdr, paplay) are the engine's to spawn;
when one is missing the engine reports it as plain text, which we surface as a one line error, not a
stack trace. Commands that return data take --json.

The pure parts (argument parsing and output formatting) are plain functions, tested with the engine
faked. main() takes its engine factory, clock and sleep as injectable arguments so the whole dispatch
can run in a test with no screen and no dongle.
"""

import json
import os

from . import cli_common
import time as _time


FM_DEFAULT_MHZ = 98.0          # a mid band default for --calibrate when no station is given
RECORD_DEFAULT_SECONDS = 10.0
FM_DEFAULT_SECONDS = 15.0
CALIBRATE_SECONDS = 3.0        # a short capture is plenty for the pilot measurement
MAX_SECONDS = 3600.0
PUMP_INTERVAL = 0.05           # how often the reader is pumped while a command runs


class CliError(Exception):
    """A plain, user-facing failure: printed as one line, no traceback."""


# ---- argument parsing (pure) ---------------------------------------------------------------------

_take_flag = cli_common.take_flag


def _take_value(args, name):
    """Remove `name VALUE`; return (value or None, remaining args). Raises CliError on a missing value."""
    out = list(args)
    if name not in out:
        return None, out
    i = out.index(name)
    if i + 1 >= len(out):
        raise CliError(f"{name} needs a value")
    value = out[i + 1]
    del out[i:i + 2]
    return value, out


def _as_mhz(text):
    try:
        mhz = float(text)
    except (TypeError, ValueError):
        raise CliError(f"not a frequency in MHz: {text}")
    if not 0.0 < mhz < 6000.0:
        raise CliError(f"frequency out of range: {text} MHz")
    return mhz


def _as_seconds(text, default):
    return cli_common.parse_seconds(text, default, CliError, maximum=MAX_SECONDS,
                                    inclusive_minimum=False)


def parse_record(args):
    """Parse the tail of --record. Returns a dict: kind ('iq'|'audio'), mhz, seconds, json."""
    as_json, rest = _take_flag(args, "--json")
    iq, rest = _take_flag(rest, "--iq")
    audio, rest = _take_flag(rest, "--audio")
    if iq and audio:
        raise CliError("choose one of --iq or --audio, not both")
    mhz_text, rest = _take_value(rest, "--mhz")
    secs_text, rest = cli_common.take_seconds(rest, CliError)
    if mhz_text is None:
        raise CliError("--record needs --mhz F")
    if rest:
        raise CliError(f"unexpected argument: {rest[0]}")
    return {"kind": "audio" if audio else "iq", "mhz": _as_mhz(mhz_text),
            "seconds": _as_seconds(secs_text, RECORD_DEFAULT_SECONDS), "json": as_json}


def parse_calibrate(args):
    """Parse the tail of --calibrate. Returns a dict: mhz, json."""
    as_json, rest = _take_flag(args, "--json")
    mhz_text, rest = _take_value(rest, "--mhz")
    if rest:
        raise CliError(f"unexpected argument: {rest[0]}")
    return {"mhz": _as_mhz(mhz_text) if mhz_text is not None else FM_DEFAULT_MHZ, "json": as_json}


def parse_fm(args):
    """Parse the tail of --fm. Returns a dict: mhz, seconds, json."""
    as_json, rest = _take_flag(args, "--json")
    mhz_text, rest = _take_value(rest, "--mhz")
    secs_text, rest = cli_common.take_seconds(rest, CliError)
    if mhz_text is None:
        raise CliError("--fm needs --mhz F")
    if rest:
        raise CliError(f"unexpected argument: {rest[0]}")
    return {"mhz": _as_mhz(mhz_text), "seconds": _as_seconds(secs_text, FM_DEFAULT_SECONDS),
            "json": as_json}


# ---- output formatting (pure) --------------------------------------------------------------------

def format_record(result):
    kind = "I/Q" if result["kind"] == "iq" else "audio"
    return (f"Recorded {result['seconds']:.1f} s of {kind} at {result['mhz']:g} MHz to "
            f"{result['path']}")


def format_calibrate(result):
    if result.get("measured") is None:
        return (f"No clear FM pilot at {result['mhz']:g} MHz; ppm left at {result['old_ppm']} "
                f"(try --mhz on a strong station)")
    return (f"ppm at {result['mhz']:g} MHz: {result['old_ppm']} to {result['new_ppm']} "
            f"(pilot {result['measured_hz']:.1f} Hz, SNR {result['snr_db']:.1f} dB)")


def format_fm(result):
    bits = [f"FM {result['mhz']:g} MHz"]
    if result.get("station"):
        bits.append(result["station"])
    if result.get("radiotext"):
        bits.append(result["radiotext"])
    if result.get("signal_db") is not None:
        bits.append(f"signal {result['signal_db']:.0f} dB")
    bits.append(f"listened {result['seconds']:.1f} s")
    return "; ".join(bits)


# ---- engine driving (hardware; kept thin and out of the pure tests) ------------------------------

def _make_engine():
    from . import sdr
    return sdr.SDR()


def _require_ready(engine):
    """Fail closed when the engine has no usable dongle. Surfaces the engine's own plain reason."""
    if not getattr(engine, "active", False):
        reason = getattr(engine, "status_reason", None) or "no RTL-SDR device available"
        raise CliError(reason)


def _tuned_or_busy(engine):
    """After a start, confirm the engine took the dongle; otherwise raise its plain reason."""
    proc = getattr(engine, "panadapter_proc", None)
    if proc is None or (proc.poll() is not None):
        raise CliError(getattr(engine, "last_error", None) or "could not take the SDR dongle")


def _pump(engine, seconds, sleep, clock):
    """Drive the engine's reader for `seconds`, so recordings and RDS fill as in the GUI."""
    deadline = clock() + seconds
    while clock() < deadline:
        engine.read_panadapter()
        if getattr(engine, "recording_error", None):
            raise CliError(engine.recording_error)
        if getattr(engine, "panadapter_proc", None) is not None and engine.panadapter_proc.poll() is not None:
            raise CliError(getattr(engine, "last_error", None) or "the SDR capture stopped")
        sleep(PUMP_INTERVAL)


def _ppm_serial(engine):
    from . import ppm
    return ppm.device_key(engine)


def _do_record(opts, engine, sleep, clock):
    _require_ready(engine)
    try:
        if not engine.start_scan(opts["mhz"], recenter=True, force=True):
            raise CliError("the receiver would not start at that frequency")
        _tuned_or_busy(engine)
        if opts["kind"] == "audio":
            engine.set_modulation("WFM")
            engine.start_audio(opts["mhz"])
            if not getattr(engine, "audio_enabled", False):
                raise CliError(getattr(engine, "audio_error", None) or "audio could not start")
            path = engine.start_audio_recording()
        else:
            path = engine.start_iq_recording()
        if not path:
            raise CliError("the recording would not start")
        _pump(engine, opts["seconds"], sleep, clock)
        saved = engine.stop_audio_recording() if opts["kind"] == "audio" else engine.stop_iq_recording()
        if getattr(engine, "recording_error", None):
            raise CliError(engine.recording_error)
    finally:
        engine.shutdown()
    return {"kind": opts["kind"], "mhz": opts["mhz"], "seconds": opts["seconds"],
            "path": saved or path}


def _do_calibrate(opts, engine, sleep, clock):
    from . import ppm, recorder
    _require_ready(engine)
    serial = _ppm_serial(engine)
    store = ppm.PpmStore()
    stored = store.get(serial)
    old_ppm = stored if stored is not None else ppm.clamp_ppm(getattr(engine, "freq_correction_ppm", 0))
    try:
        engine.set_modulation("WFM")
        if not engine.start_scan(opts["mhz"], recenter=True, force=True):
            raise CliError("the receiver would not start at that frequency")
        _tuned_or_busy(engine)
        path = engine.start_iq_recording()
        if not path:
            raise CliError("the capture would not start")
        _pump(engine, CALIBRATE_SECONDS, sleep, clock)
        saved = engine.stop_iq_recording() or path
    finally:
        engine.shutdown()
    try:
        iq = recorder.read_iq(saved, sample_rate=getattr(engine, "sample_rate", None))
    finally:
        for name in (saved, os.path.splitext(saved)[0] + ".json"):      # a working capture, not one of the person's
            try:
                os.remove(name)
            except OSError:
                pass
    measured = ppm.pilot_error_from_iq(iq, getattr(engine, "sample_rate", None))
    result = {"mhz": opts["mhz"], "old_ppm": old_ppm, "serial": serial,
              "measured": None, "measured_hz": None, "snr_db": None, "new_ppm": old_ppm}
    if measured is None:
        return result
    residual_ppm, measured_hz, snr_db = measured
    new_ppm = ppm.clamp_ppm(old_ppm + residual_ppm)
    store.set(serial, new_ppm, source="pilot")
    result.update(measured=residual_ppm, measured_hz=measured_hz, snr_db=snr_db, new_ppm=new_ppm)
    return result


def _do_fm(opts, engine, sleep, clock):
    from . import fmradio
    _require_ready(engine)
    radio = fmradio.FmRadio(engine)
    try:
        engine.set_modulation("WFM")
        if not engine.start_scan(opts["mhz"], recenter=True, force=True):
            raise CliError("the radio would not start at that frequency")
        _tuned_or_busy(engine)
        engine.rds_enabled = True                   # off unless asked for: this command is about the station's name
        engine.start_audio(opts["mhz"])
        if not getattr(engine, "audio_enabled", False):
            raise CliError(getattr(engine, "audio_error", None) or "audio could not start")
        _pump(engine, opts["seconds"], sleep, clock)
        station = radio.station_name()
        radiotext = radio.radiotext()
        signal_db = radio.signal_db()
    finally:
        engine.shutdown()
    return {"mhz": opts["mhz"], "seconds": opts["seconds"], "station": station,
            "radiotext": radiotext, "signal_db": signal_db}


_COMMANDS = {
    "--record": (parse_record, _do_record, format_record),
    "--calibrate": (parse_calibrate, _do_calibrate, format_calibrate),
    "--fm": (parse_fm, _do_fm, format_fm),
}


_HELP = {
    "--record": ("[--iq | --audio] --mhz F [--seconds N] [--json]",
                 "Record received I/Q or audio to the media store.",
                 [("--iq, --audio", "Select recording type (default I/Q)."),
                  ("--mhz F", "Receiver frequency in MHz."),
                  ("--seconds N", "Duration in seconds (default 10, maximum 3600).")]),
    "--calibrate": ("[--mhz F] [--json]", "Measure and save the receiver ppm correction.",
                    [("--mhz F", "Strong FM station in MHz (default 98).")]),
    "--fm": ("--mhz F [--seconds N] [--json]", "Listen to FM radio.",
             [("--mhz F", "Station frequency in MHz."),
              ("--seconds N", "Duration in seconds (default 15, maximum 3600).")]),
}


def _help(flag):
    syntax, description, options = _HELP[flag]
    return cli_common.usage_text(flag + " " + syntax, description, options)


def _group_help():
    return "\n\n".join(_help(flag) for flag in _HELP)

def main(argv, make_engine=_make_engine, sleep=_time.sleep, clock=_time.monotonic,
         out=print, err=None):
    """Run one SDR command. argv[0] is the mode flag (--record, --calibrate or --fm).

    Returns a process exit code. make_engine, sleep and clock are injectable so the whole dispatch
    runs in a test with the backend faked.
    """
    argv = list(argv)
    emit = err or (lambda msg: print(msg))
    if argv and argv[0] in cli_common.HELP_FLAGS:
        out(_group_help())
        return 0
    if not argv or argv[0] not in _COMMANDS:
        return cli_common.argument_error("choose " + " or ".join(_COMMANDS), emit)
    if any(arg in cli_common.HELP_FLAGS for arg in argv[1:]):
        out(_help(argv[0]))
        return 0
    parse, run, fmt = _COMMANDS[argv[0]]
    try:
        opts = parse(argv[1:])
    except CliError as exc:
        return cli_common.argument_error(exc, emit)
    try:
        result = run(opts, make_engine(), sleep, clock)
    except CliError as exc:
        emit(str(exc))
        return 1
    if opts.get("json"):
        out(json.dumps(result, sort_keys=True))
    else:
        out(fmt(result))
    return 0
