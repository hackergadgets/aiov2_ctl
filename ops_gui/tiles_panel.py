"""Shared offline map download controls for the Map tab and Settings > Map.

The controls use the Map tab's shared TileCache and centre the save area on the
current or last map view. Downloads run on a worker thread, with Qt signals for
progress and a stop flag checked per tile. The controls inherit the active skin's
fonts and read the current colour tokens when refreshing their coverage.

Map data (c) OpenStreetMap contributors, ODbL. TileCache enforces the OSMF tile
policy: a server that permits bulk downloads must be configured in Settings.
"""
import math
import threading
import time

from ops_agent import tiles

TICK_MS = 400                 # how often the progress readout refreshes while a download runs
SIZE_SECONDS = 30             # how long the size on disk is remembered: adding it up looks at every tile
DEFAULT_RADIUS_KM = 5.0       # starting half-width of the save area around the map centre
DEFAULT_ZOOMS = (10, 15)      # starting zoom span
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

def build_download_controls(win, map_centre=None):
    """Return (widget, activate, deactivate), the same shape the other tabs use.

    The caller may supply the live map centre; otherwise use the saved map view.
    activate() refreshes coverage and starts the timer. deactivate() stops the
    timer and cancels any download. Qt is imported here for the pure helpers.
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

    def saved_centre():
        """Centre on the last saved Map view."""
        view = mapview.load_view(getattr(win, "settings", None))
        return float(view["lat"]), float(view["lon"])

    centre = map_centre or saved_centre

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
            self._sized = None                       # (cache, when, bytes) of the last sum
            self.timer = QTimer(self)
            self.timer.timeout.connect(lambda: self._refresh_coverage(idle=True))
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

            note = QLabel("Save an area around the map centre. OpenStreetMap does not allow bulk "
                          "downloads. Set a tile server that permits them in Settings > Map.")
            note.setWordWrap(True)
            root.addWidget(note)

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
            self.estimate.setWordWrap(True)
            root.addWidget(self.estimate)

            buttons = QHBoxLayout()
            self.estimate_btn = QPushButton("Estimate")
            self.estimate_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.estimate_btn.clicked.connect(self._do_estimate)
            self.download_btn = QPushButton("Save this area")
            self.download_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.download_btn.clicked.connect(self._start_download)
            self.cancel_btn = QPushButton("Cancel")
            self.cancel_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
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

            self.status = QLabel("")
            self.status.setWordWrap(True)
            root.addWidget(self.status)
            root.addWidget(QLabel(tiles.ATTRIBUTION))
            root.addStretch(1)

        # ---- area from the controls
        def _area(self):
            lat, lon = centre()
            bbox = bbox_around(lat, lon, self.radius.value())
            return bbox, zoom_span(self.z0.value(), self.z1.value())

        def _do_estimate(self):
            bbox, zooms = self._area()
            est = cache().estimate_area(bbox, zooms)
            self.estimate.setText(est.describe())
            self._estimated = (bbox, zooms, cache().upstream)

        def _disk_size(self, c, idle):
            """The size of the tiles on disk. An idle tick adds it up again only when the last sum is old."""
            now = time.monotonic()
            if not idle or self._sized is None or self._sized[0] is not c or now - self._sized[1] >= SIZE_SECONDS:
                self._sized = (c, now, c.size())
            return self._sized[2]

        def _refresh_coverage(self, idle=False):
            c = cache()
            self.coverage.setText(coverage_summary(self._disk_size(c, idle), getattr(c, "max_bytes", 0)))
            self._restyle()

        # ---- the download, on a worker thread
        def _running(self):
            return self._thread is not None and self._thread.is_alive()

        def _start_download(self):
            if self._running():
                return
            previous = getattr(win, "_offline_tiles_worker", None)
            if previous is not None and previous.is_alive():
                self.status.setText("An area download is still stopping. Please try again shortly.")
                return
            bbox, zooms = self._area()
            c = cache()
            if getattr(self, "_estimated", None) != (bbox, zooms, c.upstream):
                self._do_estimate()
                self.status.setText("Estimate updated. Check the size and select Save this area again.")
                return
            self._stop.clear()
            total_hint = tiles.count_area(bbox, zooms)
            self.bar.setRange(0, max(1, min(total_hint, tiles.MAX_AREA_TILES)))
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
            win._offline_tiles_worker = self._thread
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
            self._do_estimate()

        def _on_failed(self, message):
            self._set_busy(False)
            self.status.setText(message)
            self._refresh_coverage()

        def _set_busy(self, busy):
            self.cancel_btn.setEnabled(busy)
            self.download_btn.setEnabled(not busy)
            self.estimate_btn.setEnabled(not busy)
            for control in (self.radius, self.z0, self.z1):
                control.setEnabled(not busy)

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
            thread = self._thread
            if thread is not None and thread.is_alive():
                thread.join(timeout=5.0)                 # bounded: never hang the UI on shutdown

    panel = TilesPanel()
    return panel, panel.activate, panel.deactivate



def build_panel(win, map_centre=None):
    """The Offline maps part of the Map tab: the download controls, in a page that scrolls on a short screen, with
    the panel itself as its .panel. Returns (page, activate, deactivate)."""
    from PyQt6.QtWidgets import QFrame, QScrollArea

    panel, activate, deactivate = build_download_controls(win, map_centre)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(panel)
    scroll.panel = panel
    return scroll, activate, deactivate


def download_button(win, parent, map_centre=None):
    """The shared controls in a dialog, for Settings > Map."""
    from PyQt6.QtWidgets import QDialog, QPushButton, QVBoxLayout

    button = QPushButton("Save offline area")

    def open_controls():
        dialog = QDialog(parent)
        dialog.setWindowTitle("Offline maps")
        layout = QVBoxLayout(dialog)
        panel, activate, deactivate = build_download_controls(win, map_centre)
        layout.addWidget(panel)
        close = QPushButton("Close")
        close.clicked.connect(dialog.reject)
        layout.addWidget(close)
        activate()
        try:
            dialog.exec()
        finally:
            deactivate()
            dialog.deleteLater()

    button.clicked.connect(open_controls)
    return button
