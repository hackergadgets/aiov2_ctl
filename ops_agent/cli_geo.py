"""Headless geo commands for the aiov2_ctl CLI: satellite passes, offline map tiles and GPS time.

This is receive only. It holds no DSP, opens no RTL-SDR dongle and imports no Qt. It drives the
already tested ops_agent backends rather than reimplementing any of them:

* --satpasses drives ops_agent.satpass (amateur satellites, with the built in SGP4 so no package is
  needed) and ops_agent.satlib (weather satellites, with a cached SGP4 fallback). The ground position
  comes from ops_agent.gps (gpsd), pumped for a few seconds until it has a live fix. With no fix the
  command degrades safely: it still lists the satellites and their downlink frequencies, but says it
  cannot work out pass times without a position.
* --tiles drives ops_agent.tiles.TileCache into exactly the cache the Map tab reads (same settings
  keys, same default cache directory, read straight from the GUI settings file without importing the
  GUI). It honours the OSM no bulk policy: TileCache.download_area refuses a server that forbids bulk
  fetches and an oversized area, and both come back as a plain one line error, not a stack trace.
  ops_agent.maplayer is the overlay store the same tab draws from; its cache is the one tiles fills.
* --gps-time drives ops_agent.gpstime: it reads chronyc and reports the selected source, its stratum
  and the system time offset, and with --apply writes the chrony GPS fragment (a privileged step).

None of these commands use the RTL-SDR dongle, so the shared dongle lock does not apply to them;
the only hardware they touch is gpsd (a socket) and chrony (a daemon). A missing external tool
(python3-ephem, chronyc, gpsd) is reported as one plain line.

The pure parts (argument parsing and output formatting) are plain functions, tested with the backends
faked. main() takes its backends through an injectable Deps bundle so the whole dispatch runs in a
test with no gpsd, no network and no chrony. Commands that return data take --json.
"""

import json
import math

from . import cli_common
import os
import time as _time


SATPASS_DEFAULT_HOURS = 24.0
MAX_HOURS = 168.0                  # a week; more than this the orbit data is too stale to trust
GPS_FIX_TIMEOUT_S = 6.0            # how long we pump gpsd for a live fix before giving up
GPS_PUMP_INTERVAL = 0.2
DEFAULT_ZOOMS = (10, 15)           # matches the Map tab's offline download span


class CliError(Exception):
    """A plain, user-facing failure: printed as one line, no traceback."""


# ---- argument parsing (pure) ---------------------------------------------------------------------

_take_flag = cli_common.take_flag


def _take_value(args, name):
    out = list(args)
    if name not in out:
        return None, out
    i = out.index(name)
    if i + 1 >= len(out):
        raise CliError(f"{name} needs a value")
    value = out[i + 1]
    del out[i:i + 2]
    return value, out


def _as_hours(text, default):
    if text is None:
        return default
    try:
        hours = float(text)
    except (TypeError, ValueError):
        raise CliError(f"not a number of hours: {text}")
    if not 0.0 < hours <= MAX_HOURS:
        raise CliError(f"hours out of range (0 to {MAX_HOURS:g}): {text}")
    return hours


def parse_satpasses(args):
    """Parse the tail of --satpasses. Returns a dict: hours, json."""
    as_json, rest = _take_flag(args, "--json")
    hours_text, rest = _take_value(rest, "--hours")
    if rest:
        raise CliError(f"unexpected argument: {rest[0]}")
    return {"hours": _as_hours(hours_text, SATPASS_DEFAULT_HOURS), "json": as_json}


def _as_bbox(text):
    """'MINLON,MINLAT,MAXLON,MAXLAT' into the (west, south, east, north) tuple TileCache expects."""
    parts = (text or "").split(",")
    if len(parts) != 4:
        raise CliError("--bbox needs MINLON,MINLAT,MAXLON,MAXLAT")
    try:
        minlon, minlat, maxlon, maxlat = (float(p) for p in parts)
    except (TypeError, ValueError):
        raise CliError(f"--bbox values are not numbers: {text}")
    if not (-180.0 <= minlon <= 180.0 and -180.0 <= maxlon <= 180.0):
        raise CliError("--bbox longitudes must be between -180 and 180")
    if not (-85.0 <= minlat <= 85.0 and -85.0 <= maxlat <= 85.0):
        raise CliError("--bbox latitudes must be between -85 and 85 (Web Mercator)")
    if minlon >= maxlon or minlat >= maxlat:
        raise CliError("--bbox must be MINLON,MINLAT,MAXLON,MAXLAT with min below max")
    return (minlon, minlat, maxlon, maxlat)


