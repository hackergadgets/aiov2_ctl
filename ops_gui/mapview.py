"""
The Map tab: map tiles from ops_agent/tiles.py, with aircraft (readsb), ships (AIS) and APRS stations drawn on top.

The tiles come through the TileCache, which keeps them on disk, serves the stale copy when the server cannot be
reached and never bulk downloads from tile.openstreetmap.org. The attribution is always drawn in a corner.
Tiles are fetched on a worker thread, so the window never waits for the network.

Aircraft come from readsb's aircraft.json when the readsb service is already running; the map never starts it.
Ships and APRS run their own receiver from the buttons on the tab, and only one program can hold the dongle, so
starting one stops the other. Positions are each sender's own report, never a guess from signal strength.

Covered ground (ops_gui/coverage.py) shades where the owner's saved tracks have been. It is off until switched on.

Flock sightings (off until switched on) marks where the camera watch heard a possible camera, from its own private
file. A mark is where the uConsole was, not where the camera is.

Live now (off until ticked, and only offered while the Together tab is switched on) shows how many people are on
to.gether.earth, by coarse place. It asks at most once a minute, and only while the map is showing.

Offline maps (the key under the map) opens the controls that save an area, in place of the map. It was a tab of its
own once, and its old name still opens it. Going back to the map, or leaving the tab, stops a download.

Everything above build() is pure, so it can be tested without a window. Receive only.
"""
import collections
import math
import os
import queue
import threading
import time
from pathlib import Path

from ops_agent import aircraft, flock_log, maplayer, tiles

TAB = "Map"
TILE = 256
MIN_ZOOM, MAX_ZOOM = 2, tiles.MAX_ZOOM
DEFAULT_VIEW = {"lat": 53.38, "lon": -1.47, "z": 10}
PIXMAPS_KEPT = 300
LAYERS = (("adsb", "Aircraft"), ("ais", "Ships"), ("aprs", "APRS"), ("hfdl", "HFDL"))
OFFLINE_HINT = "Offline, cached tiles only"
COVERAGE_EVERY = 30                 # seconds between looks for new or longer tracks while the shading is on
COVERAGE_ALPHA = 120
LIVE_EVERY = 60                      # seconds between looks at Live now
LIVE_COLOUR = "#3ddc97"
FLOCK_COLOUR = "#c8f04a"
FLOCK_NAMES_Z = 13                   # dates are only drawn from this zoom in, or they pile up
FLOCK_EVERY = 5                      # seconds between looks for new sightings while the layer is on
STALE_ALPHA = 0.5
DISTRESS = "#ff4040"

# Our own plane outline, pointing north, in a 24 px box centred on 0, 0: a body, swept wings and a tail.
PLANE = ((0, -11), (2, -4), (10, 1), (10, 3), (2, 1), (1.5, 7), (4.5, 9.5), (4.5, 11), (0, 10),
         (-4.5, 11), (-4.5, 9.5), (-1.5, 7), (-2, 1), (-10, 3), (-10, 1), (-2, -4))


def world_px(lat, lon, z):
    """Web Mercator pixel position at zoom z (256 px tiles)."""
    lat = max(-85.05112878, min(85.05112878, lat))
    n = TILE * (1 << z)
    x = (lon + 180.0) / 360.0 * n
    r = math.radians(lat)
    y = (1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * n
    return x, y


def lonlat_of(px, py, z):
    n = TILE * (1 << z)
    lon = px / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * py / n))))
    return lat, lon


def to_screen(lat, lon, view, w, h):
    cx, cy = world_px(view["lat"], view["lon"], view["z"])
    x, y = world_px(lat, lon, view["z"])
    return x - cx + w / 2, y - cy + h / 2


def visible_tiles(view, w, h):
    """[(x, y, screen_x, screen_y)] for every tile on screen. x wraps round the world; rows off the map are left out."""
    z = view["z"]
    n = 1 << z
    cx, cy = world_px(view["lat"], view["lon"], z)
    left, top = cx - w / 2, cy - h / 2
    out = []
    for ty in range(int(math.floor(top / TILE)), int(math.floor((top + h) / TILE)) + 1):
        if not 0 <= ty < n:
            continue
        for tx in range(int(math.floor(left / TILE)), int(math.floor((left + w) / TILE)) + 1):
            out.append((tx % n, ty, tx * TILE - left, ty * TILE - top))
    return out


def pan(view, dx, dy):
    """The view moved by dx, dy screen pixels (drag right shows what is to the west)."""
    cx, cy = world_px(view["lat"], view["lon"], view["z"])
    n = TILE * (1 << view["z"])
    lat, lon = lonlat_of((cx - dx) % n, min(max(cy - dy, 0), n), view["z"])
    return dict(view, lat=lat, lon=lon)


def zoom(view, step):
    return dict(view, z=max(MIN_ZOOM, min(MAX_ZOOM, int(view["z"]) + step)))


def view_bbox(view, w, h):
    """(west, south, east, north) of the screen."""
    north, west = lonlat_of(*_corner(view, w, h, -1), view["z"])
    south, east = lonlat_of(*_corner(view, w, h, 1), view["z"])
    return west, south, east, north


def _corner(view, w, h, sign):
    cx, cy = world_px(view["lat"], view["lon"], view["z"])
    n = TILE * (1 << view["z"])
    return min(max(cx + sign * w / 2, 0), n - 1e-6), min(max(cy + sign * h / 2, 0), n - 1e-6)


def plane_points(course):
    """PLANE turned to a course in degrees (None counts as north)."""
    a = math.radians(course or 0.0)
    c, s = math.cos(a), math.sin(a)
    return [(x * c - y * s, x * s + y * c) for x, y in PLANE]


