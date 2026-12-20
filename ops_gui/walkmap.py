"""
The map of a walk: where the uConsole went during an Everything session, and what it heard on the way.

The line is the uConsole's own track, from the session's GPS readings. Each mark comes from a wardrive or Bluetooth
log saved while the session ran, and sits where the uConsole was when it heard that network or address strongest.
It is NOT where the network or device is: one radio with one aerial cannot tell which way a signal came from or how
far away it started, so this never says so and never guesses. The time kept with a mark is when it was first heard.

The drawing uses saved tiles only, with a plain background outside coverage. No walk coordinates leave the kit.
The exports (GPX and GeoJSON) are private files beside the session, removed with it.

Everything above build_view is pure, so it can be tested without a window, a receiver or a radio.
"""
import bisect
import calendar
import csv
import json
import math
import os
import re
import time
from xml.sax.saxutils import escape

from ops_agent import tiles
from . import gps_track

KINDS = {"wifi": "Wi-Fi", "bt": "Bluetooth", "mesh": "Mesh node"}
MESH_MOST = 32
MESH_MEANING = "Position reported by the mesh node itself"
WHAT = {"wifi": "Wi-Fi network", "bt": "Bluetooth address"}
MEANING = "where the uConsole was when it heard this strongest, not where the device is"
EXPORTS = ("gpx", "geojson")
LOG_NAME = re.compile(r"^(wardrive|bluetooth)-(\d{8}-\d{6})(?:-\d+)?\.wigle\.csv$")
MAX_LOG_BYTES = 8 * 1024 * 1024      # a saved log is a few hundred bytes a network; more than this is not one of ours
MAX_HEARD = 5000                     # marks drawn and exported at most (the strongest are kept)
MIN_PER_PX = 0.1                     # metres a pixel at the closest: GPS wander is not blown up to fill the screen
REACH = 16                           # how near a tap has to be to a mark, in pixels (a finger, not a mouse)
TRACK_REACH = 48                     # and to the track
TOGETHER_PX = 6                      # marks this close on screen are read out together
CLUSTER_INLINE = 5                   # how many a tap lists in place before it opens the full scrollable list
GAP_S = 12.5                         # a step to the next fix longer than this (two and a half readings) is a dropout, not a move
NO_FIX = "No GPS fix during this session, so there is no track to draw and nothing can be placed on a map."
_BAD_XML = re.compile("[^\x09\x0a\x0d\x20-퟿-�\U00010000-\U0010ffff]")


def _number(v):
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:
        return False


def _place(lat, lon):
    return _number(lat) and _number(lon) and -90 <= lat <= 90 and -180 <= lon <= 180


# ---- the uConsole's own track

def track_of(samples):
    """The readings that had a fix, as track points ({'lat', 'lon', 't', 'alt'}), oldest first. A reading that is
    damaged or has no position is left out rather than guessed at."""
    out = []
    for s in samples or ():
        if (not isinstance(s, dict) or not _number(s.get("ts"))
                or not 0 <= s["ts"] < 253402300800 or not _place(s.get("lat"), s.get("lon"))):
            continue
        gps = s.get("gps") if isinstance(s.get("gps"), dict) else {}
        # gpsd can retain an earlier altitude after dropping to a 2D fix.
        # Older logs without a mode still carry their recorded heights.
        alt = gps.get("alt") if gps.get("mode", 3) == 3 else None
        point = {"lat": s["lat"], "lon": s["lon"], "t": s["ts"], "alt": alt if _number(alt) else None}
        rf = s.get("sdr")
        if isinstance(rf, dict):
            metrics = {}
            if _number(rf.get("noise_db")):
                metrics["noise_db"] = rf["noise_db"]
            if type(rf.get("stations")) is int and rf["stations"] >= 0:
                metrics["stations"] = rf["stations"]
            if metrics:
                if _number(rf.get("mhz")):
                    metrics["mhz"] = rf["mhz"]
                point["sdr"] = metrics
        out.append(point)
    out.sort(key=lambda p: p["t"])
    return out


def mesh_positions(snapshot, now):
    """Take a bounded snapshot of the other nodes' position reports without polling a radio."""
    from ops_agent import nodeid
    from .lora_panel import node_latlon, node_name, position_time

    rows = []
    for identity, info in (snapshot.get("node_info") or {}).items():
        if not isinstance(info, dict) or nodeid.same(identity, snapshot.get("self_id")):
            continue
        place = node_latlon(info)
        if place is None or not _place(*place):
            continue
        fix_time = position_time({"position": info.get("position")})
        if not _number(fix_time) or not 0 < fix_time <= now:
            fix_time = None
        names = info if isinstance(info.get("user"), dict) else {}
        rows.append({"addr": str(identity)[:80], "name": str(node_name(names, identity))[:80],
                     "lat": place[0], "lon": place[1], "fix_time": fix_time})
    return sorted(rows, key=lambda row: -(row["fix_time"] or 0))[:MESH_MOST]


