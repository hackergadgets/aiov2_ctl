"""The night sky above a place: the stars, the constellations and the Moon, with no signal (#557).

The whole sky as a round chart, as it looks lying on your back with your head to the north: the point overhead is in
the middle, the horizon is the rim, north is at the top and so east is on the LEFT.

The stars are kept as directions at the epoch J2000. For each picture the observer's own north, east and up are
turned into that same frame once, and then a star's place is three short sums. The Sun and Moon's longitudes come
from ops_agent/daylight.py. Stars are good to about 0.02 degrees and the Moon to about 0.3, finer than the chart.

The star and constellation files are CC BY-SA 4.0; see ops_agent/data/THIRD_PARTY.md. Everything above build_view()
is plain Python and is tested without a screen."""
import base64
import functools
import json
import math
import struct
from datetime import datetime, timezone
from pathlib import Path

from ops_agent import daylight

DATA = Path(__file__).resolve().parent.parent / "ops_agent" / "data"
STARS_FILE, LINES_FILE = DATA / "sky-stars-v1.json", DATA / "sky-constellations-v1.json"
CREDITS = ("Stars: HYG v4.4, David Nash / astronexus, CC BY-SA 4.0",
           "Constellation lines and names: Stellarium modern sky culture, CC BY-SA 4.0")
FAINTEST = 5.0                      # magnitude: about 1,600 stars, what a dark sky shows without effort
MOON_PARALLAX = 0.0166              # the Earth's radius over the Moon's mean distance
REFRESH_MS = 60_000


# ---- where things are --------------------------------------------------------------------------------------------
def vector(ra, dec):
    a, d = math.radians(ra), math.radians(dec)
    return math.cos(d) * math.cos(a), math.cos(d) * math.sin(a), math.sin(d)


def ra_dec(v):
    return math.degrees(math.atan2(v[1], v[0])) % 360.0, math.degrees(math.asin(max(-1.0, min(1.0, v[2]))))


def sidereal_deg(when, lon=0.0):
    """Mean sidereal time in degrees at a longitude: the right ascension that is due south or north just now."""
    return (280.46061837 + 360.98564736629 * daylight._days(when) + lon) % 360.0


def precess(v, when, back=False):
    """A direction at J2000 turned to the equator and equinox of the date, or `back` again."""
    t = daylight._days(when) / 36525.0
    zeta, z, theta = (math.radians(s / 3600.0) for s in (
        2306.2181 * t + 0.30188 * t * t, 2306.2181 * t + 1.09468 * t * t, 2004.3109 * t - 0.42665 * t * t))
    first, last = (-z, -zeta) if back else (zeta, z)
    theta = -theta if back else theta

    def about_pole(p, angle):
        c, s = math.cos(angle), math.sin(angle)
        return p[0] * c - p[1] * s, p[0] * s + p[1] * c, p[2]

    x, y, h = about_pole(v, first)
    c, s = math.cos(theta), math.sin(theta)
    return about_pole((x * c - h * s, y, x * s + h * c), last)


def horizon_frame(lat, lon, when):
    """The observer's (north, east, up) as directions of the date."""
    p, s = math.radians(lat), math.radians(sidereal_deg(when, lon))
    return ((-math.sin(p) * math.cos(s), -math.sin(p) * math.sin(s), math.cos(p)),
            (-math.sin(s), math.cos(s), 0.0),
            (math.cos(p) * math.cos(s), math.cos(p) * math.sin(s), math.sin(p)))


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def alt_az(ra, dec, lat, lon, when):
    """(height, bearing from true north) in degrees of a place given for the date. No refraction."""
    n, e, u = (dot(vector(ra, dec), axis) for axis in horizon_frame(lat, lon, when))
    return math.degrees(math.asin(max(-1.0, min(1.0, u)))), math.degrees(math.atan2(e, n)) % 360.0


def _from_ecliptic(along, above, when):
    """(right ascension, declination) of a place on the sky's other grid, the one the Sun moves along."""
    x, y, z = vector(along, above)
    tilt = math.radians(23.439 - 0.0000004 * daylight._days(when))
    return ra_dec((x, y * math.cos(tilt) - z * math.sin(tilt), y * math.sin(tilt) + z * math.cos(tilt)))


def sun_place(when):
    """The Sun's (right ascension, declination) in degrees, for the date."""
    return _from_ecliptic(daylight._sun_longitude(daylight._days(when)), 0.0, when)