def load_view(settings):
    v = (settings or {}).get("map_view")
    try:
        lat, lon, z = float(v["lat"]), float(v["lon"]), int(v["z"])
    except (TypeError, KeyError, ValueError):
        return dict(DEFAULT_VIEW)
    if not maplayer.valid_position(lat, lon) or not MIN_ZOOM <= z <= MAX_ZOOM:
        return dict(DEFAULT_VIEW)
    return {"lat": lat, "lon": lon, "z": z}


def look(rec):
    """(colour, alpha, shape) for a record: 'plane', 'ship' or 'dot'. None leaves it off the map."""
    src = rec.get("source")
    d = rec.get("details") or {}
    if src == "adsb":
        if rec["age_s"] >= aircraft.HEARD_S:
            return None
        alpha = aircraft.fade(rec["age_s"] + (d.get("seen_pos") or 0))
        col = DISTRESS if d.get("emergency") else aircraft.colour(d.get("altitude_ft"))
        return col, alpha, "plane"
    alpha = STALE_ALPHA if rec.get("stale") else 1.0
    if rec.get("kind") == "distress":
        return DISTRESS, 1.0, "ship"
    if src == "hfdl":
        return aircraft.colour(None), alpha, "plane"
    if src == "ais":
        return ("#ffe066" if rec.get("kind") == "aid" else "#5ab0ff"), alpha, "ship"
    return "#d98aff", alpha, "dot"


DRONE_COLOUR, OPERATOR_COLOUR = "#ff6ad5", "#ffa94d"


def drone_marks(win):
    """[(label, drone (lat, lon) or None, operator (lat, lon) or None)] from the Bluetooth page's Remote ID
    tracker (drones_view), or [] before that page exists. The page sets win.drone_records."""
    from . import drones_view
    get = getattr(win, "drone_records", None)
    if not callable(get):
        return []
    return drones_view.map_marks(get())


def flock_words(rows, error=""):
    """What the map says under the layer. None for `rows` means the file is still being read."""
    if error:
        return "The saved Flock sightings could not be read. Delete them to start again."
    if rows is None:
        return "Reading saved Flock sightings..."
    if not rows:
        return ("No Flock sightings saved. They are kept while the Flock camera watch is on in Settings and the GPS "
                "has a fix.")
    return (f"{len(rows)} place{'' if len(rows) == 1 else 's'} where a possible Flock camera was heard. A match is a "
            "hint, not proof, and a mark is where the uConsole was.")


def flock_label(row):
    return time.strftime("Flock? %d %b", time.localtime(row["last"]))


def track_row(rec):
    """A compact contact label with the known motion and time since its last report."""
    name = rec.get("label") or rec["key"]
    motion = []
    if rec.get("speed_kn") is not None:
        motion.append(f"{rec['speed_kn']:g} kn")
    if rec.get("course") is not None:
        motion.append(f"{rec['course'] % 360:g}°")
    age = max(0, int(rec["age_s"]))
    if age < 60:
        heard = f"{age}s ago"
    elif age < 3600:
        heard = f"{age // 60}m ago"
    else:
        heard = f"{age // 3600}h ago"
    return name + "\n" + "  ".join([*motion, heard])


def track_list(records, shown):
    """The contacts currently drawn on the map, in stable label and key order."""
    return sorted((rec for rec in records if shown.get(rec["source"], True) and look(rec) is not None),
                  key=lambda rec: ((rec.get("label") or rec["key"]).casefold(), rec["key"]))


def step_selection(keys, selected, step):
    """Walk the visible keys, clamping at either end and handling an expired selection."""
    if not keys:
        return None
    if selected not in keys:
        return keys[0] if step >= 0 else keys[-1]
    return keys[max(0, min(len(keys) - 1, keys.index(selected) + step))]


def sidebar_expanded(settings):
    return (settings or {}).get("map_sidebar_expanded") is True


def imagery_caches(cache_dir):
    """Separate, offline-only XYZ PNG folders inside the existing tile cache."""
    return [tiles.TileCache(cache_dir=os.path.join(cache_dir, name)) for name in ("satellite", "aerial")]


def satellite_tile(cache_dir, z, x, y):
    for cache in imagery_caches(cache_dir):
        data = cache.cached(z, x, y)
        if data and data != tiles.TILE_BLANK:
            return data
    return None


def available_views(cache_dir):
    """Offer satellite only when a real imagery tile is cached at valid XYZ coordinates."""
    for cache in imagery_caches(cache_dir):
        for path in Path(cache.cache_dir).glob("*/*/*.png"):
            try:
                z, x, y = map(int, (path.parent.parent.name, path.parent.name, path.stem))
            except ValueError:
                continue
            data = cache.cached(z, x, y)
            if data and data != tiles.TILE_BLANK:
                return ("map", "satellite")
    return ("map",)


def tile_settings(settings):
    """Keyword arguments for TileCache from the saved settings."""
    s = settings or {}
    kw = {"upstream": s.get("map_tile_url") or tiles.DEFAULT_UPSTREAM,
          "cache_dir": s.get("map_cache_dir") or tiles.DEFAULT_CACHE}
    try:
        kw["max_bytes"] = max(16, int(s.get("map_cache_mb") or 512)) * 1024 * 1024
    except (TypeError, ValueError):
        kw["max_bytes"] = tiles.DEFAULT_MAX_BYTES
    contact = (s.get("map_contact") or "").strip()
    kw["user_agent"] = tiles.USER_AGENT + (" " + contact if contact else "")
    return kw


_cache = {"key": None, "cache": None}


def shared_cache(settings):
    """One TileCache for the tab and Settings, rebuilt when the tile settings change."""
    kw = tile_settings(settings)
    key = tuple(sorted(kw.items()))
    if _cache["key"] != key:
        _cache["key"], _cache["cache"] = key, tiles.TileCache(**kw)
    return _cache["cache"]


