"""
The geometry of the two flat views of the Sense page: the radar and the view from above, testable without a
screen. The reading path also offers the current contacts to the optional speaker hook.

Like the 3D room they show which links are being disturbed and how strong each signal is, never where anything
is: signal strength from one receive chain has no direction.

The radar gives each sender an arc, a piece of a ring. How far the arc is from the middle is the signal strength
(strong is near). Which part of the circle it takes is only an even share in name order, so a sender keeps its own
place; an arc is drawn rather than a dot so that it cannot be taken for a spot. A single sender gets the whole
ring. Disturbance is drawn on the arc itself, with the same steps, fading trail and dashed "not sure" look as the
lines of the room (room3d.link_look decides all three views).

There is no sweeping beam. A beam that turns and "finds" something says the radio is looking in a direction, which
it is not, and it also needed a timer of its own. The picture now changes only when a reading arrives.

The view from above is the room's own layout looked at straight down: the same slots and the same link lines.
"""
import math

from . import room3d

TAU = 2 * math.pi
RINGS = (0.25, 0.5, 0.75, 1.0)
SHARE = 0.8                       # how much of its share of the circle an arc fills; the rest is the gap between arcs
TICK_HALF = (4, 6)                # half length in pixels of the marks across a disturbed arc, on even and odd readings

_reading_listener = None


class TrackerSounds:
    """Cadence for the strongest currently heard contact and a chirp at the start of movement."""

    def __init__(self):
        self.last_beep = None
        self.moving = False

    def reading(self, contacts, moving, now):
        if not contacts:
            self.last_beep = None
            self.moving = False
            return None
        started_moving = moving and not self.moving
        self.moving = moving
        nearest = min(s["r"] for s in contacts)
        # One to four seconds, using the same signal strength scale as the radar's arcs.
        interval = 1.0 + 3.0 * (nearest - 0.3) / 0.7
        if started_moving:
            return "ping"
        if self.last_beep is None or now < self.last_beep or now - self.last_beep >= interval:
            self.last_beep = now
            return "beep"
        return None


def install_sounds(win):
    """Connect the existing Sense reading path to the application's optional speaker."""
    from . import ace_sounds

    tracker = TrackerSounds()
    last_reading = None

    def reading(nodes, arcs):
        nonlocal last_reading
        page = win.wifi_panel.sense
        if (win.flag("ui_sounds") is not True or not page.radar.isVisible()
                or not page.timer.isActive()):
            tracker.reading([], False, 0)
            return
        engine = page.engine
        now = engine.last_step
        if now is None or (engine, now) == last_reading:
            return
        if last_reading is not None and engine is not last_reading[0]:
            tracker.reading([], False, 0)
        last_reading = engine, now
        heard = {n["name"] for n in nodes if n.get("dbm") is not None and engine.arrived.get(n["name"])}
        contacts = [s for s in arcs if s["name"] in heard]
        tone = tracker.reading(contacts, engine.state == "movement", now)
        if tone:
            ace_sounds.play_radar(win, tone)

    global _reading_listener
    _reading_listener = reading


def segments(nodes):
    """[{'name', 'label', 'db', 'sure', 'trail', 'r', 'a0', 'a1', 'mid'}]: one arc for each sender, in name order.
    r runs from 0.3 (strong) to 1 (weak). a0 to a1 is an even share of the circle and means nothing; one sender
    alone gets the whole ring."""
    ordered = sorted(nodes, key=lambda n: str(n["name"]))
    count = len(ordered)
    span = TAU if count == 1 else TAU / max(1, count) * SHARE
    out = []
    for i, n in enumerate(ordered):
        mid = TAU * i / max(1, count) - math.pi / 2
        out.append({"name": n["name"], "label": n.get("label") or n["name"], "db": max(0.0, n.get("db") or 0.0),
                    "sure": bool(n.get("sure", True)), "trail": max(0.0, n.get("trail") or 0.0),
                    "r": room3d.radius_of(n.get("dbm")) / room3d.FLOOR,
                    "a0": mid - span / 2, "a1": mid + span / 2, "mid": mid})
    if _reading_listener is not None:
        _reading_listener(ordered, out)
    return out


def ring_points(cx, cy, radius, steps=72):
    """Integer points round a circle, for drawing a ring without smoothing."""
    return arc_points(cx, cy, radius, 0.0, TAU, steps)


def arc_points(cx, cy, radius, a0, a1, steps=None):
    """Integer points along a piece of a circle from a0 to a1, a point about every five degrees."""
    if steps is None:
        steps = max(2, int(math.ceil(abs(a1 - a0) / (TAU / 72))))
    return [(round(cx + radius * math.cos(a0 + (a1 - a0) * i / steps)),
             round(cy + radius * math.sin(a0 + (a1 - a0) * i / steps))) for i in range(steps + 1)]


def arc_ticks(seg, tick, cx, cy, big):
    """Short marks across a disturbed arc, as [((x, y), (x, y))] in pixels. They are spread evenly along the whole
    arc, more of them the stronger the disturbance, and they stay where they are: they only get longer and shorter
    with each new reading (`tick` counts readings), so the arc beats without anything travelling round the circle.
    They mark the link as a whole, never one spot on it. None on a quiet link or one that cannot be trusted."""
    lv = room3d.level(seg.get("db"))
    if not lv or not seg.get("sure", True):
        return []
    count = 2 + lv
    half = TICK_HALF[tick % 2]
    radius = big * seg["r"]
    out = []
    for k in range(count):
        a = seg["a0"] + (seg["a1"] - seg["a0"]) * (k + 0.5) / count
        c, s = math.cos(a), math.sin(a)
        out.append(((round(cx + (radius - half) * c), round(cy + (radius - half) * s)),
                    (round(cx + (radius + half) * c), round(cy + (radius + half) * s))))
    return out


