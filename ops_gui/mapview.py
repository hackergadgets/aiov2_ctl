"""
The Map tab: map tiles from ops_agent/tiles.py, with aircraft (readsb), ships (AIS) and APRS stations drawn on top.

The tiles come through the TileCache, which keeps them on disk, serves the stale copy when the server cannot be
reached and never bulk downloads from tile.openstreetmap.org. The attribution is always drawn in a corner.
Tiles are fetched on a worker thread, so the window never waits for the network.

Aircraft come from readsb's aircraft.json when the readsb service is already running; the map never starts it.
Ships and APRS run their own receiver from the buttons on the tab, and only one program can hold the dongle, so
starting one stops the other. Positions are each sender's own report, never a guess from signal strength.

Everything above build() is pure, so it can be tested without a window. Receive only.
"""
import collections
import math
import os
import queue
import threading
import time

from ops_agent import aircraft, maplayer, tiles

TAB = "Map"
TILE = 256
MIN_ZOOM, MAX_ZOOM = 2, tiles.MAX_ZOOM
DEFAULT_VIEW = {"lat": 53.38, "lon": -1.47, "z": 10}
PIXMAPS_KEPT = 300
LAYERS = (("adsb", "Aircraft"), ("ais", "Ships"), ("aprs", "APRS"))
OFFLINE_HINT = "Offline, cached tiles only"
DOWNLOAD_ZOOMS = (10, 15)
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
    if src == "ais":
        return ("#ffe066" if rec.get("kind") == "aid" else "#5ab0ff"), alpha, "ship"
    return "#d98aff", alpha, "dot"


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
    return bool((settings or {}).get("map_tab"))


def save_setting(win, key, value):
    from . import data
    win.settings[key] = value
    data.save_settings(dict(data.load_settings(), **{key: value}))


# ---- the window ------------------------------------------------------------------------------------------------

def build(win):
    from PyQt6.QtCore import QObject, QPointF, Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
    from PyQt6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
    from ops_agent import ais, aprs

    from . import style

    def tok():
        """The live colour tokens for the current theme, so the map surface and attribution follow the
        theme and the Spectral skin instead of a fixed dark fill and a white chip."""
        return style.TOKENS["light" if getattr(win, "theme", "dark") == "light" else "dark"]

    class Signals(QObject):
        tile = pyqtSignal(int, int, int, bytes)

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
            self.shown = {k: True for k, _ in LAYERS}
            self.setMinimumSize(200, 150)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            signals.tile.connect(self.got_tile)
            self.worker_thread = threading.Thread(target=self.worker, daemon=True)
            self.worker_thread.start()

        def worker(self):
            while True:
                job = self.jobs.get()
                if job is None:          # shutdown sentinel
                    return
                z, x, y = job
                try:
                    data = shared_cache(win.settings).get(z, x, y)
                except Exception:
                    data = None
                signals.tile.emit(z, x, y, data or b"")

        def shutdown(self):
            """Stop the tile worker and wait for it, so destroying the page leaves no thread blocked on the queue."""
            if self.worker_thread is not None and self.worker_thread.is_alive():
                self.jobs.put(None)
                self.worker_thread.join(timeout=2)

        def got_tile(self, z, x, y, data):
            self.asked.discard((z, x, y))
            pm = QPixmap()
            if data and pm.loadFromData(data):
                self.pixmaps[(z, x, y)] = pm
                while len(self.pixmaps) > PIXMAPS_KEPT:
                    self.pixmaps.popitem(last=False)
                self.update()

        def paintEvent(self, _event):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillRect(self.rect(), QColor(tok()["bg"]))
            w, h, z = self.width(), self.height(), self.view["z"]
            for x, y, sx, sy in visible_tiles(self.view, w, h):
                pm = self.pixmaps.get((z, x, y))
                if pm is not None:
                    self.pixmaps.move_to_end((z, x, y))
                    p.drawPixmap(int(sx), int(sy), TILE, TILE, pm)
                elif (z, x, y) not in self.asked:
                    self.asked.add((z, x, y))
                    self.jobs.put((z, x, y))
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
            t = tok()
            chip = QColor(t["card"])
            chip.setAlpha(210)                          # let the map show faintly through the attribution chip
            p.setPen(QColor(t["text"]))
            p.setBrush(chip)
            note = tiles.ATTRIBUTION + ("   " + OFFLINE_HINT if shared_cache(win.settings).offline else "")
            r = p.fontMetrics().boundingRect(note)
            p.drawRect(w - r.width() - 10, h - r.height() - 6, r.width() + 10, r.height() + 6)
            p.drawText(w - r.width() - 5, h - 6, note)
            p.end()

        def remember(self):
            save_setting(win, "map_view", dict(self.view))

        def mousePressEvent(self, e):
            self.drag = e.position()

        def mouseMoveEvent(self, e):
            if self.drag is not None:
                d = e.position() - self.drag
                self.drag = e.position()
                self.view = pan(self.view, d.x(), d.y())
                self.update()

        def mouseReleaseEvent(self, _e):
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

    page = QWidget()
    outer = QVBoxLayout(page)
    bar = QHBoxLayout()
    canvas = Canvas()
    for key, label in LAYERS:
        box = QCheckBox(label)
        box.setChecked(True)
        box.toggled.connect(lambda on, k=key: (canvas.shown.__setitem__(k, on), canvas.update()))
        bar.addWidget(box)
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
    outer.addWidget(canvas, 1)
    outer.addWidget(status)

    feed = ais.AisFeed(store)
    work_dir = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "uconsole-ops-map")
    radio = {"ais": None, "aprs": None, "log": None}

    def stop_all():
        for k in ("ais", "aprs"):
            if radio[k] is not None:
                radio[k].stop()
                radio[k] = None
        radio["log"] = None
        ships_btn.setText("Listen for ships")
        aprs_btn.setText("Listen for APRS")

    def toggle(kind):
        was = radio[kind] is not None
        stop_all()
        if was:
            status.setText("Stopped")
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

    ships_btn.clicked.connect(lambda: toggle("ais"))
    aprs_btn.clicked.connect(lambda: toggle("aprs"))

    def tick():
        if not page.isVisible() and radio["ais"] is None and radio["aprs"] is None:
            return
        planes = aircraft.read_file(store)
        feed.tick()
        if radio["log"] is not None:
            radio["log"].poll()
        if radio["ais"] is None and radio["aprs"] is None:
            status.setText("%s aircraft from readsb" % planes if planes is not None
                           else "readsb is not running, so no aircraft. Ships and APRS start from the buttons.")
        canvas.update()

    timer = QTimer(page)
    timer.timeout.connect(tick)
    timer.start(1000)
    page.destroyed.connect(lambda *_: (stop_all(), canvas.shutdown()))
    page.canvas, page.store, page.stop_all = canvas, store, stop_all
    return page


