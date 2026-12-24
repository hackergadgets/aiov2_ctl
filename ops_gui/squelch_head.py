"""Just Squelch's face, as big as the screen allows, with every port on the case wired into his brain.

The face fills the screen. His mouth is a waveform between two lips: it takes the shape of his own words, the radio's
sound or the room's. The brain lies dim in a hollow behind his eyes, where the wires end, and a fold of it lights now and
then. While a radio plays, the station is on a small plate over his eyes and the receiver's waterfall runs behind him."""
import math

try:
    import numpy as np
except ImportError:                                         # everything but the waterfall works without it
    np = None
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap, QRegion

from . import squelch_body as him, squelch_dance, squelch_stage as stage, style

WIDE, HIGH = 98, 50                                         # the face
EYE_AT, CHEEKS = ((38, 21), (60, 21)), ((25, 32), (67, 32))  # the middle of each eye, and the corner of each cheek
MOUTH_X, MOUTH_Y, BARS = 49, 43, 23                         # the middle of his mouth, and the bars across it
NOSE_AT = (49.5, 32)                                        # the middle of its top row
HOLLOW = (49, 20, 82, 34)                                   # its middle, width and height
BRAIN_Y = 17                                                # the brain's middle: above his eyes and behind them
REST, FLASH, PULSE = .26, .55, .16                          # how far the brain is from the dark of the hollow to its colour
SWAY = 4                                                    # squares his face keeps to while it dances
# Each mouth while he talks: columns, rows, rows of teeth, rows of tongue.
MOUTHS = {"closed": (25, 3, 0, 0), "teeth": (31, 7, 2, 0), "narrow": (35, 7, 1, 0), "mid": (37, 9, 1, 0), "open": (41, 13, 2, 2),
          "round": (17, 13, 0, 1), "small": (11, 9, 0, 0), "tongue": (37, 11, 1, 3)}
BRAIN = ("......######....######......",
         "....##########.##########....",
         "..#####..#####.#####..#####..",
         ".####..#..####.####..#..####.",
         ".###.####..###.###..####.###.",
         "####.##.##.###.###.##.##.####",
         "###..#...#..##.##..#...#..###",
         "###.##.#.##.##.##.##.#.##.###",
         "####.#.##.#.##.##.#.##.#.####",
         ".###.#..###.##.##.###..#.###.",
         ".####.##...###.###...##.####.",
         "..####..#####.#.#####..####..",
         "....#######..###..#######....",
         "......####...###...####......")
LOBE_W, LOBE_H = 29, 14
ROWS, COLUMNS, EVERY, GONE_S = 90, 160, 4, 3                # the waterfall's grid, steps between lines, seconds until it clears


def shades(tokens, dark):
    """256 colours from the page's background through the feature colour, held back so the face stays clear of them."""
    top, out = .5 if dark else .38, np.zeros((256, 3), np.uint8)
    for i in range(256):
        part = i / 255
        ink = him.mix(tokens["bg"], tokens["accent"], part * 1.5) if part < .67 else him.mix(tokens["accent"], tokens["accent2"], (part - .67) * 3)
        out[i] = him.mix(tokens["bg"], ink, top * min(1, part * 1.5 + .1)).getRgb()[:3]
    return out


def line_of(spectrum):
    """One line of the waterfall, 0 to 255, or None when there is nothing to draw."""
    if np is None:
        return None
    try:
        values = np.asarray(spectrum, dtype=float)
    except (TypeError, ValueError):
        return None
    if values.ndim != 1 or values.size < 8 or not np.isfinite(values).all():
        return None
    parts = np.array_split(values, COLUMNS) if values.size >= COLUMNS else None
    row = np.array([part.max() for part in parts]) if parts else np.interp(np.linspace(0, values.size - 1, COLUMNS), np.arange(values.size), values)
    low = np.percentile(row, 20)
    return (np.clip((row - low) / max(12.0, row.max() - low), 0, 1) * 255).astype(np.uint8)


