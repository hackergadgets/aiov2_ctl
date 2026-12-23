"""Squelch himself: a handheld radio computer with a face on its screen, drawn like the panels on Home.

Everything is hard squares on a grid of `unit` pixels, in the theme's own colours. `Look` says how he is; `body` draws
the parts that stay put, and `head`, `arms` and `lamps` the parts that move. Nothing here knows about windows or sound."""
import copy
from dataclasses import dataclass

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtGui import QColor, QPolygon

READY, LISTENING, HEARD, THINKING, TALKING, STOPPED, ASLEEP, ERROR = (
    "ready", "listening", "heard", "thinking", "talking", "stopped", "asleep", "error")
WORDS = {READY: "Ready", LISTENING: "Listening", HEARD: "Heard you", THINKING: "Thinking", TALKING: "Talking",
         STOPPED: "Go on", ASLEEP: "Asleep", ERROR: "Trouble"}
WIDE, HIGH, ABOVE, BELOW, SIDE = 116, 90, 16, 9, 15         # the case, and the room round it for aerial, feet and arms
SCREEN = (9, 9, 98, 50)
AERIAL = 20                                                 # the column its aerial stands on
EYE_W, EYE_H, EYES, EYE_Y = 7, 11, (28, 63), 13             # inside the screen
MOUTH_X, MOUTH_Y = 49, 38                                   # its middle, inside the screen

# Each mouth while talking: columns, rows, rows of teeth, rows of tongue.
MOUTHS = {"rest": (13, 2, 0, 0), "closed": (15, 2, 0, 0), "teeth": (15, 4, 2, 0), "narrow": (21, 5, 2, 0),
          "mid": (17, 7, 2, 1), "open": (17, 11, 2, 3), "round": (11, 10, 0, 3), "small": (7, 7, 0, 0), "tongue": (17, 8, 2, 1)}
REST = ("#..............#", "##............##", ".##############.")
SMILE = ("..................##",
         "##..............###.",
         ".###..........####..",
         "...############.....",
         ".....########.......")
SMIRK = ("..............##",
         "##.........####.",
         ".###########....")
FROWN = ("....########....",
         "..####....####..",
         "###..........##.",
         "#...............")


@dataclass(frozen=True)
class Look:
    state: str = READY
    tick: int = 0                                           # tenths of a second in this state
    mouth: str = "rest"
    level: float = 0.0                                      # how loud the room is, 0 to 1
    still: bool = False                                     # Reduce motion


def mix(one, other, part):
    a, b = QColor(one), QColor(other)
    return QColor(*(round(x + (y - x) * part) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3], strict=True)))


def colours(tokens, muted):
    return {"shell": QColor(tokens["panel"]), "raised": QColor(tokens["btn"]), "lit": mix(tokens["btn"], tokens["text"], .16),
            "shade": mix(tokens["panel"], tokens["bg"], .6), "line": mix(tokens["border"], tokens["text"], .18),
            "screen": QColor(tokens["bg"]), "text": QColor(tokens["text"]), "muted": QColor(muted),
            "accent": QColor(tokens["accent"]), "accent2": QColor(tokens["accent2"]), "good": QColor(tokens["toast_good"]),
            "info": QColor(tokens["toast_info"]), "warn": QColor(tokens["toast_warn"]), "off": QColor(tokens["row"])}