def mesh_marks(samples):
    """The newest recorded report for each node, including reports with no known fix time."""
    found = {}
    for sample in samples:
        stamp = sample.get("ts")
        mesh = sample.get("mesh")
        rows = mesh.get("positions") if isinstance(mesh, dict) else None
        if not _number(stamp) or not isinstance(rows, list):
            continue
        for row in rows[:MESH_MOST]:
            if not isinstance(row, dict) or not _place(row.get("lat"), row.get("lon")):
                continue
            addr, name, fix = row.get("addr"), row.get("name"), row.get("fix_time")
            if not isinstance(addr, str) or not addr or len(addr) > 80:
                continue
            fix = fix if _number(fix) and 0 < fix <= stamp else None
            prior = found.get(addr)
            if prior and (prior["fix_time"] or prior["ts"]) > (fix or stamp):
                continue
            found[addr] = {"kind": "mesh", "addr": addr, "name": name[:80] if isinstance(name, str) else "",
                           "lat": row["lat"], "lon": row["lon"], "fix_time": fix, "ts": stamp}
    return sorted(found.values(), key=lambda row: -(row["fix_time"] or row["ts"]))[:MESH_MOST]


def here_index(track, ts, hold):
    """Which track point says where the uConsole was at a time: the newest at or before it, but only if that is
    no older than `hold` seconds. None when there was no fix around then, so no marker is drawn from old news."""
    if not track or ts is None:
        return None
    i = bisect.bisect_right([p["t"] for p in track], ts) - 1
    if i < 0 or ts - track[i]["t"] > hold:
        return None
    return i


def segments(track, gap=GAP_S):
    """The track split where the recording dropped out: a list of runs, each a stretch of fixes with no gap
    longer than `gap` seconds between them. A dropout stays a break between runs; no position is invented to
    bridge it, so a receiver outage never shows as a straight route through places that were never recorded."""
    if not track:
        return []
    runs = [[track[0]]]
    for prev, p in zip(track, track[1:]):
        (runs.append([p]) if p["t"] - prev["t"] > gap else runs[-1].append(p))
    return runs


def gaps(track, gap=GAP_S):
    """Each recording dropout: {'i': the last point before it, 'seconds': how long nothing was recorded}. The
    fix after the gap is point i + 1, so the break falls on screen between the two."""
    return [{"i": i, "seconds": p["t"] - prev["t"]}
            for i, (prev, p) in enumerate(zip(track, track[1:])) if p["t"] - prev["t"] > gap]


def gap_text(seconds):
    """A dropout read as a dropout, not as a distance covered."""
    return f"recording gap, {gps_track.duration_text(seconds)}"


# ---- what the saved logs say was heard

def _float(text):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _first_seen(text):
    """A log's FirstSeen column (UTC, to the second) as seconds since 1970, or None."""
    try:
        return float(calendar.timegm(time.strptime((text or "").strip(), "%Y-%m-%d %H:%M:%S")))
    except (ValueError, OverflowError):
        return None


def _parse_wigle(text):
    """parse_wigle()'s work, with counts: (rows, seen, skipped). `seen` is the data lines after the header that
    were looked at; `skipped` is how many of those were not a whole, sensible row and so were dropped."""
    return _parse_log_status(text)[:3]


def _parse_log_status(text):
    """Also report an incomplete parse, even when no data rows could be counted."""
    rows, columns, seen, skipped = [], None, 0, 0
    try:
        for parts in csv.reader((text or "").replace("\x00", "").splitlines()):
            if columns is None:
                if "MAC" in parts and "CurrentLatitude" in parts:
                    columns = {name.strip(): i for i, name in enumerate(parts)}
                continue
            if not any(p.strip() for p in parts):
                continue                                 # a blank line is not a dropped mark
            seen += 1

            def cell(name):
                i = columns.get(name)
                return parts[i].strip() if i is not None and i < len(parts) else ""
            kind = {"WIFI": "wifi", "BLE": "bt", "BT": "bt"}.get(cell("Type").upper())
            addr, ts, rssi = cell("MAC").lower(), _first_seen(cell("FirstSeen")), _float(cell("RSSI"))
            lat, lon = _float(cell("CurrentLatitude")), _float(cell("CurrentLongitude"))
            if kind is None or not addr or ts is None or rssi is None or not _place(lat, lon):
                skipped += 1
                continue
            rows.append({"kind": kind, "addr": addr, "name": cell("SSID"), "rssi": rssi, "ts": ts, "lat": lat,
                         "lon": lon, "channel": cell("Channel"), "auth": cell("AuthMode")})
    except csv.Error:
        return rows, seen, skipped, False
    required = {"MAC", "FirstSeen", "RSSI", "CurrentLatitude", "CurrentLongitude", "Type"}
    return rows, seen, skipped, required.issubset(columns or {})


def parse_wigle(text):
    """The rows of a WiGLE CSV as [{'kind', 'addr', 'name', 'rssi', 'ts', 'lat', 'lon', 'channel', 'auth'}].
    'kind' is wifi or bt. Anything that is not a whole, sensible row (cut short, no position, no time, a type
    we do not write) is skipped: a damaged log gives fewer marks, never a wrong one."""
    return _parse_wigle(text)[0]


def in_span(rows, t0, t1):
    """The rows first heard between two times. The log keeps whole seconds, so the start is rounded down."""
    lo = math.floor(t0)
    return [r for r in rows if lo <= r["ts"] <= t1]


def strongest_counted(rows, limit=MAX_HEARD):
    """strongest(), and how many distinct addresses were dropped because more than `limit` were heard: (kept,
    dropped)."""
    best = {}
    for r in rows:
        key = (r["kind"], r["addr"])
        if key not in best or r["rssi"] > best[key]["rssi"]:
            best[key] = r
    lim = max(0, limit)
    kept = sorted(best.values(), key=lambda r: -r["rssi"])[:lim]
    return sorted(kept, key=lambda r: (r["ts"], r["kind"], r["addr"])), max(0, len(best) - lim)


