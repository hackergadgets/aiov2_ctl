"""Return-to-start compass: the way and distance back to where a walk began, or to a saved place.

The uConsole has no magnetometer, so "which way am I facing" comes from the GPS track itself: the course
over the last stretch of the walk. While walking, the arrow points relative to the direction of travel;
standing still (no course), it falls back to an absolute bearing from north and says so.
Pure helpers here; the Qt page is built in build_page."""
import math
import time

from ops_agent import favourites
from ops_agent.gps import FIX_TTL

from .gps_track import add_point, distance_text, favourite_places, haversine_m, valid_position

COURSE_MIN_M = 10.0     # the course needs at least this much movement to be meaningful
COURSE_POINTS = 8       # look back over at most this many track points
COURSE_GAP_S = 10.0     # do not use movement across a long pause
START = "start"
CARDINALS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def initial_bearing_deg(a, b):
    """Great-circle initial bearing from point a to point b, degrees clockwise from true north, 0..360."""
    la1, la2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlon = math.radians(b["lon"] - a["lon"])
    y = math.sin(dlon) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dlon)
    return math.degrees(math.atan2(y, x)) % 360.0


def course_from_track(track, points=COURSE_POINTS, min_m=COURSE_MIN_M):
    """Direction of travel from the recent track, or None when standing still.

    Walks back from the newest point over at most `points` points until the straight-line distance reaches
    `min_m`, so GPS jitter while stationary does not produce a spinning arrow."""
    if not track or len(track) < 2:
        return None
    last = track[-1]
    # The map drops stationary fixes, so a fresh GPS fix need not mean fresh movement.
    newer = time.time()
    for p in reversed(track[-points:]):
        if not valid_position(p):
            return None
        if "t" in p:
            stamp = p["t"]
            if type(stamp) not in (int, float) or not newer - COURSE_GAP_S <= stamp <= newer:
                return None
            newer = stamp
        if p is last:
            continue
        if haversine_m(p, last) >= min_m:
            return initial_bearing_deg(p, last)
    return None


def relative_arrow(bearing, course):
    """Arrow angle to draw: bearing relative to the course (0 = straight ahead), or the absolute bearing
    from north when there is no course. Always 0..360."""
    if bearing is None:
        return None
    return (bearing - (course or 0.0)) % 360.0 if course is not None else bearing % 360.0


def turn_text(rel):
    """A plain-words hint for a relative angle."""
    rel = rel % 360.0
    if rel <= 20 or rel >= 340:
        return "straight ahead"
    if 160 <= rel <= 200:
        return "behind you"
    side = "right" if rel < 180 else "left"
    off = rel if rel < 180 else 360 - rel
    return f"bear {side}" if off < 70 else f"turn {side}"


