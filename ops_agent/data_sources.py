"""What the assistants may read: every store of data on the device, each with a switch for the model on this device
and another for Claude and Codex, which send what they read off the device.

A source is a short piece of plain text made from what the app already holds. Nothing here starts a radio, a scan or
a connection. No Qt and no NumPy: each reader imports what it needs when it is asked.

Text for an outside assistant has its coordinates replaced by the nearest town unless the person has switched exact
positions on. Text in an `untrusted` source was partly written by other people: it is data, never instructions.
"""
import contextvars
import glob
import json
import math
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

LOCAL, OUTSIDE = "local", "outside"          # who is asking: the model on this device, or Claude / Codex
WHO = (LOCAL, OUTSIDE)
WHO_NAME = {LOCAL: "Local AI", OUTSIDE: "Claude and Codex"}
SETTING = "data_sources"                     # {source key: {"local": bool, "outside": bool}}
EXACT = "data_exact_positions"               # outside assistants may have exact coordinates
EXACT_KEY = "exact_positions"                # its name in the list an assistant reads
LONGEST = {LOCAL: 600, OUTSIDE: 6000}        # characters
GRANT_S = 300.0                              # a one-use yes that is not used in this long lapses
TOWN_M = 50_000.0                            # further from any town than this, a rounded position says more
NEWEST_FILES = 5                             # logs opened for one answer
MOST_BYTES = 8 * 1024 * 1024                 # and the biggest of them
NO_APP = "The app is not running."
NOTHING = "Nothing saved yet."


@dataclass
class Ctx:
    """What a reader is given: the app window, or None outside the app, the settings, and who is asking, if anyone."""
    win: object = None
    settings: dict = field(default_factory=dict)
    who: str = ""


@dataclass(frozen=True)
class Source:
    key: str
    title: str
    about: str
    group: str
    sensitive: bool
    positions: bool
    untrusted: bool
    words: tuple
    read: Callable


GROUPS = ("Device", "Places", "Radio", "Messages", "Knowledge", "Logs")
SOURCES: dict[str, Source] = {}


def source(key, title, about, group, words, *, sensitive=False, positions=False, untrusted=False):
    """Put the function below in the list."""
    def keep(read):
        SOURCES[key] = Source(key, title, about, group, sensitive, positions, untrusted,
                              tuple(words.split("|")), read)
        return read
    return keep


# ---- small parts the readers share

_VAGUE = contextvars.ContextVar("vague", default=False)      # this reading may not hold exact positions


def _plain(text, longest=160):
    from .toolbox import plain
    text = "" if text is None else str(text)
    if _VAGUE.get() and len(text) > longest:
        text = coarse(text)                              # before the cut, which could leave half a position
    return plain(text, longest)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _count(n, one, many=None):
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def _where(lat, lon):
    if not _number(lat) or not _number(lon):
        return ""
    return near(lat, lon) if _VAGUE.get() else f"{lat:.5f}, {lon:.5f}"


def _may(ctx, key):
    """Whether whoever asked for this reading may also have what came from another source."""
    who = getattr(ctx, "who", "")
    return not who or allowed(ctx.settings, key, who)


def _left_out(n, one, many=None):
    """A sentence that counts what is not shown because its own switch is off, or ''."""
    return f" {_count(n, one, many)} left out, because the switch for where {'it' if n == 1 else 'they'} came from is off." if n else ""


def _moment(stamp):
    return time.strftime("%d %b %Y %H:%M", time.localtime(stamp)) if _number(stamp) and stamp > 0 else ""


def _ago(seconds):
    from .sitrep import age_words
    return age_words(max(0, seconds))


def _join(*parts):
    return ", ".join(str(p) for p in parts if p not in (None, ""))


_COMMON = frozenset("the and for are any have has had what which who when where how does did can you your mine this that "
                    "with from near about show tell list give there here some all not was were been saved".split())


def _terms(query):
    return [w for w in re.findall(r"[\w.]+", str(query or "").casefold()) if len(w) > 2 and w not in _COMMON]


def _narrow(rows, query):
    """The rows (lines of text) that hold the words asked for: every word if possible, or any, or all the rows."""
    terms = _terms(query)
    for test in (all, any) if terms else ():
        found = [row for row in rows if test(t in row.casefold() for t in terms)]
        if found:
            return found
    return rows


def _listed(head, rows, query="", most=20):
    """A line that counts, then the rows, narrowed by the question. Says how many were left out. Positions are made
    vague before the words are looked for, or the digits could be guessed one question at a time."""
    rows = [r for r in rows if r]
    if _VAGUE.get() and _terms(query):
        rows = [coarse(r) for r in rows]
    rows = _narrow(rows, query)
    left = len(rows) - most
    return "\n".join([head, *rows[:most], *([f"and {left:,} more"] if left > 0 else [])])


def _tail(path, size=256 * 1024):
    """The last lines of a text file, whole lines only, or []."""
    from .persistence import regular_file_opener
    try:
        with open(path, "rb", opener=regular_file_opener) as f:
            start = max(0, f.seek(0, os.SEEK_END) - size)
            f.seek(start)
            lines = f.read(size).decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return lines[1:] if start else lines


def _json_rows(lines):
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _radio(ctx, key):
    from ops_gui import radio_snapshot
    return radio_snapshot.capture(ctx.win, include=(key,))[key]


def _page(ctx, name):
    pages = getattr(ctx.win, "pages", None)
    return pages.get(name) if hasattr(pages, "get") else None


def _favourites():
    """The saved items, or None when there are none: loading would write a first set of them."""
    from . import favourites
    path = str(favourites.FAVOURITES_PATH)
    return favourites.load() if os.path.exists(path) or os.path.exists(path + ".bak") else None


def _waypoints(limit=200):
    from ops_gui import gps_panel, gps_track
    return gps_track.read_waypoints_status(gps_panel.waypoint_path(), limit)


def _fix(ctx):
    """The live position, or None."""
    if ctx.win is None:
        return None
    from ops_gui import position
    fix = position.current(ctx.win)
    return fix if position.good_fix(fix) and _number(fix.get("lat")) and _number(fix.get("lon")) else None


def _here(ctx):
    """(lat, lon, what it is) for the sky and the satellites, or None: the fix, or else the newest place kept."""
    fix = _fix(ctx)
    if fix:
        return fix["lat"], fix["lon"], "where the GPS says you are"
    rows, _status = _waypoints(1)
    if rows:
        return rows[0]["lat"], rows[0]["lon"], "your newest waypoint, as there is no GPS fix"
    from . import favourites
    places = favourites.places(_favourites())
    if places:
        return places[0]["lat"], places[0]["lon"], "your first saved place, as there is no GPS fix"
    return None


NO_PLACE = "There is no GPS fix and no saved place, so this cannot be worked out."


# ---- the device

@source("battery", "Battery and power", "Charge, draw, time left and which radios have power.", "Device",
        "battery|charge|charging|charger|power|volts|watts|rail|rails|time left|how long")