def moon_place(when):
    """The Moon's (right ascension, declination) in degrees for the date, seen from the Earth's centre."""
    days = daylight._days(when)
    d = math.radians(297.8502 + 12.19074912 * days)
    m = math.radians(357.5291 + 0.98560028 * days)
    n = math.radians(134.9634 + 13.06499295 * days)
    f = math.radians(93.2721 + 13.22935024 * days)
    above = (5.128 * math.sin(f) + 0.281 * math.sin(n + f) + 0.278 * math.sin(n - f) + 0.173 * math.sin(2 * d - f)
             + 0.055 * math.sin(2 * d - n + f) + 0.046 * math.sin(2 * d - n - f) + 0.033 * math.sin(2 * d + f)
             + 0.017 * math.sin(2 * n + f) + 0.008 * math.sin(2 * d - m - f))
    return _from_ecliptic(daylight.moon_age_deg(when) + daylight._sun_longitude(days), above, when)


def moon_height(lat, lon, when):
    """The Moon's (height, bearing) from this place: up to a degree lower than from the Earth's centre."""
    alt, az = alt_az(*moon_place(when), lat, lon, when)
    return alt - math.degrees(math.asin(math.cos(math.radians(alt)) * MOON_PARALLAX)), az


def chart_xy(alt, az):
    """Where a height and bearing go on the chart: (0, 0) overhead, 1 at the horizon, y down, east to the left."""
    r, a = (90.0 - alt) / 90.0, math.radians(az)
    return -r * math.sin(a), -r * math.cos(a)


# ---- the files ---------------------------------------------------------------------------------------------------
def read_stars(path=STARS_FILE):
    """[(direction, magnitude, colour index)], or ValueError."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        raw = base64.b64decode(doc["stars"], validate=True)
        if doc["version"] != 1 or not raw or len(raw) != doc["count"] * 6:
            raise ValueError("The star file is damaged.")
        return [(vector(ra * 360.0 / 65536, dec * 90.0 / 32767), mag / 20 - 2, colour / 100 - 0.5)
                for ra, dec, mag, colour in struct.iter_unpack("<HhBB", raw)]
    except (OSError, KeyError, TypeError) as err:
        raise ValueError("The star file could not be read.") from err


def read_constellations(path=LINES_FILE):
    """[{"name", "label": direction, "lines": [[direction, ...], ...]}], or ValueError."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if doc["version"] != 1 or not doc["constellations"]:
            raise ValueError("The constellation file is damaged.")
        return [{"name": str(c["name"]), "label": vector(*c["label"]),
                 "lines": [[vector(*point) for point in line] for line in c["lines"]]}
                for c in doc["constellations"]]
    except (OSError, KeyError, TypeError, AttributeError) as err:
        raise ValueError("The constellation file could not be read.") from err


@functools.lru_cache(maxsize=1)
def load():
    """(stars, constellations) from the shipped files, kept. Either is empty when its file is damaged."""
    out = []
    for read in (read_stars, read_constellations):
        try:
            out.append(read())
        except ValueError:
            out.append([])
    return tuple(out)


def credits():
    """The credit lines to show with the chart. The licence asks for both, and for its name."""
    return CREDITS


# ---- the picture as numbers --------------------------------------------------------------------------------------
def sky(lat, lon, when, stars, constellations=(), faintest=FAINTEST):
    """What is above the horizon, in chart_xy places: {"stars": [(x, y, magnitude, colour index)], "lines":
    [[(x, y), ...]], "names": [(x, y, name)], "moon": {...} or None, "sun_height"}. A line that goes below the
    horizon is kept to its first point under it, outside the rim, so the drawing can cut it there."""
    north, east, up = (precess(axis, when, back=True) for axis in horizon_frame(lat, lon, when))
    quarter = math.pi / 2

    def place(v):
        n, e, u = dot(v, north), dot(v, east), dot(v, up)
        flat = math.hypot(n, e)
        k = math.acos(max(-1.0, min(1.0, u))) / quarter / flat if flat > 1e-9 else 0.0
        return -e * k, -n * k, u

    seen = []
    ux, uy, uz = up
    for v, mag, colour in stars:
        if mag <= faintest and v[0] * ux + v[1] * uy + v[2] * uz > 0:
            seen.append((*place(v)[:2], mag, colour))
    lines, names = [], []
    for c in constellations:
        for line in c["lines"]:
            points = [place(v) for v in line]
            for a, b in zip(points, points[1:]):
                if a[2] > 0 or b[2] > 0:
                    lines.append((a[:2], b[:2]))
        x, y, u = place(c["label"])
        if u > 0.1:                                       # a name right on the rim would run off it
            names.append((x, y, c["name"]))
    moon, (alt, az) = None, moon_height(lat, lon, when)
    if alt > 0:
        x, y = chart_xy(alt, az)
        sx, sy = chart_xy(*alt_az(*sun_place(when), lat, lon, when))
        phase, lit = daylight.moon_phase(when)
        moon = {"x": x, "y": y, "height": alt, "bearing": az, "phase": phase, "lit": lit,
                "towards_sun": math.degrees(math.atan2(sy - y, sx - x))}
    return {"stars": seen, "lines": lines, "names": names, "moon": moon,
            "sun_height": daylight.sun_height(lat, lon, when)}


