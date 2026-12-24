"""Squelch with the whole screen to himself: wires from every port on the case run into him, and pixels run along them.

A wire is lit and carries pixels only while something really moves through that port, in the direction it moves. While
he thinks, a second colour runs in along every connected wire. The wires, the case and the background are drawn once;
after that only the pixels, the face and the lamps are painted again."""
import time
from dataclasses import replace

from PyQt6.QtCore import QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygon, QRegion
from PyQt6.QtWidgets import QWidget

from . import squelch_body as him, squelch_dance, style

GLASS = 178
PERIOD_MS, SPEED, SPACING, THOUGHT = 40, 170, 104, 260      # pixels a second, and pixels between two dots


def unit_for(width, height):
    return max(1, min(4, width // 300, height // 178))


def glass(p, rect):
    """As dark as the page behind Home's panels."""
    colour = QColor(style.TOKENS[style.theme()]["bg"])
    colour.setAlpha(GLASS)
    p.fillRect(rect, colour)


def panel(p, rect, title=""):
    """One of Home's panels: two cut corners, the orange tick and a red title."""
    t, c = style.TOKENS[style.theme()], 8
    x, y, w, h = rect.getRect()
    pen = QPen(QColor(t["border"]))
    pen.setWidth(2)
    p.setPen(pen)
    p.setBrush(QColor(t["panel"]))
    p.drawPolygon(QPolygon([QPoint(x + c, y), QPoint(x + w - 1, y), QPoint(x + w - 1, y + h - 1 - c), QPoint(x + w - 1 - c, y + h - 1),
                            QPoint(x, y + h - 1), QPoint(x, y + c)]))
    p.fillRect(x + w - 22, y, 14, 4, QColor(t["accent2"]))
    if title:
        p.setFont(style.pixel_font(16))
        box = QRect(x + 14, y - 2, p.fontMetrics().horizontalAdvance(title) + 20, 22)
        p.fillRect(box, QColor(t["accent"]))
        p.setPen(QColor(style.readable_text(style.TOKENS[style.theme()]["accent"])))
        p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), title)