# ---- Settings > Map ---------------------------------------------------------------------------------------------

def build_settings(win):
    """Settings > Map: the tab switch, the tile server and cache, and an offline download of the last map view."""
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtWidgets import (QCheckBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox,
                                 QVBoxLayout, QWidget)

    class Signals(QObject):
        progress = pyqtSignal(str)

    signals = Signals()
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
    z0, z1 = QSpinBox(), QSpinBox()
    for box, v in ((z0, DOWNLOAD_ZOOMS[0]), (z1, DOWNLOAD_ZOOMS[1])):
        box.setRange(MIN_ZOOM, MAX_ZOOM)
        box.setValue(v)
    zooms = QHBoxLayout()
    zooms.addWidget(z0)
    zooms.addWidget(QLabel("to"))
    zooms.addWidget(z1)
    form.addRow("Zoom levels", zooms)
    outer.addLayout(form)
    note = QLabel("Saves the area last shown on the Map tab, for use without a signal. "
                  "The OpenStreetMap server does not allow bulk downloads, so set a server that does first.")
    note.setWordWrap(True)
    outer.addWidget(note)
    row = QHBoxLayout()
    estimate_btn, download_btn, stop_btn = QPushButton("Estimate"), QPushButton("Download area"), QPushButton("Stop")
    for b in (estimate_btn, download_btn, stop_btn):
        row.addWidget(b)
    outer.addLayout(row)
    result = QLabel("")
    result.setWordWrap(True)
    outer.addWidget(result)
    outer.addStretch(1)
    signals.progress.connect(result.setText)
    stop = threading.Event()

    def area():
        return view_bbox(load_view(win.settings), 640, 400), range(min(z0.value(), z1.value()),
                                                                    max(z0.value(), z1.value()) + 1)

    def estimate():
        bbox, zs = area()
        result.setText(shared_cache(win.settings).estimate_area(bbox, zs).describe())

    def download():
        bbox, zs = area()
        cache = shared_cache(win.settings)
        stop.clear()

        def run():
            try:
                got = cache.download_area(bbox, zs, progress=lambda done, total, *_: signals.progress.emit(
                    "Downloaded %d of %d tiles" % (done, total)), stop=stop.is_set)
                signals.progress.emit("%s: %d downloaded, %d already saved, %d failed" % (
                    "Stopped" if got.stopped else "Finished", got.fetched, got.cached, got.failed))
            except (PermissionError, ValueError) as err:
                signals.progress.emit(str(err))
            except Exception as err:
                signals.progress.emit("Download failed: %s" % err)

        threading.Thread(target=run, daemon=True).start()

    estimate_btn.clicked.connect(estimate)
    download_btn.clicked.connect(download)
    stop_btn.clicked.connect(stop.set)
    page.refresh = lambda: on.setChecked(wanted(win.settings))
    return page
