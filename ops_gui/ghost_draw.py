"""
Where the Ghost hunt dashboard's shapes go, and in which colours: plain numbers in, plain numbers out.

Nothing here imports Qt, reads a radio or keeps anything. ghost.build() asks these functions where a tile, a
lamp, a needle, a radar wedge, a log line or a hatching line belongs and then only draws them, so the whole
look is tested without a screen.

The look, in one place:
  * every instrument is drawn in a dark "well", like the glass of a real piece of kit, in every theme (the
    light theme's wells are dark too), with colours built from the feature colour through screensaver.ramp;
  * a reading that has just jumped is shown by a THICKER BORDER and a lamp snapping to white, never by a
    warning colour; good, warn and hot are kept for REC, errors and real warnings;
  * a reading that is not sure, or not live, is shown by HATCHING over its face;
  * nothing moves unless a real number moved: the needle's tremble comes from the spread of the last few
    readings, the peak tick from the highest recent reading, and the radar only sweeps while there are blips.
    A silent room shows calm instruments.
"""
import math

from . import screensaver as ss

FLUX = 5                        # the Flux lamps: five, stepping from the feature colour's partner to the feature colour
LAMPS = 10
BORDER, BORDER_FLARE = 1, 4     # pixels: a tile's border, and its border while its reading has just jumped
HATCH_STEP = 16                 # pixels between hatching lines
GAP = 8                         # pixels between tiles
MAIN_SHARE = 0.6                # of the dashboard's width the main tile takes
SWEEP_SECONDS = 4.0             # one turn of the radar sweep
SWEEP_STEPS, SWEEP_STEP_DEGREES = 4, 11.0     # the fading wedge behind the sweep line
NEEDLE_FROM, NEEDLE_SPAN = 210.0, 240.0       # degrees: where the arc starts (anticlockwise from 3 o'clock), its sweep
RADAR_MOST = 12                 # blips drawn per source, strongest first
SECTORS = ("wifi", "bt", "mesh", "gps")       # each source keeps its own quarter of the radar
PEAK_HOLD, PEAK_FALL = 2.0, 0.15              # a peak mark stays this long (s), then falls this much a second
JITTER_MOST = 1.0               # degrees: the most the needle trembles
SLOTS = 60                      # readings across a trace or a timeline: a minute at one a second
SCAN_STEP = 3                   # pixels between scanlines


# ---- colours
def heat_ramp(pal):
    """The colours a reading climbs through inside a well, quietest first: from the well's own dark up through
    the feature colour and its partner (screensaver.ramp) to a pale tip."""
    whole = ss.ramp(pal["screen"], pal["accent"], pal["accent2"], 30)
    per = 30 // 6
    pale = ss.mix(pal["accent2"], "#ffffff", 0.6)
    return whole[1:1 + 2 * per + 1] + [ss.mix(pal["accent2"], pale, i / per) for i in range(1, per + 1)]


def heat(k, ramp):
    """The colour for a reading of k (0 to 1) on a ramp."""
    if not ramp:
        return "#808080"
    k = 0.0 if k != k else max(0.0, min(1.0, k))
    return ramp[min(len(ramp) - 1, int(k * len(ramp)))]


def colours(pal, contrast=False):
    """Everything the tab is painted with, from one theme palette. The tile itself follows the theme; the well
    an instrument sits in is the palette's own dark 'screen' in every theme, so lamp colours read the same on
    light as on dark. `contrast` is high contrast: solid fills, stronger lines, no scanlines, no fades."""
    well = ss.mix(pal["screen"], "#000000", 0.5)       # the light theme's own screen is not dark enough for a red lamp
    return {"bg": pal["bg"], "panel": pal["panel"], "line": pal["line"], "text": pal["text"], "dim": pal["dim"],
            "label": pal["label"], "accent": pal["accent"], "accent2": pal["accent2"], "hot": pal["hot"],
            "well": well, "ink": "#ffffff" if contrast else ss.mix(well, "#ffffff", 0.92),
            "faint": ss.mix(well, "#ffffff", 0.8 if contrast else 0.55),
            "grid": ss.mix(well, "#ffffff", 0.6 if contrast else 0.22),
            "unlit": ss.mix(well, "#ffffff", 0.06),          # an unlit lamp: barely there, and outlined when drawn
            "ramp": heat_ramp(pal), "solid": bool(contrast)}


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