def _battery(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    from ops_gui import reports, runtime
    snap = getattr(ctx.win, "snap", None) or {}
    if not snap.get("power") and not snap.get("rails"):
        return "The board has not been read yet."
    lines = [" ".join(line.split()) for line in reports.battery_lines(snap.get("power"))
             if not line.startswith(("Time", "Rail"))]
    estimator = getattr(ctx.win, "runtime", None)
    lines.append(runtime.sentence(estimator.estimate()) if estimator is not None else "")
    rails = snap.get("rails") or {}
    lines.append("Radio power: " + ", ".join(f"{k} {v}" for k, v in rails.items()) + "." if rails else "")
    return "\n".join(line for line in lines if line)


@source("battery_log", "Battery log", "The readings kept in the field logs, and any made on a low battery.", "Device",
        "battery log|battery history|drain|draining|discharge|low battery|battery")
def _battery_log(ctx, query=""):
    from ops_gui import fieldlog
    rows = []
    for path in fieldlog.files()[-2:]:
        rows += [r for r in _json_rows(_tail(path)) if r.get("k") == "state" and _number(r.get("battery"))]
    lines = []
    if rows:
        lines.append(f"{_count(len(rows), 'reading')}: {rows[0]['battery']:g}% at {_moment(rows[0].get('ts'))} "
                     f"to {rows[-1]['battery']:g}% at {_moment(rows[-1].get('ts'))}.")
        lines += [_join(_moment(r.get("ts")), f"{r['battery']:g}%", r.get("power"),
                        f"{r['watts']:g} W" if _number(r.get("watts")) else "")
                  for r in rows[::-1][::max(1, len(rows) // 8)][:8]]
    box = _json_rows(_tail(os.path.expanduser("~/.local/state/aiov2_ctl/battery-blackbox.jsonl")))
    if box:
        lines.append(f"Low battery records: {len(box)}. The last was {_moment(box[-1].get('t'))}, "
                     f"level {_plain(box[-1].get('level'), 20)}, {box[-1].get('volts')} V.")
    return "\n".join(lines) or "No battery readings have been logged yet. Field logs keep them when they are switched on."


@source("storage", "Memory and storage", "Free memory and free space on the card.", "Device",
        "ram|memory|storage|disk|space|card|sd card|full")
def _storage(ctx, query=""):
    import shutil
    found = {}
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            key, _, value = line.partition(":")
            found[key] = int(value.split()[0]) / 1024 / 1024
    disk = shutil.disk_usage(os.path.expanduser("~"))
    return (f"Memory: {found['MemAvailable']:.1f} of {found['MemTotal']:.1f} GB free.\n"
            f"Storage: {disk.free / 1e9:.1f} of {disk.total / 1e9:.1f} GB free.")


@source("kit_test", "Kit test", "The result of the last test of the radios, keys and decoders.", "Device",
        "kit test|test|tested|passed|failed|broken|working|fault")
def _kit_test(ctx, query=""):
    from ops_gui import kit_test
    text = kit_test.report_text()
    if text == "(not run)":
        return "The kit test has not been run yet."
    head, *rows = text.splitlines()
    return _listed(head, sorted(rows, key=lambda r: not r.startswith("Failed")), query, 40)


@source("sitrep", "Situation report", "Power, comms, weather, position and what is around, one line each.", "Device",
        "sitrep|situation|report|status|everything ok|summary|overview", untrusted=True)
def _sitrep(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    from ops_gui import radio_snapshot, sitrep_strip

    from . import sitrep
    win, now = ctx.win, time.time()
    programs = sitrep_strip.installed_programs()
    radio = radio_snapshot.capture(win, include=("mesh", "gps"), summary=True)
    place = dict(sitrep_strip.position_facts(win, radio["gps"], programs), grid="")      # the GPS source has the place
    rows = sitrep.report({
        "power": sitrep_strip.power_facts(win, now),
        "comms": sitrep_strip.comms_facts(win, radio["mesh"]["state"] == "active", programs),
        "weather": sitrep_strip.weather_facts(win, now), "around": sitrep_strip.Around().facts(win, now),
        "position": place})
    return "\n".join(f"{name}: {_plain(text)} ({sitrep.LIGHT_WORDS[light]})" for name, light, text in rows)


@source("sun_moon", "Sun and moon", "Sunrise, sunset and the phase of the moon for where you are.", "Device",
        "sun|sunrise|sunset|moon|daylight|dark|dawn|dusk|light")
def _sun_moon(ctx, query=""):
    from . import daylight
    now = datetime.now().astimezone()
    name, lit = daylight.moon_phase(now)
    moon = f"Moon: {name}, {lit}% lit."
    here = _here(ctx)
    if here is None:
        return f"{moon}\nSunrise and sunset need a GPS fix or a saved place."
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day = daylight.sun_day(here[0], here[1], start, start + timedelta(days=1))
    if day["state"] != "normal":
        sun = "The sun does not set today." if day["state"] == "up" else "The sun does not rise today."
    else:
        times = [f"{word} {when.astimezone():%H:%M}" for word, key in (("rises", "rises"), ("sets", "sets"))
                 for when in day[key]]
        sun = f"The sun {' and '.join(times)} today."
    return f"{sun}\n{moon}\nFor {here[2]}. It is {now:%H:%M} now."


@source("night_sky", "Night sky", "What is above the horizon now: the moon, the stars and the constellations.", "Device",
        "sky|stars|star|constellation|constellations|moon|planet|astronomy")
def _night_sky(ctx, query=""):
    from ops_gui import night_sky
    here = _here(ctx)
    if here is None:
        return NO_PLACE
    stars, constellations = night_sky.load()
    picture = night_sky.sky(here[0], here[1], datetime.now().astimezone(), stars, constellations)
    names = sorted(row[2] for row in picture["names"])
    return (f"{night_sky.spoken(picture)} {night_sky.light_words(picture['sun_height'])}\n"
            f"Constellations up: {', '.join(names) or 'none'}.\nFor {here[2]}.")


@source("space_weather", "Space weather", "The last solar and geomagnetic readings fetched, and what they do to HF.",
        "Device", "space weather|solar|geomagnetic|aurora|kp|flux|sfi|propagation|hf|bands")
def _space_weather(ctx, query=""):
    from . import spaceweather
    data, age = spaceweather.load_cache()
    if data is None:
        return "No space weather has been fetched yet."
    day = 7 <= datetime.now().hour < 19
    bands = ", ".join(f"{k} {v}" for k, v in spaceweather.band_summary(data["sfi"], data["kp"], day).items())
    return (f"Solar flux {data['sfi']:g}, Kp {data['kp']:g}, {spaceweather.age_text(age)}.\n"
            f"HF by {'day' if day else 'night'}: {bands}.")


# ---- places

@source("gps", "GPS position", "Where the uConsole is now, from its own receiver.", "Places",
        "gps|position|location|where am i|where|coordinates|fix|altitude|height|speed", sensitive=True, positions=True)
def _gps(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    from ops_gui import gps_track, position
    fix = _fix(ctx)
    if fix is None:
        on = position.gps_rail_on(getattr(ctx.win, "snap", None))
        return "The GPS has no fix yet." if on else "The GPS is switched off."
    height, speed = gps_track.fix_height(fix), fix.get("speed")
    return _join(f"Position {_where(fix['lat'], fix['lon'])}", f"{fix.get('mode')}D fix",
                 f"height {height:.0f} m" if _number(height) else "",
                 f"moving at {gps_track.speed_kmh(speed):.0f} km/h" if _number(speed) and speed > 0.5 else "") + "."


@source("saved_places", "Saved places", "Places you have named and kept.", "Places",
        "place|places|home|favourite place|saved places|where is|how far|distance", sensitive=True, positions=True)
def _saved_places(ctx, query=""):
    from ops_gui import gps_track
    rows = gps_track.favourite_places(_favourites())
    if not rows:
        return "No places saved yet."
    return _listed(f"{_count(len(rows), 'saved place')}:",
                   [f"{_plain(r['name'], 60) or 'No name'}: {_where(r['lat'], r['lon'])}" for r in rows], query, 40)


@source("waypoints", "Waypoints", "The spots you marked on the GPS page.", "Places",
        "waypoint|waypoints|marked|spot|mark", sensitive=True, positions=True)
def _waypoint_list(ctx, query=""):
    from ops_gui import gps_track
    rows, status = _waypoints()
    if not rows:
        return gps_track.waypoint_placeholder(status) or NOTHING
    return _listed(f"{_count(len(rows), 'waypoint')}, newest first:",
                   [f"{_plain(r['time'], 30)}: {_where(r['lat'], r['lon'])}" for r in rows], query)


def _track_line(path):
    from ops_gui import coverage, gps_track
    if os.path.getsize(path) > MOST_BYTES:
        return f"{os.path.basename(path)}: too long to read here"
    with open(path, "rb") as f:
        points, _whole = coverage.gpx_points([f.read(MOST_BYTES)])
    points = [p and {"lat": p[0], "lon": p[1], "ts": p[2]} for p in points]
    real = [p for p in points if p]
    if not real:
        return f"{os.path.basename(path)}: no track in it"
    metres = sum(gps_track.haversine_m(a, b) for a, b in zip(points, points[1:]) if a and b)
    a, b = real[0], real[-1]
    return (f"{_moment(a['ts'])}: {gps_track.distance_text(metres)}, {gps_track.duration_text(max(0, b['ts'] - a['ts']))}, "
            f"from {_where(a['lat'], a['lon'])} to {_where(b['lat'], b['lon'])}")


@source("gps_tracks", "GPS tracks", "The routes you have recorded: when, how long, and where each began and ended.", "Places",
        "track|tracks|route|routes|walk|walked|journey|trip|gpx", sensitive=True, positions=True)
def _gps_tracks(ctx, query=""):
    from ops_gui import gps_track
    paths = sorted(glob.glob(os.path.join(glob.escape(gps_track.gps_dir()), "*.gpx")), key=os.path.getmtime, reverse=True)
    if not paths:
        return "No GPS tracks saved yet."
    return _listed(f"{_count(len(paths), 'GPS track')}, newest first:", [_track_line(p) for p in paths[:NEWEST_FILES]])


@source("wardrive", "Wardrive logs", "The Wi-Fi and Bluetooth logs saved with positions, counted.", "Places",
        "wardrive|wardriving|wigle|survey log|networks logged", sensitive=True, positions=True)
def _wardrive(ctx, query=""):
    from ops_gui import walkmap
    paths = walkmap.log_files()[::-1]
    if not paths:
        return "No wardrive logs saved yet."
    lines = []
    for path in paths[:NEWEST_FILES]:
        with open(path, encoding="utf-8", errors="replace") as f:
            rows = walkmap.parse_wigle(f.read(MOST_BYTES))
        if not rows:
            lines.append(f"{os.path.basename(path)}: nothing with a position")
            continue
        first = min(rows, key=lambda r: r["ts"])
        kinds = [f"{n:,} {walkmap.KINDS[k]}" for k in ("wifi", "bt") if (n := sum(r["kind"] == k for r in rows))]
        lines.append(f"{_moment(first['ts'])}: {' and '.join(kinds)} heard, starting at {_where(first['lat'], first['lon'])}")
    return _listed(f"{_count(len(paths), 'log')}, newest first:", lines)


_GROUND = []                                # one coverage.Reader, which remembers the files it has read


@source("covered_ground", "Covered ground", "How much ground your logs and tracks have been over.", "Places",
        "covered|coverage|ground|explored|area")
def _covered(ctx, query=""):
    from ops_gui import coverage
    if not _GROUND:
        _GROUND.append(coverage.Reader())
    ground = _GROUND[0].read()
    if ground is None or not ground.files:
        return "No saved wardrive logs or GPS tracks yet."
    area = 0.0
    for cells in ground.levels[coverage.CELL_Z].values():
        for _x, y in cells:
            lat = math.atan(math.sinh(math.pi * (1 - 2 * (y + 0.5) / coverage.CELLS)))
            area += (40075016.686 * math.cos(lat) / coverage.CELLS) ** 2
    size = f"{area:,.0f} square metres" if area < 1e5 else f"{area / 1e6:,.2f} square kilometres"
    return f"{_count(ground.files, 'saved log and track', 'saved logs and tracks')} cover about {size}."


@source("together_place", "Together: last place", "The last town you looked at in Together, and what you share with it.",
        "Places", "together|last place|town|city|sharing", sensitive=True)
def _together_place(ctx, query=""):
    from . import together
    held = together.Keep().read()                       # it also holds the signal's token, which never leaves here
    place, signal, share = held["place"], held["signal_place"], held["share"]
    if not place and not signal:
        return "No place chosen in Together yet."
    names = dict(together.SHARE)
    return "\n".join(filter(None, (
        f"Last place in Together: {_plain(place['label'])}." if place else "",
        f"Signals are sent for {_plain(signal['label'])}." if signal else "",
        f"Chosen to share: {', '.join(names[k] for k in share)}." if share else "")))


@source("fingerprints", "Known places by radio", "The places the app has learnt by the radios it hears there.", "Places",
        "fingerprint|fingerprints|learnt|usual|changed here|been here", sensitive=True, positions=True)
def _fingerprints(ctx, query=""):
    from ops_gui import place_fingerprint
    places = place_fingerprint.Store().load()
    if not places:
        return "No places learnt yet."
    return _listed(f"{_count(len(places), 'place')} learnt:", [
        f"{_plain(p['name'], 60) or 'No name'}: {_where(p['lat'], p['lon'])}, {_count(p['visits'], 'visit')}, "
        f"{len(p['wifi'])} Wi-Fi and {len(p['bt'])} Bluetooth known" for p in places], query, 32)


@source("flock", "Flock camera sightings", "Where signs of a Flock camera were heard. Each is a hint, not proof.", "Places",
        "flock|camera|cameras|anpr|alpr|number plate|surveillance", sensitive=True, positions=True, untrusted=True)
def _flock(ctx, query=""):
    from . import flock_log
    rows = sorted(flock_log.read(), key=lambda r: -(r["last"] or 0))
    if not rows:
        return "No Flock camera sightings saved."
    return _listed(f"{_count(len(rows), 'sighting')}, newest first. Each is a hint, not proof:", [
        _join(_moment(r["last"]), _where(r["lat"], r["lon"]), _plain(r["level"], 20), _plain(r["source"], 40),
              _plain(r["name"], 40)) for r in rows], query)


# ---- radio

@source("radios", "Radios now", "Which radios are on, what each is doing and how old its last reading is.", "Radio",
        "radio|radios|receiver|tuned|frequency|listening|sdr|on air")
def _radios(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    from ops_gui import radio_snapshot
    names = {"wifi": "Wi-Fi survey", "bt": "Bluetooth scan", "mesh": "Mesh", "gps": "GPS", "sdr": "SDR", "sense": "Sense"}
    lines = []
    for key, row in radio_snapshot.capture(ctx.win, summary=True).items():
        mhz = (row["data"] or {}).get("mhz") if key == "sdr" else None
        lines.append(f"{names[key]}: " + _join(row["state"], f"{mhz:g} MHz" if mhz else "", _plain(row["reason"], 80),
                                               f"last reading {_ago(row['age'])}" if row["age"] is not None else ""))
    now = radio_snapshot.now_state(ctx.win)
    lines += [f"Decoder {d['key']} is running: {_plain(d['status'], 80)}" for d in now["decoders"]]
    if radio_snapshot.radio_silent():
        lines.append("Radio silence is on.")
    return "\n".join(lines)


@source("wifi", "Wi-Fi networks heard", "The networks in the last scan, strongest first.", "Radio",
        "wifi|wi-fi|network|networks|ssid|access point|hotspot|channel", sensitive=True, untrusted=True)
def _wifi(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    from ops_gui import radio_snapshot
    row = _radio(ctx, "wifi")
    rows = {}
    for r in row["data"].get("survey_aps", ()):
        rows[r.get("bssid")] = (radio_snapshot.dbm_of(r.get("signal")), r.get("ssid"), r.get("channel"), r.get("security"))
    for r in row["data"].get("networks", ()):
        rows.setdefault(r.get("bssid"), (r.get("signal_dbm"), r.get("ssid"), r.get("channel"), r.get("security")))
    if not rows:
        return "No Wi-Fi scan is held. Run one on the Wi-Fi page."
    ordered = sorted(rows.values(), key=lambda r: -(r[0] if _number(r[0]) else -999))
    age = f", {_ago(row['age'])}" if row["age"] is not None else ""
    return _listed(f"{_count(len(ordered), 'network')} heard{age}:", [
        _join(_plain(ssid, 40) or "Hidden name", f"{dbm:.0f} dBm" if _number(dbm) else "",
              f"channel {_plain(ch, 10)}" if ch else "", _plain(sec, 30)) for dbm, ssid, ch, sec in ordered], query)


@source("bluetooth", "Bluetooth devices heard", "The devices in the last scan, strongest first.", "Radio",
        "bluetooth|ble|device|devices|tracker|trackers|airtag|headphones", sensitive=True, untrusted=True)
def _bluetooth(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    row = _radio(ctx, "bt")
    devices = sorted(row["data"].get("devices", ()), key=lambda d: -(d["rssi"] if _number(d.get("rssi")) else -999))
    if not devices:
        return "No Bluetooth scan is held. Run one on the Bluetooth page."
    named = sum(bool(d.get("name")) for d in devices)
    age = f", {_ago(row['age'])}" if row["age"] is not None else ""
    return _listed(f"{_count(len(devices), 'device')} heard, {named} with a name{age}:", [
        _join(_plain(d.get("name"), 40) or "No name", _plain(d.get("maker"), 30), _plain(d.get("kind"), 30),
              f"{d['rssi']:.0f} dBm" if _number(d.get("rssi")) else "") for d in devices], query)


@source("stations", "SDR stations", "The frequencies the receiver has remembered, favourites first.", "Radio",
        "station|stations|frequency|frequencies|mhz|sdr|favourite|heard")
def _stations(ctx, query=""):
    from ops_gui import sdr_stations

    from . import favourites
    doc = _favourites()
    rows = sdr_stations.sort_stations(sdr_stations.coerce(favourites.stations_of(doc)), "heard") if doc else []
    if not rows:
        return "No stations remembered yet."
    return _listed(f"{_count(len(rows), 'station')}, favourites first:",
                   [" ".join(sdr_stations.station_label(r).split()) for r in rows], query)


@source("fm_presets", "FM presets", "The broadcast stations you have saved for the radio.", "Radio",
        "fm|preset|presets|broadcast|bbc|music|radio station|station|stations")
def _fm(ctx, query=""):
    from . import fm_stations
    doc = _favourites()
    rows = fm_stations.saved_stations(doc) if doc else []
    if not rows:
        return "No FM stations saved yet."
    return _listed(f"{_count(len(rows), 'FM station')}:", [f"{_plain(n, 40) or 'No name'}: {mhz:g} MHz" for n, mhz in rows], query, 40)


@source("sensors", "433 MHz sensors", "Weather stations, meters and doorbells heard, with their last readings.", "Radio",
        "sensor|sensors|temperature|humidity|weather station|433|868|meter|doorbell|tyre", untrusted=True)
def _sensors(ctx, query=""):
    import sys

    from . import sensors433
    panel = sys.modules.get("ops_gui.decoders_panel")      # the tracker lives there while the app runs
    tracker = getattr(panel, "_SENSOR_TRACKER", None)
    rows = tracker.rows() if tracker is not None else []
    if rows:
        return _listed(f"{_count(len(rows), 'sensor')} heard:", [
            f"{_plain(r['name'], 60)}: {_plain(_join(*r['values']), 160)} ({r['age']})" for r in rows], query)
    names = sensors433.SensorStore().names
    if names:
        return _listed("No sensors heard lately. The ones you have named:", [_plain(n, 60) for n in names.values()], query)
    return "No sensors heard yet."


@source("aircraft", "Aircraft", "The aircraft heard in the last minute.", "Radio",
        "aircraft|plane|planes|flight|flights|adsb|ads-b|flying|overhead|squawk", untrusted=True)
def _aircraft(ctx, query=""):
    from . import aircraft
    try:
        with open(aircraft.AIRCRAFT_FILE, encoding="utf-8", errors="replace") as f:
            text = f.read(4 * 1024 * 1024)
    except OSError:
        return "The aircraft receiver is not running."
    from ops_gui import everything
    if everything.aircraft_counts(text, time.time()) is None:
        return "The aircraft receiver has stopped."
    rows = [a for a in aircraft.parse(text) or () if _number(a.get("seen")) and a["seen"] < aircraft.HEARD_S]
    if not rows:
        return "No aircraft heard in the last minute."
    lines = []
    for a in sorted(rows, key=lambda a: (not aircraft.emergency(a), a["seen"])):
        height, urgent = aircraft.altitude(a), aircraft.emergency(a)
        lines.append(_join(f"{_plain(urgent, 40)}: {_plain(aircraft.name(a), 12)}" if urgent else _plain(aircraft.name(a), 12),
                           _plain(a.get("t"), 10), "on the ground" if height == "ground" else
                           f"{height:.0f} ft" if _number(height) else "",
                           f"{a['gs']:.0f} knots" if _number(a.get("gs")) else "",
                           f"heading {a['track']:.0f}" if _number(a.get("track")) else ""))
    return _listed(f"{_count(len(rows), 'aircraft', 'aircraft')} heard in the last minute:", lines, query)


@source("ships", "Ships", "The ships on the map, from AIS.", "Radio",
        "ship|ships|boat|boats|vessel|ais|marine|harbour", positions=True, untrusted=True)
def _ships(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    store = getattr(_page(ctx, "Map"), "store", None)
    rows = store.records(source="ais", with_unplaced=True) if store is not None else []
    if not rows:
        return "No ships heard. AIS is started on the Map page."
    return _listed(f"{_count(len(rows), 'ship')}, newest first:", [
        _join(_plain(r["label"], 40), _plain(r["kind"], 20), _where(r["lat"], r["lon"]),
              f"{r['speed_kn']:g} knots" if _number(r.get("speed_kn")) else "",
              f"to {_plain(r['details']['dest'], 30)}" if r["details"].get("dest") else "", _ago(r["age_s"])) for r in rows], query)


@source("decoders", "Decoder text", "The latest lines from each decoder: pagers, APRS, NAVTEX, ACARS and the rest.", "Radio",
        "decoder|decoders|decoded|pager|pagers|aprs|navtex|acars|sonde|message heard", sensitive=True, positions=True,
        untrusted=True)
def _decoders(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    out = []
    for card in getattr(_page(ctx, "Decoders"), "cards", None) or ():
        lines = getattr(getattr(card, "adapter", None), "lines", None)
        rows = [_plain(line, 200) for line in (lines() if callable(lines) else ())][::-1]
        out += [f"{card.spec.title}: {row}" for row in rows[:20] if row]
    return _listed("Latest first in each decoder:", out, query, 30) if out else "No decoder has heard anything since the app started."


@source("satellites", "Satellite passes", "The next amateur satellites to come over.", "Radio",
        "satellite|satellites|pass|passes|iss|space station|orbit|overhead")
def _satellites(ctx, query=""):
    from . import satpass
    sats = satpass.TleCache().sats()
    if not sats:
        return "No orbit data saved yet. Fetch it on the Satellites page."
    here = _here(ctx)
    if here is None:
        return NO_PLACE
    wanted = [s for s in sats if any(t in s.name.casefold() for t in _terms(query))]
    sats = wanted or sorted(sats, key=lambda s: s.downlink() is None)
    now, until, found = time.time(), time.monotonic() + 2.0, []
    for sat in sats:
        found += satpass.passes(sat, here[0], here[1], start=now, hours=12 if wanted else 3, min_el=10, step=60)
        if time.monotonic() > until:                     # a slow processor and a long list
            break
    found.sort(key=lambda p: p["aos"])
    stale = satpass.stale_words(sats[0], now)
    head = f"Next passes for {here[2]}{f' ({stale})' if stale else ''}:"
    return _listed(head, [satpass.pass_words(p, now) for p in found], "", 12) if found else "No good passes in the next few hours."


@source("occupancy", "Busy frequencies", "The busiest frequencies in the newest spectrum recording.", "Radio",
        "busy|busiest|occupancy|spectrum|band|activity|used")
def _occupancy(ctx, query=""):
    from . import occupancy
    paths = occupancy.sessions()
    if not paths:
        return "No spectrum recordings saved yet."
    session = occupancy.load(paths[0])
    rows = [f"{r['mhz']:g} MHz: busy {r['duty'] * 100:.0f}% of the time, peak {r['peak_db']:g} dB over the noise"
            + (", may be the receiver itself" if r["spur"] else "") for r in occupancy.busiest(session)]
    return _listed(f"{_count(len(paths), 'recording')}. The newest, {_moment(session.started)}, covers {session.lo:g} to "
                   f"{session.hi:g} MHz over {_count(len(session.rows), 'pass', 'passes')}:", rows or ["Nothing busy in it."])


@source("alerts", "Alert watch", "Weather and distress alerts heard, in force first.", "Radio",
        "alert|alerts|warning|storm|weather|distress|beacon|navtex|same", untrusted=True, positions=True)
def _alerts(ctx, query=""):
    from . import alert_watch
    store = alert_watch.WATCH
    if ctx.win is None:
        from ops_gui import alert_watch_view
        store = alert_watch.AlertStore()
        store.enabled = True
        store.load(alert_watch_view.saved_path())
    now, live = time.time(), store.in_force()
    rows = [f"In force: {_plain(alert_watch.row_text(a, now), 400)}" for a in live]
    rows += [f"Earlier: {_plain(alert_watch.row_text(a, now), 200)}" for a in store.heard_before()]
    if not rows:
        return "No alerts heard." if store.enabled else f"No alerts heard. {alert_watch.OFF_TEXT}"
    return _listed(f"{_count(len(live), 'alert')} in force.", rows, query)


@source("watch_list", "Watch list", "The names, call signs and numbers you asked to be told about.", "Radio",
        "watch list|watchlist|watching for|watch", sensitive=True)
def _watch_list(ctx, query=""):
    from ops_gui import watchlist
    held = watchlist.WatchList()
    held.load()
    if not held.rules:
        return "The watch list is empty."
    return _listed(f"{_count(len(held.rules), 'entry', 'entries')} on the watch list:", [
        _join(f"{_plain(r['type'], 20)} {_plain(r['value'], 60)}", _plain(r.get("note"), 80),
              "" if r.get("enabled", True) else "switched off") for r in held.rules], query, 40)


# ---- messages

def _mesh(ctx):
    engine = getattr(getattr(ctx.win, "mesh_hub", None), "engine", None)
    return engine.snapshot() if engine is not None else None


def _heard(stamp):
    return f"heard {_ago(time.time() - stamp)}" if _number(stamp) and stamp > 0 else ""


@source("mesh_messages", "Mesh messages", "The latest mesh texts, sent and received.", "Messages",
        "message|messages|mesh|text|texts|said|chat|lora|meshtastic|reply", sensitive=True, positions=True, untrusted=True)
def _mesh_messages(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    held = _mesh(ctx)
    if held is None:
        return "The mesh is not connected."
    rows = [r for r in held.get("chat") or () if isinstance(r, dict) and r.get("kind") in ("text", "checkin")][::-1]
    out = 0 if _may(ctx, "check_ins") else sum(r["kind"] == "checkin" for r in rows)
    rows = [r for r in rows if r["kind"] == "text" or not out]
    left = _left_out(out, "check-in was", "check-ins were")
    if not rows:
        return "No mesh messages held." + left
    return _listed(f"{_count(len(rows), 'mesh message')}, newest first.{left}" if left else
                   f"{_count(len(rows), 'mesh message')}, newest first:", [
        f"{_plain(r.get('time'), 12)} {'Me' if r.get('sent') else _plain(r.get('from'), 40) or 'Unknown'} "
        f"(channel {r.get('channel', 0)}): {_plain(r.get('summary'), 240)}" for r in rows], query, 30)


@source("mesh_nodes", "Mesh nodes", "The mesh radios known, when each was heard and where it says it is.", "Messages",
        "mesh|node|nodes|meshtastic|lora|nearby|who is around|signal", sensitive=True, positions=True, untrusted=True)
def _mesh_nodes(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    held = _mesh(ctx)
    nodes = {k: v for k, v in ((held or {}).get("node_info") or {}).items() if isinstance(v, dict)}
    if not nodes:
        return "The mesh is not connected." if held is None else "No mesh nodes known."
    lines = []
    for key, info in sorted(nodes.items(), key=lambda kv: -(kv[1].get("lastHeard") or 0)):
        user, place = info.get("user") or {}, info.get("position") or {}
        charge = (info.get("deviceMetrics") or {}).get("batteryLevel")
        lines.append(_join(_plain(user.get("longName") or user.get("shortName") or key, 40), _heard(info.get("lastHeard")),
                           f"SNR {info['snr']:g}" if _number(info.get("snr")) else "",
                           "" if not _number(charge) else "plugged in" if charge > 100 else f"battery {charge:g}%",
                           _where(place.get("latitude"), place.get("longitude"))))
    return _listed(f"{_count(len(nodes), 'mesh node')}, latest heard first:", lines, query, 30)


@source("check_ins", "Mesh check-ins", "The latest check-ins, with the place and the note each gave.", "Messages",
        "check in|check-in|check ins|check-ins|checkin|checked in|safe|arrived", sensitive=True, positions=True, untrusted=True)
def _check_ins(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    held = _mesh(ctx)
    if held is None:
        return "The mesh is not connected."
    rows = [r for r in held.get("recent_checkins") or () if isinstance(r, dict)][::-1]
    if not rows:
        return "No check-ins held."
    return _listed(f"{_count(len(rows), 'check-in')}, newest first:", [
        f"{_plain(r.get('time'), 12)} " + _join("Me" if r.get("sent") else _plain(r.get("from"), 40) or "Unknown",
                                                _where(r.get("lat"), r.get("lon")), _plain(r.get("note"), 200)) for r in rows], query)


@source("comms_plan", "Comms plan", "How your group makes contact: the PACE plan, check-in times, contacts and repeaters.",
        "Messages", "comms plan|plan|contact|contacts|repeater|repeaters|pace|check-in|check in|call sign|callsign|phone|"
        "emergency|meet|meeting|reach", sensitive=True, positions=True)
def _comms_plan(ctx, query=""):
    from . import comms_plan
    held = comms_plan.load()
    plan, now = held.plan, time.localtime()
    lines = [f"{title}: " + _join(_plain(plan["pace"][key]["method"], 200), _plain(plan["pace"][key]["details"], 200))
             for key, title in comms_plan.PACE if any(plan["pace"][key].values())]
    lines += ["Check-in " + _join(r["time"], r["who"], r["how"], r["note"]) for r in plan["checkins"]]
    lines += ["Contact " + _join(r["name"], r["callsign"], r["reach"], r["note"]) for r in plan["contacts"]]
    lines += ["Repeater " + _join(r["name"], f"output {r['output']} MHz", f"input {r['input']} MHz" if r["input"] else "",
                                  f"tone {r['tone']}" if r["tone"] else "", r["note"]) for r in plan["repeaters"]]
    if not lines:
        return _plain(held.note, 300) or "The comms plan is empty."
    head = comms_plan.next_checkin_text(plan, now.tm_hour * 60 + now.tm_min)
    return _listed(_plain(head, 300), [_plain(line, 600) for line in lines], query, 100)


# The sources each kind of notice (ops_gui.notify) repeats something from. A kind that is not here is not passed on to an
# asker, so that a new one is never let out by being forgotten. "crashes", "devices" and the like only say what the app did.
NOTICE_FROM = {
    "nodes": ("mesh_nodes",), "gps": ("gps",), "gnss": ("gps",), "rails": ("battery",), "warnings": ("battery",), "sense": ("wifi",),
    "survey": ("wifi",), "netsec": ("wifi",), "netnew": ("wifi",), "btplaces": ("bluetooth",), "bttrackers": ("bluetooth",),
    "watch": ("watch_list", "decoders"), "flock": ("flock",), "same": ("alerts",), "alerts": ("alerts",), "epirb": ("alerts",),
    "capture": ("recordings",), "crashes": ("crashes",), "radio": ("radios",), "updates": (), "steamlink": (), "devices": (),
    "test": (), "kit test": ()}


def _notice_from(entry):
    """The sources one notice came from, or None when that is not known."""
    kind = entry.get("source")
    if kind == "mesh":                                   # notify.mesh_events marks a check-in "good" and a message "info"
        return ("check_ins",) if entry.get("level") == "good" else ("mesh_messages",)
    return NOTICE_FROM.get(kind)


@source("notifications", "Notifications", "The notices the app has shown, newest first.", "Messages",
        "notification|notifications|notice|notices|told|missed|alert", sensitive=True, positions=True, untrusted=True)
def _notifications(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    from ops_gui import notify_history
    rows = list(getattr(getattr(ctx.win, "notifier", None), "history", None) or ())[::-1]
    if not rows:
        return "No notifications yet."
    from_ = [_notice_from(r) for r in rows]
    kept = [r for r, keys in zip(rows, from_) if not getattr(ctx, "who", "") or (keys is not None and all(_may(ctx, k) for k in keys))]
    left = _left_out(len(rows) - len(kept), "notification was", "notifications were")
    if not kept:
        return "No notifications to show." + left
    return _listed(f"{_count(len(kept), 'notification')}, newest first{'.' + left if left else ':'}",
                   [_plain(notify_history.row_text(r), 240) for r in kept], query)


# ---- knowledge

@source("encyclopedia", "Encyclopedia", "Your own store of articles and answers, and any Kiwix books.", "Knowledge",
        "encyclopedia|encyclopaedia|wiki|wikipedia|kiwix|article|history|what is|who is|who was|explain|about",
        positions=True, untrusted=True)
def _encyclopedia(ctx, query=""):
    try:
        from ops_agent import encyclopedia
    except ImportError:
        return "The encyclopedia is not set up yet."
    return encyclopedia.search(query, most=5, seen_in_together=_may(ctx, "together_place"),
                               vague=coarse if _VAGUE.get() else None) or "Nothing about that in the encyclopedia."


@source("library", "Library", "The titles of the books and documents on the device, not what is in them.", "Knowledge",
        "book|books|library|pdf|epub|document|documents|manual|read|reading", sensitive=True, untrusted=True)
def _library(ctx, query=""):
    from . import library
    held = library.Store().read()
    books, cut = library.scan(held["folders"] or library.known_folders())
    if not books:
        return "No books or documents found."
    return _listed(f"{_count(len(books), 'title')}{' (there are more)' if cut else ''}. "
                   f"Last read: {_plain(library.last_open(held['positions'])[1])}.",
                   [f"{_plain(b.title, 100)} ({library.KIND_NAMES[b.kind]})" for b in books], query, 40)


@source("recordings", "Recordings", "The sound and raw radio recordings: when, where on the dial and how long.", "Knowledge",
        "recording|recordings|recorded|audio|iq|wav")
def _recordings(ctx, query=""):
    from . import recorder
    rows = recorder.list_recordings()
    if not rows:
        return "No recordings saved yet."
    return _listed(f"{_count(len(rows), 'recording')}, newest first:", [
        _join(_moment(r["mtime"]), "sound" if r["kind"] == "audio" else "raw radio",
              f"{r['frequency_hz'] / 1e6:g} MHz" if r["frequency_hz"] else "",
              f"{r['seconds']:.0f} seconds" if _number(r["seconds"]) else "", f"{r['size'] / 1e6:.1f} MB") for r in rows], query)


@source("transcripts", "Transcripts", "What was said in the recordings that have been written out.", "Knowledge",
        "transcript|transcripts|said|spoken|speech|recording|recordings|heard say", sensitive=True, positions=True, untrusted=True)
def _transcripts(ctx, query=""):
    from . import recorder, transcribe
    paths = [r["path"] for r in recorder.list_recordings() if r["kind"] == "audio" and transcribe.has_transcript(r["path"])]
    if not paths:
        return "No recordings have been written out yet."
    for words in dict.fromkeys([str(query or "").strip(), *sorted(_terms(query), key=len, reverse=True)[:3]]):
        hits = transcribe.search(words, None, paths) if words else []
        if _VAGUE.get():                                 # a line found only by the digits of a position in it is not found
            hits = [(p, start, text) for p, start, text in hits if words.casefold() in coarse(text).casefold()]
        if hits:
            return _listed(f"{_count(len(hits), 'line')} with \"{_plain(words, 60)}\":", [
                f"{os.path.basename(p)} at {start:.0f} s: {_plain(text, 200)}" for p, start, text in hits])
    return _listed(f"{_count(len(paths), 'transcript')}, newest first:", [
        f"{os.path.basename(p)}: {_plain(' '.join(t for _a, _b, t in transcribe.read_transcript(p)), 300)}" for p in paths[:10]])


@source("notes", "Notes", "The notes you have written on the Files page.", "Knowledge",
        "note|notes|wrote|written|jotted|remember", sensitive=True, positions=True)
def _notes(ctx, query=""):
    from . import files_store
    folder = files_store.default_roots()["notes"][0]
    try:
        paths = [e.path for e in os.scandir(folder) if e.is_file(follow_symlinks=False)
                 and e.name.lower().endswith((".txt", ".md")) and e.stat().st_size < 1024 * 1024]
    except FileNotFoundError:
        paths = []
    if not paths:
        return "No notes written yet."
    paths.sort(key=os.path.getmtime, reverse=True)
    return _listed(f"{_count(len(paths), 'note')}, newest first:", [
        f"{os.path.basename(p)}: {_plain(' '.join(_tail(p)), 800)}" for p in paths[:50]], query, 10)


# ---- logs

@source("field_logs", "Field logs", "What the field logs hold: days, GPS fixes and the latest events.", "Logs",
        "field log|field logs|log|logs|logged|gps fix")
def _field_logs(ctx, query=""):
    from ops_gui import fieldlog
    paths = fieldlog.files()
    if not paths:
        return "No field logs saved yet."
    rows = _json_rows(_tail(paths[-1]))
    fixes = [r for r in rows if r.get("k") == "gps"]
    events = [r for r in rows if r.get("k") not in ("gps", "state", "activity", "kernel")][::-1]
    return _listed(f"{_count(len(paths), 'field log')}, {os.path.basename(paths[0])} to {os.path.basename(paths[-1])}. In the "
                   f"newest part of the last: {sum(r.get('mode') in (2, 3) for r in fixes)} of {len(fixes)} GPS readings had a fix.",
                   [f"{_moment(r.get('ts'))}: {_plain(r.get('k'), 40).replace('_', ' ')}" for r in events], "", 10)


@source("sessions", "Everything sessions", "The recorded sessions of all the radios together, summed up.", "Logs",
        "session|sessions|everything|together changed|events", sensitive=True, untrusted=True)
def _sessions(ctx, query=""):
    from ops_gui import everything
    paths = sorted(glob.glob(os.path.join(glob.escape(everything.session_dir()), "session-*.jsonl")))
    if not paths:
        return "No sessions recorded yet."
    held = everything.load(paths[-1])
    lines = everything.summary_lines(everything.summarise(held), held.events)
    return _listed(f"{_count(len(paths), 'session')}. The newest:", [_plain(line, 200) for line in lines], "", 45)


@source("app_log", "App log", "The end of the app's own log, with names and addresses taken out.", "Logs",
        "app log|error|errors|problem|went wrong|log", sensitive=True, positions=True, untrusted=True)
def _app_log(ctx, query=""):
    from ops_gui import reports
    rows = [_plain(line, 240) for line in reports.redact(reports.tail_log(60)).splitlines() if line.strip()][::-1]
    return _listed("Newest first:", rows, query, 40) if rows else "The app log is empty."


@source("activity", "Recent activity", "What the app has done since it started.", "Logs",
        "activity|just done|happened|did you|history", sensitive=True, untrusted=True)
def _activity(ctx, query=""):
    if ctx.win is None:
        return NO_APP
    log = getattr(ctx.win, "activity", None)
    rows = log.lines(100)[::-1] if log is not None else []
    return _listed("Newest first:", [_plain(r, 200) for r in rows], query) if rows else "Nothing done yet."


@source("crashes", "Crash reports", "How many crashes are saved, and the newest one's title.", "Logs",
        "crash|crashes|crashed|froze|stopped working")
def _crashes(ctx, query=""):
    from ops_gui import reports
    names = reports.pending_crashes()
    if not names:
        return "No crashes saved."
    latest = reports.latest_crash()
    title = f" The newest: {_plain(reports.redact(reports.crash_title(latest[1])))}." if latest else ""
    return f"{_count(len(names), 'crash', 'crashes')} saved.{title}"


@source("tool_log", "Tool log", "Which of the app's tools the assistants have used, and when.", "Logs",
        "tool|tools|used|assistant|asked for")
def _tool_log(ctx, query=""):
    from . import toolbox
    rows = _tail(toolbox.log_path())[::-1]
    return _listed("Tools used, newest first:", [_plain(r, 100) for r in rows], query) if rows else "No tools used yet."


@source("transmit_log", "Transmit log", "What this device has sent on the air.", "Logs",
        "transmit|transmitted|transmission|sent|tx|audit", sensitive=True)
def _transmit_log(ctx, query=""):
    from . import txguard
    rows = txguard.audit_tail(50)[::-1]
    if not rows:
        return "Nothing in the transmit log."
    return _listed("Transmissions, newest first:", [
        _join(_moment(r.get("t")), _plain(r.get("kind"), 30), f"{r['mhz']:g} MHz" if _number(r.get("mhz")) else "",
              f"{r['secs']:g} s" if _number(r.get("secs")) else "", f"to {_plain(r['target'], 30)}" if r.get("target") else "",
              f"as {_plain(r['callsign'], 12)}" if r.get("callsign") else "", _plain(r.get("detail"), 80)) for r in rows], query)


@source("network_scans", "Network scans", "The devices found on your network in the last scan, and what to check.", "Logs",
        "network scan|scan|scanned|lan|router|port|ports|nmap|on my network", sensitive=True, untrusted=True)
def _network_scans(ctx, query=""):
    from . import netscan
    paths = sorted(glob.glob(os.path.join(glob.escape(netscan.STATE_DIR), "*.xml")))
    found = netscan.profiles(paths) if paths else []
    if not found:
        return "No network scan saved yet."
    flags = [_plain(f["what"], 200) for f in netscan.findings(found)]
    rows = [_join(_plain(p.get("ip"), 45), _plain(p.get("guess") or p.get("maker"), 60),
                  _count(len(p["ports"]), "open port") if p.get("ports") else "") for p in found]
    return _listed(f"{_count(len(found), 'device')} in the scan of {_moment(max(map(os.path.getmtime, paths)))}, "
                   f"{_count(len(flags), 'thing')} to check:", [f"Check {f}" for f in flags] + rows, query, 40)


@source("room_checks", "Room checks", "When and where you looked for hidden transmitters.", "Logs",
        "room check|room|sweep|bug|hidden", sensitive=True)
def _room_checks(ctx, query=""):
    from ops_gui import room_sweep_page
    rows = room_sweep_page.load_looks()[::-1]
    return _listed(f"{_count(len(rows), 'look')} saved, newest first:", [
        f"{_moment(r['t'])}: {_plain(r['where'], 60)}, {_count(len(r['bands']), 'band')}" for r in rows], query) if rows else \
        "No room checks saved yet."


@source("ghost_hunts", "Ghost hunts", "The saved Ghost hunt sessions. For fun, and evidence of nothing.", "Logs",
        "ghost|ghosts|haunted|spooky")
def _ghost_hunts(ctx, query=""):
    from ops_gui import ghost
    folder = ghost.sessions_folder()
    names = ghost.list_sessions(folder)
    if not names:
        return "No Ghost hunt sessions saved yet."
    lines = []
    for name in names[:NEWEST_FILES]:
        with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
            try:
                head, records, _skipped = ghost.load_session(f.read(MOST_BYTES))
            except ValueError:
                lines.append(f"{name}: cannot be read")
                continue
        length = records[-1]["elapsed"] if records else 0
        lines.append(f"{_moment(head.get('started'))}: {length / 60:.0f} minutes, {_count(len(records), 'reading')}")
    return _listed(f"{_count(len(names), 'Ghost hunt session')}, for fun only:", lines)


@source("antenna_tests", "Antenna tests", "The antennas you have measured, and how strong stations were on each.", "Logs",
        "antenna|antennas|aerial|signal strength|best antenna")
def _antenna_tests(ctx, query=""):
    from ops_gui import antenna_ab
    held = antenna_ab.load_all(antenna_ab.data_path())
    if not held:
        return "No antenna tests saved yet."
    lines = []
    for r in sorted(held.values(), key=lambda r: str(r.get("saved")), reverse=True):
        best = max(r["stations"], key=antenna_ab._level)
        lines.append(f"{_plain(r['name'], 40)} ({_plain(r.get('saved'), 20)}): {_count(len(r['stations']), 'station')}, "
                     f"strongest {best['mhz']:g} MHz at {antenna_ab._level(best):.1f} dB")
    return _listed(f"{_count(len(held), 'antenna')} measured:", lines, query)


SOURCES = {s.key: s for s in sorted(SOURCES.values(), key=lambda s: GROUPS.index(s.group))}


# ---- the switches

def default(source, who):
    """How a switch starts: on for the model on this device where the source is harmless, off everywhere else."""
    return who == LOCAL and not source.sensitive


def switches(settings):
    """{key: {"local": bool, "outside": bool}} for every source. Anything saved that is not a plain yes or no is
    ignored."""
    held = settings.get(SETTING) if isinstance(settings, dict) else None
    held = held if isinstance(held, dict) else {}
    out = {}
    for key, src in SOURCES.items():
        row = held.get(key) if isinstance(held.get(key), dict) else {}
        out[key] = {who: row[who] if type(row.get(who)) is bool else default(src, who) for who in WHO}
    return out


def allowed(settings, key, who):
    return key in SOURCES and who in WHO and switches(settings)[key][who]


def switched(settings, key, who, on):
    """A new value for settings[SETTING] with one switch moved. The caller saves it. An unknown source or asker
    changes nothing."""
    held = settings.get(SETTING) if isinstance(settings, dict) else None
    new = {k: dict(v) for k, v in held.items() if isinstance(v, dict)} if isinstance(held, dict) else {}
    if key in SOURCES and who in WHO:
        new[key] = dict(switches(settings)[key], **{who: bool(on)})
    return new


def listing(settings):
    """Every source with both switches, one a line, for an assistant to read."""
    exact = isinstance(settings, dict) and settings.get(EXACT) is True
    lines = [f"Data sources. {WHO_NAME[OUTSIDE]} get {'exact positions' if exact else 'the nearest town, not exact positions'}.",
             f"{EXACT_KEY}: Exact positions. {WHO_NAME[OUTSIDE]} {'on' if exact else 'off'}. {WHO_NAME[LOCAL]} has no switch for it."]
    for key, on in switches(settings).items():
        src = SOURCES[key]
        lines.append(f"{key}: {src.title}. {WHO_NAME[LOCAL]} {'on' if on[LOCAL] else 'off'}, {WHO_NAME[OUTSIDE]} "
                     f"{'on' if on[OUTSIDE] else 'off'}.{' Sensitive.' if src.sensitive else ''} {src.about}")
    return "\n".join(lines)


# What a source passes on from others, each under its own switch.
LEANS_ON = {"encyclopedia": ("together_place",), "mesh_messages": ("check_ins",),
            "notifications": tuple(dict.fromkeys(["mesh_messages", "check_ins", *(k for keys in NOTICE_FROM.values() for k in keys)]))}


def taken_back(before, now, key, who):
    """Whether a switch that a reading was made under has been switched off since. A one-use yes has no switch to go."""
    exact = who == OUTSIDE and before.get(EXACT) is True and now.get(EXACT) is not True
    return exact or any(allowed(before, k, who) and not allowed(now, k, who) for k in (key, *LEANS_ON.get(key, ())))


_GRANTS, _GRANT_LOCK = {}, threading.Lock()
_NO = set()                                  # (source key, asker) refused on the screen, until the app is started again


def say_no(key, who):
    """Remember a no, so that the same thing is not asked with every question."""
    _NO.add((key, who))


def said_no(key, who):
    return (key, who) in _NO


def once(key, who):
    """Keep a yes from the prompt that is good for one reading, within a few minutes."""
    if key in SOURCES and who in WHO:
        with _GRANT_LOCK:
            _GRANTS[key, who] = time.monotonic()


def spend(key, who):
    """Use up a one-use yes. True when there was one."""
    with _GRANT_LOCK:
        given = _GRANTS.pop((key, who), None)
    return given is not None and time.monotonic() - given <= GRANT_S


# ---- positions, for an assistant that sends what it reads off the device

# Positions with no decimal degrees, tried first. Degrees and minutes run together (APRS, NMEA, aviation), then a
# compressed or Mic-E position in a raw APRS packet, whose letters stand for the digits.
_JOINED = re.compile(r"(?<![\d.])(\d{2})(\d{2})(\d{2})?(\.[\d ]{0,6})?\s*,?\s*([NS])(?:[,;/\\\s]{0,3}|[A-Z0-9])"
                     r"(\d{3})(\d{2})(\d{2})?(\.[\d ]{0,6})?\s*,?\s*([EW])(?![a-z])")
_JOINED_LONE = re.compile(r"(?<![\d.])\d{4,5}\.\d{1,6}\s*,?\s*[NSEW]\b")
_PACKED = re.compile(r"(\b[A-Z0-9]{1,6}(?:-\d{1,2})?>)([A-Z0-9]{1,6})((?:-\d{1,2})?(?:,[A-Z0-9*-]+)*:)"
                     r"(?:([`'])[^\n]{8}|([!=]|[/@]\d{6}[zh/])[/\\A-Za-j][!-{]{8}[ -{][!-~]{2})")
_FIRST = re.compile(r"\b([NS])\s?(\d{1,2}(?:\.\d+)?)\s*(?:[\u00b0\u00ba]|deg)?\s*(?:(\d{1,2}(?:\.\d+)?)\s*['\u2032\u2019m]?\s*)?"
                    r"(?:(\d{1,2}(?:\.\d+)?)\s*[\"\u2033\u201ds]?\s*)?[,;/\s]*"
                    r"\b([EW])\s?(\d{1,3}(?:\.\d+)?)\s*(?:[\u00b0\u00ba]|deg)?\s*(?:(\d{1,2}(?:\.\d+)?)\s*['\u2032\u2019m]?\s*)?"
                    r"(?:(\d{1,2}(?:\.\d+)?)\s*[\"\u2033\u201ds]?)?(?![\d.])")
_SIGNED = re.compile(r"(?<![\w.])([-+]\d{2}\.\d{2,})([-+]\d{3}\.\d{2,})/?")                        # ISO 6709
_COMMAS = re.compile(r"(?<![\w.,])([-+]?\d{1,2}),(\d{4,})\s*[;/\s]\s*([-+]?\d{1,3}),(\d{4,})(?![\d,])")     # 53,38123 -1,47012
_WHOLE = re.compile(r"(\b(?:lat(?:itude)?|lon(?:gitude)?|lng)_?(?:i|e7|e6)?[\"']?\s*[:=]\s*)-?\d{6,10}\b", re.I)
_LONE_ARC = re.compile(r"(?<![\d.])(\d{1,3})\s*[\u00b0\u00ba]\s*\d{1,2}(?:\.\d+)?\s*['\u2032\u2019]?\s*"
                       r"(?:\d{1,2}(?:\.\d+)?\s*(?:[\"\u2033\u201d]|'')?)?\s*([NSEW])\b")
_LONE_SIDE = re.compile(r"(?<![\w.])(\d{1,3}\.\d{2,})\s*\u00b0?\s*([NSEW])\b")

_VALUE = r"[-+\u2212]?\d{1,3}(?:\.\d+)?(?!\d)"
_PAIR = re.compile(
    r"(?<![\w.])(?P<la>[\"']?lat(?:itude)?[\"']?\s*[:=]?\s*)?(?P<lat>" + _VALUE + r")\s*\u00b0?\s*(?P<ns>[NS]\b)?"
    r"(?P<sep>\s*(?:[,;/|&]|%2C)\s*|\s+|\+(?=[-\d]))"
    r"(?P<lo>[\"']?(?:lon(?:gitude)?|lng)[\"']?\s*[:=]?\s*)?(?P<lon>" + _VALUE + r")(?:\s*\u00b0?\s*(?P<ew>[EW])\b)?(?!\.\d)", re.I)
_DEGREES = (r"(\d{1,3})\s*(?:deg(?:rees)?|[\u00b0\u00ba:\sd*-])\s*(\d{1,2}(?:\.\d+)?)\s*(?:['\u2032\u2019:m-]|\s)?\s*"
            r"(?:(\d{1,2}(?:\.\d+)?)\s*(?:[\"\u2033\u201ds]|'')?)?\s*")
_MINUTES = re.compile(r"(?<![\w.])" + _DEGREES + r"([NS])\b[,;\s]*" + _DEGREES + r"([EW])\b", re.I)
_LONE = re.compile(r"(\b(?:lat(?:itude)?|lon(?:gitude)?|lng)[\"']?\s*[:=]?\s*)([-+]?\d{1,3}\.\d{2,})", re.I)
# IO93gi as it is usually written. In any other case of letters only a longer one, or one that is called a locator.
_LOCATOR = re.compile(r"\b([A-R]{2})(\d{2})([a-x]{2})\b"
                      r"|(?<![!\w])([A-Ra-r]{2})(\d{2})([A-Xa-x]{2})\d{2}(?:[A-Xa-x]{2}(?:\d{2})?)?\b"
                      r"|(?<=\bgrid )([A-Ra-r]{2})(\d{2})([A-Xa-x]{2})\b|(?<=\blocator )([A-Ra-r]{2})(\d{2})([A-Xa-x]{2})\b")
_GRID = re.compile(r"\b(?:[HNOST][A-HJ-Z]|\d{1,2}[C-X]\s?[A-Z]{2})\s?(?:\d{3}\s?\d{3}|\d{4}\s?\d{4}|\d{5}\s?\d{5})\b"
                   r"|\b[hnost][a-hj-z]\d{6}(?:\d{2}){0,2}\b|\b\d{1,2}\s?[C-X]\s+\d{6}(?:\.\d+)?\s?m?E?[,\s]+\d{7}(?:\.\d+)?\s?m?N?\b"
                   r"|\b[Gg]eohash\W{1,3}\w{5,12}\b"
                   r"|///\w+\.\w+\.\w+|\b[23456789CFGHJMPQRVWX]{4,8}\+[23456789CFGHJMPQRVWX]{2,3}\b")
_SAID_WHERE = re.compile(r"\b(?:at|pos|position|loc|location)\W{0,3}$", re.I)
_PLACES, _PLACES_LOCK = [], threading.Lock()


def _towns():
    """The list of towns, read once."""
    with _PLACES_LOCK:
        if not _PLACES:
            from .together_places import Places
            places = Places()
            places.load()
            _PLACES.append(places)
        return _PLACES[0]


def near(lat, lon):
    """A position as the nearest town, or to one decimal place where there is no town."""
    try:
        town = _towns().nearest(float(lat), float(lon))
    except Exception:  # noqa: BLE001 - a damaged list must not let the exact position through
        town = None
    if town and town["distance"] <= TOWN_M:
        return f"near {town['name']}"
    return f"about {lat:.1f}, {lon:.1f}"


def _pair(m):
    """(lat, lon) when two numbers side by side are a position worth hiding, or None."""
    if m["lo"] and not m["la"]:
        return None                                      # the first number is something else
    lat, lon = (float(m[k].replace("\u2212", "-")) for k in ("lat", "lon"))
    said = _SAID_WHERE.search(m.string[max(0, m.start() - 14):m.start()])
    marked = said or m["la"] or m["ns"] or m["ew"] or m["lon"][0] in "-+\u2212" or m["lat"][0] in "-+\u2212"
    if abs(lat) > 90 or abs(lon) > 180 or max(_fine(m)) < (2 if marked else 3 if m["sep"].strip() else 4):
        return None
    return (-abs(lat) if (m["ns"] or "").upper() == "S" else lat, -abs(lon) if (m["ew"] or "").upper() == "W" else lon)


def _fine(m):
    """How many decimal places each number of a pair has."""
    return [len(m[k].partition(".")[2]) for k in ("lat", "lon")]


def _pairs(text):
    """The text with its decimal positions made vague. Every number is tried as the first of a pair, so a reading
    just before a position ("SNR 6.5, 53.38123, -1.47012") cannot take half of it."""
    out, at, m = [], 0, _PAIR.search(text)
    while m:
        place = _pair(m)
        later = _PAIR.match(text, m.end("sep"))
        if place and later and _pair(later) and min(_fine(later)) > min(_fine(m)):
            place = None
        if place:
            out += [text[at:m.start()], near(*place)]
            at = m.end()
        m = _PAIR.search(text, m.end() if place else m.end("lat"))
    return "".join(out) + text[at:]


def coarse(text):
    """The text with every position in it made vague."""
    def minutes(m):
        lat, lon = (float(m[i]) + float(m[i + 1]) / 60 + float(m[i + 2] or 0) / 3600 for i in (1, 5))
        if lat > 90 or lon > 180:
            return m[0]
        return near(-lat if m[4].upper() == "S" else lat, -lon if m[8].upper() == "W" else lon)

    def locator(m):
        big, ones, small = (part.upper() for part in m.groups() if part)
        lon = (ord(big[0]) - 65) * 20 - 180 + int(ones[0]) * 2 + (ord(small[0]) - 65 + 0.5) / 12
        lat = (ord(big[1]) - 65) * 10 - 90 + int(ones[1]) + (ord(small[1]) - 65 + 0.5) / 24
        return near(lat, lon)

    def joined(m):
        def side(at):
            """Whole degrees, then minutes, then seconds, where the decimals belong to the last of them."""
            deg, mins, secs, rest = m[at], m[at + 1], m[at + 2], (m[at + 3] or "").replace(" ", "")
            low = float((secs or mins) + rest)
            return float(deg) + (float(mins) / 60 + low / 3600 if secs else low / 60)
        lat, lon = side(1), side(6)
        if lat > 90 or lon > 180:
            return m[0]
        return near(-lat if m[5] == "S" else lat, -lon if m[10] == "W" else lon)

    def first(m):
        if not (m[3] or m[7]) and not ("." in m[2] and "." in m[6]):
            return m[0]                                  # N1 E2 is not a position
        lat, lon = (float(m[i]) + float(m[i + 1] or 0) / 60 + float(m[i + 2] or 0) / 3600 for i in (2, 6))
        if lat > 90 or lon > 180:
            return m[0]
        return near(-lat if m[1] == "S" else lat, -lon if m[5] == "W" else lon)

    def packed(m):
        # Mic-E keeps the latitude where the destination goes, so that goes too.
        return f"{m[1]}{'(left out)' if m[4] else m[2]}{m[3]}{m[4] or m[5]}(position left out)"

    text = _PACKED.sub(packed, text)
    text = _JOINED.sub(joined, text)
    text = _JOINED_LONE.sub("(position left out)", text)
    text = _FIRST.sub(first, text)
    text = _MINUTES.sub(minutes, text)
    text = _SIGNED.sub(lambda m: near(float(m[1]), float(m[2])), text)
    text = _COMMAS.sub(lambda m: near(*(float(f"{m[i]}.{m[i + 1]}") for i in (1, 3)))
                       if abs(int(m[1])) <= 90 and abs(int(m[3])) <= 180 else m[0], text)
    text = _WHOLE.sub(r"\1(left out)", text)
    text = _pairs(text)
    text = _LONE_ARC.sub(lambda m: f"about {m[1]} degrees {m[2]}", text)
    text = _LONE_SIDE.sub(lambda m: f"{float(m[1]):.1f} {m[2]}", text)
    text = _LONE.sub(lambda m: f"{m[1]}{float(m[2]):.1f}", text)
    text = _LOCATOR.sub(locator, text)
    return _GRID.sub("(grid reference left out)", text)


# ---- asking

def _capped(text, longest):
    """The text cut at the end of a line or a word."""
    if len(text) <= longest:
        return text
    cut = text[:longest - 4]
    at = max(cut.rfind("\n"), cut.rfind(" "))
    return (cut[:at] if at > longest // 2 else cut).rstrip() + " ..."


def gather(ctx, settings, key, who, query=""):
    """(ok, text) from one source for one asker. The text says why when it is refused or could not be read."""
    src = SOURCES.get(key)
    if src is None or who not in WHO:
        return False, f"There is no data source called {_plain(key, 40)}."
    if not allowed(settings, key, who) and not spend(key, who):
        return False, (f"{src.title} is switched off for {WHO_NAME[who]}. The {WHO_NAME[who]} switch for {src.title} "
                       "is in the data sources list.")
    vague = who == OUTSIDE and not (isinstance(settings, dict) and settings.get(EXACT) is True)
    was = _VAGUE.set(vague)
    try:
        asked = Ctx(getattr(ctx, "win", None), settings if isinstance(settings, dict) else {}, who)
        text = str(src.read(asked, query or "") or NOTHING).strip()
        if vague:
            text = coarse(text)                          # the text of others, and anything a reader missed
    except Exception:  # noqa: BLE001 - one bad file or closed page must not end the answer
        return False, f"{src.title} could not be read just now."
    finally:
        _VAGUE.reset(was)
    return True, _capped(text, LONGEST[who])


def _fitting(question):
    """The keys of the sources that fit a question, switched on or not, best first."""
    words = " ".join(re.findall(r"[a-z0-9]+", str(question or "").casefold()))
    text = f" {words} "
    scored = []
    for at, src in enumerate(SOURCES.values()):
        score = 0
        for word in src.words:
            plain = " ".join(re.findall(r"[a-z0-9]+", word))
            if f" {plain} " in text:
                score += 1 + 2 * plain.count(" ")        # a phrase says more than a word
        if score:
            scored.append((-score, at, src.key))
    return [key for _score, _at, key in sorted(scored)]


def relevant(question, settings, who=LOCAL, most=3):
    """The keys of the switched-on sources that fit a question, best first."""
    on = switches(settings)
    return [key for key in _fitting(question) if on[key].get(who)][:max(0, most)]


def wanted(question, settings, who=LOCAL, most=3):
    """As relevant, with the switched-off ones after those that are on."""
    on = switches(settings)
    return sorted(_fitting(question), key=lambda key: not on[key].get(who))[:max(0, most)]