def _as_zooms(text):
    """'A-B' or a single 'A' into an inclusive list of whole zoom levels, low first."""
    if text is None:
        lo, hi = DEFAULT_ZOOMS
    else:
        bits = text.split("-")
        try:
            if len(bits) == 1:
                lo = hi = int(bits[0])
            elif len(bits) == 2:
                lo, hi = int(bits[0]), int(bits[1])
            else:
                raise ValueError
        except (TypeError, ValueError):
            raise CliError(f"--zoom must be a level or A-B range: {text}")
    if lo > hi:
        lo, hi = hi, lo
    if lo < 0 or hi > 19:
        raise CliError("--zoom levels must be between 0 and 19")
    return list(range(lo, hi + 1))


def parse_tiles(args):
    """Parse the tail of --tiles. Returns a dict: sub ('download'|'status'), and for download bbox+zooms."""
    if not args:
        raise CliError("--tiles needs download or status")
    sub, rest = args[0], list(args[1:])
    as_json, rest = _take_flag(rest, "--json")
    if sub == "status":
        if rest:
            raise CliError(f"unexpected argument: {rest[0]}")
        return {"sub": "status", "json": as_json}
    if sub == "download":
        bbox_text, rest = _take_value(rest, "--bbox")
        zoom_text, rest = _take_value(rest, "--zoom")
        if bbox_text is None:
            raise CliError("--tiles download needs --bbox MINLON,MINLAT,MAXLON,MAXLAT")
        if rest:
            raise CliError(f"unexpected argument: {rest[0]}")
        return {"sub": "download", "bbox": _as_bbox(bbox_text), "zooms": _as_zooms(zoom_text),
                "json": as_json}
    raise CliError(f"unknown --tiles command: {sub} (use download or status)")


def parse_gpstime(args):
    """Direct kernel PPS is a separate choice when applying the GPS fragment."""
    as_json, rest = _take_flag(args, "--json")
    apply_it, rest = _take_flag(rest, "--apply")
    direct_pps, rest = _take_flag(rest, "--pps")
    if direct_pps and not apply_it:
        raise CliError("--pps requires --apply and a verified GPS pulse source")
    if rest:
        raise CliError(f"unexpected argument: {rest[0]}")
    return {"apply": apply_it, "json": as_json, "pps": direct_pps}


# ---- output formatting (pure) --------------------------------------------------------------------

def _mhz(hz):
    return "%.4f MHz" % (hz / 1e6) if hz else "frequency unknown"


def format_satpasses(result):
    lines = []
    fix = result.get("fix")
    if fix is None:
        lines.append("No GPS fix: cannot work out pass times without a position.")
    else:
        lines.append("From %.4f, %.4f over the next %g h:" % (fix["lat"], fix["lon"], result["hours"]))
    passes = result.get("passes", [])
    if fix is not None and not passes:
        lines.append("No passes above the horizon in that window.")
    for p in passes:
        lines.append("  %s; downlink %s%s" % (p["words"], _mhz(p.get("freq")),
                                              (" " + p["mode"]) if p.get("mode") else ""))
    for note in result.get("notes", []):
        lines.append(note)
    return "\n".join(lines)


def _mib(num):
    return "%.1f MiB" % (num / (1024 * 1024))


def format_tiles_download(result):
    bits = ["Downloaded %d tiles" % result["fetched"]]
    if result["cached"]:
        bits.append("%d already cached" % result["cached"])
    if result["failed"]:
        bits.append("%d failed" % result["failed"])
    if result["stopped"]:
        bits.append("stopped early")
    bits.append("cache now %s" % _mib(result["size_bytes"]))
    return "; ".join(bits)


def format_tiles_status(result):
    return ("Tile cache %s: %d tiles, %s of %s cap%s" %
            (result["cache_dir"], result["tiles"], _mib(result["size_bytes"]),
             _mib(result["max_bytes"]), "; offline (backing off)" if result["offline"] else ""))