def strongest(rows, limit=MAX_HEARD):
    """One row an address: the strongest (the same network is in every log saved during a walk). Oldest first.
    Past `limit` the weakest are dropped, so a huge log cannot make the map crawl."""
    return strongest_counted(rows, limit)[0]


def log_dir():
    """Where the Wi-Fi survey and the Bluetooth scan save their logs."""
    return os.path.join(os.path.expanduser("~"), "aiov2-captures")


def log_files(directory=None, since=None, *, report_errors=False):
    """The saved wardrive and Bluetooth logs, oldest first. With `since`, a log saved well before that time is
    left out without being opened: it cannot hold anything first heard later. (An hour's slack, because the
    name is in local time and the clocks may have changed.)"""
    d = directory or log_dir()
    found = []
    try:
        names = sorted(os.listdir(d))
    except FileNotFoundError:
        return []
    except OSError:
        if report_errors:
            raise
        return []
    for name in names:
        m = LOG_NAME.match(name)
        if not m:
            continue
        if since is not None:
            try:
                saved = time.mktime(time.strptime(m.group(2), "%Y%m%d-%H%M%S"))
            except (ValueError, OverflowError):
                saved = None
            if saved is not None and saved < since - 3700:
                continue
        found.append(os.path.join(d, name))
    return found


def read_heard_coverage(t0, t1, directory=None):
    """read_heard(), with a coverage summary of what could not be read in full, so a sparse map is never
    mistaken for an empty one: (rows, coverage). coverage is {'logs', 'read_failures', 'truncated',
    'skipped_rows', 'capped'}, telling an unreadable log, the per-file byte limit, a damaged row and the
    strongest-only cap apart. Reads files, so it runs on a worker thread."""
    rows = []
    read_failures = truncated = skipped = 0
    try:
        paths = log_files(directory, t0, report_errors=True)
    except OSError:
        paths, read_failures = [], 1
    for path in paths:
        try:
            with open(path, "rb") as f:
                raw = f.read(MAX_LOG_BYTES + 1)
        except OSError:
            read_failures += 1
            continue
        cut = len(raw) > MAX_LOG_BYTES
        if cut:
            truncated += 1
            # The limit is bytes. Never accept a partial final line as a complete record.
            raw = raw[:MAX_LOG_BYTES]
            raw = raw[:max(raw.rfind(b"\n"), raw.rfind(b"\r")) + 1]
        parsed, _seen, dropped, complete = _parse_log_status(raw.decode("utf-8", errors="replace"))
        if not complete and not cut:
            read_failures += 1
        skipped += dropped
        rows += in_span(parsed, t0, t1)
    kept, capped = strongest_counted(rows)
    return kept, {"logs": len(paths), "read_failures": read_failures, "truncated": truncated,
                  "skipped_rows": skipped, "capped": capped}


def read_heard(t0, t1, directory=None):
    """Everything the saved logs say was first heard between two times, one row an address. Reads files, so it
    is called from a worker thread. A log that cannot be read is skipped."""
    return read_heard_coverage(t0, t1, directory)[0]


# ---- where things go on the screen

def layout(track, heard, width, height, pad=28):
    """Pixel places for a north up drawing that fits the track and the marks in the box:
    {'track': [(x, y)], 'heard': [(x, y)], 'per_px': metres a pixel}. Never closer than MIN_PER_PX."""
    points = list(track) + list(heard)
    places, per_px = gps_track.project(points, width, height, pad)
    if places and per_px < MIN_PER_PX:
        cx, cy, shrink = width / 2, height / 2, per_px / MIN_PER_PX
        places = [(cx + (x - cx) * shrink, cy + (y - cy) * shrink) for x, y in places]
        per_px = MIN_PER_PX
    return {"track": places[:len(track)], "heard": places[len(track):], "per_px": per_px}


def cached_background(cache, points, placed, width, height):
    """Project saved tiles onto the same local plane as gps_track.project.

    Clip each image to the viewport before drawing so a coarse tile behind
    a short walk never produces a giant Qt rectangle. Bound disk reads too.
    """
    if not points or not placed["per_px"]:
        return
    first = points[0]
    x0, y0 = (placed["track"] or placed["heard"])[0]
    lat = sum(point["lat"] for point in points) / len(points)
    if abs(lat) >= 85.05112878:
        return
    sy = gps_track.EARTH_M * math.pi / 180 / placed["per_px"]
    sx = sy * math.cos(math.radians(lat))
    west, north = first["lon"] - x0 / sx, first["lat"] + y0 / sy
    bbox = west, north - height / sy, west + width / sx, north
    zoom = min(tiles.MAX_ZOOM, max(0, math.ceil(math.log2(360 * sx / 256))))
    for z in [zoom, *range(zoom + 1, tiles.MAX_ZOOM + 1), *range(zoom - 1, -1, -1)]:
        if tiles.count_area(bbox, [z]) > 64:
            continue
        found = False
        for _, x, y in tiles.area_tiles(bbox, [z]):
            data = cache.cached(z, x, y)
            if not data or data == tiles.TILE_BLANK:
                continue
            left, top = tiles.tile_to_lonlat(x, y, z)
            right, bottom = tiles.tile_to_lonlat(x + 1, y + 1, z)
            a, b = max(0, (left - west) * sx), max(0, (north - top) * sy)
            c, d = min(width, (right - west) * sx), min(height, (north - bottom) * sy)
            if c <= a or d <= b:
                continue

            def v(row):
                radians = math.radians(north - row / sy)
                return (1 - math.asinh(math.tan(radians)) / math.pi) * (1 << z) / 2 - y

            u = (west + a / sx - left) / (right - left)
            found = True
            yield data, (a, b, c - a, d - b), (u, v(b), (c - a) / (sx * (right - left)), v(d) - v(b))
        if found:
            break


