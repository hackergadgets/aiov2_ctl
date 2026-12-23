"""
Covered ground: which small squares of the map the uConsole has already been through, from the owner's own files.

It reads the saved wardrive logs and the GPX tracks on this uConsole and nothing else. The result is held in memory
only: no new file, no network, and no position in any message. There is no street data here, so the figure is the
share of the area in view and never a share of streets.

A square is one Web Mercator cell at zoom 20, about 23 metres across in Britain and 38 at the equator. That is
near the width of a street plus GPS wander. Two readings are joined only when they are close in time and distance,
so a tunnel, a lost fix or a train ride between two walks does not fill in ground nobody recorded.

Everything here is free of Qt, so it can be tested without a window.
"""
import csv
import glob
import math
import os
import stat
import threading
from datetime import datetime, timezone
from xml.parsers import expat

from ops_agent import maplayer
from ops_agent.persistence import regular_file_opener

from . import gps_track

CELL_Z = 20
CELLS = 1 << CELL_Z                 # cells round the world
BLOCK = 64                          # cells are filed in blocks this wide, so a view only opens the blocks it touches
SHIFT = 6                           # log2(BLOCK)
MIN_LEVEL = 8                       # the coarsest copy drawn, for the map zoomed right out
MAX_LAT = 85.05112878
JOIN_S = 60.0                       # readings further apart in time than this are not joined
JOIN_M = 150.0                      # nor further apart than this: the road between them could have bent
JOIN_MPS = 60.0                     # nor when the move needs more than about 130 mph
MAX_FILE_BYTES = 32 * 1024 * 1024   # above a full 200,000 row wardrive log
TOOLTIP = ("Shade the ground my saved wardrive logs and GPS tracks have been through. The figure is the share of the "
           "area in view, not of its streets. It stays on this uConsole.")


# ---- points in, cells out