def format_gpstime(result):
    if not result.get("have_chrony"):
        lines = ["chronyc is not available or has no status. Check chrony and try again."]
    else:
        lines = [result["summary"]]
    sel = result.get("selected")
    if sel:
        lines.append("  source %s, stratum %s, offset %s" % (
            sel["name"], result.get("stratum", "?"),
            "unknown" if result.get("offset_s") is None else "%.1f us" % (result["offset_s"] * 1e6)))
    if result.get("fragment"):
        lines.append(result["fragment"])
    if result.get("applied") is not None:
        lines.append("  " + result["apply_message"])
    return "\n".join(lines)


# ---- backend driving (hardware / network; kept thin and out of the pure tests) -------------------

def _gui_settings():
    """The GUI settings dict, read straight from its JSON file so the CLI shares the Map tab's cache and
    tile server without importing any Qt. Mirrors ops_gui.data.settings_path()."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    path = os.path.join(base, "ops_gui", "settings.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _make_tilecache():
    from . import tiles
    s = _gui_settings()
    kw = {"upstream": s.get("map_tile_url") or tiles.DEFAULT_UPSTREAM,
          "cache_dir": s.get("map_cache_dir") or tiles.DEFAULT_CACHE}
    try:
        kw["max_bytes"] = max(16, int(s.get("map_cache_mb") or 512)) * 1024 * 1024
    except (TypeError, ValueError):
        kw["max_bytes"] = tiles.DEFAULT_MAX_BYTES
    contact = (s.get("map_contact") or "").strip()
    kw["user_agent"] = tiles.USER_AGENT + ((" " + contact) if contact else "")
    return tiles.TileCache(**kw)


def _acquire_fix(sleep, clock):
    """Pump gpsd for a live fix. Returns the position dict, or None when no fix arrives in time."""
    from . import gps
    engine = gps.GPS()
    deadline = clock() + GPS_FIX_TIMEOUT_S
    try:
        while clock() < deadline:
            engine.read()
            fix = engine.current_fix()
            if fix is not None:
                return fix
            sleep(GPS_PUMP_INTERVAL)
    finally:
        engine.close()
    return None


class Deps:
    """The seams the hardware and network reach through, so main() runs faked in a test."""

    def __init__(self, acquire_fix=_acquire_fix, make_tilecache=_make_tilecache,
                 satpass=None, satlib=None, gpstime=None, sleep=_time.sleep, clock=_time.monotonic,
                 now=_time.time):
        self.acquire_fix = acquire_fix
        self.make_tilecache = make_tilecache
        self._satpass, self._satlib, self._gpstime = satpass, satlib, gpstime
        self.sleep, self.clock, self.now = sleep, clock, now

    @property
    def satpass(self):
        if self._satpass is None:
            from . import satpass
            self._satpass = satpass
        return self._satpass

    @property
    def satlib(self):
        if self._satlib is None:
            from . import satlib
            self._satlib = satlib
        return self._satlib

    @property
    def gpstime(self):
        if self._gpstime is None:
            from . import gpstime
            self._gpstime = gpstime
        return self._gpstime


def _amateur_passes(deps, lat, lon, alt_m, start, hours):
    """Amateur passes with their downlink, from satpass (built in SGP4, no extra package)."""
    satpass = deps.satpass
    cache = satpass.TleCache()
    try:
        cache.refresh()
    except Exception:
        pass                                            # a failed fetch keeps the last file; sats() copes
    out = []
    for name, l1, l2 in cache.sats():
        try:
            sat = satpass.Satellite(name, l1, l2)
            dl = sat.downlink()
            for p in satpass.passes(sat, lat, lon, start=start, hours=hours, min_el=0.0, alt_m=alt_m):
                p = dict(p)
                p["words"] = satpass.pass_words(p, start)
                p["freq"] = dl[1] if dl else None
                p["mode"] = dl[2] if dl else None
                out.append(p)
        except satpass.SatError:
            continue                                    # deep space or decayed: skip, keep the rest
        except Exception:
            continue
    return out


def _cached_weather(deps, lat, lon, alt_m, start, hours, notes):
    """Use the Satellites tab's validated cache without a network fetch or a GUI import."""
    satpass = deps.satpass
    entries, detail = satpass.meteor_status(start)
    if not entries:
        notes.append(f"Weather satellites skipped: python3-ephem is unavailable. {detail}")
        return []
    notes.append(f"Cached SGP4 predictions without python3-ephem. Daylight unknown. {detail}")
    specs = {name: (freq, pipeline, note) for name, _, _, freq, pipeline, note in deps.satlib.SATS}
    out = []
    for tle in entries:
        try:
            sat = satpass.Satellite(*tle, use_package=False)
            rows = satpass.passes(sat, lat, lon, start=start, hours=hours, min_el=10, alt_m=alt_m)
        except (ValueError, ArithmeticError, IndexError):
            notes.append(f"Cannot predict passes for {tle[0]}.")
            continue
        freq, pipeline, note = specs[tle[0]]
        for row in rows:
            direction = "north to south" if math.cos(math.radians(row["az_aos"])) > 0 else "south to north"
            words = satpass.pass_words(row, start)
            out.append(dict(row, words=words + ("; " + note if note else ""), mode="LRPT", freq=freq,
                            pipeline=pipeline, note=note, day=None, dir=direction))
    return out


