"""A slowly turning globe with the real edge of day and night (#557): a widget, and one of the screensavers.

The land is drawn once, flat, into a small map with a number for each point: sea, land or coast. Once a minute the
map is lit for where the Sun is. The globe itself is a list of which map point shows at each of its own points, and
turning it only slides that list along the map, so a frame is one lookup and one enlarged picture, whatever is on
show. That is what keeps it cheap on a computer that draws without a graphics chip.

The outlines are Natural Earth's (public domain), as built for to.gether.earth. Plain Python apart from the
functions that say they need Qt; NumPy is used when it is there, with bigger dots when it is not."""
import functools
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

from . import night_sky

WORLD_FILE = night_sky.DATA / "world-110m-v1.json"
CREDIT = "Made with Natural Earth"
TURN_SECONDS = 96                   # one turn: a map point a frame at 15 frames a second
TILT = 18.0                         # degrees of latitude in the middle when no place is set
SEA, LAND, COAST = 0, 1, 2
# The Sun's height at which each step of light begins: dark, deep twilight, twilight and day.
LIGHT_FROM = (-12.0, -6.0, -0.833)
LEVELS = len(LIGHT_FROM) + 1
SKY, RIM = 3 * LEVELS, 3 * LEVELS + 1        # the numbers for round the globe, and for its edge
RELIGHT_SECONDS = 60


# ---- the world ---------------------------------------------------------------------------------------------------
def outline(steps, scale):
    """[(lon, lat)] in degrees from one shape: a first point and then the step to each next, in 1/scale degrees."""
    if len(steps) < 6 or len(steps) % 2 or any(type(v) is not int for v in steps):
        raise ValueError("The world outline is damaged.")
    x = y = 0
    out = []
    for dx, dy in zip(steps[::2], steps[1::2]):
        x, y = x + dx, y + dy
        if abs(x) > 180 * scale or abs(y) > 90 * scale:
            raise ValueError("The world outline is damaged.")
        out.append((x / scale, y / scale))
    return out


