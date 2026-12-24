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
EYE_W, EYE_H, EYES, EYE_Y = 13, 13, (34, 51), 8             # inside the screen
# One eye, column by column from its outer corner to its inner one: the row its lash starts on and its last row. Then
# the rows of the arc it makes when it shuts with a smile, and the one it makes asleep.
LASH = (1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1)
FLOOR = (8, 10, 11, 12, 12, 12, 12, 12, 12, 12, 12, 11, 10)
SMILING = (9, 8, 7, 6, 6, 6, 6, 6, 6, 6, 7, 8, 9)
SLEEPING = (7, 8, 9, 10, 10, 10, 10, 10, 10, 10, 9, 8, 7)
HUES = {"thinking": "info", "listening": "good", "heard": "good", "error": "warn", "stopped": "accent2", "asleep": "muted"}
# How each state holds its eyes: rows the lid comes down, rows its inner end drops (its outer end, below nought), and
# half the width and height of the iris.
EYE_SET = {"ready": (0, 3, 3.5, 4.5), "talking": (0, 2, 3.5, 4.5), "listening": (-1, 0, 4, 5), "thinking": (4, 1, 3.5, 4.5),
           "stopped": (-2, 0, 2, 2.5), "error": (0, -3, 2.5, 3)}
# And its brows: rows each is raised, and rows its inner end drops.
BROWS = {"ready": ((0, 3), (0, 3)), "talking": ((0, 2), (0, 2)), "listening": ((2, -1), (2, -1)), "thinking": ((3, -1), (0, 3)),
         "stopped": ((3, -1), (3, -1)), "error": ((1, -3), (1, -3)), "heard": ((1, -1), (1, -1)), "asleep": ((-1, -1), (-1, -1))}
MOUTH_X, MOUTH_Y = 49, 40                                   # its middle, inside the screen

# Each mouth while talking: columns, rows, rows of teeth, rows of tongue.
MOUTHS = {"rest": (13, 2, 0, 0), "closed": (15, 2, 0, 0), "teeth": (15, 4, 2, 0), "narrow": (21, 5, 2, 0),
          "mid": (17, 7, 2, 1), "open": (17, 11, 2, 3), "round": (11, 10, 0, 3), "small": (7, 7, 0, 0), "tongue": (17, 8, 2, 1)}
# His nose is a short dash with a step under it: o its colour, r the shade.
NOSE = ("ooo",
        "..r")
GAZE = ((0, 0), (0, 0), (-2, 0), (0, 0), (-1, 2), (0, 0), (0, 0), None)    # how far his eyes look aside in turn; None is cross-eyed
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
    groove: object = None                                   # squelch_dance.Groove while he dances, else None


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

    def hatch(self, x, y, strokes, h, ink):
        """Slanted strokes side by side, the way a blush is drawn."""
        for stroke in range(strokes):
            for row in range(h):
                self.box(x + stroke * 3 + h - 1 - row, y + row, 1, 1, ink)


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
    feet(pen)
    shell(pen)


def feet(pen, steps=((0, 0), (0, 0)), dx=0, dy=0):
    """His feet, each (outwards, up) from its place, and legs that reach from them to a body that has gone (dx, dy)."""
    b = pen.box
    for side, x in enumerate((22, 78)):
        out, up = steps[side]
        at, hip, top = x + (out if side else -out), x + dx, HIGH - 1 + dy
        knee = HIGH + 3 - up
        for wide, ink, inset in ((9, "line", 3), (7, "raised", 4)):
            if at == hip:
                b(at + inset, top, wide, HIGH + 4 - up - top, ink)
                continue
            for row in range(top, knee + 1):                # a row at a time, from his hip to his foot
                b(round(hip + (at - hip) * (row - top + 1) / (knee - top + 2)) + inset, row, wide, 1, ink)
        pen.cut(at, HIGH + 3 - up, 17, 6, 1, "line")
        b(at + 1, HIGH + 4 - up, 15, 4, "raised")
        b(at + 2, HIGH + 4 - up, 13, 1, "lit")


