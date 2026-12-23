"""Just Squelch's face, as big as the screen allows, with every port on the case wired into his brain.

It is the same face and the same wires as the full view (squelch_stage), without the body. While a radio is playing his
mouth holds the frequency or the station, and the receiver's own waterfall runs behind him in the theme's colours."""
try:
    import numpy as np
except ImportError:                                         # everything but the waterfall works without it
    np = None
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap, QRegion

from . import squelch_body as him, squelch_stage as stage, style

WIDE, HIGH, BROW = 98, 50, 21                               # the face, and how far below the top of the brain it starts
MOUTH = (74, 13, 32)                                        # the radio mouth: columns, rows, and its first row in the face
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


class Head(stage.Stage):
    """`signal()` gives what a radio is playing in a few words, or "". `spectrum()` gives the receiver's latest line, or None."""

    def __init__(self, parent, look_of, overlay=lambda: None, backdrop=None, signal=lambda: "", spectrum=lambda: None, **more):
        super().__init__(parent, look_of, overlay, backdrop, **more)
        self.signal, self.spectrum = signal, spectrum
        self.words, self.fall, self.latest, self.fed, self.shade = "", None, None, 0.0, (None, None)

    # ---- where things go

    def unit(self):
        return max(2, min(8, (self.height() - 190) // (BROW + HIGH), (self.width() - 300) // WIDE))

    def case(self):
        """The face. It has no edges of its own: this is the room it takes."""
        u = self.unit()
        room = self.height() - 150 - (BROW + HIGH) * u
        return QRect((self.width() - WIDE * u) // 2, max(44, 24 + room // 2) + BROW * u, WIDE * u, HIGH * u)

    def brain(self):
        u, face = self.unit(), self.case()
        size = max(1, round(u * 1.25))
        return QRect(self.width() // 2 - LOBE_W * size // 2, face.top() - BROW * u, LOBE_W * size, LOBE_H * size)

    def caption_rect(self):
        case = self.case()
        wide, top = min(self.width() - 80, max(case.width(), 520)), case.bottom() + 10
        return QRect((self.width() - wide) // 2, top, wide, max(28, self.height() - top - 88))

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
        look = self.look_of()
        self.steps += 1
        if self.key is None or self.steps % 5 == 0 and self.wanted() != self.key:
            self.key, self.look = None, look
            self.update()
            return
        if look.state != self.look.state or moved and words != "":
            self.setAccessibleName("Squelch: " + him.WORDS[look.state] + (", playing " + words if words else ""))
        dirty, old = QRegion(), self.dots
        fresh = self.parts(look)
        for part, area in (("brain", self.brain()), ("face", self.case())):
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

    def on_air(self, look):
        """Whether his mouth holds what is playing. His own words come first."""
        return bool(self.words) and look.state in (him.READY, him.ASLEEP)

    def parts(self, look):
        """{"brain": squares, "face": squares}"""
        u, case, box = self.unit(), self.case(), self.brain()
        face = him.List(case.left(), case.top(), u, self.ink)
        him.face(face, look, mouthed=not self.on_air(look))
        brain = him.List(box.left(), box.top(), box.width() // LOBE_W, self.ink)
        t = 0 if look.still else look.tick
        hue = {him.THINKING: "info", him.LISTENING: "good", him.HEARD: "good", him.ERROR: "warn", him.ASLEEP: "muted"}.get(look.state, "accent")
        base = him.mix(self.ink["screen"], self.ink[hue], .45 if look.state == him.ASLEEP else .7)
        for y, row in enumerate(BRAIN):
            for long, x in him.runs(row):
                brain.box(x, y, long, 1, base)
        if look.state != him.ASLEEP:                        # what he is taking in, as cells that light in turn
            busy = look.state == him.THINKING or any(self.flow(name) for name in self.wires)
            for i in range(14 if look.state == him.THINKING else 6 if busy else 2):
                at = (i * 53 + (t // 2 if busy else 0) * 31) % (LOBE_W * LOBE_H)
                x, y = at % LOBE_W, at // LOBE_W
                if BRAIN[y][x] == "#":
                    brain.box(x, y, 1, 1, "text")
        return {"brain": brain.kept, "face": face.kept}

    def build(self):
        u, face, box, t = self.unit(), self.case(), self.brain(), style.TOKENS[style.theme()]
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
        lines = into_brain([port[:3] for port in ports], (self.width(), self.height()), box, face, u)
        thick = max(2, min(4, u - 2))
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
        p, t, u, region = QPainter(self), style.TOKENS[style.theme()], self.unit(), event.region()
        if self.fall is None:
            p.drawPixmap(0, 0, self.pixmap)
        else:
            self.waterfall(p)
        p.drawPixmap(0, 0, self.looms)
        for x, y, size, ink in self.dots:
            p.fillRect(x, y, size, size, QColor.fromRgba(ink))
        for part, area in (("brain", self.brain()), ("face", self.case())):
            if region.intersects(area):
                for x, y, w, h, ink in self.squares[part]:
                    p.fillRect(x, y, w, h, QColor.fromRgba(ink))
        if self.on_air(self.look) and region.intersects(self.case()):
            self.radio_mouth(p, u, t)
        if self.caption and region.intersects(self.caption_rect()):
            stage.caption(p, self.caption, self.caption_rect(), t)
        p.end()

    def radio_mouth(self, p, u, t):
        """His mouth open round the frequency, or the station's name."""
        case, (columns, rows, top) = self.case(), MOUTH
        pen = him.Pen(p, case.left(), case.top(), u, self.ink)
        left = him.MOUTH_X - columns // 2
        pen.cut(left, top, columns, rows, 3, "accent")
        pen.cut(left + 1, top + 1, columns - 2, rows - 2, 2, "screen")
        box = QRect(case.left() + (left + 3) * u, case.top() + (top + 1) * u, (columns - 6) * u, (rows - 2) * u)
        for size in (64, 48, 32, 24, 16):                   # as large as fits between his lips
            p.setFont(style.pixel_font(size))
            metrics = p.fontMetrics()
            if metrics.height() <= box.height() + 4 and metrics.horizontalAdvance(self.words) <= box.width():
                break
        p.setPen(QColor(t["text"]))
        p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), metrics.elidedText(self.words, Qt.TextElideMode.ElideRight, box.width()))