def into_brain(ports, size, brain, face, unit):
    """{port id: points from the edge to the brain}. Wires from below go up beside the face, inside those from the sides, so none cross."""
    width, height = size
    found = {}
    tops = sorted((middle, name) for name, edge, middle in ports if edge == "top")
    gap = brain.width() / max(1, len(tops))
    ends = [round(brain.left() + gap * (i + .5)) for i in range(len(tops))]
    left = [i for i, (middle, _) in enumerate(tops) if middle <= ends[i]]
    right = [i for i in reversed(range(len(tops))) if i not in left]
    for group in (left, right):
        room = brain.top() - 2 * unit - 24
        for at, i in enumerate(group):                      # the innermost wire turns first, so the outer ones pass under it
            deep = 24 + round(room * (len(group) - at) / (len(group) + 1))
            middle, name = tops[i]
            line = [(middle, 6), (middle, deep), (ends[i], deep), (ends[i], brain.top())]
            found[name] = stage.corners(line if abs(middle - ends[i]) >= 3 * unit else [(middle, 6), (middle, brain.top())], 2 * unit)
    for side in ("left", "right"):
        rows = [(middle, 0, name) for name, edge, middle in ports if edge == side]
        under = [(middle if side == "left" else width - middle, name) for name, edge, middle in ports
                 if edge == "bottom" and (middle < width / 2) == (side == "left")]
        # From the outside in, each one lower than the last: the furthest from the middle turns first.
        rows = sorted(rows) + [(height - 14 - 3 * unit * at, from_side, name)
                               for at, (from_side, name) in enumerate(sorted(under, reverse=True))][::-1]
        step = brain.height() / max(1, len(rows))
        far = (face.left() if side == "left" else width - face.right()) - 3 * unit
        pitch = min(4 * unit, (far - 40) / max(1, len(rows)))
        into = brain.left() if side == "left" else width - brain.right() - 1
        for at, (middle, start, name) in enumerate(rows):
            end = round(brain.top() + step * (at + .5))
            lane = round(far - pitch * (len(rows) - 1 - at))
            line = [(6, middle)] if not start else [(start, height - 6), (start, middle)]
            line += [(lane, middle), (lane, end), (into, end)]
            found[name] = stage.corners([(x if side == "left" else width - x, y) for x, y in line], 2 * unit)
    return found


def oval(wide, high):
    """[(row, half its width)] of a stepped oval round its own middle, in units."""
    out = []
    for row in range(high):
        up = (row + .5 - high / 2) / (high / 2)
        out.append((row - high / 2, round(wide / 2 * math.sqrt(max(0.0, 1 - up * up)))))
    return out


def line_mouth(pen, heights, lift, ink):
    """A mouth as one joined line with a bar at every other column. `lift(i)` is how far up column i sits."""
    many = len(heights)
    left = MOUTH_X - many + 1
    spots = [(left + 2 * i, MOUTH_Y - lift(i), high) for i, high in enumerate(heights)]
    for grow, colour in ((1, "screen"), (0, ink)):          # a dark edge first, so that it stands out from the waterfall
        for i, (x, y, high) in enumerate(spots):
            wide = 2 if i < many - 1 else 1
            pen.box(x - grow, y - grow, wide + 2 * grow, 2 + 2 * grow, colour)
            if high:
                pen.box(x - grow, y - high - grow, 1 + 2 * grow, 2 * high + 2 + 2 * grow, colour)