def cell_of(lat, lon):
    """The cell a position falls in, as fractions of a cell: (x, y)."""
    r = math.radians(lat)
    return (lon + 180.0) / 360.0 * CELLS % CELLS, (1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * CELLS


def believable(a, b):
    """True when the path between two (lat, lon, time) readings can be taken as the straight line between them."""
    seconds = b[2] - a[2]
    if not 0 <= seconds <= JOIN_S:
        return False
    metres = gps_track.haversine_m({"lat": a[0], "lon": a[1]}, {"lat": b[0], "lon": b[1]})
    # Saved times are whole seconds, so a step can have taken up to a second longer than it says.
    return metres <= JOIN_M and metres <= JOIN_MPS * (seconds + 1)


def usable(point):
    lat, lon, when = point
    return maplayer.valid_position(lat, lon) and abs(lat) < MAX_LAT and math.isfinite(when)


def covered_cells(points):
    """The set of (x, y) cells a track went through. `points` are (lat, lon, time) in the order they were recorded,
    with None wherever the recording is known to have stopped. An unusable reading breaks the track too."""
    cells, last, last_at = set(), None, None
    for point in points:
        if point is None or not usable(point):
            last = None
            continue
        x, y = cell_of(point[0], point[1])
        cells.add((int(x), int(y)))
        # A step over the date line looks like one right round the world, so it is left unjoined.
        if last is not None and abs(x - last_at[0]) < CELLS / 2 and believable(last, point):
            x0, y0 = last_at
            steps = math.ceil(2 * max(abs(x - x0), abs(y - y0)))
            for i in range(1, steps):
                cells.add((int(x0 + (x - x0) * i / steps), int(y0 + (y - y0) * i / steps)))
        last, last_at = point, (x, y)
    return cells


# ---- reading the files

def _when(text):
    """An ISO time in seconds, or None. One with no zone is UTC, as both kinds of file are written."""
    try:
        got = datetime.fromisoformat((text or "").strip())
        return (got if got.tzinfo else got.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError):
        return None


def wardrive_points(lines):
    """(points in time order, whole) from the lines of a WiGLE CSV. `whole` is False when a row was damaged or cut
    short, or the column names are missing. Such a row is left out rather than guessed at."""
    points, columns, whole = [], None, True
    try:
        for row in csv.reader(line.replace("\x00", "") for line in lines):
            if columns is None:
                if "MAC" in row and "CurrentLatitude" in row:
                    columns = {name.strip(): i for i, name in enumerate(row)}
                    want = [columns.get(k) for k in ("CurrentLatitude", "CurrentLongitude", "FirstSeen", "Type")]
                    if None in want:
                        return [], False
                continue
            if not any(row):
                continue
            try:
                lat, lon, when, kind = (row[i] for i in want)
                point = float(lat), float(lon), _when(when)
            except (IndexError, ValueError):
                whole = False
                continue
            # Type is the last column, so a row cut anywhere, even inside a coordinate, fails here.
            if kind.strip() not in ("WIFI", "BLE", "BT") or point[2] is None or not usable(point):
                whole = False
                continue
            points.append(point)
    except csv.Error:
        whole = False
    return sorted(points, key=lambda p: p[2]), whole and columns is not None


def log_start(path):
    """(lat, lon) of the earliest usable row in one saved wardrive or Bluetooth log, or None. Worker thread."""
    try:
        with open(path, "rb", opener=regular_file_opener) as f:
            points, _ = wardrive_points(p.decode("utf-8", "replace") for p in _pieces(f.readline))
    except OSError:
        return None
    return points[0][:2] if points else None


def _pieces(read):
    """A file a piece at a time, as far as the size limit."""
    left = MAX_FILE_BYTES
    while left > 0 and (piece := read(min(left, 65536))):
        left -= len(piece)
        yield piece


class _Refused(Exception):
    pass


def gpx_points(chunks):
    """(points, whole) from the bytes of a GPX file, with None between track segments. Only track points count:
    waypoints and routes are places, not ground covered, and a point with no time may only be a plan. A file that
    is cut off or damaged gives the points before the damage."""
    points, state, whole, parser = [], {}, True, expat.ParserCreate()
    parser.buffer_text = True

    def start(name, attrs):
        name = name.rpartition(":")[2]
        if name == "trkseg":
            points.append(None)
        elif name == "trkpt":
            state.clear()
            state.update(lat=attrs.get("lat"), lon=attrs.get("lon"), when="")
        elif name == "time" and "when" in state:
            parser.CharacterDataHandler = text

    def text(data):
        state["when"] += data[:64]

    def end(name):
        name = name.rpartition(":")[2]
        if name == "time":
            parser.CharacterDataHandler = None
        elif name == "trkpt" and state:
            when = _when(state["when"])
            try:
                point = float(state["lat"]), float(state["lon"]), when
            except (TypeError, ValueError):
                point = None
            points.append(point if when is not None else None)
            state.clear()

    def refuse(*_):
        raise _Refused                  # no GPX needs a DOCTYPE, and one can hide text that grows without end

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.StartDoctypeDeclHandler = refuse
    try:
        for chunk in chunks:
            parser.Parse(chunk, False)
        parser.Parse(b"", True)
    except (expat.ExpatError, _Refused):
        whole = False
    return points, whole


def default_files():
    """The saved wardrive logs, the GPS page's tracks and the walks exported as GPX."""
    from . import everything, walkmap
    found = []
    for folder, pattern in ((walkmap.log_dir(), "wardrive-*.wigle.csv"), (gps_track.gps_dir(), "*.gpx"),
                            (everything.session_dir(), "*.gpx")):
        found += glob.glob(os.path.join(glob.escape(str(folder)), pattern))
    return sorted(set(found))


def read_file(path):
    """(cells, whole) for one saved file. A file past the size limit is read as far as the limit."""
    with open(path, "rb", opener=regular_file_opener) as f:
        whole = os.fstat(f.fileno()).st_size <= MAX_FILE_BYTES
        if path.endswith(".gpx"):
            points, good = gpx_points(_pieces(f.read))
        else:
            points, good = wardrive_points(p.decode("utf-8", "replace") for p in _pieces(f.readline))
    return covered_cells(points), whole and good


# ---- the ground, filed for drawing and counting

class Ground:
    """The covered cells filed in blocks, with a coarser copy for each step the map zooms out. One block of the
    copy for a zoom is exactly one map tile, so drawing opens only the tiles on screen."""

    def __init__(self, cells=(), files=0, partial=0):
        self.files, self.partial = files, partial
        self.levels = {}
        cells = set(cells)
        for level in range(CELL_Z, MIN_LEVEL - 1, -1):
            blocks = self.levels[level] = {}
            for x, y in cells:
                blocks.setdefault((x >> SHIFT, y >> SHIFT), []).append((x, y))
            cells = {(x >> 1, y >> 1) for x, y in cells}

    def tile(self, z, x, y):
        """(cells across, [(column, row)]) covered in one map tile."""
        level = min(CELL_Z, z + SHIFT)
        across = 1 << (level - z)
        left, top = x * across, y * across
        block = self.levels[level].get((left >> SHIFT, top >> SHIFT), ())
        return across, [(cx - left, cy - top) for cx, cy in block
                        if left <= cx < left + across and top <= cy < top + across]

    def in_view(self, view, w, h):
        """(covered square metres, square metres in view) for a map view `w` by `h` pixels. A cell counts when its
        middle is in view. Areas are worked out on the ground, as Mercator draws the north too big."""
        n = 256 << view["z"]
        px = CELLS / n
        x, y = cell_of(view["lat"], view["lon"])
        wide = min(w * px, CELLS)
        left, top, bottom = x - wide / 2, max(0.0, y - h * px / 2), min(CELLS, y + h * px / 2)
        spans = [(max(0, left), min(CELLS, left + wide))]      # a view over the date line has two sides
        if left < 0:
            spans.append((left + CELLS, CELLS))
        if left + wide > CELLS:
            spans.append((0, left + wide - CELLS))
        blocks, metres = self.levels[CELL_Z], 0.0
        for a, b in spans:
            across = range(int(a) >> SHIFT, (int(b) >> SHIFT) + 1)
            down = range(int(top) >> SHIFT, (int(bottom) >> SHIFT) + 1)
            if len(across) * len(down) <= len(blocks):
                near = [(bx, by) for by in down for bx in across if (bx, by) in blocks]
            else:
                near = [(bx, by) for bx, by in blocks if bx in across and by in down]
            for bx, by in near:
                inside = (a <= bx * BLOCK and (bx + 1) * BLOCK <= b
                          and top <= by * BLOCK and (by + 1) * BLOCK <= bottom)
                block = blocks[bx, by]
                count = len(block) if inside else sum(1 for cx, cy in block
                                                      if a <= cx + 0.5 < b and top <= cy + 0.5 < bottom)
                metres += count * _band(by * BLOCK, (by + 1) * BLOCK, BLOCK) / BLOCK ** 2
        return metres, _band(top, bottom, wide)


def _band(top, bottom, wide):
    """The ground, in square metres, of a box `wide` cells across between two rows."""
    def sine(row):
        return math.tanh(math.pi * (1 - 2 * row / CELLS))
    return gps_track.EARTH_M ** 2 * 2 * math.pi * wide / CELLS * (sine(top) - sine(bottom))


def figure_text(covered, area):
    """The plain figure: how much of the area in view is covered."""
    if covered <= 0 or area <= 0:
        return "None of the area in view is covered"
    percent = min(100.0, 100 * covered / area)
    share = "Less than 0.1%" if percent < 0.1 else f"{percent:.1f}%" if percent < 10 else f"{percent:.0f}%"
    size = f"{covered:,.0f} m²" if covered < 1e5 else f"{covered / 1e6:,.1f} km²"
    return f"{share} of the area in view covered ({size})"


def words(ground, view, w, h):
    """What the map says about covered ground. None for `ground` means the files are still being read."""
    if ground is None:
        return "Reading saved tracks..."
    if not ground.files:
        return "No saved wardrive logs or GPS tracks yet"
    text = figure_text(*ground.in_view(view, w, h))
    if ground.partial:
        text += f". {ground.partial} file{'' if ground.partial == 1 else 's'} could not be read in full"
    return text


class Reader:
    """Reads the files and keeps each one's cells until its size or modified time changes. Called from one worker
    thread at a time."""

    def __init__(self, files=default_files):
        self.files, self.known, self.ground = files, {}, None
        self.lock = threading.Lock()

    def read(self, stopped=lambda: False):
        """The Ground for the files as they are now: the same object when nothing changed. None when stopped."""
        with self.lock:
            known, changed = {}, self.ground is None
            for path in self.files():
                if stopped():
                    return None
                key = None
                try:
                    info = os.stat(path, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    key = info.st_size, info.st_mtime_ns
                    if path in self.known and self.known[path][0] == key:
                        known[path] = self.known[path]
                        continue
                    cells, whole = read_file(path)
                except FileNotFoundError:
                    continue
                except OSError:
                    cells, whole = set(), False
                known[path] = key, cells, whole
                changed = True
            if changed or known.keys() != self.known.keys():
                ground = Ground(set().union(*(cells for _, cells, _ in known.values())), len(known),
                                sum(not whole for _, _, whole in known.values()))
                self.known, self.ground = known, ground
            return self.ground
