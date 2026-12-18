"""The Offline Maps face: cached map-tile coverage and a "save this area" download.

This is only the friendly front end. It stores to, and reports on, the one disk tile cache that the
Map tab already reads: both go through ops_agent.tiles.TileCache (reached here via the Map tab's
ops_gui.mapview.shared_cache helper so the paths and the size cap match exactly). The area maths comes
from ops_agent.tiles and ops_agent.maplayer; nothing here touches a radio. Receive only.

Downloads never run on the UI thread. activate() shows the current coverage; a download runs on a plain
worker thread, reports progress back through a Qt signal, and stops cleanly when deactivate() is called or
Cancel is pressed (the stop flag is checked per tile inside TileCache.download_area). deactivate() is
idempotent: stopping an idle worker is a no-op.

Every colour is read live from ops_gui.style.TOKENS for the current theme and style.good_colour(theme()),
so the readout repaints in the Spectral palette the moment the skin switches, with no code change here.

The tab is gated behind the win.flag("offline_tiles") Settings toggle and is off by default, so a stock
install is unchanged. The pure helpers near the top (bbox_around, format_size, coverage_summary,
download_summary, zoom_span) load without Qt or a network and are what the tests exercise.

Map data (c) OpenStreetMap contributors, ODbL. The OSMF tile policy forbids bulk downloads, so a download
needs a tile server of your own set on the Map tab; TileCache.download_area raises when it is not allowed,
and this panel shows that message rather than failing.

See build_panel's docstring and the WIRING note at the foot for exactly how the app registers this.
"""
import math
import threading

from ops_agent import maplayer, tiles

TICK_MS = 400                 # how often the progress readout refreshes while a download runs
DEFAULT_RADIUS_KM = 5.0       # starting half-width of the save area around the map centre
DEFAULT_ZOOMS = (10, 15)      # starting zoom span, matching the Map tab's offline download
EARTH_KM_PER_DEG = 111.195    # mean metres per degree of latitude, in kilometres


# ---- pure helpers (no Qt, no network): what the tests cover ----------------------------------------

def zoom_span(z0, z1):
    """The inclusive list of whole zoom levels between two bounds, low first, clamped to the tile range."""
    lo, hi = sorted((int(z0), int(z1)))
    lo = max(0, lo)
    hi = min(tiles.MAX_ZOOM, hi)
    return list(range(lo, hi + 1))


def bbox_around(lat, lon, radius_km):
    """(west, south, east, north) for a square about radius_km each way from lat, lon.

    Longitude degrees shrink with latitude, so the east-west half-width is widened by 1/cos(lat). The
    result is clamped to the valid lon and the Web Mercator lat range so an area at the poles stays sane.
    """
    radius_km = max(0.0, float(radius_km))
    dlat = radius_km / EARTH_KM_PER_DEG
    cos_lat = math.cos(math.radians(max(-85.0, min(85.0, lat))))
    dlon = radius_km / (EARTH_KM_PER_DEG * cos_lat) if cos_lat > 1e-6 else 180.0
    south = max(-85.05112878, lat - dlat)
    north = min(85.05112878, lat + dlat)
    west = max(-180.0, lon - dlon)
    east = min(180.0, lon + dlon)
    return west, south, east, north


def format_size(num_bytes):
    """A size as a short British-English string: bytes, KiB, MiB or GiB to one decimal."""
    n = float(max(0, int(num_bytes)))
    if n < 1024.0:
        return "%d bytes" % int(n)
    n /= 1024.0
    for unit in ("KiB", "MiB"):
        if n < 1024.0:
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%.1f GiB" % n


def coverage_summary(size_bytes, max_bytes=0):
    """One line describing what is on disk, e.g. '12.3 MiB cached (2% of the 512.0 MiB cap)'.

    With no cap (0 or falsey) it leaves the cap clause off. Pure, so the readout and the tests agree.
    """
    on_disk = format_size(size_bytes)
    if not max_bytes:
        return "%s cached" % on_disk
    pct = min(100, int(round(100.0 * size_bytes / max_bytes))) if max_bytes else 0
    return "%s cached (%d%% of the %s cap)" % (on_disk, pct, format_size(max_bytes))


def download_summary(result):
    """A DownloadResult as a British-English sentence, saying what was saved, reused and missed."""
    parts = ["Saved %d new tiles" % result.fetched]
    if result.cached:
        parts.append("%d already cached" % result.cached)
    if result.failed:
        parts.append("%d could not be fetched" % result.failed)
    sentence = "; ".join(parts) + "."
    if result.stopped:
        sentence = "Stopped early. " + sentence
    return sentence