def star_size(mag, radius):
    """How wide to draw a star, in pixels, on a chart this big."""
    return max(1.0, (5.6 - mag) * 0.62 * max(0.7, min(1.6, radius / 260)))


def light_words(sun_height):
    """What the Sun does to the view, in a few words. Empty when the sky is dark."""
    if sun_height >= daylight.HORIZON_DEG:
        return "Daylight now"
    return "Twilight now" if sun_height > -12 else ""


def spoken(picture):
    """The chart in words, for a screen reader."""
    moon = picture["moon"]
    words = f"{len(picture['stars'])} stars above the horizon. "
    if moon:
        words += f"Moon {round(moon['height'])} degrees up, {daylight.compass_point(moon['bearing'])}. {moon['phase']}."
    else:
        words += "The Moon is below the horizon."
    return words


# ---- on the screen -----------------------------------------------------------------------------------------------
def build_view(win):
    """The chart with its Constellations button. `win.theme` picks the palette, as on every other page."""
    from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
    from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget

    from . import pixel, style
    from .screensaver import mix

    class Chart(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumSize(240, 200)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            self.position = self.when = None
            self.constellations = True
            self.picture = None                           # the numbers, until the place, time or minute changes
            self.drawn, self.drawn_for = None, None

        def forget(self):
            self.picture = self.drawn = None
            self.update()

        def numbers(self):
            if self.picture is None:
                self.picture = sky(*self.position, self.when or datetime.now(timezone.utc), *load())
                self.setAccessibleDescription(spoken(self.picture))
            return self.picture

        def paintEvent(self, _event):
            pal = pixel.palette(getattr(win, "theme", "dark"))
            key = (self.width(), self.height(), self.constellations, self.devicePixelRatioF(), tuple(pal.values()))
            if self.drawn is None or self.drawn_for != key:
                self.drawn, self.drawn_for = self.draw(pal), key
            p = QPainter(self)
            p.drawPixmap(0, 0, self.drawn)
            p.end()

        def draw(self, pal):
            ratio = self.devicePixelRatioF()
            pix = QPixmap(max(1, round(self.width() * ratio)), max(1, round(self.height() * ratio)))
            pix.setDevicePixelRatio(ratio)
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            centre = QPointF(self.width() / 2, self.height() / 2)
            radius = max(20.0, min(self.width(), self.height()) / 2 - 24)
            # The sky is dark in the light theme too, so stars read as stars.
            dome, ink = mix(pal["screen"], "#000000", 0.5), "#ffffff"
            p.setPen(QPen(QColor(pal["line"]), 2))
            p.setBrush(QColor(dome))
            p.drawEllipse(centre, radius, radius)
            p.setBrush(Qt.BrushStyle.NoBrush)
            self.compass(p, centre, radius, pal)
            problem = ("Waiting for a position" if self.position is None
                       else "" if load()[0] else "The star data could not be read")
            if problem:
                p.setFont(style.pixel_font(16))
                p.setPen(QColor(ink))
                p.drawText(QRectF(centre.x() - radius, centre.y() - 20, 2 * radius, 40),
                           Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, problem)
            if self.position is not None:
                p.save()
                rim = QPainterPath()
                rim.addEllipse(centre, radius - 1, radius - 1)
                p.setClipPath(rim)
                self.contents(p, centre, radius, pal, dome, ink)
                p.restore()
                self.words(p, centre, radius, dome)
                if self.numbers()["moon"]:
                    self.moon(p, centre, radius, self.numbers()["moon"], pal, dome, ink)
                words = light_words(self.numbers()["sun_height"])
                if words:
                    p.setFont(style.pixel_font(16))
                    p.setPen(QColor(pal["warn"]))
                    p.drawText(QPointF(4, 16), words)
            p.end()
            return pix

        def compass(self, p, centre, radius, pal):
            p.setFont(style.pixel_font(16))
            for word, bearing in (("N", 0), ("E", 90), ("S", 180), ("W", 270)):
                x, y = chart_xy(0, bearing)
                at = QPointF(centre.x() + x * (radius + 12), centre.y() + y * (radius + 12))
                p.setPen(QColor(pal["accent"] if word == "N" else pal["text"]))
                p.drawText(QRectF(at.x() - 10, at.y() - 10, 20, 20), Qt.AlignmentFlag.AlignCenter, word)
            p.setPen(Qt.PenStyle.NoPen)                   # an arrowhead as well, so north never relies on colour
            p.setBrush(QColor(pal["accent"]))
            top = centre.y() - radius
            p.drawPolygon([QPointF(centre.x() - 6, top + 9), QPointF(centre.x() + 6, top + 9),
                           QPointF(centre.x(), top)])
            p.setBrush(Qt.BrushStyle.NoBrush)

        def contents(self, p, centre, radius, pal, dome, ink):
            picture = self.numbers()

            def at(x, y):
                return QPointF(centre.x() + x * radius, centre.y() + y * radius)

            if self.constellations:
                p.setPen(QPen(QColor(mix(dome, pal["accent"], 0.7)), 1))
                for a, b in picture["lines"]:
                    p.drawLine(at(*a), at(*b))
            p.setPen(Qt.PenStyle.NoPen)
            colours = [QColor(mix(dome, ink, k)) for k in (0.55, 0.75, 1.0)]
            for x, y, mag, _colour in picture["stars"]:
                size = star_size(mag, radius)
                p.setBrush(colours[0 if mag > 4 else 1 if mag > 2.5 else 2])
                where = at(x, y)
                if size < 2:
                    p.fillRect(QRectF(where.x() - size / 2, where.y() - size / 2, size, size), p.brush())
                else:
                    p.drawEllipse(where, size / 2, size / 2)

        def words(self, p, centre, radius, dome):
            """The constellations' names, moved in from the rim where they would run over it."""
            if not self.constellations:
                return
            p.setFont(style.pixel_font(12 if radius < 300 else 16))
            p.setPen(QColor(mix(dome, "#ffffff", 0.7)))
            taken, metrics = [], p.fontMetrics()
            for x, y, name in self.numbers()["names"]:
                wide, tall = metrics.horizontalAdvance(name), metrics.height()
                room = math.sqrt(max(0.0, radius ** 2 - (abs(y * radius) + tall / 2) ** 2)) - wide / 2 - 4
                if room < 0:
                    continue
                middle = centre.x() + max(-room, min(room, x * radius))
                box = QRectF(middle - wide / 2, centre.y() + y * radius - tall / 2, wide, tall)
                if not any(box.intersects(other) for other in taken):         # one name over another reads as neither
                    p.drawText(box, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextDontClip, name)
                    taken.append(box)

        def moon(self, p, centre, radius, moon, pal, dome, ink):
            r, where = 9.0, QPointF(centre.x() + moon["x"] * radius, centre.y() + moon["y"] * radius)
            p.save()
            p.translate(where)
            p.setPen(QPen(QColor(ink), 1))
            p.setBrush(QColor(mix(dome, ink, 0.2)))
            p.drawEllipse(QPointF(0, 0), r, r)
            # The bright half faces the Sun. The edge of the shadow is half an ellipse, added to it or taken off.
            p.rotate(moon["towards_sun"])
            half = QPainterPath()
            half.moveTo(0, r)
            half.arcTo(QRectF(-r, -r, 2 * r, 2 * r), 270, 180)
            half.closeSubpath()
            bulge = r * abs(2 * moon["lit"] / 100 - 1)
            shadow = QPainterPath()
            shadow.addEllipse(QPointF(0, 0), bulge, r)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ink))
            p.drawPath(half.united(shadow) if moon["lit"] > 50 else half.subtracted(shadow))
            p.restore()
            p.setFont(style.pixel_font(16))
            p.setPen(QColor(pal["warn"] if getattr(win, "theme", "dark") != "light" else ink))
            p.drawText(QPointF(where.x() + r + 4, where.y() + 5), "Moon")

    class NightSky(QWidget):
        def __init__(self):
            super().__init__()
            self.chart = Chart()
            self.chart.setAccessibleName("Night sky")
            self.toggle = QPushButton("Constellations")
            self.toggle.setCheckable(True)
            self.toggle.setChecked(True)
            self.toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.toggle.setToolTip("Show the constellation lines and names")
            self.toggle.toggled.connect(self.set_constellations)
            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.addWidget(self.chart, 1)
            row = QHBoxLayout()
            row.addWidget(self.toggle)
            row.addStretch(1)
            root.addLayout(row)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)

        def set_position(self, lat, lon):
            """Where from, in degrees. None for either clears it."""
            wanted = None if lat is None or lon is None else (float(lat), float(lon))
            if wanted is not None and not (abs(wanted[0]) <= 90 and abs(wanted[1]) <= 180):
                wanted = None
            if wanted != self.chart.position:
                self.chart.position = wanted
                self.chart.forget()

        def set_time(self, when=None):
            """Show the sky at an aware datetime, or as it is now, kept up to date, with None."""
            self.chart.when = when.astimezone(timezone.utc) if when is not None else None
            self.chart.forget()

        def set_constellations(self, on):
            self.chart.constellations = bool(on)
            self.toggle.setChecked(bool(on))
            self.chart.update()

        def refresh(self):
            if self.chart.when is None:
                self.chart.forget()

        def showEvent(self, event):
            super().showEvent(event)
            self.refresh()
            self.timer.start(REFRESH_MS)

        def hideEvent(self, event):
            super().hideEvent(event)
            self.timer.stop()

    return NightSky()