def read_world(path=WORLD_FILE):
    """{"land": [[(lon, lat), ...]], "lakes": [...]}, or ValueError."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if doc["version"] != 1 or not doc["land"] or doc["scale"] < 1:
            raise ValueError("The world outline is damaged.")
        return {part: [outline(steps, doc["scale"]) for steps in doc[part]] for part in ("land", "lakes")}
    except (OSError, KeyError, TypeError) as err:
        raise ValueError("The world outline could not be read.") from err


@functools.lru_cache(maxsize=1)
def world():
    """The shipped outline, kept. With a damaged file the globe is all sea, and still has its day and night."""
    try:
        return read_world()
    except ValueError:
        return {"land": [], "lakes": []}


def credit():
    """The credit to show with the globe. Natural Earth does not ask for one; this is the wording it suggests."""
    return CREDIT


# ---- day and night -----------------------------------------------------------------------------------------------
def subsolar(when):
    """The (lat, lon) that has the Sun straight overhead."""
    ra, dec = night_sky.sun_place(when)
    return dec, (ra - night_sky.sidereal_deg(when) + 180.0) % 360.0 - 180.0


def lit_half_width(lat, sun_lat, height):
    """How far either side of noon, in degrees of longitude, the Sun is above `height` at a latitude: 0 to 180."""
    p, d = math.radians(lat), math.radians(sun_lat)
    k = (math.sin(math.radians(height)) - math.sin(p) * math.sin(d)) / max(1e-9, math.cos(p) * math.cos(d))
    return math.degrees(math.acos(max(-1.0, min(1.0, k))))


SHADES = [bytes(min(255, kind * LEVELS + level) for kind in range(256)) for level in range(LEVELS)]


def light_map(kinds, cols, rows, sun):
    """The map lit for a subsolar point, each row twice over so that a turned globe never runs off its end.
    `kinds` is cols * rows of SEA, LAND and COAST; the result holds kind * LEVELS + level."""
    sun_lat, sun_lon = sun
    start = (round((sun_lon + 180.0) / 360.0 * cols) + cols // 2) % cols        # midnight: a row from here never wraps
    out = bytearray(2 * cols * rows)
    for y in range(rows):
        row = kinds[y * cols:(y + 1) * cols]
        row = row[start:] + row[:start]
        lit = bytearray(row.translate(SHADES[0]))
        lat = 90.0 - (y + 0.5) * 180.0 / rows
        for level, height in enumerate(LIGHT_FROM, 1):
            half = round(lit_half_width(lat, sun_lat, height) / 360.0 * cols)
            a, b = cols // 2 - half, cols // 2 + half
            lit[a:b] = row[a:b].translate(SHADES[level])
        out[2 * y * cols:2 * (y + 1) * cols] = (lit[cols - start:] + lit[:cols - start]) * 2
    return out


# ---- the globe ---------------------------------------------------------------------------------------------------
def map_size(np):
    return (1440, 720) if np is not None else (360, 180)


def globe_points(side, tilt, cols, rows, np=None):
    """(where, which, rim) for a globe `side` points across with latitude `tilt` in the middle: the points of the
    picture on the globe, the map point each shows when longitude -180 is in the middle, and the points of its edge."""
    t, half = math.radians(tilt), side / 2
    if np is not None:
        across = (np.arange(side) + 0.5) / half - 1
        x, y = np.meshgrid(across, -across)
        far = x * x + y * y
        edge = 1 - 2.2 / half
        rim = np.flatnonzero((far < 1) & (far >= edge * edge))
        where = np.flatnonzero(far < edge * edge)
        x, y = x.ravel()[where], y.ravel()[where]
        z = np.sqrt(1 - x * x - y * y)
        up = np.clip(y * math.cos(t) + z * math.sin(t), -1, 1)
        lon = np.arctan2(x, z * math.cos(t) - y * math.sin(t))
        row = np.minimum(rows - 1, ((0.5 - np.arcsin(up) / math.pi) * rows).astype(np.intp))
        col = np.floor(lon / (2 * math.pi) * cols).astype(np.intp) % cols
        return where, row * 2 * cols + col, rim
    where, which, rim, edge = [], [], [], 1 - 2.2 / half
    for j in range(side):
        y = 1 - (j + 0.5) / half
        for i in range(side):
            x = (i + 0.5) / half - 1
            far = x * x + y * y
            if far >= 1:
                continue
            if far >= edge * edge:
                rim.append(j * side + i)
                continue
            z = math.sqrt(1 - far)
            up = max(-1.0, min(1.0, y * math.cos(t) + z * math.sin(t)))
            lon = math.atan2(x, z * math.cos(t) - y * math.sin(t))
            row = min(rows - 1, int((0.5 - math.asin(up) / math.pi) * rows))
            where.append(j * side + i)
            which.append(row * 2 * cols + math.floor(lon / (2 * math.pi) * cols) % cols)
    return where, which, rim


def spot(lat, lon, tilt, middle):
    """Where a place is on the globe, as (x, y) from -1 to 1 with y down, or None when it is round the back."""
    p, k, t = math.radians(lat), math.radians(lon - middle), math.radians(tilt)
    x, y, z = math.cos(p) * math.sin(k), math.sin(p), math.cos(p) * math.cos(k)
    if y * math.sin(t) + z * math.cos(t) <= 0.05:
        return None
    return x, -(y * math.cos(t) - z * math.sin(t))


def middle_at(seconds, start=0.0):
    """The longitude in the middle after so many seconds. The world turns to the east, so it counts down."""
    return (start - seconds * 360.0 / TURN_SECONDS + 180.0) % 360.0 - 180.0


def tilt_for(lat):
    """A tilt that always has the place on show, without looking straight down on a pole."""
    return max(-60.0, min(60.0, lat * 0.6))


def colours(pal, mix):
    """The '#rrggbb' for each number in the picture, in the theme's colours."""
    # Night is dark in the light theme too, or it would look like the brighter side.
    dark = mix(pal["screen"], "#000000", 0.4)
    sea, land = mix(pal["bg"], pal["data"], 0.30), mix(pal["bg"], pal["accent"], 0.85)
    out = []
    for colour in (sea, land, mix(pal["accent"], pal["text"], 0.45)):
        out += [mix(dark, colour, k) for k in (0.26, 0.42, 0.68, 1.0)]
    return out + [pal["bg"], mix(pal["bg"], pal["data"], 0.7)]