def cardinal(deg):
    return CARDINALS[int(((deg % 360.0) + 22.5) // 45) % 8]


def targets(track, places):
    """The picker's entries: [(key, label, point-or-None)]. 'Start of this walk' is first, with no point while
    the track is empty, then each saved place."""
    out = [(START, "Start of this walk", dict(track[0]) if track and valid_position(track[0]) else None)]
    for p in places or []:
        if not valid_position(p):
            continue
        out.append((f"place:{float(p['lat'])}:{float(p['lon'])}", p.get("name") or "Saved place", {"lat": p["lat"], "lon": p["lon"]}))
    return out


def pick(entries, key):
    """The (label, point) for a key, falling back to the first entry when the key has gone."""
    for k, label, point in entries:
        if k == key:
            return label, point
    return (entries[0][1], entries[0][2]) if entries else (None, None)


def _known_age(age):
    try:
        return type(age) in (float, int) and math.isfinite(age) and age >= 0
    except OverflowError:
        return False


def guidance(here, target, track, fix_age=None, stale_s=FIX_TTL):
    """Everything the page shows, as a dict: arrow (deg or None), mode ('relative'/'north'/None), distance
    text, and a caption that says what the arrow means or why there is none."""
    if not valid_position(target):
        return {"arrow": None, "mode": None, "distance": "-",
                "caption": "No start yet. Mark a start here, choose a saved place or start recording in Track."}
    if not valid_position(here):
        return {"arrow": None, "mode": None, "distance": "-", "caption": "No GPS fix: no direction to show."}
    bearing = initial_bearing_deg(here, target)
    dist = haversine_m(here, target)
    stale = not _known_age(fix_age) or fix_age > stale_s
    # Saved coordinates are rounded to six decimals. At the displayed zero
    # distance a bearing to that rounding error is meaningless.
    if round(dist) == 0:
        return {"arrow": None, "mode": None, "distance": distance_text(dist),
                "caption": "Last known position at target." if stale else "At target."}
    course = None if stale else course_from_track(track)
    arrow = relative_arrow(bearing, course)
    if course is not None:
        mode, caption = "relative", f"Relative to your direction of travel: {turn_text(arrow)}"
    else:
        mode = "north"
        caption = f"From north: head {cardinal(bearing)} ({bearing:.0f} deg). Walk a few steps for a relative arrow."
    if stale:
        reason = f"Fix is {fix_age:.0f} s old" if _known_age(fix_age) else "No confirmed live fix"
        caption = f"{reason}: last known position. From north: {cardinal(bearing)} ({bearing:.0f} deg)."
    return {"arrow": arrow, "mode": mode, "distance": distance_text(dist), "caption": caption,
            "bearing": bearing}


def add_place(doc, name, lat, lon):
    """Save a place into the shared favourites store (the 'fav' list), as favourites.change does for a
    frequency. Returns (ok, message); the caller saves the doc when ok."""
    return _add_place_item(doc, favourites.place(name, lat, lon))


def _add_place_item(doc, it):
    if it is None:
        return False, "not a usable position"
    g = favourites.group(doc, "fav")
    if g is None or g.get("kind") != "list":
        g = next((x for x in doc.get("groups") or [] if x.get("kind") == "list" and not x.get("preset")), None)
    if g is None:
        return False, "no list to save into"
    if len(g["items"]) >= favourites.MAX_ITEMS:
        return False, "that group is full"
    g["items"].append(it)
    return True, f"saved to {g['name']}"


def start_name(now=None):
    return time.strftime("Start %Y-%m-%d %H:%M", time.localtime(now if now is not None else time.time()))


def build_page(win, live_page):
    from PyQt6.QtCore import QPointF, Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter, QPen, QPolygonF
    from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

    from . import style

    def tok(name):
        mode = "light" if getattr(win, "theme", "dark") == "light" else "dark"
        return QColor(style.TOKENS[mode][name])

    class Arrow(QWidget):
        def __init__(self):
            super().__init__()
            self.angle = None
            self.setMinimumSize(160, 160)

        def set_angle(self, angle):
            self.angle = angle
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            r = min(self.width(), self.height()) / 2 - 6
            c = QPointF(self.width() / 2, self.height() / 2)
            p.setPen(QPen(tok("border"), 2))
            p.drawEllipse(c, r, r)
            if self.angle is None:
                p.setPen(tok("muted"))
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "?")
                p.end()
                return
            p.translate(c)
            p.rotate(self.angle)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tok("accent"))
            p.drawPolygon(QPolygonF([QPointF(0, -r * 0.85), QPointF(r * 0.35, r * 0.5),
                                     QPointF(0, r * 0.25), QPointF(-r * 0.35, r * 0.5)]))
            p.end()

    class BackPage(QWidget):
        def __init__(self):
            super().__init__()
            self.key = START
            self.recent = []
            self.before_gap = None
            self.entries = []
            root = QHBoxLayout(self)
            self.arrow = Arrow()
            root.addWidget(self.arrow, 1)
            col = QVBoxLayout()
            self.target = QComboBox()       # focusable: trackball/arrow keys step through the targets
            self.target.currentIndexChanged.connect(self.picked)
            col.addWidget(self.target)
            self.distance = QLabel("-")
            self.distance.setStyleSheet("font-size: 28pt; font-weight: bold;")
            col.addWidget(self.distance)
            self.caption = QLabel("")
            self.caption.setWordWrap(True)
            self.caption.setStyleSheet("font-size: 12pt;")
            col.addWidget(self.caption, 1)
            self.mark = QPushButton("Mark start here")
            self.mark.clicked.connect(self.mark_start)
            col.addWidget(self.mark)
            self.save_status = QLabel()
            self.save_status.setTextFormat(Qt.TextFormat.PlainText)
            self.save_status.setWordWrap(True)
            col.addWidget(self.save_status)
            root.addLayout(col, 1)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)

        def places(self):
            try:
                return favourite_places(favourites.load())
            except OSError:
                return []

        def reload_targets(self, marked=None):
            track = getattr(getattr(win, "gps_track_page", None), "track", None) or []
            entries = targets(track, self.places())
            if marked is not None:
                # Match the exact stored item, not the original higher precision fix.
                point = {"lat": marked["lat"], "lon": marked["lon"]}
                idx = next((i for i, (_, label, pos) in enumerate(entries)
                            if label == marked["n"] and pos == point), None)
                if idx is None:
                    return False
            else:
                idx = next((i for i, (key, _, _) in enumerate(entries) if key == self.key), 0)
            self.entries = entries
            self.target.blockSignals(True)
            self.target.clear()
            for k, label, _ in self.entries:
                self.target.addItem(label, k)
            self.target.setCurrentIndex(idx)
            self.key = self.target.itemData(idx)
            self.target.blockSignals(False)
            return True

        def picked(self, _=0):
            self.key = self.target.currentData() or START
            self.refresh()

        def here(self):
            """Take a single reading for the position, age and permission to mark a start."""
            g = live_page.gps
            current = g.current_fix() if g else None
            age = g.fix_age() if g else None
            if (valid_position(current) and current.get("mode") in (2, 3)
                    and _known_age(age) and age <= FIX_TTL):
                return current, age, True
            tpv = getattr(g, "last_valid_tpv", None) or live_page.tpv
            if not valid_position(tpv) or tpv.get("mode") not in (2, 3):
                return None, None, False
            # A dropped link or explicit loss of fix can precede expiry of the old position.
            return tpv, age if _known_age(age) and age > FIX_TTL else None, False

        def refresh(self):
            recorder = getattr(win, "gps_track_page", None)
            track = getattr(recorder, "track", None) or []
            if self.entries and self.entries[0][0] == START:   # the start point appears with the first fix
                self.entries[0] = targets(track, [])[0]
            _, target = pick(self.entries, self.key)
            here, age, live = self.here()
            recording = getattr(recorder, "recording", bool(track))
            # A brief loss of fix need not exceed COURSE_GAP_S. Keep the walk's
            # original destination, but never infer travel across that gap.
            if not live:
                self.before_gap = track[-1] if track else None
            elif self.before_gap is not None:
                track = track[-COURSE_POINTS:]
                for i, point in enumerate(track):
                    if point is self.before_gap:
                        track = track[i + 1:]
                        break
                else:
                    self.before_gap = None
            # The recorder ignores fixes when switched off. Keep only the few points
            # needed for the visible compass, separate from the saved walk and its start.
            if not live or not target or recording:
                self.recent.clear()
            else:
                stamp = getattr(live_page.gps, "last_fix_time", None)
                if stamp is None:
                    stamp = time.time() - age
                if self.recent and not 0 <= stamp - self.recent[-1]["t"] <= COURSE_GAP_S:
                    self.recent.clear()
                add_point(self.recent, here, now=stamp)
                del self.recent[:-COURSE_POINTS]
                track = self.recent
            g = guidance(here, target, track, age)
            self.arrow.set_angle(g["arrow"])
            self.distance.setText(g["distance"])
            self.caption.setText(g["caption"])
            self.mark.setEnabled(live)

        def mark_start(self):
            t, _, live = self.here()
            if not live:
                self.save_status.setText("A live GPS fix is needed to mark a start.")
                return
            name = start_name()
            marked = favourites.place(name, t["lat"], t["lon"])
            try:
                doc = favourites.load()
                ok, msg = _add_place_item(doc, marked)
                if ok:
                    favourites.save(doc)
            except OSError as e:
                ok, msg = False, f"could not confirm save: {e}"
            if ok:
                if not self.reload_targets(marked):
                    self.save_status.setText("Could not reload the marked start. Check Favourites. Target unchanged.")
                    return
                self.refresh()
                tp = getattr(win, "gps_track_page", None)
                if tp is not None and hasattr(tp, "load_waypoints"):
                    tp.load_waypoints()
            self.save_status.setText(f"{name}: {msg}")

        def entering(self):
            self.save_status.clear()
            self.reload_targets()
            self.refresh()
            self.timer.start(1000)

        def leaving(self):
            self.timer.stop()
            self.recent.clear()

    return BackPage()
