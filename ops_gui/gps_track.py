"""
The GPS Track page: coordinate formats, an opt in track recorder, trip stats, a trace and waypoints.

Recording is off until the switch is turned on, nothing leaves the uConsole, and track files are
private (mode 600) GPX files in ~/aiov2-captures/gps. The helpers at the top are pure so they can
be tested without a screen or a receiver.
"""
import fcntl
import math
import tempfile
import os
import time
from xml.sax.saxutils import escape

from ops_agent import favourites
from ops_agent.persistence import atomic_write_text, ensure_directory, regular_file_opener, sync_directory

EARTH_M = 6371000.0
MAX_POINTS = 20000
MIN_MOVE_M = 3.0
SAVE_EVERY = 20
CHECKPOINT_MS = 30_000
FORMATS = (("decimal", "Decimal degrees"), ("dm", "Degrees and minutes"),
           ("dms", "Degrees, minutes, seconds"), ("grid", "Maidenhead locator"))


# ---- coordinate formats

def _split(value, digits_min=0):
    sign = -1 if value < 0 else 1
    value = abs(value)
    deg = int(value)
    return sign, deg, (value - deg) * 60


def maidenhead(lat, lon, pairs=3):
    """Maidenhead locator such as 'IO91wm' (2 chars per pair, up to 4 pairs)."""
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return ""
    lon += 180.0
    lat += 90.0
    lon = min(lon, 359.999999)
    lat = min(lat, 179.999999)
    out = [chr(ord("A") + int(lon // 20)), chr(ord("A") + int(lat // 10))]
    lon, lat = lon % 20, lat % 10
    if pairs >= 2:
        out += [str(int(lon // 2)), str(int(lat // 1))]
        lon, lat = lon % 2, lat % 1
    if pairs >= 3:
        out += [chr(ord("a") + int(lon * 12)), chr(ord("a") + int(lat * 24))]
        lon, lat = (lon * 12) % 1, (lat * 24) % 1
    if pairs >= 4:
        out += [str(int(lon * 10)), str(int(lat * 10))]
    return "".join(out)


def format_position(lat, lon, fmt="decimal"):
    if lat is None or lon is None:
        return ""
    ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
    if fmt == "grid":
        return maidenhead(lat, lon)
    if fmt == "dm":
        _, d1, m1 = _split(lat)
        _, d2, m2 = _split(lon)
        return f"{d1} {m1:06.3f}' {ns}, {d2} {m2:06.3f}' {ew}"
    if fmt == "dms":
        _, d1, m1 = _split(lat)
        _, d2, m2 = _split(lon)
        return (f"{d1} {int(m1)}' {(m1 % 1) * 60:04.1f}\" {ns}, "
                f"{d2} {int(m2)}' {(m2 % 1) * 60:04.1f}\" {ew}")
    return f"{abs(lat):.5f} {ns}, {abs(lon):.5f} {ew}"


# ---- recording and stats

def haversine_m(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * EARTH_M * math.asin(math.sqrt(min(h, 1.0)))


def valid_position(point):
    """Only finite numeric coordinates, whether from the track or a decoded fix."""
    if not isinstance(point, dict):
        return False
    lat, lon = point.get("lat"), point.get("lon")
    return (type(lat) in (float, int) and type(lon) in (float, int)
            and -90 <= lat <= 90 and -180 <= lon <= 180)


def _measurement(value, *, speed=False):
    """Optional receiver readings can be missing, malformed or outside float range."""
    if type(value) not in (float, int) or (speed and value < 0):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def fix_height(tpv):
    """Keep legacy waypoints without mode, but never carry height over from a 2D fix."""
    if "mode" in tpv and tpv["mode"] != 3:
        return None
    return _measurement(tpv.get("altMSL", tpv.get("alt")))


def add_point(track, tpv, now=None, min_move=MIN_MOVE_M):
    """Append a fix to the track when it is a real position and has moved. Returns True if added."""
    if not valid_position(tpv) or tpv.get("mode") not in (2, 3):
        return False
    point = {"lat": tpv["lat"], "lon": tpv["lon"], "alt": fix_height(tpv),
             "speed": _measurement(tpv.get("speed"), speed=True), "t": now if now is not None else time.time()}
    if track and haversine_m(track[-1], point) < min_move:
        return False
    if len(track) >= MAX_POINTS:
        return False
    track.append(point)
    return True


def track_stats(track):
    if not track:
        return {"points": 0, "distance": 0.0, "duration": 0.0, "avg": None, "max": None,
                "alt_min": None, "alt_max": None}
    dist = sum(haversine_m(a, b) for a, b in zip(track, track[1:]))
    duration = max(0.0, track[-1]["t"] - track[0]["t"])
    speeds = [v for p in track if (v := _measurement(p.get("speed"), speed=True)) is not None]
    alts = [v for p in track if (v := _measurement(p.get("alt"))) is not None]
    return {"points": len(track), "distance": dist, "duration": duration,
            "avg": dist / duration if duration > 0 else None,
            "max": max(speeds) if speeds else None,
            "alt_min": min(alts) if alts else None, "alt_max": max(alts) if alts else None}


def distance_text(m):
    return f"{m:.0f} m" if m < 1000 else f"{m / 1000:.2f} km"


def duration_text(s):
    s = int(s)
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {sec:02d}s"


def speed_kmh(mps):
    return "-" if mps is None else f"{mps * 3.6:.1f} km/h"


def stats_lines(stats):
    alt = "-" if stats["alt_min"] is None else f"{stats['alt_min']:.0f} to {stats['alt_max']:.0f} m"
    return [("Points", str(stats["points"])), ("Distance", distance_text(stats["distance"])),
            ("Time", duration_text(stats["duration"])), ("Average", speed_kmh(stats["avg"])),
            ("Top speed", speed_kmh(stats["max"])), ("Altitude", alt)]


# ---- drawing

def nice_length(metres):
    """A round scale bar length at or below `metres`."""
    if metres <= 0:
        return 0
    base = 10 ** math.floor(math.log10(metres))
    for m in (5, 2, 1):
        if m * base <= metres:
            return m * base
    return base


def project(track, width, height, pad=16):
    """Pixel positions for a north up trace that fits the box, plus metres per pixel.

    Returns ([(x, y), ...], metres_per_pixel). One point sits in the middle.
    """
    if not track:
        return [], 0.0
    lat0 = sum(p["lat"] for p in track) / len(track)
    kx = math.cos(math.radians(lat0)) * math.pi / 180 * EARTH_M
    ky = math.pi / 180 * EARTH_M
    xs = [p["lon"] * kx for p in track]
    ys = [-p["lat"] * ky for p in track]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    avail_w, avail_h = max(1.0, width - 2 * pad), max(1.0, height - 2 * pad)
    span = max(w / avail_w, h / avail_h)
    if span <= 0:
        return [(width / 2, height / 2) for _ in track], 0.0
    ox = pad + (avail_w - w / span) / 2
    oy = pad + (avail_h - h / span) / 2
    return [(ox + (x - min(xs)) / span, oy + (y - min(ys)) / span) for x, y in zip(xs, ys)], span


# ---- files

def gps_dir():
    return os.path.join(os.path.expanduser("~"), "aiov2-captures", "gps")


def gpx_text(track, name="uConsole track"):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<gpx version="1.1" creator="uConsole AIO" xmlns="http://www.topografix.com/GPX/1/1">',
             f"<trk><name>{escape(name)}</name><trkseg>"]
    for p in track:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p["t"]))
        alt = _measurement(p.get("alt"))
        ele = "" if alt is None else f"<ele>{alt:.1f}</ele>"
        lines.append(f'<trkpt lat="{p["lat"]:.6f}" lon="{p["lon"]:.6f}">{ele}<time>{stamp}</time></trkpt>')
    lines += ["</trkseg></trk>", "</gpx>", ""]
    return "\n".join(lines)


def new_track_path(directory=None, now=None):
    directory = directory or gps_dir()
    ensure_directory(directory)
    return os.path.join(directory, time.strftime("track-%Y%m%d-%H%M%S.gpx", time.localtime(time.time() if now is None else now)))


def _checkpoint_stamp(path):
    """Equal-size edits can share a filesystem timestamp. Check the bytes as well."""
    import hashlib
    import stat
    try:
        info = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024:
            return None
        with open(path, "rb", opener=lambda p, flags: os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            opened = os.fstat(f.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return None
            digest = hashlib.sha256()
            remaining = info.st_size
            while remaining:
                chunk = f.read(min(remaining, 65536))
                if not chunk:
                    return None
                digest.update(chunk)
                remaining -= len(chunk)
            if f.read(1):
                return None
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest.digest()


def write_track(track, path):
    """Publish a complete GPX file and sync its directory, retaining existing permissions.

    A pre-publication failure preserves the old track. A post-rename sync failure raises without
    rolling back the visible complete file, whose power-loss durability could not be confirmed.
    """
    atomic_write_text(path, gpx_text(track))
    return path


WAYPOINT_MAX_BYTES = 1024 * 1024     # the table shows the newest rows, so only this much of the tail is read


def waypoint_rows(lines, limit=200):
    """The newest-first waypoint rows parsed from CSV lines. A line that is cut short or not three numbers (the
    header, a half-written tail) is skipped, never guessed at."""
    rows = []
    for line in lines:
        parts = line.split(",")
        if len(parts) < 3:
            continue
        try:
            lat, lon = float(parts[1]), float(parts[2])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            rows.append({"time": parts[0], "lat": lat, "lon": lon,
                         "alt": parts[3] if len(parts) > 3 else ""})
        except ValueError:
            continue
    return rows[::-1][:limit]


def append_prefix(size, ends_with_newline, header=""):
    """What to write before a new appended line so the file keeps clean record boundaries. An empty file gets
    the header. A file whose last write did not end on a newline (a flat battery mid-line) gets a newline first,
    so the new record starts on its own line and the torn bytes above are left intact rather than joined to.
    Otherwise nothing is needed."""
    if size <= 0:
        return header
    if not ends_with_newline:
        return "\n"
    return ""


def tail_state(path):
    """(size, whether the file ends on a newline) for `path`, read without pulling the whole file in. A missing
    or empty file is (0, True), and a file that cannot be read is treated as already ending cleanly."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0, True
    if size <= 0:
        return 0, True
    try:
        with open(path, "rb", opener=regular_file_opener) as f:
            f.seek(-1, os.SEEK_END)
            return size, f.read(1) == b"\n"
    except OSError:
        return size, True


def append_record(path, line, header="", tail_valid=None):
    """Archive an incomplete final record before truncating it. Keep a valid line missing its newline."""
    directory = os.path.dirname(path) or "."
    ensure_directory(directory)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        import stat
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Expected a regular record file")
        fcntl.flock(stream, fcntl.LOCK_EX)
        size = stream.seek(0, os.SEEK_END)
        needs_newline = False
        if size:
            stream.seek(-1, os.SEEK_END)
        if size and stream.read(1) != b"\n":
            stream.seek(max(0, size - 65536))
            data = stream.read(65536)
            boundary = data.rfind(b"\n") + 1
            if not boundary and size > len(data):
                raise OSError("Incomplete record exceeds the recovery window")
            tail = data[boundary:]
            if tail_valid is not None and tail_valid(tail):
                needs_newline = True
            else:
                with tempfile.NamedTemporaryFile(dir=os.path.dirname(path) or ".", delete=False,
                                                 prefix=os.path.basename(path) + "-recovery-tail-") as recovery:
                    recovery.write(tail)
                    recovery.flush()
                    os.fsync(recovery.fileno())
                sync_directory(os.path.dirname(path) or ".")
                size = size - len(data) + boundary
                stream.truncate(size)
        prefix = header if not size else "\n" if needs_newline else ""
        stream.write((prefix + line).encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())
        sync_directory(directory)


def _stage(final_path, text):
    """Write `text` to a unique private temp sibling of `final_path`, flushed and fsynced, never through a
    symlink. Returns the temp path, with the bytes already on disk, so it can be published under its final name
    in one atomic step. A failed write removes the temp and raises rather than leaving a stray file."""
    directory = os.path.dirname(final_path) or "."
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    for n in range(1000):
        tmp = os.path.join(directory, f".{os.path.basename(final_path)}.{os.getpid()}.{n}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
        except FileExistsError:
            continue
        break
    else:
        raise FileExistsError(directory)
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return tmp


def publish_replace(path, text):
    """Durably replace an export with a complete private file."""
    atomic_write_text(path, text, mode=0o600)
    return path


def publish_new(paths, text):
    """Stage `text` in full, then publish it under the first of `paths` not already taken, atomically and
    without overwriting anyone else's file (the collision protection). Returns the published path. Raises
    FileExistsError when every candidate name is taken."""
    tmp = _stage(paths[0], text)
    try:
        for path in paths:
            try:
                os.link(tmp, path)
            except FileExistsError:
                continue
            sync_directory(os.path.dirname(path) or ".")
            return path
        raise FileExistsError(os.path.dirname(paths[0]) or ".")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def complete_waypoint_tail(tail):
    """A longitude needs its closing comma when no newline proves the row ended.

    A three-column legacy row with a newline remains valid. Without one, even
    a plausible longitude might just be the first digit of a longer value.
    """
    from .gps_panel import WAYPOINT_HEADER
    try:
        text = tail.decode("utf-8").removesuffix("\r")
    except UnicodeDecodeError:
        return False
    return text == WAYPOINT_HEADER.rstrip() or (text.count(",") == 3 and bool(waypoint_rows([text])))


def read_waypoints_status(path, limit=200, cap=WAYPOINT_MAX_BYTES):
    """Return the newest complete rows and report damaged records even when others survived."""
    rows, status, _ = _waypoint_report(path, limit, cap)
    return rows, status


def _waypoint_report(path, limit=200, cap=WAYPOINT_MAX_BYTES):
    if not path or cap <= 0:
        return [], "empty", 0
    try:
        with open(path, "rb", opener=regular_file_opener) as f:
            size = f.seek(0, os.SEEK_END)
            start = max(0, size - cap)
            f.seek(max(0, start - 1))
            cut = start and f.read(1) != b"\n"
            data = f.read(cap)
    except FileNotFoundError:
        return [], "empty", 0
    except OSError:
        return [], "unreadable", 0
    if cut:
        _, boundary, data = data.partition(b"\n")
        if not boundary or not data:
            return [], "damaged", 1
    tail = data.rpartition(b"\n")[2]
    damaged_tail = bool(tail.strip()) and not complete_waypoint_tail(tail)
    if damaged_tail:
        data = data[:-len(tail)]
    lines = data.decode("utf-8", "replace").splitlines()
    records = [line for line in lines if line.strip() and not line.startswith("time,lat,lon,")]
    rows = waypoint_rows(records, len(records))
    skipped = len(records) - len(rows) + int(damaged_tail)
    status = ("partial" if skipped else "ok") if rows else ("damaged" if skipped else "empty")
    return rows[:limit], status, skipped


def read_waypoints(path, limit=200):
    """Newest first rows from the waypoints CSV the Live tab writes. Missing file gives []."""
    return read_waypoints_status(path, limit)[0]


def favourite_places(doc):
    """Saved places from the one shared store, as waypoint-style rows for the GPS and Map views.

    The single saved-items store (ops_agent.favourites) now holds places alongside frequencies, so a place
    the user keeps on the Favourites tab shows here too. Each row carries a name and no timestamp, which the
    table shows in place of a time."""
    rows = []
    for p in favourites.places(doc):
        rows.append({"time": "", "name": p.get("n", ""), "lat": p["lat"], "lon": p["lon"], "alt": ""})
    return rows


def waypoint_placeholder(status):
    """What an empty saved-waypoints table should say, or None once there are rows to show."""
    if status == "unreadable":
        return "The saved waypoints could not be read."
    if status == "damaged":
        return "No valid waypoints could be recovered from the saved file."
    if status == "empty":
        return "No waypoints saved yet. On Live, tap Save waypoint to keep where you are."
    return None


def build_page(win, Switch, waypoint_file):
    from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
    from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QFrame, QGridLayout, QHBoxLayout,
                                 QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
                                 QVBoxLayout, QWidget)

    class WaypointTable(QTableWidget):
        """The saved-waypoints table with a centred note while it is empty, so it says whether nothing has been
        saved or the file could not be read rather than sitting blank."""

        def __init__(self):
            super().__init__(0, 2)
            self._note = QLabel("", self.viewport())
            self._note.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._note.setWordWrap(True)
            self._note.setStyleSheet("color: #9e9e9e; font-size: 12pt; background: transparent;")
            self._note.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._note.hide()

        def resizeEvent(self, e):
            super().resizeEvent(e)
            self._note.setGeometry(self.viewport().rect())

        def set_note(self, text):
            self._note.setText(text or "")
            self._note.setGeometry(self.viewport().rect())
            self._note.setVisible(bool(text) and self.rowCount() == 0)
            if text:
                self._note.raise_()

    class Trace(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumSize(260, 180)
            self.track = []

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            text = self.palette().color(QPalette.ColorRole.WindowText)
            pts, per_px = project(self.track, self.width(), self.height())
            if not pts:
                p.setPen(text)
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Nothing recorded yet")
                p.end()
                return
            p.setPen(QPen(QColor("#2e9bff"), 3))
            for a, b in zip(pts, pts[1:]):
                p.drawLine(QPointF(*a), QPointF(*b))
            p.setPen(QPen(QColor("#111111"), 1))
            p.setBrush(QColor("#37b24d"))
            p.drawEllipse(QPointF(*pts[0]), 5, 5)
            p.setBrush(QColor("#f59f00"))
            p.drawEllipse(QPointF(*pts[-1]), 6, 6)
            p.setPen(text)
            p.drawText(QRectF(self.width() - 26, 4, 22, 18), Qt.AlignmentFlag.AlignCenter, "N")
            if per_px > 0:
                length = nice_length(per_px * self.width() / 4)
                if length:
                    px = length / per_px
                    y = self.height() - 12
                    p.drawLine(QPointF(10, y), QPointF(10 + px, y))
                    p.drawText(QPointF(14 + px, y + 4), distance_text(length))
            p.end()

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.track = []
            self.path = None
            self.recording = False
            self.retry_save = False
            self.confirmed = 0
            self.checkpoint_timer = QTimer(self)
            self.checkpoint_timer.setSingleShot(True)
            self.checkpoint_timer.timeout.connect(self.checkpoint)
            self.last = None
            root = QHBoxLayout(self)

            left = QVBoxLayout()
            rec = QFrame()
            rec.setObjectName("card")
            rl = QVBoxLayout(rec)
            row = QHBoxLayout()
            self.switch = Switch()
            self.switch.setAccessibleName("Record GPS track")
            self.switch.clicked.connect(self.toggle)
            title = QLabel("Record track")
            title.setStyleSheet("font-size: 14pt; font-weight: bold;")
            row.addWidget(title)
            row.addStretch(1)
            row.addWidget(self.switch)
            rl.addLayout(row)
            self.note = QLabel("Off. Turn it on to log where you go to a private GPX file on this device.")
            self.note.setWordWrap(True)
            self.note.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            rl.addWidget(self.note)
            left.addWidget(rec)
            stats = QFrame()
            stats.setObjectName("card")
            grid = QGridLayout(stats)
            self.values = {}
            for r, (name, _) in enumerate(stats_lines(track_stats([]))):
                a = QLabel(name)
                a.setStyleSheet("font-size: 13pt; color: #9e9e9e;")
                b = QLabel("-")
                b.setStyleSheet("font-size: 15pt;")
                grid.addWidget(a, r, 0)
                grid.addWidget(b, r, 1)
                self.values[name] = b
            left.addWidget(stats)
            self.trace = Trace()
            tr = QFrame()
            tr.setObjectName("card")
            QVBoxLayout(tr).addWidget(self.trace)
            left.addWidget(tr, 1)
            root.addLayout(left, 3)

            right = QFrame()
            right.setObjectName("card")
            wl = QVBoxLayout(right)
            cap = QLabel("Saved waypoints")
            cap.setStyleSheet("font-size: 13pt; color: #9e9e9e;")
            self.waypoint_caption = cap
            wl.addWidget(cap)
            self.table = WaypointTable()
            self.table.setHorizontalHeaderLabels(["When", "Position"])
            self.table.verticalHeader().setVisible(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            self.table.itemSelectionChanged.connect(self.sync)
            vp = self.table.viewport()
            vp.menu_target_at = self._wp_menu_target_at
            vp.menu_do = self._wp_menu_do
            wl.addWidget(self.table, 1)
            self.near = QLabel("")                      # the selected row's nearest place, while Together is on (#557)
            self.near.setWordWrap(True)
            self.near.setStyleSheet("font-size: 12pt;")
            self.near.hide()
            wl.addWidget(self.near)
            self.copy_b = QPushButton("Copy position")
            self.copy_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.copy_b.clicked.connect(self.copy)
            wl.addWidget(self.copy_b)
            root.addWidget(right, 2)
            self.rows = []
            self.load_waypoints()
            self.sync()

        def sync(self):
            r = self.table.currentRow()
            picked = 0 <= r < len(self.rows)
            self.copy_b.setEnabled(picked)
            from .together_views import beside
            near = beside(win, self.rows[r]["lat"], self.rows[r]["lon"], self.sync) if picked else ""
            self.near.setText(near)
            self.near.setVisible(bool(near))

        def load_waypoints(self):
            rows, status, skipped = _waypoint_report(waypoint_file())
            suffix = f" ({skipped} skipped)" if skipped else " (unreadable)" if status == "unreadable" else ""
            self.waypoint_caption.setText("Saved waypoints" + suffix)
            try:
                places = favourite_places(favourites.load())
            except OSError:
                places = []
            self.rows = list(rows) + places
            self.table.setRowCount(len(self.rows))
            for r, row in enumerate(self.rows):
                when = (row["time"].replace("T", " ")[:19] if row.get("time")
                        else (row.get("name") or "Saved place"))
                self.table.setItem(r, 0, QTableWidgetItem(when))
                self.table.setItem(r, 1, QTableWidgetItem(format_position(row["lat"], row["lon"],
                                                                          win_format())))
            self.table.set_note(waypoint_placeholder(status) if not self.rows else None)
            self.sync()

        def _wp_menu_target_at(self, pos):
            """A saved waypoint row: copy its position. The time+position is captured now and the row found
            again by it in menu_do, as the table can refill."""
            r = self.table.rowAt(pos.y())
            if not (0 <= r < len(self.rows)):
                return None
            row = self.rows[r]
            self._wp_pick = (row.get("time"), row.get("lat"), row.get("lon"))
            return ("waypoint", {})

        def _wp_menu_do(self, item_id):
            pick = getattr(self, "_wp_pick", None)
            if item_id == "copy" and pick:
                r = next((i for i, row in enumerate(self.rows)
                          if (row.get("time"), row.get("lat"), row.get("lon")) == pick), -1)
                if r >= 0:
                    self.table.selectRow(r)
                    self.copy()

        def copy(self):
            r = self.table.currentRow()
            if 0 <= r < len(self.rows):
                QApplication.clipboard().setText(format_position(self.rows[r]["lat"], self.rows[r]["lon"],
                                                                 win_format()))

        def toggle(self):
            if self.recording:
                self.stop()
            else:
                self.start()

        def start(self):
            if self.retry_save:
                self.switch.show_state(False)
                self.save_points(final=True)
                return
            try:
                path = new_track_path()
            except OSError as exc:
                self.switch.show_state(False)
                self.note.setText(f"Cannot start recording: {exc}")
                return
            self.track = []
            self.confirmed = 0
            self.path = path
            self.checkpoint_stamp = None
            self.recording = True
            self.switch.show_state(True)
            self.note.setText("Recording. Waiting for a fix... " + self.path)
            self.show_stats()

        def checkpoint(self):
            if self.recording and len(self.track) > self.confirmed:
                self.save_points(final=False)

        def save_points(self, final):
            self.checkpoint_timer.stop()
            try:
                # A restored or edited file at our old path belongs to the user.
                # Publish the entire walk under a free name, just like its first save.
                if not self.confirmed or _checkpoint_stamp(self.path) != self.checkpoint_stamp:
                    self.confirmed = 0
                    stem, ext = os.path.splitext(self.path)
                    paths = [self.path] + [f"{stem}-{n}{ext}" for n in range(2, 101)]
                    self.path = publish_new(paths, gpx_text(self.track))
                else:
                    write_track(self.track, self.path)
                self.checkpoint_stamp = _checkpoint_stamp(self.path)
                if self.checkpoint_stamp is None:
                    raise OSError("The track disappeared while saving")
            except OSError as exc:
                self.retry_save = final
                if not final and self.recording:
                    self.checkpoint_timer.start(CHECKPOINT_MS)
                hint = "Turn the switch on to retry before closing Ops." if final else "Stop to retry."
                self.note.setText(f"Save unconfirmed. {self.confirmed} of {len(self.track)} points confirmed. "
                                  f"{hint} {exc}")
                return
            self.confirmed = len(self.track)
            self.retry_save = False
            if final:
                self.note.setText(f"Saved {self.confirmed} points to {self.path} (private).")
            else:
                self.note.setText(f"Recording. {self.confirmed} points saved to {self.path}")

        def stop(self):
            self.checkpoint_timer.stop()
            if self.recording and self.track:
                self.save_points(final=True)
            elif self.recording:
                self.note.setText("Stopped. Nothing was recorded, so no file was written.")
            self.recording = False
            self.switch.show_state(False)

        def feed(self, tpv):
            if not self.recording:
                return
            if add_point(self.track, tpv):
                if len(self.track) >= MAX_POINTS:
                    self.stop()
                    self.note.setText("Point limit reached. " + self.note.text())
                elif (len(self.track) - 1) % SAVE_EVERY == 0:
                    self.save_points(final=False)
                elif not self.checkpoint_timer.isActive():
                    # The first unsaved point sets the deadline. Later fixes never postpone it.
                    self.checkpoint_timer.start(CHECKPOINT_MS)
                self.show_stats()

        def show_stats(self):
            for name, value in stats_lines(track_stats(self.track)):
                self.values[name].setText(value)
            self.trace.track = list(self.track)
            self.trace.update()

        def leaving(self):
            """The GPS link closes when the tab is left, so close the file off properly."""
            self.stop()

    def win_format():
        return getattr(win, "gps_format", "decimal")

    return Page()