def label_spot(seg, cx, cy, big, push=12):
    """Where an arc's name goes: just outside the middle of the arc."""
    radius = big * seg["r"] + push
    return round(cx + radius * math.cos(seg["mid"])), round(cy + radius * math.sin(seg["mid"]))


def plan_fit(width, height, margin=14):
    """(scale, cx, cy) that make the square floor fill the widget seen from straight above, leaving a line for
    the caption."""
    scale = max(1.0, (min(width, height - 16) - 2 * margin) / (2 * room3d.FLOOR))
    return scale, width / 2.0, (height - 16) / 2.0


def plan_point(x, z, scale, cx, cy):
    """A floor point of the room's layout as a whole pixel, looking straight down."""
    return round(cx + x * scale), round(cy + z * scale)


def plan_grid(scale, cx, cy):
    """The plain floor grid from above, as [((x, y), (x, y))]: the same lines as the room's floor, never shaded."""
    n, f = room3d.CELLS, room3d.FLOOR
    lines = []
    for i in range(n + 1):
        v = -f + 2 * f * i / n
        lines.append((plan_point(v, -f, scale, cx, cy), plan_point(v, f, scale, cx, cy)))
        lines.append((plan_point(-f, v, scale, cx, cy), plan_point(f, v, scale, cx, cy)))
    return lines


def caption_lines(parts, width, measure):
    """The caption under a view: all on one line when it fits, else one part to a line. `measure` gives the width
    of a piece of text in pixels."""
    whole = "; ".join(parts)
    return [whole] if measure(whole) <= width else list(parts)


# ---- where each sender's name chip goes, so a crowded arc never writes one name over another
#
# A chip is the measured name in 16px Spleen with a little padding, chamfered top left and bottom right like the
# cards. Each chip wants to sit at its arc's spot; it is clamped inside the view and then pushed down past any
# chip already placed. A sender that cannot keep its name without overlapping (a crowded arc, or more names than
# the view is tall) is given a small numbered tag at its spot instead, and listed by that number in a compact
# sender list. The measuring is done with a font elsewhere and passed in, so this stays pure and testable.
LABEL_CHIP_H = 22                 # a name chip: 16px Spleen text with two pixels of padding above and below
LABEL_CHIP_PAD = 4                # pixels either side of the text inside a chip
LABEL_TAG = 16                    # the side of a numbered arc tag, a small square chip
LABEL_GAP = 3                     # clear pixels kept between one chip and the next


def chip_width(text_px):
    """A name chip is as wide as its measured text plus padding either side."""
    return int(text_px) + 2 * LABEL_CHIP_PAD


def _overlaps(a, b, gap):
    """Whether two [x, y, w, h] chips come within `gap` pixels of each other on both axes."""
    return (a[0] - gap < b[0] + b[2] and b[0] - gap < a[0] + a[2] and
            a[1] - gap < b[1] + b[3] and b[1] - gap < a[1] + a[3])


def place_labels(anchors, width, bottom, chip_h=LABEL_CHIP_H, gap=LABEL_GAP, margin=2):
    """Lay out the sender name chips so none overlaps another. `anchors` is a list of
    {'cx', 'top', 'w', 'name', 'text', 'sure', 'rank'}: cx/top is where the name wants to go (centre x, top y),
    w the chip width, rank who keeps their name when room runs short (smaller placed first). Each chip is clamped
    inside the view, kept above `bottom` so the caption has its line, and pushed down past any chip already there.
    One that still cannot fit becomes a numbered tag at its spot. Returns
    {'chips': [{'rect', 'name', 'text', 'sure'}], 'tags': [{'n', 'at', 'name', 'sure'}]}, tags numbered in order
    from the top. Pure: no drawing, no Qt."""
    chips, tags = [], []
    for a in sorted(anchors, key=lambda a: (a.get("rank", 0), a["top"], a["cx"])):
        w = a["w"]
        x = max(margin, min(width - w - margin, a["cx"] - w // 2))
        y = max(margin, min(bottom - chip_h, a["top"]))
        rect = [x, y, w, chip_h]
        for _ in range(len(chips) + 1):                         # settle below whatever it lands on
            hit = [c["rect"] for c in chips if _overlaps(rect, c["rect"], gap)]
            if not hit:
                break
            rect[1] = max(r[1] + r[3] + gap for r in hit)
        if rect[1] <= bottom - chip_h and not any(_overlaps(rect, c["rect"], gap) for c in chips):
            chips.append({"rect": tuple(rect), "name": a["name"], "text": a["text"], "sure": a["sure"]})
        else:
            tags.append({"at": (a["cx"], a["top"]), "name": a["name"], "sure": a["sure"]})
    tags.sort(key=lambda t: (t["at"][1], t["at"][0]))
    for i, t in enumerate(tags, 1):
        t["n"] = i
    return {"chips": chips, "tags": tags}