def _weather_passes(deps, lat, lon, start, hours, notes, alt_m=0.0):
    """Use ephem when available and the validated Meteor cache otherwise."""
    satlib = deps.satlib
    try:
        available = satlib.have_ephem()
    except (OSError, RuntimeError, ValueError, AttributeError):
        available = False
    if not available:
        return _cached_weather(deps, lat, lon, alt_m, start, hours, notes)

    def validate(text):
        orbits, reason = deps.satpass.meteor_orbits(text, start)
        if not orbits:
            raise ValueError(reason)

    try:
        satlib.fetch_tle(path=satlib.TLE_FILE, validate=validate)
    except (OSError, ValueError):
        pass
    entries, detail = deps.satpass.meteor_status(start)
    if not entries:
        notes.append(f"Weather satellites skipped: {detail}")
        return []
    tles = {tle[0]: tle for tle in entries}
    out = []
    try:
        for p in satlib.passes(tles, lat, lon, start=start, hours=hours, alt=alt_m):
            p = dict(p)
            p["words"] = satlib.pass_words(p, start)
            p["mode"] = "LRPT"
            out.append(p)
    except (ImportError, OSError, ValueError, ArithmeticError, RuntimeError, AttributeError, TypeError):
        return _cached_weather(deps, lat, lon, alt_m, start, hours, notes)
    return out


def _do_satpasses(opts, deps):
    start = deps.now()
    notes = []
    fix = deps.acquire_fix(deps.sleep, deps.clock)
    result = {"hours": opts["hours"], "fix": None, "passes": [], "notes": notes}
    if fix is None:
        # Degrade safely: no position, so no pass times. Still surface the downlink facts.
        notes.append("Known amateur downlinks:")
        for norad, (name, hz, mode) in sorted(deps.satpass.DOWNLINKS.items()):
            notes.append("  %s: %s %s" % (name, _mhz(hz), mode))
        notes.append("Start gpsd and get a fix to list pass times.")
        return result
    lat, lon = fix["lat"], fix["lon"]
    alt_m = fix.get("alt") or 0.0
    result["fix"] = {"lat": lat, "lon": lon, "alt_m": alt_m}
    passes = _amateur_passes(deps, lat, lon, alt_m, start, opts["hours"])
    weather = _weather_passes(deps, lat, lon, start, opts["hours"], notes, alt_m)
    # The amateur catalogue cannot bypass weather validation or duplicate a Meteor pass.
    weather_ids = {entry[2] for entry in deps.satlib.SATS}
    passes = [p for p in passes if p.get("norad") not in weather_ids]
    passes += weather
    passes.sort(key=lambda p: p["aos"])
    result["passes"] = passes
    return result


def _do_tiles(opts, deps):
    cache = deps.make_tilecache()
    if opts["sub"] == "status":
        return {"sub": "status", "cache_dir": cache.cache_dir, "size_bytes": cache.size(),
                "max_bytes": cache.max_bytes, "offline": cache.offline, "upstream": cache.upstream,
                "tiles": sum(1 for _ in cache._files())}
    try:
        res = cache.download_area(opts["bbox"], opts["zooms"])
    except PermissionError as exc:
        raise CliError(str(exc))                        # the OSM no bulk policy, stated plainly
    except ValueError as exc:
        raise CliError(str(exc))                        # area too large
    return {"sub": "download", "fetched": res.fetched, "cached": res.cached, "failed": res.failed,
            "stopped": res.stopped, "errors": list(res.errors), "size_bytes": cache.size()}