def wanted(settings):
    """Whether the Map tab is shown. Anyone who only had Offline maps on, and never chose about the Map, gets the Map:
    it is where Offline maps is now."""
    chosen = (settings or {}).get("map_tab")
    return bool((settings or {}).get("offline_tiles") if chosen is None else chosen)


def save_setting(win, key, value):
    from . import data
    win.settings[key] = value
    data.save_settings(dict(data.load_settings(), **{key: value}))


# ---- the window ------------------------------------------------------------------------------------------------

def build(win):
    from PyQt6.QtCore import QObject, QPointF, QRect, Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QPolygonF
    from PyQt6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                                 QPushButton, QStackedWidget, QVBoxLayout, QWidget)
    from ops_agent import ais, aprs

    from . import coverage, style, tiles_panel

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        """Live surface and text colours for the active theme and skin."""
        return style.TOKENS[theme()]

    class Signals(QObject):
        tile = pyqtSignal(object, bytes)
        ground = pyqtSignal(object)
        live = pyqtSignal(object)
        flock = pyqtSignal(object, str)

    store = maplayer.TrackStore()
    signals = Signals()

    class Canvas(QWidget):
        def __init__(self):
            super().__init__()
            self.view = load_view(win.settings)
            self.pixmaps = collections.OrderedDict()
            self.asked = set()
            self.jobs = queue.Queue()
            self.drag = None
            self.mode = "map"
            self.selected_key = None
            self.sidebar_open = False
            self.shown = {k: True for k, _ in LAYERS}
            self.setMinimumSize(200, 150)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.covering = False
            self.live = []                              # [(lat, lon, label)] from Together, while the layer is on
            self.flock = []                             # the saved Flock sightings, while the layer is on
            self.ground, self.ground_tiles, self.ground_words = None, collections.OrderedDict(), (None, "")
            self.reader, self.reading = coverage.Reader(), None
            self.closing = threading.Event()
            signals.ground.connect(self.got_ground)
            signals.tile.connect(self.got_tile)
            self.worker_thread = threading.Thread(target=self.worker, daemon=True)
            self.worker_thread.start()

        def worker(self):
            while True:
                job = self.jobs.get()
                if job is None:          # shutdown sentinel
                    return
                mode, z, x, y = job
                if mode != self.mode:
                    signals.tile.emit(job, b"")
                    continue
                try:
                    cache = shared_cache(win.settings)
                    data = (satellite_tile(cache.cache_dir, z, x, y) if mode == "satellite"
                            else cache.get(z, x, y))
                except Exception:
                    data = None
                signals.tile.emit(job, data or b"")

        def shutdown(self):
            """Stop the tile worker and wait for it, so destroying the page leaves no thread blocked on the queue."""
            if self.worker_thread is not None and self.worker_thread.is_alive():
                self.jobs.put(None)
                self.worker_thread.join(timeout=2)
            self.closing.set()
            if self.reading is not None:
                self.reading.join(timeout=2)

        def read_ground(self):
            """Look for new or changed tracks on a thread, one look at a time."""
            if self.closing.is_set() or (self.reading is not None and self.reading.is_alive()):
                return

            def work():
                ground = self.reader.read(self.closing.is_set)
                if ground is not None and not self.closing.is_set():
                    signals.ground.emit(ground)

            self.reading = threading.Thread(target=work, daemon=True)
            self.reading.start()

        def got_ground(self, ground):
            if ground is not self.ground:
                self.ground, self.ground_words = ground, (None, "")
                self.ground_tiles.clear()
                self.update()

        def set_covering(self, on):
            self.covering = on
            if on:
                self.read_ground()
            self.update()

        def ground_tile(self, z, x, y, colour):
            """One map tile of covered ground, a dot a cell, or None when there is none. Drawn once and kept."""
            key = (z, x, y, colour)
            if key not in self.ground_tiles:
                across, cells = self.ground.tile(z, x, y)
                image = None
                if cells:
                    image = QImage(across, across, QImage.Format.Format_ARGB32)
                    image.fill(0)
                    c = QColor(colour)
                    c.setAlpha(COVERAGE_ALPHA)
                    for cx, cy in cells:
                        image.setPixel(cx, cy, c.rgba())
                self.ground_tiles[key] = image
                while len(self.ground_tiles) > PIXMAPS_KEPT:
                    self.ground_tiles.popitem(last=False)
            self.ground_tiles.move_to_end(key)
            return self.ground_tiles[key]

        def ground_note(self):
            """The words for the shading, worked out again only when the view or the tracks change."""
            key = (*self.view.values(), self.width(), self.height())
            if self.ground_words[0] != key:
                self.ground_words = key, coverage.words(self.ground, self.view, self.width(), self.height())
            return self.ground_words[1]

        def got_tile(self, key, data):
            self.asked.discard(key)
            pm = QPixmap()
            if data and pm.loadFromData(data):
                self.pixmaps[key] = pm
                while len(self.pixmaps) > PIXMAPS_KEPT:
                    self.pixmaps.popitem(last=False)
                self.update()

        def paintEvent(self, _event):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillRect(self.rect(), QColor(tok()["bg"]))
            w, h, z = self.width(), self.height(), self.view["z"]
            for x, y, sx, sy in visible_tiles(self.view, w, h):
                key = (self.mode, z, x, y)
                pm = self.pixmaps.get(key)
                if pm is not None:
                    self.pixmaps.move_to_end(key)
                    p.drawPixmap(int(sx), int(sy), TILE, TILE, pm)
                elif key not in self.asked:
                    self.asked.add(key)
                    self.jobs.put(key)
            if self.covering and self.ground is not None:
                for x, y, sx, sy in visible_tiles(self.view, w, h):
                    image = self.ground_tile(z, x, y, tok()["accent"])
                    if image is not None:
                        p.drawImage(QRect(int(sx), int(sy), TILE, TILE), image)
            for rec in store.records():
                if not self.shown.get(rec.get("source"), True):
                    continue
                got = look(rec)
                if got is None:
                    continue
                col, alpha, shape = got
                c = QColor(col)
                c.setAlphaF(alpha)
                track = rec.get("track") or []
                if len(track) > 1:
                    tc = QColor(c)
                    tc.setAlphaF(alpha * 0.5)
                    p.setPen(QPen(tc, 1.5))
                    pts = [QPointF(*to_screen(la, lo, self.view, w, h)) for _, la, lo in track]
                    p.drawPolyline(QPolygonF(pts))
                sx, sy = to_screen(rec["lat"], rec["lon"], self.view, w, h)
                if not (-30 <= sx <= w + 30 and -30 <= sy <= h + 30):
                    continue
                if self.sidebar_open and rec["key"] == self.selected_key:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(tok()["bg"]), 5))
                    p.drawEllipse(QPointF(sx, sy), 16, 16)
                    p.setPen(QPen(QColor(tok()["accent"]), 3))
                    p.drawEllipse(QPointF(sx, sy), 16, 16)
                p.setPen(QPen(QColor(0, 0, 0, int(255 * alpha)), 1))
                p.setBrush(c)
                if shape == "plane":
                    p.drawPolygon(QPolygonF([QPointF(sx + a, sy + b) for a, b in plane_points(rec.get("course"))]))
                elif shape == "ship":
                    a = math.radians(rec.get("course") or 0)
                    pts = [(0, -8), (5, 6), (-5, 6)]
                    p.drawPolygon(QPolygonF([QPointF(sx + x * math.cos(a) - y * math.sin(a),
                                                     sy + x * math.sin(a) + y * math.cos(a)) for x, y in pts]))
                else:
                    p.drawEllipse(QPointF(sx, sy), 4, 4)
                p.setPen(c)
                p.drawText(QPointF(sx + 12, sy + 4), rec.get("label") or "")
            for row in self.flock:
                sx, sy = to_screen(row["lat"], row["lon"], self.view, w, h)
                if -30 <= sx <= w + 30 and -30 <= sy <= h + 30:
                    p.setPen(QPen(QColor(0, 0, 0), 4))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawRect(int(sx) - 6, int(sy) - 6, 12, 12)
                    p.setPen(QPen(QColor(FLOCK_COLOUR), 2))
                    p.drawRect(int(sx) - 6, int(sy) - 6, 12, 12)
                    if z >= FLOCK_NAMES_Z:
                        p.drawText(QPointF(sx + 12, sy + 4), flock_label(row))
            for lat, lon, label in self.live:
                spot = QPointF(*to_screen(lat, lon, self.view, w, h))
                p.setPen(QPen(QColor(LIVE_COLOUR), 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(spot, 9, 9)
                p.drawText(QPointF(spot.x() + 14, spot.y() + 4), label)
            # Unverified Remote ID. A ground point may be a takeoff site, not a person.
            for label, drone, op in drone_marks(win):
                dpt = QPointF(*to_screen(*drone, self.view, w, h)) if drone else None
                opt = QPointF(*to_screen(*op, self.view, w, h)) if op else None
                p.setPen(QPen(QColor(0, 0, 0), 1))
                if opt is not None:
                    p.setBrush(QColor(OPERATOR_COLOUR))
                    p.drawRect(int(opt.x()) - 4, int(opt.y()) - 4, 8, 8)
                    p.setPen(QColor(OPERATOR_COLOUR))
                    p.drawText(QPointF(opt.x() + 12, opt.y() + 4), "Ground point ?")
                if dpt is not None:
                    p.setBrush(QColor(DRONE_COLOUR))
                    p.drawPolygon(QPolygonF([QPointF(dpt.x(), dpt.y() - 7), QPointF(dpt.x() + 7, dpt.y()),
                                             QPointF(dpt.x(), dpt.y() + 7), QPointF(dpt.x() - 7, dpt.y())]))
                    p.setPen(QColor(DRONE_COLOUR))
                    p.drawText(QPointF(dpt.x() + 12, dpt.y() + 4), "Remote ID ?")
            t = tok()
            chip = QColor(t["card"])
            chip.setAlpha(210)                          # let the map show faintly through the attribution chip
            p.setPen(QColor(t["text"]))
            p.setBrush(chip)
            note = tiles.ATTRIBUTION
            if self.mode == "satellite":
                hint = "Satellite (cached only)"
                metrics = p.fontMetrics()
                r = metrics.boundingRect(hint)
                y = h - metrics.height() - 12
                p.drawRect(w - r.width() - 10, y - r.height(), r.width() + 10, r.height() + 6)
                p.drawText(w - r.width() - 5, y, hint)
            elif shared_cache(win.settings).offline:
                note += "   " + OFFLINE_HINT
            r = p.fontMetrics().boundingRect(note)
            p.drawRect(w - r.width() - 10, h - r.height() - 6, r.width() + 10, r.height() + 6)
            p.drawText(w - r.width() - 5, h - 6, note)
            if self.covering:
                note = self.ground_note()
                r = p.fontMetrics().boundingRect(note)
                p.drawRect(0, 0, r.width() + 10, r.height() + 6)
                p.drawText(5, r.height(), note)
            p.end()

        def remember(self):
            save_setting(win, "map_view", dict(self.view))

        def mousePressEvent(self, e):
            if e.button() != Qt.MouseButton.LeftButton:
                return
            self.drag = e.position()

        def mouseMoveEvent(self, e):
            if e.buttons() != Qt.MouseButton.LeftButton:
                return
            if self.drag is not None:
                d = e.position() - self.drag
                self.drag = e.position()
                self.view = pan(self.view, d.x(), d.y())
                self.update()

        def mouseReleaseEvent(self, e):
            if e.button() != Qt.MouseButton.LeftButton:
                return
            if self.drag is not None:
                self.drag = None
                self.remember()

        def wheelEvent(self, e):
            self.step(1 if e.angleDelta().y() > 0 else -1)

        def keyPressEvent(self, e):
            k = e.key()
            moves = {Qt.Key.Key_Left: (64, 0), Qt.Key.Key_Right: (-64, 0), Qt.Key.Key_Up: (0, 64),
                     Qt.Key.Key_Down: (0, -64)}
            if k in moves:
                self.view = pan(self.view, *moves[k])
                self.update()
                self.remember()
            elif k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                self.step(1)
            elif k == Qt.Key.Key_Minus:
                self.step(-1)
            else:
                super().keyPressEvent(e)

        def step(self, s):
            self.view = zoom(self.view, s)
            self.update()
            self.remember()

    page, view = QStackedWidget(), QWidget()        # the map, and in its place Offline maps once it is opened
    page.addWidget(view)
    outer = QVBoxLayout(view)
    bar = QHBoxLayout()
    canvas = Canvas()

    class Tracks(QListWidget):
        _menu_key = None

        def mousePressEvent(self, event):
            # QListWidget otherwise changes the current item before Qt requests a menu.
            if event.button() == Qt.MouseButton.RightButton:
                event.accept()
                return
            super().mousePressEvent(event)

        def contextMenuEvent(self, event):
            show_menu = getattr(win, "_show_context_menu", None)
            item = self.itemAt(event.pos())
            if item is None or not show_menu:
                event.ignore()
                return
            event.accept()
            self._menu_key = item.data(Qt.ItemDataRole.UserRole)
            try:
                show_menu(self, event.globalPos(), [("centre", "Centre map on track")])
            finally:
                self._menu_key = None

        def menu_do(self, action):
            # A refresh can rebuild the list while the menu is open. Never centre a replacement row.
            key = self._menu_key
            if action != "centre" or key is None or not any(rec["key"] == key for rec in store.records()):
                return
            for row in range(self.count()):
                if self.item(row).data(Qt.ItemDataRole.UserRole) == key:
                    if row == self.currentRow():
                        self.nav_activate()
                    else:
                        self.setCurrentRow(row)
                    return

        def nav_move(self, direction):
            if direction in ("left", "right"):
                canvas.step(1 if direction == "right" else -1)
            else:
                keys = [self.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.count())]
                key = step_selection(keys, canvas.selected_key, 1 if direction == "down" else -1)
                if key is not None:
                    self.blockSignals(True)
                    self.setCurrentRow(keys.index(key))
                    self.blockSignals(False)
                    select_contact(self.currentItem(), centre=False)
            return True

        def nav_activate(self):
            select_contact(self.currentItem())

        def keyPressEvent(self, event):
            directions = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down",
                          Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right"}
            key = event.key()
            if key in directions:
                self.nav_move(directions[key])
            elif key in (Qt.Key.Key_A, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.nav_activate()
            elif key == Qt.Key.Key_Space:
                if not event.isAutoRepeat() and track_radio_btn.isEnabled():
                    track_radio_btn.click()
            else:
                super().keyPressEvent(event)

    sidebar = Tracks()
    sidebar.setAccessibleName("Map tracks")
    sidebar.setToolTip("Up/Down: select track | A or Enter: centre | Left/Right: zoom | Space: Start/Stop")
    track_radio_btn = QPushButton("Start")
    track_radio_btn.setAccessibleName("Selected track receiver Start/Stop")
    track_radio_btn.setEnabled(False)
    track_radio_btn.hide()
    sidebar.setWordWrap(True)
    sidebar.setMinimumWidth(140)
    sidebar.setMaximumWidth(280)
    sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    contacts_btn = QPushButton("Show contacts")
    contacts_btn.setCheckable(True)
    satellite_btn = QPushButton("Satellite")
    satellite_btn.setCheckable(True)
    satellite_btn.setToolTip("Offline imagery in satellite/z/x/y.png or aerial/z/x/y.png inside the map tile cache")

    ground_btn = QPushButton("Covered ground")
    ground_btn.setCheckable(True)
    ground_btn.setToolTip(coverage.TOOLTIP)

    flock_btn = QPushButton("Flock sightings")
    flock_btn.setCheckable(True)
    flock_btn.setChecked((win.settings or {}).get("map_flock") is True)
    flock_btn.setToolTip("Mark where the Flock camera watch heard a possible camera. The list is kept on this uConsole.")

    def toggle_ground(on):
        canvas.set_covering(on)
        save_setting(win, "map_coverage", on)

    def refresh_contacts():
        if not canvas.sidebar_open:
            return
        records = track_list(store.records(), canvas.shown)
        role = Qt.ItemDataRole.UserRole
        keys = [rec["key"] for rec in records]
        if canvas.selected_key not in keys:
            canvas.selected_key = None
        sidebar.blockSignals(True)
        scroll = sidebar.verticalScrollBar().value()
        if keys != [sidebar.item(i).data(role) for i in range(sidebar.count())]:
            sidebar.clear()
            for key in keys:
                item = QListWidgetItem()
                item.setData(role, key)
                sidebar.addItem(item)
        for i, rec in enumerate(records):
            item = sidebar.item(i)
            item.setText(track_row(rec))
            if rec["key"] == canvas.selected_key:
                sidebar.setCurrentItem(item)
        sidebar.verticalScrollBar().setValue(scroll)
        sidebar.blockSignals(False)
        refresh_track_radio()

    def select_contact(item, centre=True):
        if item is None:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        for rec in store.records():
            if rec["key"] == key:
                canvas.selected_key = key
                if centre and (canvas.view["lat"], canvas.view["lon"]) != (rec["lat"], rec["lon"]):
                    canvas.view = dict(canvas.view, lat=rec["lat"], lon=rec["lon"])
                    canvas.remember()
                canvas.update()
                break
        refresh_track_radio()

    def set_sidebar(expanded):
        canvas.sidebar_open = expanded
        sidebar.setVisible(expanded)
        track_radio_btn.setVisible(expanded)
        contacts_btn.setText("Hide contacts" if expanded else "Show contacts")
        refresh_contacts()
        canvas.update()

    def toggle_sidebar(expanded):
        set_sidebar(expanded)
        save_setting(win, "map_sidebar_expanded", expanded)
        if expanded:
            sidebar.setFocus()

    def set_mode(satellite):
        canvas.mode = "satellite" if satellite else "map"
        canvas.update()

    def refresh_views():
        enabled = "satellite" in available_views(tile_settings(win.settings)["cache_dir"])
        satellite_btn.setEnabled(enabled)
        if not enabled:
            satellite_btn.setChecked(False)
            for key in list(canvas.pixmaps):
                if key[0] == "satellite":
                    del canvas.pixmaps[key]

    def refresh_style():
        # Fonts and control styling come from the active application stylesheet in style.py.
        t = tok()
        sheet = (f"QListWidget {{ background: {t['field']}; color: {t['text']}; "
                 f"border: 1px solid {t['border']}; }} "
                 f"QListWidget::item {{ padding: 4px; border-bottom: 1px solid {t['border']}; }} "
                 f"QListWidget::item:selected {{ background: {t['accent']}; "
                 f"color: {style.readable_text(t['accent'])}; }}")
        if sidebar.styleSheet() != sheet:
            sidebar.setStyleSheet(sheet)

    sidebar.currentItemChanged.connect(lambda item, _: select_contact(item))
    sidebar.itemClicked.connect(lambda item: select_contact(item))
    contacts_btn.setChecked(sidebar_expanded(win.settings))
    contacts_btn.toggled.connect(toggle_sidebar)
    satellite_btn.toggled.connect(set_mode)
    ground_btn.setChecked((win.settings or {}).get("map_coverage") is True)
    canvas.set_covering(ground_btn.isChecked())
    ground_btn.toggled.connect(toggle_ground)
    refresh_views()
    refresh_style()

    for key, label in LAYERS:
        box = QCheckBox(label)
        box.setChecked(True)
        box.toggled.connect(lambda on, k=key: (canvas.shown.__setitem__(k, on), refresh_contacts(), canvas.update()))
        bar.addWidget(box)
    live_box = QCheckBox("Live now")
    live_box.setToolTip("How many people are on to.gether.earth, by coarse place. Uses the network.")
    live_box.setChecked((win.settings or {}).get("map_live_now") is True)
    live_box.setVisible(getattr(win, "together_on", False))
    bar.addWidget(live_box)
    zoom_in, zoom_out = QPushButton("+"), QPushButton("-")
    zoom_in.clicked.connect(lambda: canvas.step(1))
    zoom_out.clicked.connect(lambda: canvas.step(-1))
    ships_btn, aprs_btn = QPushButton("Listen for ships"), QPushButton("Listen for APRS")
    for b in (zoom_in, zoom_out, ships_btn, aprs_btn):
        bar.addWidget(b)
    bar.addStretch(1)
    status = QLabel("")
    status.setWordWrap(True)
    outer.addLayout(bar)
    body = QHBoxLayout()
    body.addWidget(sidebar)
    body.addWidget(canvas, 1)
    outer.addLayout(body, 1)
    outer.addWidget(status)
    live_note = QLabel("")
    live_note.setTextFormat(Qt.TextFormat.PlainText)
    live_note.setWordWrap(True)
    live_note.hide()
    outer.addWidget(live_note)
    flock_row = QWidget()
    flock_lay = QHBoxLayout(flock_row)
    flock_lay.setContentsMargins(0, 0, 0, 0)
    flock_note, flock_delete = QLabel(""), QPushButton("Delete sightings")
    flock_note.setWordWrap(True)
    flock_lay.addWidget(flock_note, 1)
    flock_lay.addWidget(flock_delete)
    flock_row.setVisible(flock_btn.isChecked())
    outer.addWidget(flock_row)
    controls = QHBoxLayout()
    controls.addWidget(contacts_btn)
    controls.addWidget(track_radio_btn)
    controls.addWidget(satellite_btn)
    controls.addWidget(ground_btn)
    controls.addWidget(flock_btn)
    offline_btn = QPushButton("Offline maps")
    offline_btn.setToolTip("Save the map around its centre, for use with no signal")
    offline_btn.clicked.connect(lambda: show_offline(True))
    controls.addWidget(offline_btn, 1)
    outer.addLayout(controls)
    offline = {}

    def show_offline(on):
        """Open Offline maps in place of the map, or go back to the map, which stops a running download."""
        if on and not offline:
            part = QWidget()
            lay = QVBoxLayout(part)
            top = QHBoxLayout()
            back = QPushButton("Back to map")
            back.clicked.connect(lambda: show_offline(False))
            area, activate, deactivate = tiles_panel.build_panel(win, lambda: (canvas.view["lat"], canvas.view["lon"]))
            top.addWidget(back)
            top.addSpacing(12)
            top.addWidget(area.panel.title, 1)      # beside the key, so the progress and its words fit a short screen
            lay.addLayout(top)
            lay.setSpacing(0)
            lay.addWidget(area, 1)
            style.crisp_fonts(part)
            page.addWidget(part)
            offline.update(on=activate, off=deactivate, panel=area.panel)
            page.offline, page.back_btn = area.panel, back
        if on != (page.currentWidget() is not view):
            page.setCurrentIndex(1 if on else 0)
            offline["on" if on else "off"]()
        elif not on:
            return
        if page.isVisible():
            (offline["panel"].estimate_btn if on else offline_btn).setFocus()

    feed = ais.AisFeed(store)
    work_dir = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "uconsole-ops-map")
    radio = {"ais": None, "aprs": None, "hfdl": None, "log": None}

    def selected_source():
        return next((rec["source"] for rec in track_list(store.records(), canvas.shown)
                     if rec["key"] == canvas.selected_key), None)

    def hfdl_card():
        decoder = getattr(win, "dec_widget", None)
        return next((card for card in getattr(decoder, "cards", ()) if card.spec.key == "hfdl"), None)

    def needs_aprs():
        if radio["aprs"] is not None or not callable(getattr(win, "show_decoder_feature", None)):
            return False
        from . import decoders_panel as dp
        return not dp.decoder_status(next(s for s in dp.DECODERS if s.key == "aprs"))[0]

    def refresh_track_radio():
        setup = needs_aprs()
        if radio["aprs"] is None:
            aprs_btn.setText("Set up APRS" if setup else "Listen for APRS")
        source = selected_source()
        card = hfdl_card() if source == "hfdl" else None
        enabled = source in ("ais", "aprs") or card is not None
        running = card.running() if card is not None else radio.get(source) is not None
        track_radio_btn.setEnabled(enabled)
        track_radio_btn.setText("Stop" if running else "Set up" if source == "aprs" and setup else "Start")
        track_radio_btn.setToolTip("readsb is managed externally" if source == "adsb" else
                                   "Start or stop the selected track's receiver (Space)")

    def toggle_track_radio():
        source = selected_source()
        if source in ("ais", "aprs"):
            toggle(source)
        elif source == "hfdl":
            card = hfdl_card()
            if card is not None:
                if not card.running():
                    stop_all()
                card.toggle()
                radio["hfdl"] = card if card.running() else None
                status.setText(card.message)
        refresh_track_radio()

    def stop_all():
        for k in ("ais", "aprs"):
            if radio[k] is not None:
                radio[k].stop()
                radio[k] = None
        if radio["hfdl"] is not None:
            radio["hfdl"].stop()
            radio["hfdl"] = None
        radio["log"] = None
        ships_btn.setText("Listen for ships")
        aprs_btn.setText("Listen for APRS")

    def toggle(kind):
        if kind == "aprs" and radio[kind] is None:
            from . import decoders_panel as dp
            dp.clear_tool_cache()
        if kind == "aprs" and needs_aprs():
            if any(radio[key] is not None for key in ("ais", "hfdl")):
                status.setText("Stop listening before opening APRS setup.")
                return
            win.show_decoder_feature("aprs")
            return
        was = radio[kind] is not None
        stop_all()
        if was:
            status.setText("Stopped")
            refresh_track_radio()
            return
        if kind == "ais":
            runner = ais.AisRunner(feed)
        else:
            os.makedirs(work_dir, mode=0o700, exist_ok=True)
            runner = aprs.AprsRunner(work_dir, region=int((win.settings or {}).get("aprs_region") or 1))
        ok, msg = runner.start()
        status.setText(msg)
        if ok:
            radio[kind] = runner
            if kind == "aprs":
                radio["log"] = aprs.AprsLog(store, runner.log_dir)
            (ships_btn if kind == "ais" else aprs_btn).setText("Stop listening")

        refresh_track_radio()

    track_radio_btn.clicked.connect(toggle_track_radio)
    set_sidebar(contacts_btn.isChecked())
    ships_btn.clicked.connect(lambda: toggle("ais"))
    aprs_btn.clicked.connect(lambda: toggle("aprs"))

    live = {"at": None, "busy": False}

    def live_wanted():
        return live_box.isChecked() and bool(getattr(win, "together_on", False))

    def live_tick():
        """Ask Together again when it is time. Nothing is asked while the layer, the tab or the map is off."""
        live_box.setVisible(bool(getattr(win, "together_on", False)))
        if not live_wanted():
            if canvas.live or live_note.isVisible():
                canvas.live = []
                live_note.hide()
                canvas.update()
            return
        now = time.monotonic()
        unseen = not view.isVisible() or getattr(win, "presentation_suspended", False)
        if unseen or live["busy"] or (live["at"] is not None and now - live["at"] < LIVE_EVERY):
            return
        live["at"], live["busy"] = now, True
        from . import together_panel
        client = together_panel.shared(win).client

        def work():
            answer = client.live()
            try:
                signals.live.emit(answer)
            except RuntimeError:                        # the app has closed since
                pass

        threading.Thread(target=work, daemon=True).start()

    def got_live(answer):
        from ops_agent import together
        live["busy"] = False
        if not live_wanted():
            return
        people, canvas.live = together.live_marks(answer.data)
        text = f"Live now: {people} on the map. " + " ".join(together.credit_lines(answer.data)[:1])
        live_note.setText(" ".join(x for x in (text if answer.data else "", answer.note) if x))
        live_note.show()
        canvas.update()

    def toggle_live(on):
        save_setting(win, "map_live_now", on)
        live_tick()

    signals.live.connect(got_live)
    live_box.toggled.connect(toggle_live)

    sightings = {"at": None, "busy": False, "stamp": None, "rows": None}

    def flock_tick():
        """Read the saved sightings again on a thread when the file has changed. Nothing is read while the layer or
        the map is off."""
        now = time.monotonic()
        if (not flock_btn.isChecked() or not view.isVisible() or sightings["busy"]
                or (sightings["at"] is not None and now - sightings["at"] < FLOCK_EVERY)):
            return
        sightings["at"], sightings["busy"] = now, True
        known = sightings["stamp"], sightings["rows"]

        def work():
            error = ""
            try:
                try:
                    st = os.stat(flock_log.path())
                    stamp = st.st_ino, st.st_size, st.st_mtime_ns
                except FileNotFoundError:
                    stamp = ()
                rows = known[1] if stamp == known[0] else flock_log.read()
            except (OSError, ValueError) as exc:
                stamp, rows, error = None, [], str(exc) or "unreadable"
            try:
                signals.flock.emit((known[0], stamp, rows), error)
            except RuntimeError:                        # the app has closed since
                pass

        threading.Thread(target=work, daemon=True).start()

    def got_flock(found, error):
        was, stamp, rows = found
        sightings["busy"] = False
        if was != sightings["stamp"]:                   # deleted while it was being read
            sightings["at"] = None
            return
        sightings.update(stamp=stamp, rows=rows)
        show_flock(error)

    def show_flock(error=""):
        on, rows = flock_btn.isChecked(), sightings["rows"]
        canvas.flock = list(rows or ()) if on else []
        failed = " The last one could not be saved." if flock_log.WRITER.error and not error else ""
        flock_note.setText(flock_words(rows, error) + failed)
        flock_delete.setEnabled(bool(rows or error))
        flock_row.setVisible(on)
        canvas.update()

    def toggle_flock(on):
        save_setting(win, "map_flock", on)
        sightings["at"] = None
        show_flock()
        flock_tick()

    def delete_flock():
        if win.ask("Delete every saved Flock sighting? This cannot be undone."):
            flock_log.WRITER.clear()
            sightings.update(at=None, stamp="deleted", rows=[])
            show_flock()

    signals.flock.connect(got_flock)
    flock_btn.toggled.connect(toggle_flock)
    flock_delete.clicked.connect(delete_flock)
    show_flock()

    def tick():
        live_tick()
        flock_tick()
        if not view.isVisible() and radio["ais"] is None and radio["aprs"] is None and radio["hfdl"] is None:
            return
        planes = aircraft.read_file(store)
        decoder = getattr(win, "dec_widget", None)
        if radio["hfdl"] is not None:
            radio["hfdl"].tick()
            if not radio["hfdl"].running():
                radio["hfdl"] = None
        if decoder is not None and hasattr(decoder, "track_reports"):
            now = time.time()
            previous = {rec["key"]: rec["last_seen"] for rec in store.records(source="hfdl")}
            for key, fields, heard in decoder.track_reports(now):
                if heard > previous.get(key, 0) and now - heard <= maplayer.AGE_OUT_S:
                    store.update(key, fields, now=heard)
        feed.tick()
        if radio["log"] is not None:
            radio["log"].poll()
        if radio["ais"] is None and radio["aprs"] is None and radio["hfdl"] is None:
            status.setText("%s aircraft from readsb" % planes if planes is not None
                           else "readsb is not running, so no aircraft. Ships and APRS start from the buttons.")
        refresh_views()
        refresh_style()
        refresh_contacts()
        canvas.update()

    def look_for_tracks():
        if canvas.covering and view.isVisible():
            canvas.read_ground()

    refresh_track_radio()
    timer = QTimer(page)
    timer.timeout.connect(tick)
    timer.start(1000)
    ground_timer = QTimer(page)
    ground_timer.timeout.connect(look_for_tracks)
    ground_timer.start(COVERAGE_EVERY * 1000)
    page.destroyed.connect(lambda *_: (stop_all(), canvas.shutdown()))
    page.canvas, page.store, page.stop_all = canvas, store, stop_all
    page.flock_btn, page.flock_note, page.flock_delete = flock_btn, flock_note, flock_delete
    page.live_box, page.live_note, page.live_tick = live_box, live_note, live_tick

    def go_to(lat, lon):
        """Centre the map on a saved place (Favourites)."""
        if maplayer.valid_position(lat, lon):
            canvas.view = dict(canvas.view, lat=float(lat), lon=float(lon))
            canvas.update()
            canvas.remember()

    page.go_to, page.show_offline, page.offline_btn = go_to, show_offline, offline_btn
    return page


# ---- Settings > Map ---------------------------------------------------------------------------------------------

def build_settings(win):
    """Settings > Map: the tab switch, the tile server and cache, and an offline download of the last map view."""
    from PyQt6.QtWidgets import QCheckBox, QFormLayout, QLineEdit, QSpinBox, QVBoxLayout, QWidget

    from . import tiles_panel
    page = QWidget()
    outer = QVBoxLayout(page)
    on = QCheckBox("Show the Map tab")
    on.setChecked(wanted(win.settings))

    def flip(state):
        save_setting(win, "map_tab", bool(state))
        win.rebuild_tabs()

    on.toggled.connect(flip)
    outer.addWidget(on)
    form = QFormLayout()
    url = QLineEdit((win.settings or {}).get("map_tile_url") or tiles.DEFAULT_UPSTREAM)
    contact = QLineEdit((win.settings or {}).get("map_contact") or "")
    contact.setPlaceholderText("optional contact address for the tile server")
    size = QSpinBox()
    size.setRange(16, 8192)
    size.setSuffix(" MB")
    size.setValue(tile_settings(win.settings)["max_bytes"] // (1024 * 1024))
    url.editingFinished.connect(lambda: save_setting(win, "map_tile_url", url.text().strip()))
    contact.editingFinished.connect(lambda: save_setting(win, "map_contact", contact.text().strip()))
    size.valueChanged.connect(lambda v: save_setting(win, "map_cache_mb", int(v)))
    form.addRow("Tile server", url)
    form.addRow("Contact", contact)
    form.addRow("Cache size", size)
    outer.addLayout(form)
    outer.addWidget(tiles_panel.download_button(win, page))
    outer.addStretch(1)
    page.refresh = lambda: on.setChecked(wanted(win.settings))
    return page
