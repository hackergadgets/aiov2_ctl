"""Where the mini player may sit: against an edge of the window, clear of the glowing marks, the tabs and the status bar.

A place is (edge, part): which edge, and how far along it the middle of the tab is, 0 to 1. Rectangles are (x, y, w, h)
in the window's own pixels. No Qt here, so every rule can be tested by itself."""
EDGES = ("left", "right", "top", "bottom")
HOME = ("left", .42)
LONG, THICK = 48, 24                                        # the tab along its edge, and out from it
GLOW = 36                                                   # how deep a glowing mark reaches in from its edge
JUMP = 24                                                   # one press of an arrow while it is being moved


def saved(value):
    """The place kept in the settings, or its usual one."""
    if isinstance(value, dict) and value.get("edge") in EDGES:
        at = value.get("at")
        if isinstance(at, (int, float)) and not isinstance(at, bool) and 0 <= at <= 1:
            return value["edge"], float(at)
    return HOME


def upright(edge):
    return edge in ("left", "right")


def overlap(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


class Room:
    """One window: its size, the marks as [(edge, rectangle)], and the height of the bars along its top and bottom. `floor` is
    the top of a row of keys the open player must not cover, such as F1 to F6 on Home."""

    def __init__(self, width, height, marks=(), top=0, bottom=0, floor=None):
        self.width, self.height, self.marks = width, height, tuple(marks)
        self.top, self.bottom, self.floor = top, bottom, floor

    def ends(self, edge):
        """The first and last pixel a tab may reach along this edge. The corners belong to the edges beside them."""
        if upright(edge):
            return max(GLOW, self.top), self.height - max(GLOW, self.bottom)
        return GLOW, self.width - GLOW

    def tab(self, edge, start, thick=THICK):
        """The tab's rectangle when it starts here."""
        if upright(edge):
            return (0 if edge == "left" else self.width - thick, start, thick, LONG)
        return (start, self.top if edge == "top" else self.height - self.bottom - thick, LONG, thick)

    def taken(self, edge):
        """[(from, to)] along this edge that belong to a mark, in order. A mark keeps its stretch even where a bar covers it."""
        found, which = [], 0 if not upright(edge) else 1
        low, high = self.ends(edge)
        strip = list(self.tab(edge, low))
        strip[2 + which] = high - low
        for home, mark in self.marks:
            if home == edge or overlap(mark, strip):
                found.append((mark[which], mark[which] + mark[2 + which]))
        return sorted(found)

    def free(self, edge):
        """[(first, last)] places the tab may start along this edge."""
        low, high = self.ends(edge)
        found = []
        for start, end in (*self.taken(edge), (high, high)):
            if min(start, high) - low >= LONG:
                found.append((low, min(start, high) - LONG))
            low = max(low, end)
        return found

    def start(self, place):
        """(edge, start) nearest to this place that is allowed. Another edge is used only when this one has no room at all."""
        edge, at = place
        for side in (edge, *(e for e in EDGES if e != edge)):
            want = round(at * (self.height if upright(side) else self.width)) - LONG // 2
            spots = [max(low, min(high, want)) for low, high in self.free(side)]
            if spots:
                return side, min(spots, key=lambda spot: abs(spot - want))
        return None

    def place(self, edge, start):
        return edge, (start + LONG / 2) / max(1, self.height if upright(edge) else self.width)

    def nearest(self, x, y):
        """The allowed place nearest to this point, on the edge the point is closest to."""
        gaps = {"left": x, "right": self.width - x, "top": y - self.top, "bottom": self.height - self.bottom - y}
        edge = min(EDGES, key=gaps.get)
        found = self.start((edge, max(0, min(1, y / max(1, self.height) if upright(edge) else x / max(1, self.width)))))
        return self.place(*found) if found else HOME

    def moved(self, place, way):
        """The place one press of an arrow away: along the edge over any mark, round the corner at its end, or straight across."""
        found = self.start(place)
        if found is None:
            return place
        edge, now = found
        along = ("up", "down") if upright(edge) else ("left", "right")
        if way not in along:
            across = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}[edge]
            there = {"up": "top", "down": "bottom"}.get(way, way)
            return self.settled((across, place[1])) if there == across else self.place(edge, now)
        ahead = way == along[1]
        spots = []
        for low, high in self.free(edge):
            spot = max(low, min(high, now + (JUMP if ahead else -JUMP)))
            if spot != now and (spot > now) == ahead:
                spots.append(spot)
        if spots:
            return self.place(edge, min(spots, key=lambda spot: abs(spot - now)))
        # Past the end: round the corner on to the next edge.
        beyond = {"up": "top", "down": "bottom"}.get(way, way)
        return self.settled((beyond, 0.0 if edge in ("left", "top") else 1.0))

    def settled(self, place):
        found = self.start(place)
        return self.place(*found) if found else place

    def panel(self, edge, start, wide, high):
        """The opened player's rectangle beside its tab, clear of the marks on every edge."""
        tab = self.tab(edge, start)
        top, bottom = max(GLOW, self.top), self.height - max(GLOW, self.bottom)
        if upright(edge):
            x, y = GLOW if edge == "left" else self.width - GLOW - wide, tab[1] + LONG // 2 - high // 2
        else:
            x = tab[0] + LONG // 2 - wide // 2
            y = max(GLOW, tab[1] + THICK) if edge == "top" else min(self.height - GLOW, tab[1]) - high
        if self.floor is not None and self.floor - top >= high:
            bottom = min(bottom, self.floor)
        return (max(GLOW, min(x, self.width - GLOW - wide)), max(top, min(y, bottom - high)), wide, high)

    def joined(self, edge, start, panel):
        """The tab's rectangle drawn out to meet the open player."""
        x, y, w, h = self.tab(edge, start)
        seam = 2                                            # over the player's own border, so the two read as one
        if edge == "left":
            return (x, y, panel[0] + seam, h)
        if edge == "right":
            left = panel[0] + panel[2] - seam
            return (left, y, self.width - left, h)
        if edge == "top":
            return (x, y, w, panel[1] + seam - y)
        up = panel[1] + panel[3] - seam
        return (x, up, w, y + h - up)
