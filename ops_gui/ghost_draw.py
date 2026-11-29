"""
Where the Ghost hunt dashboard's shapes go, and in which colours: plain numbers in, plain numbers out.

Nothing here imports Qt, reads a radio or keeps anything. ghost.build() asks these functions where a tile, a
needle, a lamp, a radar blip or a hatching line belongs and then only draws them, so the whole look is tested
without a screen.

The look, in one place:
  * colours come from the theme's own palette and the feature colour, through screensaver.ramp, so the tab
    follows dark, light and high contrast and whatever accent is chosen in Settings;
  * a reading that has just jumped is shown by a THICKER BORDER, not by a colour, so it reads in every theme;
  * a reading that is not sure, or not live, is shown by HATCHING over its picture.
"""
import math

from . import screensaver as ss

LAMPS = 10                      # lamps in a mini tile's bar and in the STATIC lamp row
BORDER, BORDER_FLARE = 1, 4     # pixels: a tile's border, and its border while its reading has just jumped
HATCH_STEP = 16                 # pixels between hatching lines
GAP = 8                         # pixels between tiles
MAIN_SHARE = 0.6                # of the dashboard's width the main tile takes
SWEEP_SECONDS = 4.0             # one turn of the radar sweep
NEEDLE_FROM, NEEDLE_SPAN = 210.0, 240.0     # degrees: where the arc starts (anticlockwise from 3 o'clock), and its sweep
RADAR_MOST = 12                 # blips drawn per source, strongest first
SECTORS = ("wifi", "bt", "mesh", "gps")     # each source keeps its own quarter of the radar


# ---- colours
def heat_ramp(pal, light=False):
    """The colours a reading climbs through, quietest first, built from the theme's background and the feature
    colour and its partner (screensaver.ramp). On a dark ground it ends pale; on a light one it ends dark, so
    the top of the scale always stands out from the page."""
    whole = ss.ramp(pal["bg"], pal["accent"], pal["accent2"], 30)
    per = 30 // 6
    rising = whole[1:1 + 2 * per + 1]                    # the dim feature colour, up to its partner
    tip = pal["text"] if light else ss.mix(pal["accent2"], "#ffffff", 0.6)
    return rising + [ss.mix(pal["accent2"], tip, i / per) for i in range(1, per + 1)]


def heat(k, ramp):
    """The colour for a reading of k (0 to 1) on a ramp."""
    if not ramp:
        return "#808080"
    k = 0.0 if k != k else max(0.0, min(1.0, k))
    return ramp[min(len(ramp) - 1, int(k * len(ramp)))]


def colours(pal, light=False):
    """Everything the dashboard is painted with, from one theme palette."""
    return {"bg": pal["bg"], "panel": pal["panel"], "line": pal["line"], "text": pal["text"], "dim": pal["dim"],
            "label": pal["label"], "off": pal["off"], "accent": pal["accent"], "accent2": pal["accent2"],
            "warn": pal["warn"], "ramp": heat_ramp(pal, light)}


# ---- tiles
def tiles(minis, width, height, expanded=False, gap=GAP):
    """Where the tiles go: {"main": (x, y, w, h), "minis": [(x, y, w, h), ...]}. One main tile on the left and
    the others stacked in a column on the right; with no others, or when the main tile is expanded, it takes
    the whole space."""
    width, height = max(0, int(width)), max(0, int(height))
    if expanded or minis <= 0:
        return {"main": (0, 0, width, height), "minis": []}
    main_w = int(width * MAIN_SHARE)
    x = main_w + gap
    each = (height - gap * (minis - 1)) // minis
    return {"main": (0, 0, main_w, height),
            "minis": [(x, i * (each + gap), width - x, each) for i in range(minis)]}


def tile_at(layout, x, y):
    """What is under a tap: "main", the number of a mini tile, or None."""
    for i, (rx, ry, rw, rh) in enumerate(layout.get("minis", ())):
        if rx <= x < rx + rw and ry <= y < ry + rh:
            return i
    rx, ry, rw, rh = layout["main"]
    return "main" if rx <= x < rx + rw and ry <= y < ry + rh else None


def border(flared):
    """A tile's border in pixels: thicker for a moment after its reading jumped."""
    return BORDER_FLARE if flared else BORDER


def hatch(x, y, w, h, step=HATCH_STEP):
    """Diagonal lines [(x1, y1, x2, y2)] across a box, for a reading that is not sure or not live."""
    out = []
    if w <= 0 or h <= 0 or step <= 0:
        return out
    for d in range(step, w + h, step):
        x1, y1 = (x + d, y) if d <= w else (x + w, y + d - w)
        x2, y2 = (x, y + d) if d <= h else (x + d - h, y + h)
        out.append((x1, y1, x2, y2))
    return out