class ProjectionCache:
    """Remembers the last projection so a repaint or a pointer move does not reproject the whole walk. The
    caller gives a `token` that stands for the data: the same token and box return the very same layout, and a
    new walk or a resize recomputes it."""

    def __init__(self):
        self._sig = None
        self._lay = None

    def layout(self, token, track, heard, width, height, pad=28):
        sig = (token, width, height, pad)
        if sig != self._sig:
            self._lay = layout(track, heard, width, height, pad)
            self._sig = sig
        return self._lay


def scale_bar(per_px, width):
    """A round length about a quarter of the width: {'metres', 'px', 'text'}, or None with nothing to measure."""
    if per_px <= 0 or width <= 0:
        return None
    metres = gps_track.nice_length(per_px * width / 4)
    if metres <= 0:
        return None
    return {"metres": metres, "px": metres / per_px, "text": gps_track.distance_text(metres)}


def nearest(places, x, y, reach):
    """The index of the place nearest a tap, if one is within `reach` pixels."""
    best, best_d = None, reach * reach
    for i, (px, py) in enumerate(places):
        d = (px - x) ** 2 + (py - y) ** 2
        if d <= best_d:
            best, best_d = i, d
    return best


def together(places, i, within=TOGETHER_PX):
    """Every place drawn on top of place `i` (itself first). Many networks are heard strongest from the same
    spot, so one tap has to be able to read them all out."""
    x, y = places[i]
    rest = [j for j, (px, py) in enumerate(places) if j != i and (px - x) ** 2 + (py - y) ** 2 <= within * within]
    return [i] + rest


# ---- words

def clock(ts):
    return time.strftime("%H:%M:%S", time.localtime(ts))


def mark_text(row):
    """One heard thing in a line: what it is, its name, address, signal and when it was first heard."""
    name = " ".join((row.get("name") or "").split()) or "(no name)"
    if row["kind"] == "mesh":
        fix = row["fix_time"]
        age = gps_track.duration_text(row["ts"] - fix) + " old at capture" if fix is not None else "fix age unknown"
        return f"Mesh node {name} ({row['addr']}) · {age} · {MESH_MEANING}"
    return f"{KINDS[row['kind']]}  {name}  {row['addr']}  {row['rssi']:.0f} dBm  first heard {clock(row['ts'])}"


def picked_lines(rows, limit=CLUSTER_INLINE):
    """What a tap on a mark says. The position is the uConsole's, and the words say so."""
    if not rows:
        return []
    if any(row["kind"] == "mesh" for row in rows):
        lines = [mark_text(row) for row in rows[:limit]]
        if len(rows) > limit:
            lines.append(f"and {len(rows) - limit} more (right-click to list all)")
        return lines
    at = f"{rows[0]['lat']:.5f}, {rows[0]['lon']:.5f}"
    what = "this" if len(rows) == 1 else f"these {len(rows)}"
    lines = [f"The uConsole was here ({at}) when it heard {what} strongest. That is not where "
             f"{'it is' if len(rows) == 1 else 'they are'}."]
    lines += [mark_text(r) for r in rows[:limit]]
    if len(rows) > limit:
        lines.append(f"and {len(rows) - limit} more at the same spot (right-click the mark to list them all)")
    return lines


def cluster_heading(rows):
    """The one line above the cluster list: how many marks sit on this spot, and the reminder that the position
    is the uConsole's, not the device's. The whole point of the list is that none of them is hidden, so it leads
    with the true total."""
    if not rows:
        return "Nothing here."
    if any(row["kind"] == "mesh" for row in rows):
        return f"{len(rows)} marks here. Mesh positions are self-reported. Wi-Fi and Bluetooth marks show the uConsole’s position."
    at = f"{rows[0]['lat']:.5f}, {rows[0]['lon']:.5f}"
    n = len(rows)
    return (f"{n} mark{'' if n == 1 else 's'} at this spot. The uConsole was here ({at}) when it heard "
            f"{'it' if n == 1 else 'them'} strongest. That is not where {'it is' if n == 1 else 'they are'}.")


def cluster_labels(rows):
    """Each mark in the cluster as its own selectable line, in the order it was heard."""
    return [mark_text(r) for r in rows]


def step_index(current, count, delta):
    """The next or previous row for the D-pad, wrapping round at the ends so every mark is reachable without
    precise trackball aim. Returns None when there is nothing to step through."""
    if count <= 0:
        return None
    if current is None:
        return 0 if delta >= 0 else count - 1
    return (current + delta) % count


def cluster_addr_text(rows):
    """The address or addresses to copy from a cluster, with what to say back once they are on the clipboard."""
    text = "\n".join(str(r.get("addr", "")) for r in rows)
    said = "Address copied." if len(rows) == 1 else f"{len(rows)} addresses copied."
    return text, said


def legend_lines(sdr=False, mesh=False):
    lines = ["Line: the uConsole's own track, from this session's GPS readings, with its start and end marked.",
            f"Square: a Wi-Fi network. Diamond: a Bluetooth address. Each mark is {MEANING}.",
            "Marks come from the wardrive and Bluetooth logs saved during the session. Tap a mark to read it; "
            "tap the track to go to that moment."]


    if mesh:
        lines.append("Cross: self-reported mesh node position. Tap for the fix age at capture.")
    if sdr:
        lines.append("Dot on the track: an SDR reading at the uConsole’s GPS fix. Tap the track to read it.")
    return lines