# ---- the panel -------------------------------------------------------------------------------------

def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the same shape the other tabs use.

    `win` is the main window. The tab reuses the Map tab's shared TileCache, so the tiles it saves are the
    exact ones the Map tab draws. activate() refreshes the coverage readout and starts the progress timer;
    deactivate() stops any running download and the timer (both idempotent). Qt is imported here so the
    pure helpers above load without it.
    """
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QProgressBar,
                                 QPushButton, QSpinBox, QVBoxLayout, QWidget)

    from . import mapview, style

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def cache():
        """The one disk cache the Map tab reads, rebuilt from settings if the tile options changed."""
        return mapview.shared_cache(getattr(win, "settings", None))

    def map_centre():
        """Where to centre the save area: the last Map view, so the two tabs agree."""
        view = mapview.load_view(getattr(win, "settings", None))
        return float(view["lat"]), float(view["lon"])

    class Signals(QObject):
        progress = pyqtSignal(int, int)          # done, total
        done = pyqtSignal(object)                # a tiles.DownloadResult
        failed = pyqtSignal(str)

    class TilesPanel(QWidget):
        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._thread = None
            self._stop = threading.Event()
            self.signals = Signals()
            self.signals.progress.connect(self._on_progress)
            self.signals.done.connect(self._on_done)
            self.signals.failed.connect(self._on_failed)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self._refresh_coverage)
            self._build()

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(14, 14, 14, 14)
            root.setSpacing(10)

            self.title = QLabel("Offline maps")
            self.title.setObjectName("stationName")
            root.addWidget(self.title)

            self.coverage = QLabel("")
            root.addWidget(self.coverage)

            form = QFormLayout()
            self.radius = QDoubleSpinBox()
            self.radius.setRange(0.1, 200.0)
            self.radius.setSingleStep(0.5)
            self.radius.setSuffix(" km")
            self.radius.setValue(DEFAULT_RADIUS_KM)
            form.addRow("Area radius", self.radius)

            self.z0, self.z1 = QSpinBox(), QSpinBox()
            for box, val in ((self.z0, DEFAULT_ZOOMS[0]), (self.z1, DEFAULT_ZOOMS[1])):
                box.setRange(0, tiles.MAX_ZOOM)
                box.setValue(val)
            zrow = QHBoxLayout()
            zrow.addWidget(self.z0)
            zrow.addWidget(QLabel("to"))
            zrow.addWidget(self.z1)
            zrow.addStretch(1)
            form.addRow("Zoom levels", zrow)
            root.addLayout(form)

            self.estimate = QLabel("")
            root.addWidget(self.estimate)

            buttons = QHBoxLayout()
            self.estimate_btn = QPushButton("Estimate")
            self.estimate_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.estimate_btn.clicked.connect(self._do_estimate)
            self.download_btn = QPushButton("Save this area")
            self.download_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.download_btn.clicked.connect(self._start_download)
            self.cancel_btn = QPushButton("Cancel")
            self.cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.cancel_btn.clicked.connect(self._cancel)
            self.cancel_btn.setEnabled(False)
            buttons.addWidget(self.estimate_btn)
            buttons.addWidget(self.download_btn)
            buttons.addWidget(self.cancel_btn)
            buttons.addStretch(1)
            root.addLayout(buttons)

            self.bar = QProgressBar()
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            root.addWidget(self.bar)

            self.status = QLabel(tiles.ATTRIBUTION)
            self.status.setObjectName("stationName")
            root.addWidget(self.status)
            root.addStretch(1)

        # ---- area from the controls
        def _area(self):
            lat, lon = map_centre()
            bbox = bbox_around(lat, lon, self.radius.value())
            return bbox, zoom_span(self.z0.value(), self.z1.value())

        def _do_estimate(self):
            bbox, zooms = self._area()
            est = cache().estimate_area(bbox, zooms)
            self.estimate.setText(est.describe())

        def _refresh_coverage(self):
            c = cache()
            self.coverage.setText(coverage_summary(c.size(), getattr(c, "max_bytes", 0)))
            self._restyle()

        # ---- the download, on a worker thread
        def _running(self):
            return self._thread is not None and self._thread.is_alive()

        def _start_download(self):
            if self._running():
                return
            bbox, zooms = self._area()
            self._stop.clear()
            c = cache()
            total_hint = tiles.count_area(bbox, zooms)
            self.bar.setRange(0, max(1, total_hint))
            self.bar.setValue(0)
            self._set_busy(True)
            self.status.setText("Saving tiles...")

            def work():
                try:
                    result = c.download_area(
                        bbox, zooms,
                        progress=lambda done, total: self.signals.progress.emit(done, total),
                        stop=self._stop.is_set)
                except (PermissionError, ValueError) as exc:
                    self.signals.failed.emit(str(exc))
                    return
                except Exception as exc:                 # never let the worker crash silently
                    self.signals.failed.emit("Download failed: %s" % exc)
                    return
                self.signals.done.emit(result)

            self._thread = threading.Thread(target=work, name="tiles-download", daemon=True)
            self._thread.start()

        def _cancel(self):
            self._stop.set()
            self.status.setText("Stopping...")

        def _on_progress(self, done, total):
            if total and self.bar.maximum() != total:
                self.bar.setRange(0, total)
            self.bar.setValue(done)

        def _on_done(self, result):
            self._set_busy(False)
            self.status.setText(download_summary(result))
            self._refresh_coverage()

        def _on_failed(self, message):
            self._set_busy(False)
            self.status.setText(message)
            self._refresh_coverage()

        def _set_busy(self, busy):
            self.cancel_btn.setEnabled(busy)
            self.download_btn.setEnabled(not busy)
            self.estimate_btn.setEnabled(not busy)

        def _restyle(self):
            t = tok()
            self.title.setStyleSheet("color: %s;" % t["accent"])
            self.coverage.setStyleSheet("color: %s;" % t["text"])
            self.estimate.setStyleSheet("color: %s;" % t["muted"])
            good = style.good_colour(theme())
            colour = good if self._running() else t["muted"]
            self.status.setStyleSheet("color: %s;" % colour)

        # ---- tab lifecycle
        def activate(self):
            self._refresh_coverage()
            self._do_estimate()
            self.timer.start(TICK_MS)

        def deactivate(self):
            self.timer.stop()                            # idempotent: stop on a stopped timer is fine
            self._stop.set()                             # ask any running download to end at the next tile
            thread, self._thread = self._thread, None
            if thread is not None and thread.is_alive():
                thread.join(timeout=5.0)                 # bounded: never hang the UI on shutdown

    panel = TilesPanel()
    return panel, panel.activate, panel.deactivate


# =================================================================================================
# WIRING (for the shared-file register pass, not done here so no existing file is edited)
# -------------------------------------------------------------------------------------------------
# 1. Register beside the Map tab in ops_gui/app.py. The Map tab is lazy (built on first open via
#    self.page_factories), and so should this be: a stock, feature-off install never builds a TileCache
#    or walks the cache. Add a `wanted`-style flag reader and list it with the other optional tabs:
#        from . import tiles_panel
#        self.optional_tabs = (
#            ...,
#            ("offline_tiles", lambda s: bool((s or {}).get("offline_tiles")), "Offline maps",
#             tiles_panel.build_panel),
#        )
#    Keeping it in optional_tabs puts it in self.page_factories (lazy) and under read_optional_tabs()/
#    sync_optional_tabs() just like Wiki/IGA/Media. Place it directly after the "Map" tab. Drive its
#    activate()/deactivate() from the currentChanged handler exactly as the other tabs are, so a running
#    download is stopped the moment you leave the tab.
#
# 2. Gate: the flag key is "offline_tiles", default OFF. Add one Platform Settings toggle (another agent
#    owns settings_*.py) that writes the "offline_tiles" flag via win.set_flag, then win.rebuild_tabs().
#
# 3. resources.CONSUMERS needs an entry: "Offline maps": Need(). It owns no radio and nothing to keep
#    running in the background: the worker thread is stopped in deactivate(), so it is not background=True.
#
# 4. data.TAB_ICONS: reuse an existing bitmap, "Offline maps": "globe" (the Wi-Fi tab's globe reads as a
#    map and needs no new art); "compass" is the alternative if a map-ish glyph is preferred.
#
# 5. helpview.TAB_PURPOSE: "Offline maps": "Save map tiles for an area so the Map works without a signal."
#
# 6. Both skins for free: every colour is read live from style.TOKENS[theme()] and style.good_colour() in
#    _restyle(), called each tick and on every state change, so style.switch(app, look_id) repaints this
#    panel in the Spectral palette on the next tick with no change here.