def dot_size(size, np):
    """Screen pixels to each point of a globe `size` pixels across."""
    return 2 if np is not None else max(2, math.ceil(size / 110))


class Globe:
    """What is kept between frames. frame() and paint() need Qt."""

    def __init__(self, pal, mix, np=None, land=None):
        self.np, self.land = np, land or world()
        self.cols, self.rows = map_size(np)
        self.inks, self.bg = colours(pal, mix), pal["bg"]
        self.kinds = self.lit = self.lit_at = self.shape = None

    def draw_map(self):
        """The flat map, once: SEA, LAND and COAST as bytes."""
        from PyQt6.QtCore import QPointF, Qt
        from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF

        image = QImage(self.cols, self.rows, QImage.Format.Format_Grayscale8)
        image.fill(QColor(SEA, SEA, SEA))
        p = QPainter(image)
        coast = QPen(QColor(COAST, COAST, COAST), 1)
        for part, ink in (("land", LAND), ("lakes", SEA)):
            p.setBrush(QColor(ink, ink, ink))
            for shape in self.land[part]:
                flat = QPolygonF([QPointF((lon + 180) / 360 * self.cols, (90 - lat) / 180 * self.rows)
                                  for lon, lat in shape])
                p.setPen(Qt.PenStyle.NoPen)
                p.drawPolygon(flat)
                p.setPen(coast)
                # The outline is cut at the date line and at the pole. Those cuts are not coast.
                for a, b, (alon, alat), (blon, blat) in zip(flat, list(flat)[1:] + [flat[0]], shape,
                                                            shape[1:] + shape[:1]):
                    if not (abs(alon) == abs(blon) == 180 or alat == blat == -90):
                        p.drawLine(a, b)
        p.end()
        return bytes(image.constBits().asstring(image.bytesPerLine() * self.rows))

    def light(self, when):
        """Light the map again when it is new or the light on it is a minute old."""
        if self.kinds is None:
            self.kinds = self.draw_map()
        if self.lit is None or abs((when - self.lit_at).total_seconds()) >= RELIGHT_SECONDS:
            self.lit, self.lit_at = light_map(self.kinds, self.cols, self.rows, subsolar(when)), when
            if self.np is not None:
                self.lit = self.np.frombuffer(self.lit, dtype=self.np.uint8)

    def set_shape(self, side, tilt):
        if self.shape == (side, tilt):
            return
        self.shape = (side, tilt)
        self.where, self.which, rim = globe_points(side, tilt, self.cols, self.rows, self.np)
        blank = bytearray([SKY]) * (side * side)
        for i in rim:
            blank[i] = RIM
        self.points = blank if self.np is None else self.np.frombuffer(blank, dtype=self.np.uint8)

    def frame(self, side, tilt, middle, when):
        """The globe as a QImage `side` points across."""
        from PyQt6.QtGui import QColor, QImage

        self.light(when)
        self.set_shape(side, tilt)
        turn = round((middle + 180.0) / 360.0 * self.cols) % self.cols
        if self.np is not None:
            self.points[self.where] = self.lit[self.which + turn]
        else:
            points, lit = self.points, self.lit
            for i, at in zip(self.where, self.which):
                points[i] = lit[at + turn]
        # QImage reads the buffer it is given; self.points outlives it, and it is drawn before the next frame.
        image = QImage(self.points.data if self.np is not None else bytes(self.points), side, side, side,
                       QImage.Format.Format_Indexed8)
        image.setColorTable([QColor(ink).rgb() for ink in self.inks])
        return image

    def paint(self, painter, x, y, size, middle, when, tilt=TILT, marker=None, marker_ink="#ffffff"):
        """Draw the globe `size` pixels across with its top left corner at (x, y). Returns where the marker, a
        (lat, lon), was drawn, or None when it is round the back or there is none."""
        from PyQt6.QtCore import QRect
        from PyQt6.QtGui import QColor

        dot = dot_size(size, self.np)
        side = max(8, size // dot // 4 * 4)
        wide = side * dot
        x, y = int(x + (size - wide) // 2), int(y + (size - wide) // 2)
        painter.drawImage(QRect(x, y, wide, wide), self.frame(side, tilt, middle, when))
        at = spot(*marker, tilt, middle) if marker else None
        if at is None:
            return None
        mx, my = round(x + (at[0] + 1) * wide / 2), round(y + (at[1] + 1) * wide / 2)
        painter.fillRect(mx - 5, my - 5, 11, 11, QColor(self.bg))
        painter.fillRect(mx - 3, my - 3, 7, 7, QColor(marker_ink))
        return mx, my


# ---- the widget --------------------------------------------------------------------------------------------------
def build_view(win):
    """The globe as a widget. It turns only while it can be seen, and not at all with Reduce motion on."""
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import QSizePolicy, QWidget

    from . import pixel, screensaver, style

    np = screensaver.numpy_or_none()

    class GlobeView(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumSize(200, 160)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.setAccessibleName("World globe")
            self.setAccessibleDescription("The world, with where it is day and night now")
            self.place, self.label, self.when = None, "", None
            self.turning, self.middle, self.tilt = True, 0.0, TILT
            self.globe = self.look = self.pacer = None
            self.last, self.paint_ms = 0.0, 0.0
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)

        def set_place(self, lat, lon, label=""):
            """Mark a place and turn to it. None for either takes the marker away."""
            ok = lat is not None and lon is not None and abs(lat) <= 90 and abs(lon) <= 180
            self.place, self.label = ((float(lat), float(lon)), str(label)) if ok else (None, "")
            self.tilt = tilt_for(lat) if ok else TILT
            if ok:
                self.middle = float(lon)
            self.update()

        def set_time(self, when=None):
            """Day and night at an aware datetime, or as they are now with None."""
            self.when = when
            if self.globe is not None:
                self.globe.lit = None
            self.update()

        def set_turning(self, on):
            self.turning = bool(on)
            if not on and self.place:
                self.middle = self.place[1]
            self.sync()
            self.update()

        def moving(self):
            return self.turning and not getattr(win, "settings", {}).get("reduce_motion")

        def sync(self):
            """Start or stop the timer. A still globe only needs its light seen to once a minute."""
            if not self.isVisible():
                self.timer.stop()
                return
            self.last = time.monotonic()
            if self.moving():
                self.pacer = screensaver.new_pacer("globe")
                self.timer.start(self.pacer.interval)
            else:
                self.pacer = None
                self.timer.start(RELIGHT_SECONDS * 1000)

        def tick(self):
            if win.isMinimized() or getattr(win, "presentation_suspended", False):
                self.last = time.monotonic()
                return
            if self.moving() != (self.pacer is not None):               # the setting was changed while we were showing
                self.sync()
            now = time.monotonic()
            gap, self.last = now - self.last, now
            if self.pacer is not None:
                self.middle = middle_at(min(gap, 0.25), self.middle)
                changed = self.pacer.frame(gap * 1000, self.paint_ms)
                if changed:
                    self.timer.setInterval(changed)
            self.update()

        def showEvent(self, event):
            super().showEvent(event)
            self.sync()

        def hideEvent(self, event):
            super().hideEvent(event)
            self.timer.stop()

        def paintEvent(self, _event):
            began = time.monotonic()
            pal = pixel.palette(getattr(win, "theme", "dark"))
            look = tuple(pal.values())
            if self.globe is None or self.look != look:
                self.globe, self.look = Globe(pal, screensaver.mix, np), look
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(pal["bg"]))
            size = max(16, min(self.width(), self.height()) - 8)
            at = self.globe.paint(p, (self.width() - size) // 2, (self.height() - size) // 2, size, self.middle,
                                  self.when or datetime.now(timezone.utc), self.tilt, self.place, pal["text"])
            if at and self.label:
                p.setFont(style.pixel_font(16))
                metrics = p.fontMetrics()
                words = metrics.elidedText(self.label, Qt.TextElideMode.ElideRight, self.width() // 2)
                wide = metrics.horizontalAdvance(words)
                x = max(2, min(self.width() - wide - 6, at[0] + 10))
                p.fillRect(x - 3, at[1] - 10, wide + 6, 20, QColor(pal["bg"]))
                p.setPen(QColor(pal["text"]))
                p.drawText(x, at[1] + 5, words)
            p.end()
            self.paint_ms = (time.monotonic() - began) * 1000

    return GlobeView()