def main_layout(x, y, w, h, readout_chars=0, marked=False, pad=12):
    """Where a main tile's parts go: the head line (24), the dark well the instrument sits in, the big readout
    (64 when there is room, else 32) and the 'Really:' caption (16). `marked` leaves a line under the head for
    the REPLAY mark."""
    lines = 4 if h >= 380 else 3
    cap_y = y + h - pad - lines * 18
    inner = w - 2 * pad
    big = 64 if h >= 340 and readout_chars * 32 <= inner else 32
    read_y = cap_y - 6 - big
    top = y + pad + 32 + (20 if marked else 0)
    return {"head": (x + pad, y + pad, inner), "mark": (x + pad, y + pad + 30),
            "well": (x + pad, top, inner, max(0, read_y - 8 - top)),
            "readout": (x + pad, read_y, inner, big), "caption": (x + pad, cap_y, inner, lines)}


def mini_layout(x, y, w, h, pad=8):
    """Where a small tile's parts go: a small face of the instrument on the left, and beside it the name (24),
    the real number (32) and the short 'Really:' caption (16)."""
    face = max(40, min(140, h - 2 * pad))                # square, as large as the tile's height allows
    tx = x + pad + face + 10
    tw = max(0, x + w - pad - tx)
    return {"face": (x + pad, y + pad, face, face), "name": (tx, y + pad + 4, tw),
            "readout": (tx, y + pad, tw), "caption": (tx, y + pad + 36, tw, max(1, (h - pad - 36 - 6) // 18))}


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


def scanlines(y, h, step=SCAN_STEP):
    """The rows a scanline falls on across a well. They are drawn once into a small picture and laid over the
    well; high contrast leaves them out."""
    return list(range(y + step - 1, y + h, step)) if step > 0 else []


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


# ---- what moves, and only because a number did
def peak_step(peak, value, now, hold=PEAK_HOLD, fall=PEAK_FALL):
    """The peak mark after one more reading: (value, when). It jumps up with the reading, stays for `hold`
    seconds, then falls steadily back to the reading. `peak` is the last answer, or None."""
    if peak is None or value >= peak[0]:
        return (value, now)
    held = now - peak[1]
    if held <= hold:
        return peak
    return (max(value, peak[0] - fall * (held - hold)), now - hold)


def jitter(values, beat, most=JITTER_MOST):
    """How far the needle trembles, in degrees, this time: at most `most` either way, and only as much as the
    last few real readings were spread. Steady readings give none at all; it is never random."""
    recent = [v for v in (values or ())[-6:] if isinstance(v, (int, float))]
    if len(recent) < 2:
        return 0.0
    mean = sum(recent) / len(recent)
    spread = math.sqrt(sum((v - mean) ** 2 for v in recent) / len(recent))
    if spread < 1e-9:
        return 0.0
    return min(most, 30.0 * spread) * (1 if beat % 2 else -1)


# ---- lamps
def lamps(value, count=LAMPS):
    """How many of a row of lamps are lit for a reading of 0 to 1."""
    return ss.lit(value, 1.0, count)


def lamp_boxes(x, y, w, h, count=LAMPS, gap=4):
    """The boxes of a row of lamps, left to right."""
    each = max(2, (w - gap * (count - 1)) // count)
    return [(x + i * (each + gap), y, each, h) for i in range(count)]


def flux_lit(value):
    """How many of the five Flux lamps are lit: none at rest, all five only when the scale is full."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return min(FLUX, int(value * FLUX + 0.5))


def flux_lamps(value, peak=0.0, flared=False):
    """Each Flux lamp's state, lowest first: "on"; "white" for the top lamp when the scale is pegged, and for
    the highest lit lamp for a moment after the reading jumped (the snap); "trail" for lamps the reading has
    just fallen back from (up to the peak mark); "off"."""
    lit, held = flux_lit(value), flux_lit(max(value, peak or 0.0))
    out = []
    for i in range(FLUX):
        if i < lit:
            out.append("white" if (i == FLUX - 1 and lit == FLUX) or (flared and i == lit - 1) else "on")
        else:
            out.append("trail" if i < held else "off")
    return out


def flux_colour(i, accent, accent2):
    """A Flux lamp's own colour: the feature colour's partner at the bottom, the feature colour at the top."""
    return ss.mix(accent2, accent, i / (FLUX - 1))


def flux_text(value):
    """'3/5': the lamps as words, so the state reads without colour."""
    return f"{flux_lit(value)}/{FLUX}"


# ---- the arc needle
def needle_angle(value):
    """The needle's angle in degrees, anticlockwise from 3 o'clock: far left at 0, far right at 1."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return NEEDLE_FROM - NEEDLE_SPAN * value


def on_arc(cx, cy, radius, value, nudge=0.0):
    """The point on the arc for a reading (screen coordinates: y grows downwards); `nudge` turns it a few
    degrees more, for the tremble."""
    a = math.radians(needle_angle(value) - nudge)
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


def sweep_trail(angle, steps=SWEEP_STEPS, each=SWEEP_STEP_DEGREES):
    """The fading wedge behind the sweep line: [(start, span, strength)], degrees clockwise from the top, the
    step just behind the line first and strongest."""
    return [((angle - (i + 1) * each) % 360.0, each, round(1.0 - i / steps, 3)) for i in range(steps)]


def pie(start, span):
    """A wedge given clockwise from the top, as the (start, span) a painter's pie wants: sixteenths of a
    degree, anticlockwise from 3 o'clock."""
    return round((90.0 - start - span) * 16), round(span * 16)


def glow(angle, sweep):
    """How bright a blip is, 0.35 to 1: brightest just after the sweep has passed it, fading until it comes
    round. With the sweep at rest (None) every blip is at full."""
    if sweep is None:
        return 1.0
    return 1.0 - 0.65 * ((sweep - angle) % 360.0) / 360.0


def blips(heard, cx, cy, radius, most=RADAR_MOST):
    """The radar's blips from {source: [strength 0 to 1, ...]}: [(x, y, strength, angle, source)]. Each source has
    its own quarter; within it the blips are spread evenly, stronger ones nearer the middle. A blip's bearing
    is arbitrary and says nothing about where anything is: the radios give a strength, never a bearing or a
    range."""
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


# ---- the in and out timeline, and the traces
def timeline(pairs, x, y, w, h, full, slots=SLOTS):
    """The ARRIVALS tick timeline: [(x, y, w, h, "in" | "out")] for a minute of (newly heard, no longer heard)
    pairs, newest at the right. A tick above the middle line is newly heard, one below is no longer heard; a
    second in which neither happened has no tick at all."""
    pairs = list(pairs or ())[-slots:]
    step = max(2, w // slots)
    half = h // 2
    out = []
    for i, (came, went) in enumerate(pairs):
        bx = x + w - (len(pairs) - i) * step
        for n, way in ((came, "in"), (went, "out")):
            if n and n > 0:
                tall = max(2, min(half - 1, round(half * min(1.0, n / full))))
                out.append((bx, y + half - tall if way == "in" else y + half + 1, step - 1, tall, way))
    return out


def trace_points(values, x, y, w, h, slots=SLOTS):
    """A minute of readings (0 to 1) as the points of a line, newest at the right edge, a flat reading along
    the bottom."""
    values = list(values or ())[-slots:]
    step = w / max(1, slots - 1)
    start = x + w - step * (len(values) - 1)
    return [(round(start + i * step), round(y + h - 1 - max(0.0, min(1.0, v)) * (h - 2))) for i, v in enumerate(values)]


# ---- the first-heard log
def log_rows(ages, rows):
    """The VISITORS log: one line for each device first heard in the last minute, newest first, as (words,
    freshness 0 to 1). No device is named. With none, one calm line says so."""
    rows = max(1, rows)
    ages = sorted(a for a in ages or () if isinstance(a, (int, float)))
    if not ages:
        return [("NOTHING NEW IN THE LAST MINUTE", 0.0)]
    out = [(f"FIRST HEARD {int(a):>2} S AGO", max(0.0, 1.0 - a / 60.0)) for a in ages[:rows]]
    if len(ages) > rows:
        out[-1] = (f"AND {len(ages) - rows + 1} MORE", 0.0)
    return out


# ---- the list dial
def dial(index, count, x, w):
    """The SPIRIT BOX's dial: one tick for each word on the list, [(x, picked)], with the tick the noise landed
    on marked. `index` None marks none."""
    step = w / max(1, count)
    return [(round(x + (i + 0.5) * step), i == index) for i in range(count)]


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


# ---- the stillness ring
def dial_span(value):
    """How far round the stillness clock's ring is filled, in degrees."""
    value = 0.0 if value != value else max(0.0, min(1.0, value))
    return 360.0 * value


def ring_marks(cx, cy, radius, count=4, length=8):
    """Marks round the stillness ring, the first at the top: [(x1, y1, x2, y2)]."""
    out = []
    for i in range(count):
        a = math.radians(360.0 * i / count)
        out.append((round(cx + radius * math.sin(a)), round(cy - radius * math.cos(a)),
                    round(cx + (radius + length) * math.sin(a)), round(cy - (radius + length) * math.cos(a))))
    return out


# ---- the first screen
INTRO_BEATS = (0.2, 0.9, 1.6)       # seconds at which each of the three sentences starts to appear
INTRO_FADE = 0.4                    # each one comes up over this long, in three steps
INTRO_FLICKER = (1.0, 0.3, 1.0, 0.5, 1.0)     # the last sentence catches like a lamp: five steps of 0.12 s, then steady
INTRO_CARDS = (2.4, 3.0)            # the cards underneath come up between these


def intro_stage(elapsed, plain=False):
    """What the first screen shows `elapsed` seconds after it opened: {"hero": [0 to 1 for each of the three
    sentences], "cards": 0 to 1, "done": whether it has finished moving}. A short beat: the sentences arrive one
    at a time, the last one catching like a lamp, then the cards. `plain` (high contrast) shows everything at
    once, with no fade and no flicker."""
    if plain or elapsed >= INTRO_CARDS[1]:
        return {"hero": [1.0, 1.0, 1.0], "cards": 1.0, "done": True}
    hero = []
    for i, start in enumerate(INTRO_BEATS):
        t = elapsed - start
        if t < 0:
            hero.append(0.0)
        elif i == 2 and t < 0.12 * len(INTRO_FLICKER):
            hero.append(INTRO_FLICKER[int(t / 0.12)])
        else:
            hero.append(min(1.0, (int(t / (INTRO_FADE / 3)) + 1) / 3))
    cards = 0.0 if elapsed < INTRO_CARDS[0] else min(1.0, (int((elapsed - INTRO_CARDS[0]) / 0.2) + 1) / 3)
    return {"hero": hero, "cards": cards, "done": False}


def intro_layout(w, h, cards, cols=3, gap=8):
    """Where the first screen's parts go: the dark well with the three sentences (stacked when there is height
    for it, else on one line), a heading, a grid of cards (one for each tool) and a last line."""
    stacked = h >= 470 or w < 58 * 16 + 40
    px = 32 if w >= 23 * 16 + 40 else 24
    if stacked:
        well_h = 3 * (px + 8) + 16
        hero = [(0, 12 + i * (px + 8), w, px) for i in range(3)]
    else:
        well_h = px + 28
        third = w // 3
        hero = [(i * third, 14, third, px) for i in range(3)]
    title_y = well_h + 12
    top = title_y + 24
    rows = (cards + cols - 1) // cols
    foot_y = h - 20
    each_h = max(40, min(76, (foot_y - 6 - top - gap * (rows - 1)) // max(1, rows)))
    each_w = (w - gap * (cols - 1)) // cols
    return {"well": (0, 0, w, well_h), "hero": hero, "title": (0, title_y, w),
            "cards": [((i % cols) * (each_w + gap), top + (i // cols) * (each_h + gap), each_w, each_h)
                      for i in range(cards)],
            "foot": (0, foot_y, w)}