def corners(points, cut):
    """The same line with each square corner cut at 45 degrees."""
    out = [points[0]]
    for before, at, after in zip(points, points[1:], points[2:], strict=False):
        near = []
        for other in (before, after):
            dx, dy = other[0] - at[0], other[1] - at[1]
            long = max(abs(dx), abs(dy))
            c = min(cut, long // 2)
            near.append((at[0] + (dx > 0) * c - (dx < 0) * c, at[1] + (dy > 0) * c - (dy < 0) * c))
        out += near
    out.append(points[-1])
    return [p for i, p in enumerate(out) if i == 0 or p != out[i - 1]]


def routes(ports, size, case, unit, low):
    """{port id: points from the edge to the case}. `ports` is [(id, edge, middle)], `low` the box to go round below.

    Wires on one edge keep their order, and each takes a lane of its own, so none cross and none reach the face."""
    width, height = size
    left, top, right, bottom = case.left(), case.top(), case.right() + 1, case.bottom() + 1
    found = {}
    for edge in ("top", "left", "right"):
        row = sorted((middle, name) for name, side, middle in ports if side == edge)
        if not row:
            continue
        if edge == "top":
            first, last, near, far = left + 32 * unit, right - 8 * unit, 40, top - 4 * unit
        else:
            first, last, near = top + 14 * unit, top + 56 * unit, 44
            far = (left if edge == "left" else width - right) - (him.SIDE + 9) * unit
            under = sum(side == "bottom" and (middle < width / 2) == (edge == "left") for middle, _, side in
                        ((m, n, s) for n, s, m in ports))
            far = min(far, (low.left() if edge == "left" else width - low.right()) - 4 * unit * (under + 1))   # inside those from below
        gap = (last - first) / max(1, len(row))
        ends = [round(first + gap * (i + .5)) for i in range(len(row))]
        far = max(near + 8, far)
        ahead = [i for i, (middle, _) in enumerate(row) if middle <= ends[i]]
        behind = [i for i in range(len(row)) if i not in ahead]
        lanes = {}
        for group in (list(reversed(ahead)), behind):       # the outermost wire turns last
            pitch = min(5 * unit, (far - near) / max(1, len(group)))
            for at, i in enumerate(group):
                lanes[i] = round(far - pitch * (len(group) - 1 - at)) if edge != "top" else round(near + pitch * at)
        for i, (middle, name) in enumerate(row):
            deep = lanes[i]
            into = top if edge == "top" else left if edge == "left" else width - right
            line = [(middle, 6), (middle, deep), (ends[i], deep), (ends[i], into)]
            if abs(middle - ends[i]) < 3 * unit:
                line = [(middle, 6), (middle, into)]
            if edge == "left":
                line = [(d, a) for a, d in line]
            elif edge == "right":
                line = [(width - d, a) for a, d in line]
            found[name] = corners(line, 3 * unit)
    row = sorted((middle, name) for name, side, middle in ports if side == "bottom")
    sides = {"left": [], "right": []}
    for middle, name in row:
        sides["left" if middle < width / 2 else "right"].append((middle, name))
    floor = bottom + him.BELOW * unit
    for side, group in sides.items():
        group.sort(reverse=side == "right")                 # from the outside in
        for i, (middle, name) in enumerate(group):
            step = (len(group) - i) * 4 * unit
            clear = low.left() - step if side == "left" else low.right() + step
            out = clear                                     # past the ends of the side wires, so they never cross
            deck = round(min(floor + (2 + 3 * (len(group) - 1 - i)) * unit, low.top() - 2))
            end = width // 2 + (-1 if side == "left" else 1) * (4 + 4 * (len(group) - 1 - i)) * unit
            start = height - 14 - 3 * unit * (len(group) - 1 - i)
            line = [(middle, start), (out, start)] if out != middle else [(middle, start)]
            found[name] = corners([*line, (out, deck), (end, deck), (end, bottom)], 3 * unit)
    return found


def along(points):
    """[(distance from the start, point, next point)] and the whole length."""
    out, far = [], 0.0
    for a, b in zip(points, points[1:], strict=False):
        out.append((far, a, b))
        far += max(abs(a[0] - b[0]), abs(a[1] - b[1]))
    return out, far


def spot(parts, at):
    for start, a, b in reversed(parts):
        if at >= start:
            long = max(abs(a[0] - b[0]), abs(a[1] - b[1])) or 1
            k = min(1.0, (at - start) / long)
            return round(a[0] + (b[0] - a[0]) * k), round(a[1] + (b[1] - a[1]) * k)
    return parts[0][1]


class Stage(QWidget):
    """`look_of()` gives his state, `overlay()` the window's edge glow, `backdrop(painter, rect)` draws what is behind."""

    def __init__(self, parent, look_of, overlay=lambda: None, backdrop=None, clock=time.monotonic):
        super().__init__(parent)
        self.look_of, self.overlay, self.backdrop, self.clock = look_of, overlay, backdrop, clock
        self.look, self.caption, self.key, self.pixmap = him.Look(), "", None, None
        self.wires, self.dots, self.steps, self.squares, self.ink = {}, [], 0, {}, None
        self.dancer, self.groove, self.bare, self.shell, self.pose = squelch_dance.dancer_of(parent), None, None, None, None
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAccessibleName("Squelch: Ready")
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(PERIOD_MS)
        self.timer.timeout.connect(self.step)

    # ---- where things go

    def unit(self):
        return unit_for(self.width(), self.height())

    def case(self):
        u = self.unit()
        room = self.height() - 41 * u                       # below him: the caption and the keys
        top = max(40 + him.ABOVE * u, (room + him.ABOVE * u - him.HIGH * u) // 2 + 4 * u)
        return QRect((self.width() - him.WIDE * u) // 2, top, him.WIDE * u, him.HIGH * u)

    def caption_rect(self):
        u, case = self.unit(), self.case()
        wide = min(self.width() - 80, max(him.WIDE * u + 80, 520))
        top = case.bottom() + (him.BELOW + 6) * u
        return QRect((self.width() - wide) // 2, top, wide, max(28, self.height() - top - 84))

    def ports(self):
        """[(id, edge, middle, colour, connected)] of every glow on show."""
        glow = self.overlay()
        if glow is None:
            return []
        out = []
        for port in getattr(glow, "_ports", ()):
            edge = port["edge"]
            if not getattr(glow, "expansion", True) and edge in ("left", "bottom"):
                continue
            rect = glow._geometry(port)
            if rect.isEmpty():
                continue
            middle = rect.center().x() if edge in ("top", "bottom") else rect.center().y()
            joined = glow.activity is None or port.get("id") in glow.activity
            out.append((port.get("id"), edge, middle, port["colour"], joined))
        return out

    def flow(self, name):
        glow = self.overlay()
        flags = (getattr(glow, "activity", None) or {}).get(name, ())
        return () if name == "charge" and not flags else tuple(w for w in ("in", "out") if w in flags)

    # ---- moving

    def showEvent(self, event):
        super().showEvent(event)
        self.key = None
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        self.dancer.music.close()
        self.groove = None
        super().hideEvent(event)

    def dance(self, look, pose=squelch_dance.body):
        """The same look, dancing when there is music and nobody needs him."""
        if look.still:
            self.dancer.music.close()
            self.groove = None
            return look
        now = self.clock()
        level = self.dancer.music.level(getattr(self.parentWidget(), "win", None), now)
        place = self.dancer.step(level, now) if level is not None or self.dancer.size else None
        if place is not None and look.state == him.READY:
            fresh = pose(place)                             # from a standstill the first of it is half as far
            self.groove = replace(fresh, dx=int(fresh.dx / 2), dy=int(fresh.dy / 2), lean=int(fresh.lean / 2)) if self.groove is None else fresh
        elif self.groove is not None:
            self.groove = squelch_dance.eased(self.groove)
        return look if self.groove is None else replace(look, groove=self.groove)

    def set_caption(self, text):
        if text != self.caption:
            self.caption = text
            self.update(self.caption_rect())

    def wanted(self):
        return (self.size().width(), self.size().height(), style.theme(), tuple(style.TOKENS[style.theme()].values()),
                tuple((*port, bool(self.flow(port[0]))) for port in self.ports()))

    def step(self):
        look, u, case = self.dance(self.look_of()), self.unit(), self.case()
        self.steps += 1
        if self.key is None or self.steps % 5 == 0 and self.wanted() != self.key:
            self.key, self.look = None, look
            self.update()
            return
        dirty = QRegion()
        if look != self.look:
            if look.state != self.look.state:
                self.setAccessibleName("Squelch: " + him.WORDS[look.state])
                dirty += QRect(case.left(), case.top() - 3, 40 * u, 32)
            if look.groove != self.look.groove:
                dirty += self.floor()
                self.pose = None
            fresh, area = him.squares(case, u, self.ink, look) if look.groove is None else {}, him.ground(u)
            for part, squares in fresh.items():
                if squares != self.squares.get(part):
                    for rect in area[part]:
                        dirty += rect.translated(case.topLeft())
            self.look, self.squares = look, fresh
        old, self.dots = self.dots, self.find_dots(look)
        if old != self.dots:
            for x, y, size, _ink in (*old, *self.dots):
                dirty += QRect(x, y, size, size)
        if not dirty.isEmpty():
            self.update(dirty)

    def floor(self):
        """The room he dances in."""
        u, room, case = self.unit(), him.ROOM, self.case()
        return QRect(case.left() + room.left() * u, case.top() + room.top() * u, room.width() * u, room.height() * u)

    def poses(self, look):
        """{part: its squares} of him dancing."""
        u, case = self.unit(), self.case()
        return {part: pen.kept for part, pen in him.dancing(lambda: him.List(case.left(), case.top(), u, self.ink), look).items()}

    def dot_unit(self):
        return self.unit()

    def find_dots(self, look):
        """[(x, y, size, colour)] of every pixel on a wire now."""
        u, now, out, t = self.dot_unit(), self.clock(), [], style.TOKENS[style.theme()]
        if look.state != him.THINKING and not any(self.flow(name) for name in self.wires):
            return out
        shades = {}
        for name, (parts, length, colour, joined) in self.wires.items():
            ways = [(way, SPEED, SPACING, colour) for way in self.flow(name)]
            if look.state == him.THINKING and joined:
                ways.append(("in", THOUGHT, SPACING * 2, t["toast_info"]))
            for way, speed, spacing, ink in ways:
                shift = spacing / 2 if look.still else (now * speed) % spacing
                at = shift + (spacing / 2 if way == "out" and len(ways) > 1 else 0)
                while at < length:
                    for tail, size in enumerate((2 * u, u, u)):
                        behind = at - tail * 2 * u - (u if tail else 0)
                        if behind < 0:
                            break
                        x, y = spot(parts, behind if way == "in" else length - behind)
                        if (ink, tail) not in shades:
                            shades[ink, tail] = him.mix(ink, t["bg"], tail * .3).rgba()
                        out.append((x - size // 2, y - size // 2, size, shades[ink, tail]))
                    at += spacing
        return out

    # ---- drawing

    def inks(self):
        return him.colours(style.TOKENS[style.theme()], style.MUTED[style.theme()])

    def build(self):
        u, case, t = self.unit(), self.case(), style.TOKENS[style.theme()]
        self.key, self.wires = self.wanted(), {}
        ratio = self.devicePixelRatioF()
        self.pixmap = QPixmap(self.size() * ratio)
        self.pixmap.setDevicePixelRatio(ratio)
        self.pixmap.fill(QColor(t["bg"]))
        p = QPainter(self.pixmap)
        if self.backdrop is not None:
            self.backdrop(p, self.rect())
            glass(p, self.rect())
        ports = self.ports()
        lines = routes([port[:3] for port in ports], (self.width(), self.height()), case, u, self.around())
        wide = max(2, u - 1)
        for name, edge, _middle, colour, joined in ports:
            points = lines[name]
            parts, length = along(points)
            self.wires[name] = (parts, length, colour, joined)
            busy = bool(self.flow(name))
            ink = him.mix(t["border"], colour, .62 if busy else .22 if joined else 0)
            for a, b in zip(points, points[1:], strict=False):
                self.trace(p, a, b, wide + 4, him.mix(t["bg"], "#000000", .35))
            for a, b in zip(points, points[1:], strict=False):
                self.trace(p, a, b, wide, ink)
            for (x, y), pad in ((points[-1], 3 * u), (points[0], 3 * u)):
                p.fillRect(x - pad // 2, y - pad // 2, pad, pad, QColor(t["border"]))
                p.fillRect(x - pad // 2 + 2, y - pad // 2 + 2, pad - 4, pad - 4, QColor(colour) if joined else QColor(t["bg"]))
        self.ink = self.inks()
        p.end()
        self.bare, self.shell = self.without_him(ports, lines, wide), None
        p = QPainter(self.pixmap)
        him.body(him.Pen(p, case.left(), case.top(), u, self.ink))
        p.end()
        self.dots, self.squares, self.pose = self.find_dots(self.look), him.squares(case, u, self.ink, self.look), None

    def without_him(self, ports, lines, wide):
        """What is behind him where he dances, with the wires going a little further in, so that none comes loose."""
        u, floor, ratio = self.unit(), self.floor(), self.pixmap.devicePixelRatio()
        bare = self.pixmap.copy(QRect(*(round(side * ratio) for side in floor.getRect())))
        bare.setDevicePixelRatio(ratio)
        p = QPainter(bare)
        p.translate(-floor.topLeft())
        for name, edge, _middle, _colour, _joined in ports:
            (x, y), (dx, dy) = lines[name][-1], {"top": (0, 1), "left": (1, 0), "right": (-1, 0)}.get(edge, (0, -1))
            for more, shade in ((4, him.mix(style.TOKENS[style.theme()]["bg"], "#000000", .35)), (0, style.TOKENS[style.theme()]["border"])):
                self.trace(p, (x, y), (x + dx * 9 * u, y + dy * 9 * u), wide + more, shade)
        p.end()
        return bare

    def dancer_parts(self, p, case, u):
        """Him, dancing: his legs, then his case in three pieces that lean, then his face and lamps, then his arms."""
        groove, moves, ratio = self.look.groove, self.poses(self.look), self.pixmap.devicePixelRatio()
        if self.shell is None:                              # his case on its own, drawn once
            self.shell = QPixmap(round(him.WIDE * u * ratio), round((him.HIGH + 3) * u * ratio))
            self.shell.setDevicePixelRatio(ratio)
            self.shell.fill(QColor(0, 0, 0, 0))
            q = QPainter(self.shell)
            him.shell(him.Pen(q, 0, 3 * u, u, self.ink))
            q.end()

        def squares(part):
            for x, y, w, h, ink in moves[part]:
                p.fillRect(x, y, w, h, QColor.fromRgba(ink))
        squares("feet")
        for first, last, across in him.leaning(groove):
            upper, lower = (round((row + 3) * u * ratio) for row in (first, last))
            p.drawPixmap(QPoint(case.left() + across * u, case.top() + (first + groove.dy) * u), self.shell,
                         QRect(0, upper, self.shell.width(), lower - upper))
        tip = case.top() + (groove.dy - 11) * u             # the aerial's tip comes after the rest of him
        for x, y, w, h, ink in moves["top"]:
            p.fillRect(x + (groove.whip * u if y < tip else 0), y, w, h, QColor.fromRgba(ink))
        tab(p, case.translated((groove.dx + groove.lean) * u, groove.dy * u), u, self.ink, self.look)
        squares("arms")

    def around(self):
        """What the bottom wires go round: the caption and the keys."""
        return self.caption_rect().adjusted(-16, 0, 16, self.height())

    @staticmethod
    def trace(p, a, b, wide, ink):
        ink, half = QColor(ink), wide // 2
        if a[0] == b[0] or a[1] == b[1]:
            p.fillRect(QRect(QPoint(min(a[0], b[0]) - half, min(a[1], b[1]) - half),
                             QPoint(max(a[0], b[0]) - half + wide - 1, max(a[1], b[1]) - half + wide - 1)), ink)
            return
        steps = abs(a[0] - b[0])
        for i in range(0, steps + 1, 2):
            p.fillRect(a[0] + (i if b[0] > a[0] else -i) - half, a[1] + (i if b[1] > a[1] else -i) - half, wide, wide, ink)

    def paintEvent(self, event):
        if self.pixmap is None or self.key is None or self.key[:2] != (self.width(), self.height()):
            self.build()
        p, u, case, t = QPainter(self), self.unit(), self.case(), style.TOKENS[style.theme()]
        region = event.region()
        p.drawPixmap(0, 0, self.pixmap)                     # Qt keeps it to the parts that need it
        dancing = self.look.groove is not None
        if dancing:
            p.drawPixmap(self.floor().topLeft(), self.bare)
        for x, y, size, ink in self.dots:                   # Qt keeps these to the parts that need them too
            p.fillRect(x, y, size, size, QColor.fromRgba(ink))
        if dancing and region.intersects(self.floor()):
            if self.pose is None:                           # drawn once, however often a wire's pixels run past him
                floor, ratio = self.floor(), self.pixmap.devicePixelRatio()
                self.pose = QPixmap(floor.size() * ratio)
                self.pose.setDevicePixelRatio(ratio)
                self.pose.fill(QColor(0, 0, 0, 0))
                q = QPainter(self.pose)
                q.translate(-floor.topLeft())
                self.dancer_parts(q, case, u)
                q.end()
            p.drawPixmap(self.floor().topLeft(), self.pose)
        for part, rects in him.ground(u).items():
            if not dancing and any(region.intersects(rect.translated(case.topLeft())) for rect in rects):
                for x, y, w, h, ink in self.squares[part]:
                    p.fillRect(x, y, w, h, QColor.fromRgba(ink))
        if not dancing and region.intersects(QRect(case.left(), case.top() - 3, 40 * u, 32)):
            tab(p, case, u, self.ink, self.look)
        box = self.caption_rect()
        if self.caption and region.intersects(box):
            caption(p, self.caption, box, t)
        p.end()


def caption(p, words, box, t):
    p.setFont(style.pixel_font(24))
    row = p.fontMetrics().lineSpacing() + 4
    for at, line in enumerate(fit(p.fontMetrics(), words, box.width(), max(1, box.height() // row))):
        for shift, ink in ((2, t["bg"]), (0, t["text"])):
            p.setPen(QColor(ink))
            p.drawText(QRect(box.left() + shift, box.top() + at * row + shift, box.width(), row),
                       int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop), line)


def fit(metrics, text, wide, rows):
    """The last `rows` lines of the words, so a long answer shows where it has got to."""
    lines, line = [], ""
    for word in str(text).split():
        more = f"{line} {word}".strip()
        if line and metrics.horizontalAdvance(more) > wide:
            lines.append(line)
            more = word
        line = more
    lines.append(line)
    if len(lines) > rows:
        lines = lines[:rows]
        lines[-1] = metrics.elidedText(lines[-1] + " \u2026", Qt.TextElideMode.ElideRight, wide)
    return [metrics.elidedText(line, Qt.TextElideMode.ElideRight, wide) for line in lines]


def draw_moving(p, case, u, inks, look):
    pen = him.Pen(p, case.left(), case.top(), u, inks)
    him.arms(pen, look)
    him.head(pen, look)
    him.lamps(pen, look)
    tab(p, case, u, inks, look)


def tab(p, case, u, inks, look):
    words = him.WORDS[look.state].upper()                   # his name tab is Home's panel title, and says how he is
    p.setFont(style.pixel_font(16 if u < 5 else 24))
    wide = p.fontMetrics().horizontalAdvance(words) + 20
    p.fillRect(case.left() + 6 * u, case.top() - 2, wide, 22, inks["accent"])  # the size Home uses
    p.setPen(QColor(style.readable_text(style.TOKENS[style.theme()]["accent"])))
    p.drawText(QRect(case.left() + 6 * u, case.top() - 2, wide, 22), int(Qt.AlignmentFlag.AlignCenter), words)


class Small(QWidget):
    """The same character beside the chat, at a smaller size and without the wires."""

    def __init__(self, parent, look_of, unit=2):
        super().__init__(parent)
        self.look_of, self.unit, self.look = look_of, 0, him.Look()
        self.resize_to(unit)
        self.setAccessibleName("Squelch: Ready")
        self.timer = QTimer(self)
        self.timer.setInterval(66)
        self.timer.timeout.connect(self.step)

    def resize_to(self, unit):
        if unit != self.unit:
            self.unit = unit
            left, top, wide, high = him.extent(unit)
            self.at = QPoint(-left, -top)
            self.setFixedSize(wide, high)

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def step(self):
        look = self.look_of()
        if look != self.look:
            if look.state != self.look.state:
                self.setAccessibleName("Squelch: " + him.WORDS[look.state])
            self.look = look
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        inks = him.colours(style.TOKENS[style.theme()], style.MUTED[style.theme()])
        case = QRect(self.at.x(), self.at.y(), him.WIDE * self.unit, him.HIGH * self.unit)
        him.body(him.Pen(p, case.left(), case.top(), self.unit, inks))
        draw_moving(p, case, self.unit, inks, self.look)
        p.end()