def sdr_point_text(point):
    rf = point.get("sdr") or {}
    pieces = []
    if "mhz" in rf:
        pieces.append(f"{rf['mhz']:.3f} MHz tuned")
    if "noise_db" in rf:
        pieces.append(f"noise floor {rf['noise_db']:.1f} dB relative")
    if "stations" in rf:
        pieces.append(f"{rf['stations']} station candidates in the receiver window")
    result = "SDR " + " · ".join(pieces) if pieces else "No SDR measurement at this fix."
    return clock(point["t"]) + " · " + result


def coverage_detail(coverage):
    """A compact line naming what the import could not read in full, or None when every log was read whole. The
    unreadable logs, the per-file byte limit, the damaged rows and the strongest-only cap are kept apart, so a
    thin map is never read as an empty one."""
    if not coverage:
        return None
    rf = coverage.get("read_failures", 0)
    tr = coverage.get("truncated", 0)
    sk = coverage.get("skipped_rows", 0)
    cap = coverage.get("capped", 0)
    parts = []
    if rf and coverage.get("logs") == 0:
        parts.append("could not read the saved log folder")
    elif rf:
        parts.append(f"{rf} log{'' if rf == 1 else 's'} could not be read in full")
    if tr:
        parts.append(f"{tr} log{'' if tr == 1 else 's'} too large to read in full")
    if sk:
        parts.append(f"{sk} damaged row{'' if sk == 1 else 's'} dropped")
    if cap:
        parts.append(f"the {cap} weakest beyond {MAX_HEARD} not shown")
    if not parts:
        return None
    return "Partial log coverage: " + "; ".join(parts) + "."


def status_line(track, heard, coverage=None):
    """What the map holds, or plainly why it holds nothing, with a partial-coverage note when some marks could
    not be read."""
    if not track:
        return NO_FIX
    text = f"{len(track)} positions of the uConsole."
    if heard is None:
        return text + " Reading the saved logs..."
    detail = coverage_detail(coverage)
    if not heard:
        if detail:
            return text + " No matching records in the data read. " + detail
        return text + " No saved wardrive or Bluetooth log has anything first heard during this session."
    wifi = sum(1 for r in heard if r["kind"] == "wifi")
    bt = sum(1 for r in heard if r["kind"] == "bt")
    base = text + (f" {wifi} Wi-Fi network{'' if wifi == 1 else 's'} and {bt} Bluetooth address{'' if bt == 1 else 'es'} "
                   "from the saved logs, first heard during this session.")
    return base if not detail else base + " " + detail


# ---- exports

def _xml(text):
    """Text safe inside XML: network names are whatever a stranger chose to broadcast."""
    return escape(_BAD_XML.sub("", str(text)))


def _utc(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def describe(row):
    if row["kind"] == "mesh":
        return mark_text(row)
    return (f"{WHAT[row['kind']]} {row['addr']}, {row['rssi']:.0f} dBm at its strongest, recorded {_utc(row['ts'])}. "
            f"This point is {MEANING}.")


def gpx_text(track, heard, name="uConsole walk", gap=GAP_S):
    """The walk as GPX 1.1: a waypoint for each heard thing, then the track. Built on the GPS page's own writer.
    A recording dropout becomes a break between track segments, never a trkpt invented in between."""
    # The track header must occupy one line even after a session file is renamed.
    name = _BAD_XML.sub("", name).replace("\n", " ").replace("\r", " ")
    base = gps_track.gpx_text(track, name).split("\n")
    points = []
    for r in heard or ():
        label = " ".join((r.get("name") or "").split()) or r["addr"]
        points.append(f'<wpt lat="{r["lat"]:.6f}" lon="{r["lon"]:.6f}"><time>{_utc(r["ts"])}</time>'
                      f"<name>{_xml(label)}</name><desc>{_xml(describe(r))}</desc><type>{KINDS[r['kind']]}</type></wpt>")
    trk_open, trkpts, tail = base[2], base[3:3 + len(track)], base[3 + len(track):]
    trkpts = [xml.replace("</trkpt>", f"<desc>{_xml(sdr_point_text(point))}</desc></trkpt>")
              if "sdr" in point else xml for point, xml in zip(track, trkpts)]
    body, i = [], 0
    for seg_no, run in enumerate(segments(track, gap)):
        if seg_no:
            body.append("</trkseg><trkseg>")                 # the receiver was out: a new segment, not a line across
        body += trkpts[i:i + len(run)]
        i += len(run)
    return "\n".join(base[:2] + points + [trk_open] + body + tail)   # waypoints go before the track in a GPX file


def geojson_text(track, heard, name="uConsole walk", gap=GAP_S):
    """The walk as GeoJSON: the track as a LineString (a Point if there was only one fix, a MultiLineString if
    the recording dropped out). A collection preserves any isolated fixes between gaps as points.
    Nothing bridges a dropout."""
    features = []
    if track:
        runs = [[[round(p["lon"], 6), round(p["lat"], 6)] for p in run] for run in segments(track, gap)]
        if len(track) == 1:
            shape = {"type": "Point", "coordinates": runs[0][0]}
        elif len(runs) == 1:
            shape = {"type": "LineString", "coordinates": runs[0]}
        elif any(len(run) == 1 for run in runs):
            # Each LineString needs at least two positions. Keep the same order as times.
            shape = {"type": "GeometryCollection", "geometries": [
                {"type": "Point", "coordinates": run[0]} if len(run) == 1
                else {"type": "LineString", "coordinates": run} for run in runs]}
        else:
            shape = {"type": "MultiLineString", "coordinates": runs}
        features.append({"type": "Feature", "geometry": shape,
                         "properties": {"kind": "track", "name": name, "what": "the uConsole's own track",
                                        "start": _utc(track[0]["t"]), "end": _utc(track[-1]["t"]),
                                        "times": [_utc(p["t"]) for p in track]}})
    for point in track:
        if "sdr" in point:
            features.append({"type": "Feature",
                             "geometry": {"type": "Point", "coordinates": [round(point["lon"], 6), round(point["lat"], 6)]},
                             "properties": {"kind": "sdr_sample", "time": _utc(point["t"]), **point["sdr"]}})
    for r in heard or ():
        if r["kind"] == "mesh":
            features.append({"type": "Feature",
                             "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                             "properties": {"kind": "mesh_position", "name": r["name"], "id": r["addr"],
                                            "recorded": _utc(r["ts"]), "fix_time": r["fix_time"],
                                            "position_is": MESH_MEANING}})
            continue
        features.append({"type": "Feature",
                         "geometry": {"type": "Point", "coordinates": [round(r["lon"], 6), round(r["lat"], 6)]},
                         "properties": {"kind": "heard", "type": KINDS[r["kind"]], "name": r.get("name") or "",
                                        "address": r["addr"], "rssi_dbm": r["rssi"], "recorded": _utc(r["ts"]),
                                        "channel": r.get("channel") or "", "security": r.get("auth") or "",
                                        "position_is": MEANING}})
    return json.dumps({"type": "FeatureCollection", "features": features}, indent=1) + "\n"