def lip_mouth(pen, shape, beat):
    """An open mouth: two lips, the dark between them, teeth and tongue, and his voice as bars inside."""
    wide, high, teeth, tongue = MOUTHS.get(shape, MOUTHS["mid"])
    rows = [(MOUTH_Y + row + .5, half) for row, half in oval(wide, high)]
    for y, half in rows:
        pen.box(MOUTH_X - half - 1, y - 1, 2 * half + 3, 3, "screen")
    for y, half in rows:
        pen.box(MOUTH_X - half, y, 2 * half + 1, 1, "accent")
    if high <= 3:
        return
    dark = him.mix(pen.inks["screen"], pen.inks["accent"], .22)
    inner = [(MOUTH_Y + row + .5, half) for row, half in oval(wide - 2, high - 2)]
    for y, half in inner:
        pen.box(MOUTH_X - half, y, 2 * half + 1, 1, dark)
    reach = max(half for _, half in inner)
    for i in range(-reach + 2, reach - 1, 2):               # the bars never touch the lips, so it still reads as a mouth
        room = max((y for y, half in inner if half > abs(i) + 1), default=MOUTH_Y) - MOUTH_Y
        up = round(min(2, max(0, room - 1)) * (.35 + .65 * abs(math.sin(i * .9 + beat * .8) * math.cos(i * .35 - beat * .5))))
        pen.box(MOUTH_X + i, MOUTH_Y - up + .5, 1, 2 * up + 1, "accent")
    for y, half in inner[:teeth]:
        pen.box(MOUTH_X - half + 1, y, 2 * half - 1, 1, him.white(pen.inks))
    if high > 11 and wide > 30:                                           # wide open, one tooth is longer than the rest
        pen.box(MOUTH_X + 4, inner[teeth][0], 5, 1, him.white(pen.inks))
        pen.box(MOUTH_X + 5, inner[teeth][0] + 1, 3, 1, him.white(pen.inks))
    for y, half in inner[len(inner) - tongue:]:
        pen.box(MOUTH_X - round(half * .6), y, 2 * round(half * .6) + 1, 1, "accent2")