def shell(pen):
    b, u = pen.box, pen.u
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

def lid(look, side):
    """How far one eye is shut: 0 open, 1 half, 2 shut. A blink comes down, and the second eye opens a moment late."""
    if look.still or look.groove or look.state not in (READY, TALKING, LISTENING):
        return 0
    if side and look.tick % 141 > 94:                       # now and then a wink
        return 0
    return {43: 1, 44: 2, 45: 2, 46: 2 if side else 1}.get(look.tick % 47, 0)


def pupil(look, side):
    """(columns, rows) a pupil is from the middle of its eye. They dart, then rest."""
    if look.groove:
        return look.groove.glance, 0
    if look.state == THINKING:                              # up and to one side, then the other
        return (-2 if look.still or look.tick // 14 % 3 != 2 else 2), -1
    if look.still or look.state not in (READY, TALKING):
        return 0, 0
    at = GAZE[look.tick // 19 % len(GAZE)]
    return at or ((2, 1) if side == 0 else (-2, 1))


def spring(look):
    """Rows added to his eyes as a state begins: they squash, stretch too far and settle."""
    return 0 if look.still or look.state not in (LISTENING, TALKING, STOPPED, ERROR) else {0: -3, 1: 2, 2: 1}.get(look.tick, 0)


def grinning(look):
    """Now and then his resting smile shows a tooth."""
    return look.state == READY and not look.still and not look.groove and 60 <= look.tick % 170 < 74


def white(inks):
    return max(inks["text"], inks["screen"], key=lambda ink: ink.lightness())


def black(inks):
    return min(inks["text"], inks["screen"], key=lambda ink: ink.lightness())


def eye(pen, look, side, dy=0):
    """One eye: a heavy lash with a flick at its outer corner, the white, and an iris in the colour of his mood with a
    pupil and two lights in it. The lid slants and comes down with his mood, and a shut eye is one curved line."""
    s = look.state
    left, top, hue = EYES[side], EYE_Y + dy, HUES.get(s, "accent")
    lash, pale, dark = pen.inks[hue], white(pen.inks), black(pen.inks)
    shut = lid(look, side)

    def column(x):
        return x if side == 0 else EYE_W - 1 - x
    happy = look.groove is not None and look.groove.eyes in ("happy", ("left", "right")[side])
    if s in (ASLEEP, HEARD) or shut == 2 or happy:
        arc = SMILING if s == HEARD or happy else SLEEPING
        for x in range(EYE_W):
            pen.box(left + x, top + arc[column(x)], 1, 2, lash)
        return
    lower, slant, wide, high = EYE_SET[s]
    lower += (6 if shut else 0) - spring(look)
    aside, down = pupil(look, side)
    mx, my = EYE_W / 2 + aside, 7.5 + down
    deep, bright = mix(pen.inks[hue], dark, .55), pen.inks[hue]
    seen = {}
    for x in range(EYE_W):
        c = column(x)
        at = LASH[c] + lower + (round(slant * c / 12) if slant > 0 else round(-slant * (12 - c) / 12))
        first, last = at + 2, FLOOR[c]
        if first > last:
            continue
        seen[x] = (first, last)
        pen.box(left + x, top + at, 1, 2, lash)
        pen.box(left + x, top + first, 1, last - first + 1, pale)
        if 2 <= c <= 10:                                    # the lower lid, which is all that shows of the white on a pale page
            pen.box(left + x, top + last + 1, 1, 1, mix(pen.inks["screen"], pen.inks[hue], .5))
        off = (x + .5 - mx) / wide
        if abs(off) >= 1:
            continue
        half = high * (1 - off * off) ** .5
        a, b = max(first, round(my - half)), min(last, round(my + half) - 1)
        if b < a:
            continue
        pen.box(left + x, top + a, 1, b - a + 1, deep)
        glow = max(a, round(my + high * .25))               # lighter towards the bottom
        if b >= glow:
            pen.box(left + x, top + glow, 1, b - glow + 1, bright)
        if abs(x + .5 - mx) < 1.6:
            pa, pb = max(a, round(my - min(3, high * .6))), min(b, round(my + min(3, high * .6)) - 1)
            if pb >= pa:
                pen.box(left + x, top + pa, 1, pb - pa + 1, dark)
    if 0 in seen or EYE_W - 1 in seen:                      # the flick
        out = -1 if side == 0 else EYE_W
        pen.box(left + out, top + LASH[0] + lower - 1, 1, 2, lash)
    lights = [(int(mx - wide * .7) + i, round(my - high * .7) + j) for i in range(2 if wide >= 3 else 1) for j in range(2 if wide >= 3 else 1)]
    if s == LISTENING:                                      # wide eyed, with one more
        lights.append((int(mx + wide * .4), round(my + high * .5)))
    for x, y in lights:                                     # the light falls from the same side in both eyes
        if x in seen and seen[x][0] <= y <= seen[x][1]:
            pen.box(left + x, top + y, 1, 1, pale)


def brow(pen, look, side, dy=0, ceiling=None):
    """A heavy brow that thins towards its outer end. Its slant says most of what he feels."""
    s, t = look.state, 0 if look.still else look.tick
    up, slant = BROWS[s][side]
    hair = "muted" if s == ASLEEP else "accent" if s == STOPPED else "accent2"      # never the colour of the lash under it
    if s == TALKING and t // 9 % 4 == 0:                    # one goes up, the other comes down
        up, slant = ((3, 0), (0, 2))[(side + t // 36) % 2]
    if s in (LISTENING, STOPPED, THINKING) and not look.still:
        up += {0: -3, 1: 2, 2: 1}.get(t, 0)
    if look.groove:
        up, slant = up + look.groove.brow, 1 if look.groove.laugh else slant
    for c in range(-1, EYE_W - 1):                          # one row clear of the lid, and as slanted
        thick, on = (1 if c < 1 else 2), max(0, c)
        y = EYE_Y + dy - 4 - up + (round(slant * on / 12) if slant > 0 else round(-slant * (12 - on) / 12)) + 2 - thick
        if ceiling is not None:
            y = max(ceiling, y)
        pen.box(EYES[side] + (c if side == 0 else EYE_W - 1 - c), y, 1, thick, hair)


def nose(pen, look, x, y):
    """His nose, with (x, y) the middle of its top row. It moves with his mood."""
    s, t = look.state, None if look.still else look.tick
    dx, dy, lean, rows = 0, 0, 0, list(NOSE)
    middle = len(rows) // 2
    if s == READY and t is not None and not look.groove:
        dx = {70: -1, 71: 1, 72: -1}.get(t % 113, 0)
    elif s == LISTENING:
        rows.insert(middle, rows[middle])
        dy = -1
    elif s == HEARD and t is not None:
        dy = {0: -1, 1: -2, 2: -1}.get(t, 0)
    elif s == THINKING and t is not None:
        dx = {0: -2, 1: -2, 2: 2, 3: 2}.get(t % 21, 0)
    elif s == TALKING and t is not None:
        dy = -1 if look.mouth in ("open", "round", "tongue") else 0
    elif s == STOPPED:
        del rows[middle]
        dy = 1
    elif s == ASLEEP:
        dy = 1
        if t is not None and t // 10 % 2:
            rows.insert(middle, rows[middle])
            dy = 0
    elif s == ERROR:
        lean = 1
    left = x - len(rows[0]) / 2 + dx
    paints = {"o": "warn" if s == ERROR and white(pen.inks) == pen.inks["text"] else "muted" if s == ASLEEP else "accent2"}
    paints["r"] = "line" if s == ASLEEP else mix(pen.inks[paints["o"]], black(pen.inks), .4)
    for at, row in enumerate(rows):
        slant = lean * (1 if at < middle else -1 if at > middle else 0)
        for mark, ink in paints.items():
            for run, col in runs(row.replace("#", ".").replace(mark, "#")):
                pen.box(left + col + slant, y + dy + at, run, 1, ink)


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
    page, cheeks = face, ((29, 24), (63, 24)) if big is None else big[2]
    s, t = look.state, 0 if look.still else look.tick
    nod = (0, 2, 2, 1)[t] if s == HEARD and t < 4 else 0
    for side, left in enumerate(EYES):
        if big is not None:
            x, y = big[1][side]
            face = copy.copy(page)
            face.u = big[0]
            face.x = page.x + round(x * page.u) - round((left + EYE_W / 2) * big[0])
            face.y = page.y + round(y * page.u) - round((EYE_Y + EYE_H / 2) * big[0])
        eye(face, look, side, nod)
        brow(face, look, side, nod, 0 if big is None else None)
        if s == ERROR and side:                             # a bead of sweat
            face.rows(left + EYE_W + 2, EYE_Y - 1, ("..#", ".##", "###", "###", ".#."), "info")
    face = page
    if s in (READY, TALKING, HEARD):                        # a little colour in his cheeks
        for left, top in cheeks:
            face.hatch(left, top + nod, 2, 3, mix(face.inks["screen"], face.inks["accent"], .75))
    if mouthed:
        nose(face, look, MOUTH_X + .5, 26 + nod)
        mouth(face, look, nod, 0)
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
    if s == READY and look.groove and look.groove.laugh:
        laugh(face, x, y - 3)
        return
    if s == READY:
        face.rows(x - 10, y - 2, SMILE, "accent")
        if grinning(look):
            face.box(x + 1, y + 2, 3, 2, white(face.inks))
            face.box(x + 2, y + 4, 1, 1, white(face.inks))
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


def laugh(face, x, y, half=10):
    """A wide open grin with a flat top, with y its top row: teeth along the top, and his tongue."""
    dark = mix(face.inks["screen"], face.inks["accent"], .35)
    sides = [round(half * (1 - (row / 8) ** 2) ** .5) for row in range(8)]
    for row, reach in enumerate(sides):
        face.box(x - reach, y + row, 2 * reach, 1, "accent")
    for row, reach in enumerate(sides[1:-1]):
        face.box(x - reach + 1, y + 1 + row, 2 * reach - 2, 1, white(face.inks) if row < 2 else dark)
    face.box(x - 3, y + 5, 6, 2, "accent2")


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
        face.box(left + 1 + c, top + 1, wide - 2 - 2 * c, teeth, white(face.inks))
        if high > 10 and wide > 14:                                       # wide open, one tooth is longer than the rest
            face.box(x + 1, top + 1 + teeth, 3, 1, white(face.inks))
            face.box(x + 2, top + 2 + teeth, 1, 1, white(face.inks))
    if tongue:
        room = min(tongue, high - 2 - teeth)
        face.box(left + 2 + c, top + high - 1 - room, wide - 4 - 2 * c, room, "accent2")


def lamps(pen, look):
    """The three lights over the screen, the grilles either side of it and the aerial's tip."""
    s, t, groove = look.state, look.tick, look.groove
    for i in range(3):
        on = i == groove.lamp if groove and groove.lamp >= 0 else i == t // 2 % 3 if s == THINKING and not look.still else s in (THINKING, HEARD) or i == 1 and s != ASLEEP
        ink = {THINKING: "info", HEARD: "good", LISTENING: "good", ERROR: "warn", STOPPED: "accent2"}.get(s, "accent")
        pen.box(51 + i * 5, 3, 4, 2, ink if on else "off")
    if s == LISTENING:
        lit = 1 + round(look.level * 5)
    elif s == TALKING:
        lit = max(1, min(6, MOUTHS.get(look.mouth, (0, 2))[1] // 2 + 1))
    else:
        lit = round(groove.pulse * 6) if groove else 0      # they jump with the beat
    for left in (2, WIDE - 6):
        for i in range(6):
            pen.box(left, 46 - i * 6, 4, 3, ("good" if s == LISTENING else "accent") if i < lit else "off")
    glow = {LISTENING: "good", THINKING: "info", TALKING: "accent", ERROR: "warn", STOPPED: "accent2", HEARD: "good"}.get(s, "muted")
    if s == ASLEEP and t // 10 % 2:
        glow = "off"
    elif groove and groove.pulse > .5:
        glow = "accent"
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


# ---- all of him, dancing

ROOM = QRect(-34, -26, WIDE + 68, HIGH + 26 + BELOW)        # what no pose goes past, in squares from the case's corner
WAIST, ANKLE = 61, 84                                       # the rows he bends at: under his screen, and under his keys


def leaning(groove):
    """[(first row, last row, how far across)] of each part of him that moves as one."""
    half = int(groove.lean / 2)
    return ((-3, WAIST, groove.dx + groove.lean), (WAIST, ANKLE, groove.dx + half), (ANKLE, HIGH, groove.dx))


def dancing(pen, look):
    """{"feet", "arms", "top"}: a pen's squares for each part that dances, in the order to fill them."""
    groove = look.groove
    out = {}
    out["feet"] = pen()
    feet(out["feet"], groove.feet, groove.dx, groove.dy)
    top = groove.dx + groove.lean
    out["top"] = pen()
    head(out["top"].inside(top, groove.dy), look)
    lamps(out["top"].inside(top, groove.dy), look)
    out["arms"] = pen()
    across = groove.dx + int(groove.lean / 2)
    if groove.arms is None:
        arms(out["arms"].inside(across, groove.dy), look)
    else:
        for side, (elbow, hand, does) in enumerate(groove.arms):
            limb(out["arms"].inside(across, groove.dy), side, elbow, hand, does, groove.squash)
    return out


def limb(pen, side, elbow, hand, does, squash=False):
    """An arm from his shoulder over its elbow to a hand: a "mitt", a "fist", or one that is out to "point"."""
    def piece(out, y, w, h, ink):
        pen.box(-out - w if side == 0 else WIDE + out, y, w, h, ink)
    line, last = [], (1, 66)
    for spot in (elbow, hand):
        long = max(abs(spot[0] - last[0]), abs(spot[1] - last[1])) or 1
        line += [(round(last[0] + (spot[0] - last[0]) * i / long), round(last[1] + (spot[1] - last[1]) * i / long)) for i in range(long)]
        last = spot
    for grow, ink in ((3, "line"), (2, "raised")):          # a dark edge all round, then the arm
        for x, y in line:
            piece(x - grow, y - grow, 2 * grow, 2 * grow, ink)
    x, y, up = hand[0], hand[1], hand[1] < 62
    wide = (9 if does == "fist" else 11) + (2 if squash else 0)
    left, top = x - wide // 2, y - 4
    piece(left, top, wide, 9, "line")
    piece(left + 1, top + 1, wide - 2, 7, "lit")
    if does == "point":                                     # one finger, up and out
        for step in range(4):
            piece(x + step, top - 2 - 2 * step, 4, 4, "line")
        for step in range(4):
            piece(x + 1 + step, top - 1 - 2 * step, 2, 3, "lit")
    elif does == "fist":
        for gap in (2, 5):
            piece(left + gap, top + 3, 1, 3, "line")
        return
    else:
        for gap in (3, 6):                                  # the lines between his fingers
            piece(left + gap, top if up else top + 6, 1, 3, "line")
    piece(left - 2, y - 1, 3, 4, "line")                    # the thumb, on the side of his head
    piece(left - 1, y, 2, 2, "lit")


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