class Pen:
    """Fills squares on the grid."""

    def __init__(self, painter, x, y, unit, inks):
        self.p, self.x, self.y, self.u, self.inks = painter, x, y, unit, inks

    def box(self, x, y, w, h, ink):
        self.fill(self.x + round(x * self.u), self.y + round(y * self.u), round(w * self.u), round(h * self.u),
                  self.inks[ink] if isinstance(ink, str) else ink)

    def fill(self, x, y, w, h, ink):
        self.p.fillRect(x, y, w, h, ink)

    def inside(self, x, y):
        """The same pen, counting from another square."""
        other = copy.copy(self)
        other.x, other.y = self.x + x * self.u, self.y + y * self.u
        return other

    def rows(self, x, y, rows, ink):
        for at, row in enumerate(rows):
            for run, col in runs(row):
                self.box(x + col, y + at, run, 1, ink)

    def cut(self, x, y, w, h, c, ink):
        """A box with its corners stepped away."""
        for i in range(c):
            self.box(x + c - i, y + i, w - 2 * (c - i), 1, ink)
            self.box(x + c - i, y + h - 1 - i, w - 2 * (c - i), 1, ink)
        self.box(x, y + c, w, h - 2 * c, ink)

    def dither(self, x, y, w, h, ink):
        for row in range(h):
            for col in range((row + 1) % 2, w, 2):
                self.box(x + col, y + row, 1, 1, ink)


class List(Pen):
    """Keeps the squares instead of filling them, to see whether a part has changed and to fill them later."""

    def __init__(self, x, y, unit, inks):
        super().__init__(None, x, y, unit, inks)
        self.kept = []

    def fill(self, *square):
        self.kept.append((*square[:4], square[4].rgba()))


def runs(row):
    """(length, start) of each run of # in a row."""
    out, start = [], None
    for at, mark in enumerate(row + "."):
        if mark == "#" and start is None:
            start = at
        elif mark != "#" and start is not None:
            out.append((at - start, start))
            start = None
    return out


# ---- the parts that stay put