def mouth(pen, look, beat, playing=False, wave=()):
    """His mouth for this moment. `beat` counts frames, `wave` is the shape of the radio's sound, loudest first in the middle."""
    s, beat, middle = look.state, 0 if look.still else beat, BARS // 2

    def smile(i, deep=3):
        return round(deep * ((i - middle) / middle) ** 2)

    def taper(i, half=middle):
        return math.sqrt(max(0.0, 1 - ((i - half) / (half + 1)) ** 2))

    def loud(i):
        if wave:
            return wave[min(len(wave) - 1, abs(i - middle))]
        return .25 if look.still else .3 + .3 * math.sin(i * .7 - beat * .22) * math.sin(beat * .09 + 1)
    if s == him.TALKING:
        if look.mouth != "rest" or look.still:
            lip_mouth(pen, "mid" if look.still else look.mouth, beat // 2)
        else:
            line_mouth(pen, [0] * BARS, smile, "accent")
    elif s == him.HEARD:
        lip_mouth(pen, "teeth", 0)
    elif s == him.LISTENING:                                # the room, and under it the radio when one is playing
        def room(i):
            return round(taper(i) * (1 + look.level * 4 * abs(math.sin(i * .8 + beat * .35)))) if look.level else 0
        line_mouth(pen, [max(room(i), round(taper(i) * 4 * loud(i)) if playing else 0) for i in range(BARS)], lambda i: smile(i, 2), "good")
    elif s == him.THINKING:
        at = beat // 2 % (BARS + 8) - 4
        line_mouth(pen, [max(0, 2 - abs(i - at)) if not look.still else 0 for i in range(BARS)], lambda i: round(i / BARS * 2), "info")
    elif s == him.ERROR:
        line_mouth(pen, [0] * BARS, lambda i: 3 - smile(i, 4), "accent")
    elif s == him.STOPPED:
        line_mouth(pen, [0] * 13, lambda i: 0, "accent")
    elif playing:                                           # the radio sings through him
        line_mouth(pen, [round(taper(i) * 5 * loud(i)) for i in range(BARS)], lambda i: smile(i, 2), "accent")
    elif s == him.ASLEEP:
        many = 9 if look.still or look.tick // 12 % 2 else 11
        line_mouth(pen, [0] * many, lambda i: 0, "muted")
    else:                                                   # at rest a small ripple crosses the smile now and then
        at = beat // 2 % 130
        line_mouth(pen, [max(0, 2 - abs(i - at)) if not look.still else 0 for i in range(BARS)], smile, "accent")
        if him.grinning(look):
            for row in range(3):                            # a fang
                pen.box(MOUTH_X + 4 + row, MOUTH_Y + 2 + row, 5 - 2 * row, 1, him.white(pen.inks))


class Head(stage.Stage):
    """`signal()` gives what a radio is playing in a few words, or "". `spectrum()` gives the receiver's latest line, or
    None. `wave()` gives the shape of its sound, or ()."""

    def __init__(self, parent, look_of, overlay=lambda: None, backdrop=None, signal=lambda: "", spectrum=lambda: None,
                 wave=lambda: (), **more):
        super().__init__(parent, look_of, overlay, backdrop, **more)
        self.signal, self.spectrum, self.wave = signal, spectrum, wave
        self.words, self.fall, self.latest, self.fed, self.shade = "", None, None, 0.0, (None, None)
        # How far his face has come down into the room its keys left, 0 to 1, where it is going, and who to tell.
        self.sunk, self.sink_to, self.sinking = 0.0, 0.0, lambda part: None

    # ---- where things go

    def unit(self):
        below = 220 if self.height() >= 600 else 150        # his words and the keys, and the plate over his eyes
        return max(2, min(16, (self.height() - below) // HIGH, (self.width() - 300) // WIDE))

    def case(self):
        """The face. It has no edges of its own: this is the room it takes."""
        u = self.unit()
        return QRect((self.width() - WIDE * u) // 2, 44 if self.height() >= 600 else 24, WIDE * u, HIGH * u)

    def drop(self):
        """Pixels his face is below its place over the keys. All the way down, it is in the middle of the screen."""
        u, case = self.unit(), self.case()
        middle = case.top() + 27 * u                        # half way from his brows to his chin
        return round(self.sunk * max(0, min(self.height() // 2 - middle, self.height() - 48 - case.top() - (MOUTH_Y + 8) * u)))

    def face_case(self):
        """The face where it is now. The brain, the hollow and the wires stay with `case`."""
        return self.case().translated(0, self.drop())

    def swayed(self, look):
        """The face where it is while it dances. The wires and his words stay where they were."""
        u, groove = self.unit(), look.groove
        return self.face_case().translated(groove.dx * u, groove.dy * u) if groove else self.face_case()

    def eyes(self):
        """The room each eye takes when it looks straight ahead."""
        u, face, big = self.unit(), self.face_case(), self.eye_unit()
        wide = him.EYE_W + 2                                # with the flick at its outer corner
        return [QRect(round(face.left() + x * u - wide * big / 2), round(face.top() + y * u - him.EYE_H * big / 2), wide * big, him.EYE_H * big)
                for x, y in EYE_AT]

    def eye_unit(self):
        return round(self.unit() * 1.3)

    def mouth_rect(self):
        u, face = self.unit(), self.face_case()
        return QRect(face.left() + (MOUTH_X - BARS - 2) * u, face.top() + (MOUTH_Y - 8) * u, (2 * BARS + 5) * u, 16 * u)

    def brain(self):
        u, face = self.unit(), self.case()
        size = max(1, round(u * 1.4))
        return QRect(self.width() // 2 - LOBE_W * size // 2, face.top() + BRAIN_Y * u - LOBE_H * size // 2, LOBE_W * size, LOBE_H * size)

    def roots(self):
        """Where the wires end: the brain, and the outer side of each eye."""
        brain, (one, other) = self.brain(), self.eyes()
        left = min(brain.left(), one.left() - self.unit())
        return QRect(left, brain.top(), max(brain.right(), other.right() + self.unit()) - left + 1, brain.height())

    def plate_rect(self):
        """Where the station is shown: over his eyes, where a radio has its dial."""
        tall = self.height() >= 600
        return QRect(self.width() // 2 - 124, 16 if tall else 6, 248, 34 if tall else 24)

    def caption_rect(self):
        case, u = self.face_case(), self.unit()
        wide, top = min(self.width() - 80, max(case.width(), 520)), case.top() + (MOUTH_Y + 8) * u
        return QRect((self.width() - wide) // 2, top, wide, max(28, self.height() - top - round(88 - 76 * self.sunk)))

    def areas(self, moving=None):
        """{part: the room it is drawn in}, with more round his face while it dances."""
        case, u = self.face_case(), self.unit()
        out = {"brain": self.brain(), "eyes": QRect(case.left(), 0, case.width(), case.top() + (MOUTH_Y - 2) * u), "mouth": self.mouth_rect()}
        if self.look.groove if moving is None else moving:
            for part in ("eyes", "mouth"):
                out[part] = out[part].adjusted(-SWAY * u, -2 * u, SWAY * u, 2 * u)
        return out

    # ---- moving

    def showEvent(self, event):
        self.fall, self.latest = None, None                 # a line from last time is not what is on the air now
        super().showEvent(event)

    def receive(self):
        """Take the receiver's newest line. True when the waterfall has moved, or gone."""
        now, got = self.clock(), self.spectrum()
        fresh = got is not None and len(got) and (self.latest is None or got is not self.latest)
        line = line_of(got) if fresh else None
        if line is not None:
            self.latest, self.fed = got, now
            if self.fall is None:
                self.fall = np.zeros((ROWS, COLUMNS), np.uint8)
            self.fall = np.vstack((line[None], self.fall[:-1]))
            return True
        if self.fall is not None and now - self.fed > GONE_S:
            self.fall = None
            return True
        return False

    def step(self):
        words = self.signal()
        moved = self.receive() if self.steps % EVERY == 0 else False
        if words != self.words:
            self.words, moved = words, True
        look = self.dance(self.look_of(), squelch_dance.face)
        self.steps += 1
        if self.key is None or self.steps % 5 == 0 and self.wanted() != self.key:
            self.key, self.look = None, look
            self.update()
            return
        if self.sunk != self.sink_to:                       # coming down as the keys go, or back up to make room for them
            near = self.sink_to - self.sunk
            self.sunk = self.sink_to if look.still or abs(near) <= .25 else self.sunk + (.25 if near > 0 else -.25)
            self.sinking(self.sunk)
            self.look, self.squares, self.dots = look, self.parts(look), self.find_dots(look)
            self.update()
            return
        if look.state != self.look.state or moved and words != "":
            self.setAccessibleName("Squelch: " + him.WORDS[look.state] + (", playing " + words if words else ""))
        dirty, old = QRegion(), self.dots
        fresh = self.parts(look)
        for part, area in self.areas(look.groove or self.look.groove).items():
            if fresh[part] != self.squares.get(part):
                dirty += area
        self.look, self.squares, self.dots = look, fresh, self.find_dots(look)
        if old != self.dots:
            for x, y, size, _ink in (*old, *self.dots):
                dirty += QRect(x, y, size, size)
        if moved:
            self.update()
        elif not dirty.isEmpty():
            self.update(dirty)

    # ---- drawing

    def parts(self, look):
        """{"brain": squares, "eyes": squares, "mouth": squares}"""
        u, case, box, groove = self.unit(), self.swayed(look), self.brain(), look.groove
        tilt, places, rest = groove.tilt if groove else 0, EYE_AT, self.face_case()
        eyes, lips = (him.List(case.left(), case.top(), u, self.ink) for _ in range(2))
        cheeks, (middle, top) = CHEEKS, NOSE_AT
        if tilt:                                            # one side of his face up and the other down, and his chin to one side
            places, cheeks = ([(x, y + way) for (x, y), way in zip(spots, (-tilt, tilt), strict=True)] for spots in (EYE_AT, CHEEKS))
            lips.x -= tilt * u
        for eye, way in zip(self.eyes(), (-tilt, tilt), strict=True):       # clear of the brain, so nothing behind an eye can take from it
            eyes.cut((eye.left() - rest.left()) / u + 1, (eye.top() - rest.top()) / u + 1 + way, eye.width() / u - 2, eye.height() / u + 1, 3, self.dark())
        him.face(eyes, look, mouthed=False, big=(self.eye_unit(), places, cheeks))
        eyes.cut(middle - 3.5, top - 2, 7, 6, 2, self.dark())      # and nothing of the brain touches his nose
        him.nose(eyes, look, middle, top)
        mouth(lips, look, self.steps, bool(self.words) and look.state in (him.READY, him.LISTENING, him.ASLEEP), self.wave() if self.words else ())
        brain = him.List(box.left(), box.top(), box.width() // LOBE_W, self.ink)
        hue = {him.THINKING: "info", him.LISTENING: "good", him.HEARD: "good", him.ERROR: "warn", him.ASLEEP: "muted"}.get(look.state, "accent")
        base = him.mix(self.dark(), self.ink[hue], REST + PULSE * groove.pulse if groove else REST)
        for y, row in enumerate(BRAIN):
            for long, x in him.runs(row):
                brain.box(x, y, long, 1, base)
        for fold, part in self.flashes(look):
            ink = him.mix(self.dark(), self.ink[hue], REST + (FLASH - REST) * part)
            for y in range(fold // 3 * 7, fold // 3 * 7 + 7):
                for long, x in him.runs(BRAIN[y][fold % 3 * 10:fold % 3 * 10 + 10]):
                    brain.box(x + fold % 3 * 10, y, long, 1, ink)
        return {"brain": brain.kept, "eyes": eyes.kept, "mouth": lips.kept}

    def flashes(self, look):
        """[(which sixth of the brain, how bright from 0 to 1)] that is lit now: one every seven seconds or so, and more often
        while he thinks or takes something in. Never with Reduce motion on."""
        if look.still or look.groove or look.state == him.ASLEEP:
            return []
        busy = look.state == him.THINKING or any(self.flow(name) for name in self.wires)
        every, out = (45 if look.state == him.THINKING else 80) if busy else 175, []
        turn, at = divmod(self.steps, every)
        at -= turn * 67 % (every - 14)                      # not on a beat that can be counted
        if 0 <= at < 12:
            out.append((turn * 5 % 6 if turn % 2 else turn * 2 % 6, 1.0 if at < 6 else .5))
        return out

    def dot_unit(self):
        return max(2, round(self.unit() * .6))              # his eyes are what to look at, not the wires

    def dark(self):
        """The bottom of the hollow."""
        return him.mix(style.TOKENS[style.theme()]["bg"], "#000000", .4 if style.theme() == "dark" else .1)

    def find_dots(self, look):
        """The pixels on the wires, which fade as they go down into the hollow."""
        u, case, dark, out = self.unit(), self.case(), self.dark(), []
        mx, my, wide, high = case.left() + HOLLOW[0] * u, case.top() + HOLLOW[1] * u, HOLLOW[2] * u / 2, HOLLOW[3] * u / 2
        for x, y, size, ink in super().find_dots(look):
            far = ((x - mx) / wide) ** 2 + ((y - my) / high) ** 2
            out.append((x, y, size, him.mix(QColor.fromRgba(ink), dark, min(.75, 1.1 - far)).rgba() if far < 1 else ink))
        return out

    def clearing(self, p):
        """The waterfall fades out behind his face, so that no band of it cuts through him."""
        u, case = self.unit(), self.case()
        veil = QColor(style.TOKENS[style.theme()]["bg"])
        veil.setAlphaF(.42)
        for grow in (6, 3, 0, -3):
            for row, half in oval(WIDE + 2 * grow, HIGH + 2 * grow):
                p.fillRect(case.left() + (MOUTH_X - half) * u, case.top() + round((HIGH / 2 + 1 + row) * u), 2 * half * u, u, veil)

    def hollow(self, p):
        """Steps going down behind his face, each a little darker than the last, with no edge drawn round them. They dim
        whatever is under them."""
        u, case, (x, y, wide, high) = self.unit(), self.case(), HOLLOW
        veil = QColor(self.dark())
        for step in range(6):
            scale = 1 - step * .055
            veil.setAlphaF(.27 if style.theme() == "dark" else .16)
            for row, half in oval(round(wide * scale), round(high * scale / 2) * 2):
                p.fillRect(case.left() + (x - half) * u, case.top() + round((y + row) * u), 2 * half * u, u, veil)

    def build(self):
        u, face, t = self.unit(), self.case(), style.TOKENS[style.theme()]
        self.key, self.wires = self.wanted(), {}
        ratio = self.devicePixelRatioF()
        self.pixmap = QPixmap(self.size() * ratio)          # the page behind, and over it the wires on their own
        self.pixmap.setDevicePixelRatio(ratio)
        self.pixmap.fill(QColor(t["bg"]))
        p = QPainter(self.pixmap)
        if self.backdrop is not None:
            self.backdrop(p, self.rect())
            stage.glass(p, self.rect())
        p.end()
        self.looms = QPixmap(self.size() * ratio)
        self.looms.setDevicePixelRatio(ratio)
        self.looms.fill(QColor(0, 0, 0, 0))
        p, ports = QPainter(self.looms), self.ports()
        lines = into_brain([port[:3] for port in ports], (self.width(), self.height()), self.roots(), face, u)
        thick = max(2, min(4, u - 3))
        self.clearing(p)
        for name, _edge, _middle, colour, joined in ports:
            points = lines[name]
            self.wires[name] = (*stage.along(points), colour, joined)
            ink = him.mix(t["border"], colour, .62 if self.flow(name) else .22 if joined else 0)
            for wide, shade in ((thick + 4, him.mix(t["bg"], "#000000", .35)), (thick, ink)):
                for a, b in zip(points, points[1:], strict=False):
                    self.trace(p, a, b, wide, shade)
            for (x, y), pad in ((points[-1], thick + 6), (points[0], thick + 6)):
                p.fillRect(x - pad // 2, y - pad // 2, pad, pad, QColor(t["border"]))
                p.fillRect(x - pad // 2 + 2, y - pad // 2 + 2, pad - 4, pad - 4, QColor(colour) if joined else QColor(t["bg"]))
        self.hollow(p)
        p.end()
        self.ink = self.inks()
        self.dots, self.squares = self.find_dots(self.look), self.parts(self.look)

    def waterfall(self, p):
        t, theme = style.TOKENS[style.theme()], style.theme()
        key = (theme, t["bg"], t["accent"], t["accent2"])
        if self.shade[0] != key:
            self.shade = (key, shades(t, theme == "dark"))
        colours = np.ascontiguousarray(self.shade[1][self.fall])
        image = QImage(colours.data, COLUMNS, ROWS, COLUMNS * 3, QImage.Format.Format_RGB888)
        p.drawImage(self.rect(), image)                     # hard squares, like the rest of him

    def paintEvent(self, event):
        if self.pixmap is None or self.key is None or self.key[:2] != (self.width(), self.height()):
            self.build()
        p, t, region = QPainter(self), style.TOKENS[style.theme()], event.region()
        if self.fall is None:
            p.drawPixmap(0, 0, self.pixmap)
        else:
            self.waterfall(p)
        p.drawPixmap(0, 0, self.looms)
        for x, y, size, ink in self.dots:
            p.fillRect(x, y, size, size, QColor.fromRgba(ink))
        for part, area in self.areas().items():
            if region.intersects(area):
                for x, y, w, h, ink in self.squares[part]:
                    p.fillRect(x, y, w, h, QColor.fromRgba(ink))
        if self.words and region.intersects(self.plate_rect()):
            self.plate(p, t)
        if self.caption and region.intersects(self.caption_rect()):
            stage.caption(p, self.caption, self.caption_rect(), t)
        p.end()

    def plate(self, p, t):
        """What is playing, on a small plate like a radio's dial, with a light that says it is live."""
        box = self.plate_rect()
        p.setFont(style.pixel_font(24 if box.height() > 28 else 16))
        words = p.fontMetrics().elidedText(self.words, Qt.TextElideMode.ElideRight, box.width() - 38)
        wide = p.fontMetrics().horizontalAdvance(words) + 38
        box = QRect(box.center().x() - wide // 2, box.top(), wide, box.height())
        p.fillRect(box, QColor(t["border"]))
        p.fillRect(box.adjusted(2, 2, -2, -2), QColor(t["panel"]))
        p.fillRect(box.left() + 10, box.center().y() - 3, 8, 8, QColor(t["toast_info"]))
        p.setPen(QColor(t["text"]))
        p.drawText(box.adjusted(26, 0, -10, 0), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), words)