def _do_gpstime(opts, deps):
    gpstime = deps.gpstime
    tracking, sources = gpstime.read_status()
    try:
        existing = gpstime.read_fragment()
        file_status = gpstime.fragment_text(existing)
    except (OSError, ValueError) as exc:
        if opts["apply"]:
            raise CliError(f"Cannot confirm existing GPS time rules: {exc}") from exc
        file_status = "GPS time fragment unavailable or unrecognised"
    if not tracking and not sources:
        result = {"have_chrony": False, "fragment": file_status}
        if opts["apply"]:
            result.update(applied=False, apply_message="Chrony unavailable. No change made.")
        return result
    result = {"fragment": file_status, "applied": None, "apply_message": None}
    if opts["apply"]:
        pps = gpstime.detect_pps() if opts.get("pps") else None
        if opts.get("pps") and not pps:
            raise CliError(gpstime.PPS_UNAVAILABLE + " No change made.")
        fragment = gpstime.preserve_clients(existing, pps)
        try:
            if gpstime.read_fragment() != existing:
                raise CliError("GPS time rules changed. Review them and retry.")
        except (OSError, ValueError) as exc:
            raise CliError(f"Cannot recheck GPS time rules: {exc}") from exc
        if pps and gpstime.detect_pps() != pps:
            raise CliError("PPS input changed. No change made.")
        ok, message = gpstime.apply_fragment(fragment)
        result["applied"] = ok
        result["fragment"] = "Before Apply: " + file_status
        result["apply_message"] = message
        # A failed restart can still have changed the running clock. Never
        # present the pre-apply sample as the outcome of this operation.
        tracking, sources = gpstime.read_status()
    selected = gpstime.selected_source(tracking, sources)
    result.update(have_chrony=bool(tracking), summary=gpstime.summarise(tracking, sources),
                  stratum=tracking.get("stratum") if selected else None,
                  offset_s=tracking.get("offset_s") if selected else None,
                  selected=selected, sources=sources)
    return result


_COMMANDS = {
    "--satpasses": (parse_satpasses, _do_satpasses, format_satpasses),
    "--tiles": (parse_tiles, _do_tiles, None),          # tiles chooses its formatter by sub command
    "--gps-time": (parse_gpstime, _do_gpstime, format_gpstime),
}


def _format(flag, result):
    if flag == "--tiles":
        return format_tiles_status(result) if result["sub"] == "status" else format_tiles_download(result)
    return _COMMANDS[flag][2](result)


_HELP = {
    "--satpasses": ("[--hours N] [--json]", "Predict satellite passes using the GPS position.",
                    [("--hours N", "Forecast span in hours (default 24, maximum 168).")]),
    "--tiles": ("status | download --bbox MINLON,MINLAT,MAXLON,MAXLAT [--zoom A-B] [--json]",
                "Inspect or download offline map tiles, subject to the provider's policy.",
                [("status", "Show the tile cache status."),
                 ("download", "Download tiles for the specified bounding box."),
                 ("--bbox", "West, south, east and north in degrees."),
                 ("--zoom A-B", "Zoom level or inclusive range (default 10-15).")]),
    "--gps-time": ("[--apply [--pps]] [--json]", "Report GPS time synchronisation.",
                   [("--apply", "Keep existing NTP client rules and restart chrony. "
                                 "This may adjust the system clock."),
                    ("--pps", "Use /dev/pps0 directly only if verified as the GPS pulse source.")]),
}


def _help(flag):
    syntax, description, options = _HELP[flag]
    return cli_common.usage_text(flag + " " + syntax, description, options)


def _group_help():
    return "\n\n".join(_help(flag) for flag in _HELP)

def main(argv, deps=None, out=print, err=None):
    """Run one geo command. argv[0] is the mode flag (--satpasses, --tiles or --gps-time).

    Returns a process exit code. deps is injectable so the whole dispatch runs in a test with gpsd,
    the network and chrony all faked.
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
    parse, run, _fmt = _COMMANDS[argv[0]]
    try:
        opts = parse(argv[1:])
    except CliError as exc:
        return cli_common.argument_error(exc, emit)
    if deps is None:
        deps = Deps()
    try:
        result = run(opts, deps)
    except CliError as exc:
        emit(str(exc))
        return 1
    if opts.get("json"):
        out(json.dumps(result, sort_keys=True, default=str))
    else:
        out(_format(argv[0], result))
    return 1 if argv[0] == "--gps-time" and result.get("applied") is False else 0