def export_path(session_path, kind):
    return os.path.splitext(session_path)[0] + "." + kind


def write_private(path, text):
    """Write a file only its owner can read, replacing an older copy. The export is staged in full and synced,
    then published under its final name in one step, so a failed export never leaves a partial file and never
    truncates a good one. Never follows a symlink."""
    return gps_track.publish_replace(path, text)


def export(kind, session_path, track, heard):
    """Write the GPX or GeoJSON beside the session file, private like it, and return its path."""
    if kind not in EXPORTS:
        raise ValueError(f"unknown export: {kind}")
    name = os.path.splitext(os.path.basename(session_path))[0]
    text = gpx_text(track, heard, name) if kind == "gpx" else geojson_text(track, heard, name)
    return write_private(export_path(session_path, kind), text)


# ---- the drawing

def build_view(win):
    from PyQt6.QtCore import QPoint, QRectF, Qt, pyqtSignal
    from PyQt6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPen
    from PyQt6.QtWidgets import QWidget
    from . import mapview, pixel

    def theme():
        return win.theme if getattr(win, "theme", None) in ("light", "dark") else "dark"

    class MapView(QWidget):
        """The track and the marks. Repainted only when it is given something new or touched."""
        moved = pyqtSignal(float)                # the track was touched: the time of that position
        picked = pyqtSignal(object)              # marks were touched: their rows

        def __init__(self):
            super().__init__()
            self.track, self.heard, self.here, self.chosen, self.words = [], [], None, [], ""
            self.gap = GAP_S
            self.fonts, self.available = {}, set(QFontDatabase.families())
            self._cache = ProjectionCache()
            self._gen = 0                                    # bumped when the walk changes, so the cache knows
            self._base, self._base_sig = None, None          # the still part of the picture, drawn once
            self.setMinimumHeight(170)

        def show_walk(self, track, heard, words="", gap=GAP_S):
            self.track, self.heard, self.words, self.gap = list(track or ()), list(heard or ()), words, gap
            self.here, self.chosen = None, []
            self._gen += 1
            self.update()

        def set_here(self, ts, hold):
            here = here_index(self.track, ts, hold)
            if here != self.here:
                self.here = here
                self.update()                                # only the cursor moves; the base picture is reused

        def placed(self):
            return self._cache.layout(self._gen, self.track, self.heard, self.width(), self.height())

        def pixel_font(self, px):
            if px not in self.fonts:
                family = pixel.font_family(px, self.available)
                f = QFont(family) if family else QFont()
                f.setPixelSize(px)
                f.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
                self.fonts[px] = f
            return self.fonts[px]

        def text(self, p, x, y, s, colour, px=16):
            p.setFont(self.pixel_font(px))
            p.setPen(QColor(colour))
            p.drawText(QPoint(int(x), int(y + px - 3)), s)

        def mark(self, p, kind, x, y, colour, grow=0):
            """A square for Wi-Fi, a diamond for Bluetooth: told apart by shape as well as colour."""
            x, y, c = int(x), int(y), QColor(colour)
            if kind == "wifi":
                p.fillRect(x - 4 - grow, y - 4 - grow, 9 + 2 * grow, 9 + 2 * grow, c)
            elif kind == "mesh":
                p.fillRect(x - 2 - grow, y - 6 - grow, 5 + 2 * grow, 13 + 2 * grow, c)
                p.fillRect(x - 6 - grow, y - 2 - grow, 13 + 2 * grow, 5 + 2 * grow, c)
            else:
                for half in (1, 3, 5):
                    other = 6 - half + grow
                    p.fillRect(x - half - grow, y - other, 2 * (half + grow) + 1, 2 * other + 1, c)

        def _draw_text_only(self, p, pal, w):
            wide = max(20, (w - 24) // 8)
            words, line, y = (self.words or NO_FIX).split(), "", 12
            for word in words + [""]:
                if word and len(line) + len(word) + 1 <= wide:
                    line = f"{line} {word}".strip()
                    continue
                self.text(p, 12, y, line, pal["text"])
                line, y = word, y + 20

        def _draw_base(self, p, pal, lay, w, h):
            """The still part of the picture: the track, the marks, the start and end, north and the scale bar.
            Drawn once into a pixmap and kept until the walk, the size or the theme changes."""
            p.fillRect(0, 0, w, h, QColor(pal["panel"]))
            cache = mapview.shared_cache(getattr(win, "settings", None))
            p.save()
            p.setOpacity(0.58)
            drawn = False
            for data, dst, src in cached_background(cache, self.track + self.heard, lay, w, h):
                image = QImage.fromData(data, "PNG")
                if image.isNull():
                    continue
                u, v, du, dv = src
                p.drawImage(QRectF(*dst), image, QRectF(u * image.width(), v * image.height(),
                                                       du * image.width(), dv * image.height()))
                drawn = True
            p.restore()
            if drawn:
                p.save()
                font = QFont()
                font.setPixelSize(12)
                p.setFont(font)
                size = p.fontMetrics().horizontalAdvance(tiles.ATTRIBUTION) + 8
                p.fillRect(w - size, h - 18, size, 18, QColor(pal["panel"]))
                p.setPen(QColor(pal["text"]))
                p.drawText(w - size + 4, h - 5, tiles.ATTRIBUTION)
                p.restore()
            line = lay["track"]
            breaks = {g["i"] for g in gaps(self.track, self.gap)}
            p.setPen(QPen(QColor(pal["dim"]), 2))
            for i, (a, b) in enumerate(zip(line, line[1:])):
                if i in breaks:                              # the receiver was out here: leave the gap honest
                    for x, y in (a, b):
                        p.fillRect(int(x) - 2, int(y) - 2, 5, 5, QColor(pal["dim"]))
                    continue
                p.drawLine(QPoint(int(a[0]), int(a[1])), QPoint(int(b[0]), int(b[1])))
            for point, (x, y) in zip(self.track, line):
                if "sdr" in point:
                    p.fillRect(int(x) - 2, int(y) - 2, 5, 5, QColor(pal["accent2"]))
            colours = {"wifi": pal["data"], "bt": pal["accent2"], "mesh": pal["good"]}
            for row, (x, y) in zip(self.heard, lay["heard"]):
                self.mark(p, row["kind"], x, y, colours[row["kind"]])
            endpoints = ((line[0], "start", pal["good"]), (line[-1], "end", pal["hot"])) if line else ()
            for (x, y), word, colour in endpoints:
                p.fillRect(int(x) - 5, int(y) - 5, 11, 11, QColor(pal["text"]))
                p.fillRect(int(x) - 3, int(y) - 3, 7, 7, QColor(colour))
                self.text(p, min(int(x) + 9, w - len(word) * 8 - 2), int(y) - (18 if word == "start" else -2), word,
                          pal["text"])
            self.text(p, w - 20, 4, "N", pal["text"])
            p.fillRect(w - 17, 22, 2, 12, QColor(pal["text"]))
            bar = scale_bar(lay["per_px"], w)
            if bar:
                px, y = int(bar["px"]), h - 12
                p.fillRect(10, y, px, 2, QColor(pal["text"]))
                p.fillRect(10, y - 4, 2, 6, QColor(pal["text"]))
                p.fillRect(8 + px, y - 4, 2, 6, QColor(pal["text"]))
                self.text(p, 16 + px, y - 12, bar["text"], pal["text"])

        def _base_pixmap(self, pal, lay, w, h):
            from PyQt6.QtGui import QPixmap
            sig = (self._gen, w, h, theme())
            if self._base is None or self._base_sig != sig:
                pm = QPixmap(w, h)
                bp = QPainter(pm)
                self._draw_base(bp, pal, lay, w, h)
                bp.end()
                self._base, self._base_sig = pm, sig
            return self._base

        def paintEvent(self, _):
            pal = pixel.palette(theme())
            p = QPainter(self)
            w, h = self.width(), self.height()
            if not (self.track or self.heard):
                p.fillRect(self.rect(), QColor(pal["panel"]))
                self._draw_text_only(p, pal, w)
                p.end()
                return
            lay = self.placed()
            p.drawPixmap(0, 0, self._base_pixmap(pal, lay, w, h))
            line = lay["track"]
            colours = {"wifi": pal["data"], "bt": pal["accent2"], "mesh": pal["good"]}
            for j in self.chosen:                            # the marks a tap read out, lit on top of the base
                if j < len(lay["heard"]):
                    self.mark(p, self.heard[j]["kind"], *lay["heard"][j], pal["text"], grow=2)
                    self.mark(p, self.heard[j]["kind"], *lay["heard"][j], colours[self.heard[j]["kind"]])
            if self.here is not None and self.here < len(line):
                x, y = int(line[self.here][0]), int(line[self.here][1])
                for dx, dy, ww, hh in ((-12, -1, 9, 3), (4, -1, 9, 3), (-1, -12, 3, 9), (-1, 4, 3, 9)):
                    p.fillRect(x + dx, y + dy, ww, hh, QColor(pal["warn"]))
                self.text(p, min(x + 14, w - 15 * 8), max(2, y - 20), "you were here", pal["warn"])
                for g in gaps(self.track, self.gap):         # at the edge of a dropout, say how long it was out
                    if self.here in (g["i"], g["i"] + 1):
                        self.text(p, min(x + 14, w - 22 * 8), min(h - 16, y + 8), gap_text(g["seconds"]), pal["warn"])
            p.end()

        def cluster_at(self, x, y):
            """The indices into self.heard of the marks under a point, nearest first, or [] for a bare tap."""
            lay = self.placed()
            i = nearest(lay["heard"], x, y, REACH)
            if i is None:
                return []
            return [j for j in together(lay["heard"], i) if j < len(self.heard)]

        def touch(self, x, y):
            if not (self.track or self.heard):
                return
            chosen = self.cluster_at(x, y)
            if chosen:
                if chosen != self.chosen:
                    self.chosen = chosen
                    self.update()
                    self.picked.emit([self.heard[j] for j in chosen])
                if len(chosen) > CLUSTER_INLINE:                 # a dense spot: show the full list at once, so
                    self.open_cluster_list(chosen)               # nothing stays hidden behind "more"
                return
            lay = self.placed()
            i = nearest(lay["track"], x, y, TRACK_REACH)
            if i is not None:
                self.moved.emit(float(self.track[i]["t"]))

        def mousePressEvent(self, event):
            if event.button() != Qt.MouseButton.LeftButton:
                return
            self.touch(event.position().x(), event.position().y())

        def mouseMoveEvent(self, event):
            if event.buttons() != Qt.MouseButton.LeftButton:
                return
            self.touch(event.position().x(), event.position().y())

        def menu_target_at(self, pos):
            """The right-click menu for a mark: list every mark on the spot, copy its address (or all of them
            when several marks sit together) and copy where the uConsole was when it heard it strongest. A tap
            off the marks (bare map or a track point) offers no menu and leaves the map open."""
            if not (self.track or self.heard):
                return None
            chosen = self.cluster_at(pos.x(), pos.y())
            if not chosen:
                return None
            self._menu_cluster = chosen
            return ("walk_mark", {"count": len(chosen)})

        def menu_do(self, item_id):
            chosen = getattr(self, "_menu_cluster", None)
            if not chosen:
                return
            rows = [self.heard[j] for j in chosen if j < len(self.heard)]
            if item_id == "list":
                self.open_cluster_list(chosen)
            elif item_id == "copy_addr":
                win.copy_text(*cluster_addr_text(rows))
            elif item_id == "copy_here":
                r = rows[0]
                where = gps_track.format_position(r.get("lat"), r.get("lon"),
                                                  getattr(win, "gps_format", "decimal"))
                win.copy_text(where, "Copied where the uConsole was (not where the device is).")

        def _light(self, indices):
            """Light a run of marks on the map and keep them lit under whatever sits on top."""
            self.chosen = list(indices)
            self.update()

        def open_cluster_list(self, indices):
            """A scrollable list of every mark on one spot: the true total up top, one selectable row each, the
            same copy actions as the right-click menu, and Previous/Next so the D-pad steps through them all
            without needing precise trackball aim on overlapping marks."""
            indices = [j for j in indices if j < len(self.heard)]
            if not indices:
                return
            rows = [self.heard[j] for j in indices]
            from PyQt6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QPushButton,
                                         QVBoxLayout)
            from . import style

            dlg = QDialog(win)
            dlg.setModal(True)
            dlg.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
            dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            outer = QVBoxLayout(dlg)
            outer.setContentsMargins(0, 0, 0, 0)
            card = QFrame(dlg)
            card.setObjectName("card")
            outer.addWidget(card)
            lay = QVBoxLayout(card)
            lay.setContentsMargins(20, 18, 20, 16)
            lay.setSpacing(12)

            head = QLabel(cluster_heading(rows), card)
            head.setWordWrap(True)
            head.setMinimumWidth(320)
            lay.addWidget(head)

            listing = QListWidget(card)
            listing.addItems(cluster_labels(rows))
            listing.setMinimumHeight(180)
            lay.addWidget(listing)

            def show(i):
                if i is None:
                    return
                listing.setCurrentRow(i)
                self._light([indices[i]])                        # light just the mark being read

            listing.currentRowChanged.connect(lambda i: self._light([indices[i]]) if i >= 0 else None)

            def selected():
                i = listing.currentRow()
                return i if i >= 0 else 0

            row = QHBoxLayout()
            row.setSpacing(10)
            for label, slot in (
                ("Previous", lambda: show(step_index(selected(), len(rows), -1))),
                ("Next", lambda: show(step_index(selected(), len(rows), +1))),
                ("Copy address", lambda: win.copy_text(*cluster_addr_text([rows[selected()]]))),
                ("Copy here", lambda: win.copy_text(
                    gps_track.format_position(rows[selected()].get("lat"), rows[selected()].get("lon"),
                                              getattr(win, "gps_format", "decimal")),
                    "Copied where the uConsole was (not where the device is).")),
            ):
                btn = QPushButton(label, card)
                btn.clicked.connect(lambda _checked=False, s=slot: s())
                row.addWidget(btn)
            row.addStretch(1)
            close = QPushButton("Close", card)
            close.clicked.connect(dlg.accept)
            close.setDefault(True)
            row.addWidget(close)
            lay.addLayout(row)

            was = list(self.chosen)
            show(0)
            try:
                style.crisp_fonts(dlg)
            except Exception:
                pass
            listing.setFocus()
            dlg.exec()
            self._light(was)                                     # the whole cluster lit again once the list closes

    return MapView()