# ---- words
def wrap(text, chars, lines):
    """`text` as at most `lines` lines of at most `chars` characters, broken at spaces; what does not fit ends
    in '...'. A word longer than a line is cut."""
    chars = max(4, int(chars))
    out, line = [], ""
    for word in str(text).split():
        while len(word) > chars:
            if line:
                out.append(line)
                line = ""
            out.append(word[:chars])
            word = word[chars:]
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= chars:
            line += " " + word
        else:
            out.append(line)
            line = word
    if line:
        out.append(line)
    if len(out) > lines > 0:
        out = out[:lines]
        out[-1] = out[-1][:chars - 3].rstrip() + "..."
    return out[:max(0, lines)]


def clock_text(seconds):
    """'01:42', or '1:02:03' past an hour."""
    s = max(0, int(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


# ---- lamps
def lamps(value, count=LAMPS):
    """How many of a row of lamps are lit for a reading of 0 to 1."""
    return ss.lit(value, 1.0, count)


def lamp_boxes(x, y, w, h, count=LAMPS, gap=4):
    """The boxes of a row of lamps, left to right."""
    each = max(2, (w - gap * (count - 1)) // count)
    return [(x + i * (each + gap), y, each, h) for i in range(count)]


# ---- the arc needle
def needle_angle(value):
    """The needle's angle in degrees, anticlockwise from 3 o'clock: far left at 0, far right at 1."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return NEEDLE_FROM - NEEDLE_SPAN * value


def on_arc(cx, cy, radius, value):
    """The point on the arc for a reading (screen coordinates: y grows downwards)."""
    a = math.radians(needle_angle(value))
    return round(cx + radius * math.cos(a)), round(cy - radius * math.sin(a))


def arc_ticks(cx, cy, radius, count=LAMPS, length=12):
    """The tick marks round the arc: [(x1, y1, x2, y2, k)], k the reading each one stands for."""
    out = []
    for i in range(count + 1):
        k = i / count
        out.append(on_arc(cx, cy, radius, k) + on_arc(cx, cy, radius - length, k) + (k,))
    return out


# ---- the radar
def sweep_angle(t, period=SWEEP_SECONDS):
    """Where the radar's sweep line is at time t, in degrees clockwise from the top."""
    return (t % period) / period * 360.0


def glow(angle, sweep):
    """How bright a blip is, 0.35 to 1: brightest just after the sweep has passed it, fading until it comes round."""
    behind = (sweep - angle) % 360.0
    return 1.0 - 0.65 * behind / 360.0


def blips(heard, cx, cy, radius, most=RADAR_MOST):
    """The radar's blips from {source: [strength 0 to 1, ...]}: [(x, y, strength, angle, source)]. Each source has
    its own quarter; within it the blips are spread evenly, stronger ones nearer the middle. Where a blip sits
    says nothing about where anything is: the radios give a strength, never a bearing or a range."""
    out = []
    for q, key in enumerate(SECTORS):
        bars = [k for k in (heard or {}).get(key) or () if isinstance(k, (int, float)) and not isinstance(k, bool)]
        bars = bars[:most]
        for j, k in enumerate(bars):
            k = max(0.0, min(1.0, float(k)))
            angle = q * 90.0 + (j + 0.5) / len(bars) * 90.0
            r = radius * (0.12 + 0.8 * (1.0 - k))
            a = math.radians(angle)
            out.append((round(cx + r * math.sin(a)), round(cy - r * math.cos(a)), k, angle, key))
    return out


def sweep_end(cx, cy, radius, angle):
    a = math.radians(angle)
    return round(cx + radius * math.sin(a)), round(cy - radius * math.cos(a))


# ---- the sky
def sky_xy(az, el, radius):
    """A satellite on a round sky: straight up in the middle, the horizon on the rim, north at the top."""
    r = (90.0 - max(0.0, min(90.0, el))) / 90.0 * radius
    a = math.radians(az)
    return r * math.sin(a), -r * math.cos(a)


def sky_points(sats, cx, cy, radius, full=50.0):
    """[(x, y, strength 0 to 1, placed)] for a list of [az, el, dB-Hz]. A satellite whose place in the sky is
    not known (a replayed session never holds it) is put on a ring in the order given, and `placed` is False."""
    rows = [s for s in sats or () if isinstance(s, (list, tuple)) and len(s) == 3
            and isinstance(s[2], (int, float)) and not isinstance(s[2], bool)]
    out = []
    for i, (az, el, ss_) in enumerate(rows):
        k = max(0.0, min(1.0, float(ss_) / full))
        if isinstance(az, (int, float)) and isinstance(el, (int, float)):
            dx, dy = sky_xy(float(az), float(el), radius)
            out.append((round(cx + dx), round(cy + dy), k, True))
        else:
            dx, dy = sky_xy(360.0 * i / len(rows), 30.0, radius)
            out.append((round(cx + dx), round(cy + dy), k, False))
    return out


# ---- the stillness dial
def dial_span(value):
    """How far round the stillness clock's ring is filled, in degrees."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return 360.0 * value