def body(pen):
    b, u = pen.box, pen.u
    for x in (22, 78):                                      # feet
        b(x + 3, HIGH - 1, 9, 5, "line")
        b(x + 4, HIGH - 1, 7, 5, "raised")
        pen.cut(x, HIGH + 3, 17, 6, 1, "line")
        b(x + 1, HIGH + 4, 15, 4, "raised")
        b(x + 2, HIGH + 4, 13, 1, "lit")
    b(AERIAL - 3, -2, 8, 3, "line")
    b(AERIAL - 2, -1, 6, 2, "raised")
    c = 2 * u                                               # Home's panel: two corners cut, two square
    x, y, w, h = pen.x, pen.y, WIDE * u, HIGH * u

    def panel(inset, ink):
        i = inset
        pen.p.setPen(pen.inks[ink])
        pen.p.setBrush(pen.inks[ink])
        pen.p.drawPolygon(QPolygon([QPoint(x + c + i, y + i), QPoint(x + w - 1 - i, y + i), QPoint(x + w - 1 - i, y + h - 1 - c - i),
                                    QPoint(x + w - 1 - c - i, y + h - 1 - i), QPoint(x + i, y + h - 1 - i), QPoint(x + i, y + c + i)]))
    panel(0, "line")
    panel(max(2, u // 2), "shell")
    pen.dither(2, HIGH - 9, WIDE - 5, 7, "shade")
    b(3, 1, WIDE - 5, 1, "raised")
    b(WIDE - 8, 0, 5, 1, "accent2")                         # the tick every panel on Home has
    sx, sy, sw, sh = SCREEN
    b(sx - 2, sy - 2, sw + 4, sh + 4, "shade")
    b(sx - 1, sy - 1, sw + 2, sh + 2, "line")
    b(sx, sy, sw, sh, "screen")
    for cx, cy in ((3, 5), (WIDE - 5, 5), (3, HIGH - 5), (WIDE - 6, HIGH - 5)):
        b(cx, cy, 2, 2, "line")
    # The deck of a radio: a tuning dial, the ball, three presets and a few rows of typing keys.
    pen.cut(11, 63, 17, 17, 5, "line")
    pen.cut(12, 64, 15, 15, 5, "raised")
    pen.cut(14, 66, 11, 11, 3, "lit")
    b(21, 67, 2, 4, "accent2")
    for tx, ty in ((9, 71), (11, 64), (19, 61), (27, 64), (29, 71)):
        b(tx, ty, 1, 1, "muted")
    pen.cut(53, 64, 10, 9, 2, "line")
    pen.cut(54, 65, 8, 7, 2, "accent")
    b(56, 66, 2, 1, "text")
    for row, ink in enumerate(("good", "warn", "info")):
        b(89, 63 + row * 6, 18, 5, "line")
        b(90, 64 + row * 6, 16, 3, "raised")
        b(91, 65 + row * 6, 2, 1, ink)
        b(95, 65 + row * 6, 9 - row * 2, 1, "lit")
    for row, (left, count) in enumerate(((32, 13), (34, 12), (32, 13))):
        for key in range(count):
            b(left + key * 4, 76 + row * 3, 3, 2, "raised" if (key + row) % 5 else "lit")


# ---- the parts that move

def blinking(look):
    return not look.still and look.state in (READY, TALKING, LISTENING) and look.tick % 47 in (45, 46)


def head(pen, look):
    """The screen and the face on it."""
    sx, sy, sw, sh = SCREEN
    pen.box(sx, sy, sw, sh, "screen")
    for row in range(1, sh, 2):                             # the lines of an old screen
        pen.box(sx, sy + row, sw, .25, "off")
    face(pen.inside(sx, sy), look)


def face(face, look, mouthed=True, big=None):
    """Only the eyes, cheeks and mouth. Without `mouthed` the mouth is left for something else to draw. `big` is
    (the eyes' own unit, the middle of each eye, the corner of each cheek), for a face with more room."""
    page, cheeks = face, ((17, 29), (74, 29)) if big is None else big[2]
    s, t = look.state, 0 if look.still else look.tick
    nod = (0, 2, 2, 1)[t] if s == HEARD and t < 4 else 0
    dx, dy, tall, drop = 0, nod, EYE_H, 0
    ink = "muted" if s == ASLEEP else "text"
    if s == THINKING:
        dx, dy = (-3 if t // 14 % 3 != 2 else 3), -3
    elif s == LISTENING:
        tall, dy = EYE_H + 1, 0
    elif s == STOPPED:
        tall, dy = EYE_H + 3, -1
    elif s == ERROR:
        dy = 1
    for side, left in enumerate(EYES):
        if big is not None:
            x, y = big[1][side]
            face = copy.copy(page)
            face.u = big[0]
            face.x = page.x + round(x * page.u) - round((left + EYE_W / 2) * big[0])
            face.y = page.y + round(y * page.u) - round((EYE_Y + EYE_H / 2) * big[0])
        shut = blinking(look) and not (side and look.tick % 141 > 94)     # now and then a wink
        if s == ASLEEP or shut:
            face.box(left, EYE_Y + 7 + dy, EYE_W, 2, ink)
        elif s == HEARD:
            face.rows(left - 1, EYE_Y + 3 + dy, ("...###...", ".#######.", "###...###", "#.......#"), ink)
        else:
            high = tall - (3 if s == READY and side else 0)
            top = EYE_Y + dy + (tall - high)
            face.box(left + 1 + dx, top, EYE_W - 2, 1, ink)
            face.box(left + dx, top + 1, EYE_W, high - 1, ink)
            if s in (READY, LISTENING, STOPPED, TALKING):
                face.box(left + 4 + dx, top + 2, 2, 3, "screen")          # the glint
            elif s == THINKING:
                face.box(left + (1 if dx < 0 else 4) + dx, top + 1, 3, 4, "screen")
        brow = {THINKING: (3, 0), LISTENING: (4, 3), STOPPED: (5, 5), TALKING: (1, 1), ERROR: (0, 0)}.get(s)
        if brow:
            if s == TALKING and t // 9 % 4 == 0:
                brow = (2, 2)
            y, wide, hair = 8 - brow[side] + nod, EYE_W + 2, "muted"
            if big is not None:                             # shorter, nearer and in the colour of his mood
                y, wide = y + 1.4, EYE_W - 1
                hair = {THINKING: "info", LISTENING: "good", ERROR: "warn", STOPPED: "accent2"}.get(s, "accent")
            if s == ERROR:                                  # worried: the inside ends up
                for i in range(4):
                    face.box(left - 1 + i * 2, y + (3 - i if side == 0 else i), 3, 1.5, hair)
            else:
                face.box(left + (EYE_W - wide) / 2 + dx, y, wide, 1.5, hair)
    face = page
    if s in (READY, TALKING, HEARD):                        # a little colour in his cheeks
        for left, top in cheeks:
            face.dither(left, top + nod, 7, 3, mix(face.inks["screen"], face.inks["accent"], .75))
    if mouthed:
        mouth(face, look, nod, drop)
    if s == ASLEEP:
        up = t // 6 % 4
        for i, size in enumerate((3, 4, 5)):
            if look.still or i <= up:
                zx, zy = 76 + i * 6, 17 - i * 6
                face.box(zx, zy, size, 1, "muted")
                face.box(zx, zy + size - 1, size, 1, "muted")
                for j in range(1, size - 1):
                    face.box(zx + size - 1 - j, zy + j, 1, 1, "muted")


def mouth(face, look, nod, drop):
    s = look.state
    x, y = MOUTH_X, MOUTH_Y + nod
    if s == READY:
        face.rows(x - 10, y - 2, SMILE, "accent")
        return
    if s == HEARD:
        blob(face, x, y, 19, 7, 2, 3)
        return
    if s == THINKING:
        face.rows(x - 4, y, SMIRK, "accent")
        return
    if s == ERROR:
        face.rows(x - 8, y - 1, FROWN, "accent")
        return
    if s == STOPPED:
        face.box(x - 5, y, 10, 2, "accent")
        return
    if s == ASLEEP:
        wide = 5 if look.still or look.tick // 12 % 2 else 7
        face.box(x - wide / 2, y, wide, 3, "accent")
        return
    if s == LISTENING:
        blob(face, x, y, 7, 6, 0, 0)
        return
    shape = "mid" if look.still else look.mouth
    if shape == "rest":                                     # between words the corners turn up; for m, b and p they do not
        face.rows(x - 8, y - 1, REST, "accent")
        return
    blob(face, x, y, *MOUTHS.get(shape, MOUTHS["mid"]))
    if shape == "teeth":
        face.box(x - 6, y + 2, 12, 2, "accent")             # the lower lip tucked under them
    elif shape == "tongue":
        face.box(x - 3, y - 2, 6, 5, "accent2")             # up behind the teeth


def blob(face, x, y, wide, high, teeth, tongue):
    left, top = x - wide / 2, y - high / 2
    c = 2 if high > 6 else 1 if high > 3 else 0
    dark = mix(face.inks["screen"], face.inks["accent"], .35)
    if high <= 3:
        face.box(left, top, wide, high, "accent")
        return
    face.cut(left, top, wide, high, c, "accent")
    face.cut(left + 1, top + 1, wide - 2, high - 2, max(0, c - 1), dark)
    if teeth:
        face.box(left + 1 + c, top + 1, wide - 2 - 2 * c, teeth, "text")
    if tongue:
        room = min(tongue, high - 2 - teeth)
        face.box(left + 2 + c, top + high - 1 - room, wide - 4 - 2 * c, room, "accent2")


def lamps(pen, look):
    """The three lights over the screen, the grilles either side of it and the aerial's tip."""
    s, t = look.state, look.tick
    for i in range(3):
        on = i == t // 2 % 3 if s == THINKING and not look.still else s in (THINKING, HEARD) or i == 1 and s != ASLEEP
        ink = {THINKING: "info", HEARD: "good", LISTENING: "good", ERROR: "warn", STOPPED: "accent2"}.get(s, "accent")
        pen.box(51 + i * 5, 3, 4, 2, ink if on else "off")
    if s == LISTENING:
        lit = 1 + round(look.level * 5)
    elif s == TALKING:
        lit = max(1, min(6, MOUTHS.get(look.mouth, (0, 2))[1] // 2 + 1))
    else:
        lit = 0
    for left in (2, WIDE - 6):
        for i in range(6):
            pen.box(left, 46 - i * 6, 4, 3, ("good" if s == LISTENING else "accent") if i < lit else "off")
    glow = {LISTENING: "good", THINKING: "info", TALKING: "accent", ERROR: "warn", STOPPED: "accent2", HEARD: "good"}.get(s, "muted")
    if s == ASLEEP and t // 10 % 2:
        glow = "off"
    pen.box(AERIAL, -11, 2, 10, "line")
    pen.cut(AERIAL - 2, -16, 6, 6, 1, "line")
    pen.box(AERIAL - 1, -15, 4, 4, glow)
    if s in (THINKING, LISTENING):
        reach = 3 if look.still else 1 + t // 3 % 3
        for i in range(reach):
            for way in (-1, 1):
                x = AERIAL + 1 + way * (5 + i * 3) - .5
                pen.box(x, -15 - i, 1, 4 + 2 * i, glow)


def arms(pen, look):
    """Short arms with mittens. Where the hands are says as much as the face does."""
    s, t = look.state, 0 if look.still else look.tick
    wave = (0, -1, -2, -1)[t // 3 % 4]
    hands = {READY: (9, 9), LISTENING: (9, -21), HEARD: (-4, -4), THINKING: (9, -15), STOPPED: (-21, -21), ASLEEP: (11, 11),
             ERROR: (3, 3), TALKING: (4 + wave, 4 - (0, 0, 1, 2)[t // 4 % 4])}[s]
    for side, lift in enumerate(hands):
        x = -1 if side == 0 else WIDE + 1
        way = -1 if side == 0 else 1

        def piece(out, y, w, h, ink, x=x, way=way):
            pen.box(x - out - w if way < 0 else x + out, y, w, h, ink)
        shoulder = 63
        piece(-1, shoulder, 7, 6, "line")
        piece(0, shoulder + 1, 5, 4, "raised")
        low, high = sorted((shoulder + 1, shoulder + 1 + lift))
        piece(4, low - 1, 6, high - low + 6, "line")
        piece(5, low, 4, high - low + 4, "raised")
        y = shoulder + 1 + lift + (3 if lift >= 0 else -6)
        piece(2, y - 1, 11, 9, "line")
        piece(3, y, 9, 7, "lit")
        piece(1, y - 2 if lift < 0 else y + 1, 3, 4, "line")    # the thumb
        piece(2, y - 1 if lift < 0 else y + 2, 2, 2, "lit")
        for gap in (5, 8):                                  # and the lines between the fingers
            piece(gap, y if lift < 0 else y + 5, 1, 2, "line")


def extent(unit):
    """(left, top, width, height) of everything he can cover, from the case's corner, in pixels."""
    return -SIDE * unit, -ABOVE * unit - 3 * unit, (WIDE + 2 * SIDE) * unit, (HIGH + ABOVE + BELOW + 3) * unit


def moving(unit):
    """The parts that change, as rectangles from the case's corner: screen, lamps, grilles, aerial, arms."""
    return [rect for part in ground(unit).values() for rect in part]


def ground(unit):
    """{the part that draws them: the rectangles it keeps to}"""
    def r(x, y, w, h):
        return QRect(round(x * unit), round(y * unit), round(w * unit), round(h * unit))
    return {head: [r(*SCREEN)], lamps: [r(49, 2, 18, 4), r(1, 14, 6, 38), r(WIDE - 7, 14, 6, 38), r(AERIAL - 14, -19, 30, 19)],
            arms: [r(-SIDE, 34, SIDE + 1, 52), r(WIDE - 1, 34, SIDE + 1, 52)]}


def squares(case, unit, inks, look):
    """{part: its squares now}"""
    out = {}
    for part in (arms, head, lamps):
        pen = List(case.left(), case.top(), unit, inks)
        part(pen, look)
        out[part] = pen.kept
    return out

