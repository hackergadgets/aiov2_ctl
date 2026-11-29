"""Screensavers: something to look at when the app has been left alone.

Off until switched on in Settings > General, where the wait is chosen too. After that long with no key, button,
click or pointer movement, the chosen one covers the app's window; any of those takes it away again and is
used up doing so, so the key that wakes the app does nothing else. It only draws. No rail is switched, nothing
is started or stopped, and whatever the app was doing carries on underneath.

It covers the app's own window, not the desktop: with the app in full screen that is the whole screen.

Each one is drawn dark, in the app's pixel style and the feature colour, whatever the theme:
  mandelbrot  a slow, steady dive into the Mandelbrot set, each picture gliding into the next
  system      the processor, temperature, memory and disk as bars, with the last minutes as graphs
  stars       a starfield
  rain        falling code
  clock       the time and date, drifting so nothing stays in one place
  signals     what the radios the app is already listening to can hear, as a level meter per radio

Everything above build() is plain Python and is tested without a screen."""
import colorsys
import math
import queue
import random
import threading
import time

KINDS = (("mandelbrot", "Mandelbrot"), ("system", "System"), ("stars", "Starfield"), ("rain", "Falling code"),
         ("clock", "Clock"), ("signals", "Signals"))
MINUTES = (1, 2, 5, 10, 30)
DEFAULT_KIND, DEFAULT_MINUTES = "mandelbrot", 5
WAKE_GRACE = 0.7            # seconds after it appears in which pointer movement does not count: showing it moves things
WAKE_DISTANCE = 6           # pixels the pointer has to travel to count as someone being there


def kind_of(value):
    return value if value in dict(KINDS) else DEFAULT_KIND


def minutes_of(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MINUTES
    return value if value in MINUTES else DEFAULT_MINUTES


def due(idle_seconds, on, minutes):
    """Whether it is time: switched on, and nothing has been touched for the chosen wait."""
    return bool(on) and idle_seconds >= minutes_of(minutes) * 60


def moved_enough(start, now, since_shown):
    """Whether pointer movement means someone is there: not in the first moment, and more than a twitch."""
    if since_shown < WAKE_GRACE or start is None:
        return False
    return abs(now[0] - start[0]) + abs(now[1] - start[1]) > WAKE_DISTANCE


def mix(a, b, k):
    """A colour k of the way from a to b, both '#rrggbb'."""
    ra, rb = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * k) for x, y in zip(ra, rb))


def saturate(a, k):
    """A more (k>1) or less (k<1) saturated '#rrggbb': push each channel away from the colour's own grey."""
    r, g, b = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    grey = (r + g + b) / 3.0
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(grey + (c - grey) * k))) for c in (r, g, b))


# ---- Mandelbrot
# One endless dive: the view magnifies steadily towards a point on the edge of the set, and each picture is
# worked out one step deeper than the last, so the detail keeps resolving as it falls. There is no restart,
# nothing is drawn twice, and only the two or three pictures the view still needs are kept; the rest are dropped.
#
# Honesty about depth: ordinary double-precision floats can only tell points apart down to about 1e-13 to 1e-15
# of the starting width. Past that the picture would pixelate. Going deeper needs arbitrary-precision or
# perturbation maths, far too heavy for a background screensaver on the handheld, so it is not done. Instead, as
# the view nears that floor the dive eases into a fresh deep target on another part of the edge and cross-fades
# to it (see dive(), closer() and at_precision_floor()). It is a smooth hand-off, not the jarring restart it
# once did: the eye sees one field of detail dissolve into another at the same pace, never a jump back out.
TARGETS = ((-0.743643887037151, 0.131825904205330), (-1.25066, 0.02012), (-0.16070135, 1.0375665),
           (0.001643721971153, -0.822467633298876), (-0.7453, 0.1127))
# These edge points are validated by tests.test_screensaver (on_boundary). The real guard against the dive
# going flat blue is picture_is_flat below: if a picture turns almost all-inside or a single colour band, the
# dive hands off to the next target instead of magnifying the flatness, so a point that drifts into a bulb at
# depth no longer leaves the screen stuck on blue.
ZOOM, START_SPAN = 1.55, 3.4                        # each level is 1.55x closer; the first picture is 3.4 across
FLOOR_SPAN = 5.0e-13                                # the honest precision floor: hand off before a float pixelates
HANDOFF_LEVEL = 10.0                                # the zoom a fresh target eases in at: deep-looking, far from the floor
ITER_CAP = 1200                                     # most iterations any picture may cost, so the deep dive stays affordable
BUDGET = 0.010                                      # without numpy: seconds of working out per tick
SECONDS_PER_LEVEL = 5.0                             # how long the glide from one picture to the next, closer one takes
FADE_SECONDS = 0.7                                  # the sharper picture is faded in over the magnified one
HANDOFF_SECONDS = 1.8                               # a longer, gentler cross-fade for the hand-off to a fresh target
DUTY = 0.25                                         # with numpy: the share of one processor core the working out may use
BAILOUT = 256.0                                     # |z| squared at which a point has left: far enough out that the
                                                    # shading runs evenly from one band into the next
DENSITY = 5.0                                       # colours stepped through for each step a point takes to leave
PALETTE = 240                                       # colours in one turn of the ramp
LOG2 = math.log(2.0)


def numpy_or_none():
    """numpy if it is installed (it comes with the ops console), or None. With it the picture is worked out a
    strip at a time off the main thread and can be three times as fine; without it, it is drawn in blocks."""
    try:
        import numpy
        return numpy
    except Exception:
        return None


def smooth(cx, cy, limit):
    """How long z = z*z + c takes to leave, as a number with a fraction (so the colour changes evenly, with no
    bands), or -1.0 when it has not left after `limit` steps, which is taken to mean c is in the set."""
    x = y = 0.0
    for n in range(limit):
        xx, yy = x * x, y * y
        if xx + yy > BAILOUT:
            return max(0.0, n + 1.0 - math.log(math.log(xx + yy) / 2.0) / LOG2)
        x, y = xx - yy + cx, 2.0 * x * y + cy
    return -1.0


def view(level, target):
    """(centre x, centre y, width) of the picture at a zoom level, which may be a fraction. The dive closes on
    the target exactly as fast as the picture shrinks, so every picture lies wholly inside the one before it
    and the last one can be magnified into the next without an edge showing. It starts from the whole set."""
    span = START_SPAN / (ZOOM ** level)
    k = span / START_SPAN
    start_x, start_y = -0.6 + (target[0] + 0.6) * 0.5, target[1] * 0.5
    return target[0] + (start_x - target[0]) * k, target[1] + (start_y - target[1]) * k, span


def limit_for(level):
    """More steps the deeper it goes, or the detail would smear into the set, but never past ITER_CAP so the
    deepest pictures stay affordable on the handheld."""
    return min(ITER_CAP, 48 + 9 * int(level))


def smooth_row(y, cols, rows, cx, cy, span, limit):
    """One row of the picture: smooth() for each point across it."""
    step = span / cols
    im = cy + (y - rows / 2.0 + 0.5) * step
    left = cx - span / 2.0 + step / 2.0
    return [smooth(left + x * step, im, limit) for x in range(cols)]


def smooth_rows_np(np, y0, y1, cols, rows, cx, cy, span, limit):
    """Rows y0 up to y1 of the picture at once, with numpy: the same numbers smooth_row() gives, as an array."""
    step = span / cols
    cr = np.repeat((cx - span / 2.0 + step / 2.0 + np.arange(cols) * step)[None, :], y1 - y0, 0)
    ci = np.repeat((cy + (np.arange(y0, y1) - rows / 2.0 + 0.5) * step)[:, None], cols, 1)
    x, y = np.zeros_like(cr), np.zeros_like(cr)
    out = np.full(cr.shape, -1.0)
    live = np.ones(cr.shape, dtype=bool)
    for n in range(limit):
        xx, yy = x * x, y * y
        mag = xx + yy
        gone = live & (mag > BAILOUT)
        if gone.any():
            out[gone] = np.maximum(0.0, n + 1.0 - np.log(np.log(mag[gone]) / 2.0) / LOG2)
            live &= ~gone
            if not live.any():
                break
        y = np.where(live, 2.0 * x * y + ci, 0.0)
        x = np.where(live, xx - yy + cr, 0.0)
    return out


def work_rows(np, job, put, alive, duty=DUTY, strip=24, clock=time.monotonic, sleep=time.sleep):
    """Work a whole picture out, a strip of rows at a time, handing each to put(first row, numbers). Run on a
    thread of its own. After each strip it rests long enough that the working out takes only `duty` of a
    processor core, and it gives up as soon as alive() says no. True when the picture was finished."""
    cols, rows, (cx, cy, span), limit = job
    y = 0
    while y < rows and alive():
        y1 = min(rows, y + strip)
        began = clock()
        put(y, smooth_rows_np(np, y, y1, cols, rows, cx, cy, span, limit))
        y = y1
        if 0 < duty < 1 and y < rows and alive():
            sleep((clock() - began) * (1.0 / duty - 1.0))
    return y >= rows


def flags_still_needed(flags, pictures):
    """The stop flags worth keeping: those of `pictures` not yet finished, whose threads may still be running.
    A finished picture's thread has ended, so its flag would only make the list grow for as long as a dive runs."""
    live = [p.get("flag") for p in pictures or () if isinstance(p, dict) and not p.get("done")]
    return [f for f in flags or () if any(f is x for x in live)]


def ramp(bg, accent, accent2, steps=32):
    """The colours of the picture: the first is the set itself, the rest run from the background up through
    the feature colour and its partner to a pale tip and back down, so neighbouring bands flow into each other."""
    pale = mix(accent2, "#ffffff", 0.6)
    stops = [mix(bg, accent, 0.25), accent, accent2, pale, accent2, accent, mix(bg, accent, 0.25)]
    out = [bg]
    per = max(1, steps // (len(stops) - 1))
    for a, b in zip(stops, stops[1:]):
        out += [mix(a, b, i / per) for i in range(per)]
    return out


def hsv(hexcol):
    """(hue 0-360, saturation 0-1, value 0-1) of a '#rrggbb'."""
    r, g, b = (int(hexcol[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    return h * 360.0, s, v


def from_hsv(h, s, v):
    """A '#rrggbb' from hue (degrees, wrapped), saturation and value (both clamped to 0-1)."""
    r, g, b = colorsys.hsv_to_rgb((h % 360.0) / 360.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))


def hsv_mix(c1, c2, k):
    """A colour k of the way from c1 to c2 through HSV, taking the short way round the hue circle, so the
    bands stay vivid between stops instead of greying through the middle the way a straight RGB blend does."""
    h1, s1, v1 = hsv(c1)
    h2, s2, v2 = hsv(c2)
    dh = ((h2 - h1 + 540.0) % 360.0) - 180.0
    return from_hsv(h1 + dh * k, s1 + (s2 - s1) * k, v1 + (v2 - v1) * k)


def mandel_palette(accent, accent2, steps=PALETTE):
    """The Mandelbrot dive's own colours: a vivid, MULTI-HUE gradient anchored on the theme accent.

    The accent sets the hue the whole image sits in and is its most-used colour, so the fractal stays themed
    to the user's chosen colour. But the iteration bands sweep through analogous hues to either side of it and
    a contrasting highlight (the theme's second colour when its hue really differs, otherwise the accent's
    complement), with brightness climbing from a dark near-set shade to a pale tip and back, so the picture
    reads with real colour range and legible structure instead of one flat single-hue wash. Unlike ramp(), the
    stops are laid out in HSV and filled through hsv_mix(), which keeps every band saturated. Pure: no screen."""
    ha, sa, va = hsv(accent)
    sa = max(0.78, sa)                 # vivid even if the chosen accent is muted
    va = max(0.82, va)
    h2, s2, _v2 = hsv(accent2)
    far = min((h2 - ha) % 360.0, (ha - h2) % 360.0)
    hot = h2 if (s2 > 0.15 and far > 40.0) else ha + 170.0   # theme 2nd colour, else the accent complement
    base = from_hsv(ha, min(1.0, sa + 0.12), 0.16)           # a dark shade of the accent: the near-set band
    stops = [
        base,
        from_hsv(ha - 48.0, 0.86, 0.52),      # cooler analogous, mid-dark
        from_hsv(ha, sa, va),                 # the accent itself: dominant
        from_hsv(ha + 40.0, 0.92, 0.90),      # warmer analogous, bright
        from_hsv(hot, 0.82, 1.00),            # contrasting highlight, pale tip
        from_hsv(ha + 40.0, 0.92, 0.80),
        from_hsv(ha, sa, va),                 # accent again, so it keeps dominating the ring
        from_hsv(ha - 48.0, 0.86, 0.46),
    ]
    out = [base]
    per = max(1, steps // (len(stops) - 1))
    for a, b in zip(stops, stops[1:]):
        out += [hsv_mix(a, b, i / per) for i in range(per)]
    return out


def colour_index(count, size):
    """Which of `size` colours a point gets from smooth(): the first for the set, the rest in a ring."""
    return 0 if count < 0 else 1 + int(count * DENSITY) % (size - 1)


def colour_words(colours):
    """Each '#rrggbb' as the number a picture's memory holds for it."""
    return [0xff000000 | int(c[1:], 16) for c in colours]


def glide(level, seconds, newest):
    """The zoom `seconds` later: steady, but never more than one step past the newest finished picture, so
    what is on screen is never magnified further than that while the next one is being worked out."""
    return min(level + seconds / SECONDS_PER_LEVEL, newest + 1.0)


def window_in(picture, now, cols, rows):
    """Where the view `now` lies inside a picture worked out for the view `picture`, in that picture's own
    points: (left, top, width, height), fractions and all. Both views are (centre x, centre y, width)."""
    scale = cols / picture[2]
    w = now[2] * scale
    h = w * rows / cols
    return (now[0] - picture[0]) * scale + cols / 2.0 - w / 2.0, (now[1] - picture[1]) * scale + rows / 2.0 - h / 2.0, w, h


def placed(window, cols, rows, width, height):
    """(the part of the picture to take, where on a width x height screen to put it), each (left, top, width,
    height), for a window from window_in(). The window is cut down to what the picture actually has, and the
    place on screen is cut down to match; None when none of it is in the picture."""
    x, y, w, h = window
    if w <= 0 or h <= 0:
        return None
    x0, y0, x1, y1 = max(0.0, x), max(0.0, y), min(float(cols), x + w), min(float(rows), y + h)
    if x1 <= x0 or y1 <= y0:
        return None
    fx, fy = width / w, height / h
    return (x0, y0, x1 - x0, y1 - y0), ((x0 - x) * fx, (y0 - y) * fy, (x1 - x0) * fx, (y1 - y0) * fy)


def span_at(level):
    """How wide the picture is at a zoom level."""
    return START_SPAN / (ZOOM ** level)


def at_precision_floor(level, floor=FLOOR_SPAN):
    """Whether the view has reached the depth where a double-precision float can no longer tell neighbouring
    points apart. Past here the picture would pixelate, so the dive hands off to a fresh target rather than
    going deeper. This is the honest limit: no arbitrary-precision maths is used."""
    return span_at(level) <= floor


def picture_is_flat(inside, total, imin, imax, inside_frac=0.75):
    """Whether a finished picture is nearly featureless, so the dive has zoomed into a plain area (a bulb of
    the set, all one colour) instead of detail. True when almost every point is inside the set, or the whole
    picture is a single colour band. The dive hands off to a fresh target rather than magnifying flatness."""
    if not total:
        return False
    if imin is not None and imin == imax:
        return True
    return inside / total >= inside_frac


def steer_target(np, counts, view, cols, rows, target_pt, max_pan_frac=0.15, central=0.55):
    """Pan the dive's target towards the detail. `counts` is the finished picture's escape counts (<0 inside
    the set, >=0 out). The edge of the set - inside meeting outside - is where the detail lives. This finds the
    edge point nearest the centre of the central part of the view and nudges the target towards it, capped so
    the next picture still lies inside this one, pulling the detail back to the middle so the dive follows the
    boundary and pans rather than letting it slide into an empty corner. Returns (new target, found): found is
    False when the central view holds no edge at all, the dive's cue to hand off to a fresh target."""
    cx, cy, span = view
    inside = counts < 0
    nb = np.zeros((rows, cols), dtype=bool)
    nb[:-1, :] |= inside[:-1, :] != inside[1:, :]
    nb[1:, :] |= inside[:-1, :] != inside[1:, :]
    nb[:, :-1] |= inside[:, :-1] != inside[:, 1:]
    nb[:, 1:] |= inside[:, :-1] != inside[:, 1:]
    y0, y1 = int(rows * (1 - central) / 2), int(rows * (1 + central) / 2)
    x0, x1 = int(cols * (1 - central) / 2), int(cols * (1 + central) / 2)
    if not np.any(nb[y0:y1, x0:x1]):             # no edge in the middle: the detail has drifted out, hand off
        return target_pt, False
    ys, xs = np.nonzero(nb)                       # pan toward the centre of mass of ALL the edge, to balance the frame
    mx, my = float(xs.mean()), float(ys.mean())
    px = cx + (mx - cols / 2.0) * span / cols
    py = cy + (my - rows / 2.0) * span / cols
    dx, dy = px - target_pt[0], py - target_pt[1]
    cap = max_pan_frac * span
    d = math.hypot(dx, dy)
    if d > cap and d > 0:
        dx, dy = dx * cap / d, dy * cap / d
    return (target_pt[0] + dx, target_pt[1] + dy), True


def choose_target(index):
    """The next dive's target: the one after `index`, wrapping round. Every target is a point on the edge of
    the set, so the fresh dive has detail waiting for it straight away."""
    return (index + 1) % len(TARGETS)


def on_boundary(cx, cy, span=1.0e-3, limit=400, cols=11):
    """Whether a point sits on the edge of the set, which is where the detail never runs out: in a small
    window around it some points belong to the set and some have left it, so the boundary runs through. A
    point deep inside the set (all points stay) or well outside it (all points leave) is not on the edge."""
    half = cols // 2
    inside = outside = False
    for i in range(cols):
        for j in range(cols):
            count = smooth(cx + (i - half) * span / cols, cy + (j - half) * span / cols, limit)
            inside = inside or count < 0
            outside = outside or count >= 0
    return inside and outside


def dive_step(zoom, dt, shown_level, work_level, work_done, work_handoff):
    """The dive's next move, as plain numbers so it can be tested without a screen. Given the current zoom, the
    time since the last tick, the level of the picture on screen and of the one being worked out, and whether
    that one is finished and whether it is a hand-off to a fresh target, return (new zoom, action):
      "none"     carry on magnifying towards the next picture;
      "advance"  the next picture is ready and the zoom has reached it: show it and start the one beyond;
      "handoff"  the view is near the precision floor: cross-fade the deep view into the fresh dive and reset
                 the zoom to HANDOFF_LEVEL (a smooth hand-off, never a jump back out to the whole set)."""
    if work_done and work_handoff:
        return HANDOFF_LEVEL, "handoff"
    zoom = glide(zoom, dt, shown_level)
    if work_done and zoom >= work_level:
        return zoom, "advance"
    return zoom, "none"


def live_pictures(shown, work, fade_old):
    """The pictures still in use: the one on screen, the one being worked out one step deeper, and the one
    fading out beneath them. Everything else has left the view and is dropped, so the working set never grows
    however long the dive runs. Deduped, since one picture may hold two of these roles for a tick."""
    out = []
    for pic in (shown, work, fade_old):
        if isinstance(pic, dict) and not any(pic is seen for seen in out):
            out.append(pic)
    return out


# ---- starfield
def new_star(rng, far=False):
    return [rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(0.6, 1.0) if far else rng.uniform(0.05, 1.0)]


def star_ink(index, text, accent, accent2):
    """The colour a star shines in: most are the plain text colour, one in four the feature colour and one in
    twelve its partner, so the sky belongs to the same look as everything else."""
    if index % 12 == 6:
        return accent2
    return accent if index % 4 == 0 else text


def star_step(star, dt, rng, speed=0.22):
    """Move a star towards the viewer; one that has passed starts again far away."""
    star[2] -= speed * dt
    if star[2] <= 0.02:
        star[:] = new_star(rng, far=True)
    return star


def star_at(star, width, height):
    """(x, y, size in pixels, brightness 0 to 1) on the screen, or None when it has left it."""
    x = width / 2 + star[0] / star[2] * width / 2
    y = height / 2 + star[1] / star[2] * height / 2
    if not (0 <= x < width and 0 <= y < height):
        return None
    near = 1.0 - min(1.0, star[2])
    return int(x), int(y), 2 + int(near * 6) // 2 * 2, 0.3 + 0.7 * near


# ---- falling code
GLYPHS = "0123456789ABCDEF<>[]{}/\\|=+-*#$%&"


def new_drop(col, rows, rng, anywhere=False):
    return {"col": col, "y": rng.uniform(-rows, rows if anywhere else 0), "speed": rng.uniform(6, 18),
            "length": rng.randint(5, 18)}


def rain_step(drops, rows, dt, rng):
    """Move every drop down; one whose tail has left the bottom starts again above the top."""
    for i, d in enumerate(drops):
        d["y"] += d["speed"] * dt
        if d["y"] - d["length"] > rows:
            drops[i] = new_drop(d["col"], rows, rng)
    return drops


def drop_cells(drop, rows):
    """[(row, brightness 0 to 1)] for a drop: brightest at its head, fading up its tail."""
    head = int(drop["y"])
    return [(head - i, 1.0 - i / drop["length"]) for i in range(drop["length"]) if 0 <= head - i < rows]


# ---- clock
def drift(t, width, height, box_w, box_h):
    """Where the clock's top left corner is at time t: a slow wander that keeps the whole box on the screen and
    never rests, so no pixel is lit all the time."""
    free_w, free_h = max(0, width - box_w), max(0, height - box_h)
    return (int(free_w * (0.5 + 0.5 * math.sin(t / 37.0))), int(free_h * (0.5 + 0.5 * math.sin(t / 23.0 + 1.3))))


# ---- signals
# What the app's radios are already hearing, drawn as bars: Wi-Fi networks, Bluetooth devices, mesh nodes and
# GPS satellites. It only reads what the pages already hold; it never starts a scan, switches a rail or asks a
# radio anything, and the software radio is left out altogether. A bar's height is signal strength and nothing
# more: no distance, direction, position or movement is worked out from it.
# signal_bands() and signal_layout() are kept apart from the widget so that a later, optional "ghost hunt"
# add-on can reuse them with the same data.
SIGNAL_SOURCES = (  # key, title, the word for one and for many, the field holding the strength, its range, its unit
    ("wifi", "WI-FI", "NETWORK", "NETWORKS", "rssi", -100.0, -30.0, "dBm"),
    ("bt", "BLUETOOTH", "DEVICE", "DEVICES", "rssi", -100.0, -30.0, "dBm"),
    ("mesh", "MESH", "NODE", "NODES", "snr", -20.0, 12.0, "dB"),
    ("gps", "GPS", "SATELLITE", "SATELLITES", "ss", 0.0, 50.0, "dB-Hz"))
SIGNAL_MIN_BAR, SIGNAL_MAX_BAR, SIGNAL_GAP = 6, 48, 4   # pixels: the narrowest and widest a bar may be, and between two
SIGNAL_SEGMENT, SIGNAL_SEGMENT_GAP = 6, 2               # pixels: one block of a bar, and the gap above it
SIGNAL_WANDER = 8                   # the whole picture drifts up to twice this many pixels each way, slowly
SIGNAL_SCALE = 112                  # pixels kept at the right of each band for the two ends of its scale


def dbm_of(text):
    """The number in a table's signal text such as '-50 dBm', or None when there is none."""
    try:
        return float(str(text).split()[0])
    except (IndexError, ValueError):
        return None


def wifi_heard(survey_rows, scan_networks):
    """The Wi-Fi networks the app has heard, for signal_bands(): [{"id", "rssi"}], each network once. Two pages
    hold them: the listening survey's table (signal as text, '-50 dBm') and the ordinary scan's list
    ('signal_dbm'). The survey's reading is used when both have a network; a network without a usable reading
    is left out."""
    out, seen = [], set()
    for row in survey_rows or ():
        if isinstance(row, dict):
            key, dbm = str(row.get("bssid") or "").lower(), dbm_of(row.get("signal"))
            if key and key not in seen and dbm is not None:
                seen.add(key)
                out.append({"id": key, "rssi": dbm})
    for net in scan_networks or ():
        if isinstance(net, dict):
            key, dbm = str(net.get("bssid") or "").lower(), net.get("signal_dbm")
            if key and key not in seen and isinstance(dbm, (int, float)) and not isinstance(dbm, bool):
                seen.add(key)
                out.append({"id": key, "rssi": dbm})
    return out


def strength(value, lo, hi):
    """A reading from lo to hi as 0 to 1, clamped at both ends; None when it is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or hi <= lo:
        return None
    return max(0.0, min(1.0, (float(value) - lo) / (hi - lo)))


def signal_bands(sources):
    """The bands to draw from plain data: `sources` maps 'wifi', 'bt', 'mesh' and 'gps' to lists of dicts, each
    with its strength under 'rssi' (dBm), 'snr' (dB) or 'ss' (dB-Hz), and optionally an 'id'. Anything else,
    including the SDR, is ignored. All four bands are always returned, in a fixed order, so each keeps its place:
    [{"key", "title", "caption", "state", "bars", "lo", "hi", "unit"}]. The state is "heard" with at least one
    usable reading, "nothing" when the source is there but has nothing usable, and "off" when it is not there at
    all (None or missing). The bars are strongest first (ties by id), as 0 to 1."""
    out = []
    sources = sources if isinstance(sources, dict) else {}
    for key, title, one, many, field, lo, hi, unit in SIGNAL_SOURCES:
        items = sources.get(key)
        found = []
        for item in items or ():
            if isinstance(item, dict):
                k = strength(item.get(field), lo, hi)
                if k is not None:
                    found.append((-k, str(item.get("id", "")), k))
        found.sort()
        state = "heard" if found else ("off" if items is None else "nothing")
        caption = f"{title}  {len(found)} {one if len(found) == 1 else many}" if found else title
        out.append({"key": key, "title": title, "caption": caption, "state": state,
                    "bars": [k for _, _, k in found], "lo": lo, "hi": hi, "unit": unit})
    return out


def nothing_heard(bands):
    """Whether not one of the bands has a bar to draw."""
    return not any(b.get("bars") for b in bands or ())


def scale_text(lo, hi, unit):
    """(the label for the bottom of a band's scale, the label for its top), in the band's own unit."""
    return f"{lo:g}", f"{hi:g} {unit}"


def fit_bars(count, room, least=SIGNAL_MIN_BAR, most=SIGNAL_MAX_BAR, gap=SIGNAL_GAP):
    """(how many bars are shown, how wide each is) for `count` bars across `room` pixels: as wide as fits with a
    gap between, from `least` to `most`; when more than fit at `least`, only as many as fit (the strongest)."""
    if count <= 0 or room < least:
        return 0, 0
    shown = min(count, (room + gap) // (least + gap))
    return shown, max(least, min(most, (room + gap) // shown - gap))


def segments_lit(k, total):
    """How many of a bar's `total` blocks are lit for a strength k from 0 to 1: at least one, so every thing
    heard shows."""
    return max(1, min(total, int(round(k * total))))


def segment_colour(i, total, k, bg, low, high):
    """The colour of block i (0 at the bottom) of a bar `total` blocks tall at strength k: from `low` at the
    bottom of the scale to `high` at its top, and dimmer, nearer the background, the weaker the bar."""
    ink = mix(low, high, i / (total - 1) if total > 1 else 1.0)
    return mix(bg, ink, 0.45 + 0.55 * max(0.0, min(1.0, k)))


def signal_layout(bands, width, height, t, margin=36, caption=34):
    """Where everything goes on a width x height screen at time t, from signal_bands(). The bands stack down the
    screen, always in the same places, and the whole picture drifts a few pixels on a slow cycle so nothing stays
    lit in one spot; the bars themselves keep their order. Returns {} on a screen too small, otherwise
    {"offset": (dx, dy), "message": (x, y, w, text) or None, "bands": [...]} where each band is
    {"key", "dim", "caption": (x, y, text), "note": (x, y, text) or None, "baseline": (x, y, w, h),
     "scale": ((x, y, w, top text), (x, y, w, bottom text)), "segments": blocks in a full bar,
     "bars": [(x, baseline y, w, blocks lit, strength)]}.
    Texts at (x, y, w, ...) are right-aligned (the scale) or centred (the message) in w."""
    wander = SIGNAL_WANDER
    inner_w, inner_h = width - 2 * margin - 2 * wander, height - 2 * margin - 2 * wander
    room_w = inner_w - SIGNAL_SCALE
    if not bands or room_w < SIGNAL_MIN_BAR or inner_h < len(bands) * (caption + 30):
        return {}
    dx, dy = drift(t, width, height, width - 2 * wander, height - 2 * wander)
    left, top0 = margin + dx, margin + dy
    tall = inner_h // len(bands)
    pitch = SIGNAL_SEGMENT + SIGNAL_SEGMENT_GAP
    total = max(1, (tall - caption - 14) // pitch)
    idle = nothing_heard(bands)
    out = []
    for i, band in enumerate(bands):
        top = top0 + i * tall
        base = top + caption + total * pitch                # the bars stand on this line
        shown, bw = fit_bars(len(band["bars"]), room_w)
        text = band["caption"]
        if shown < len(band["bars"]):
            text += f", STRONGEST {shown} SHOWN"
        note = None
        if band["state"] != "heard" and not idle:
            note = (left, top + caption + (total * pitch) // 2 - 8,
                    "NOT LISTENING" if band["state"] == "off" else "NOTHING HEARD")
        bottom, top_text = scale_text(band["lo"], band["hi"], band["unit"])
        out.append({"key": band["key"], "dim": band["state"] != "heard", "caption": (left, top, text), "note": note,
                    "baseline": (left, base + 2, inner_w, 2),
                    "scale": ((left + room_w, top + caption, SIGNAL_SCALE, top_text),
                              (left + room_w, base - 18, SIGNAL_SCALE, bottom)),
                    "segments": total,
                    "bars": [(left + j * (bw + SIGNAL_GAP), base, bw, segments_lit(k, total), k)
                             for j, k in enumerate(band["bars"][:shown])]})
    message = None
    if idle:                                                # in the empty room of the band just above the middle
        mid = out[(len(out) - 1) // 2]
        message = (left, mid["caption"][1] + caption + (total * pitch) // 2 - 12, inner_w, "NOTHING BEING RECEIVED")
    return {"offset": (dx, dy), "message": message, "bands": out}


def read_heard(win):
    """What the app's pages already hold, as plain lists for signal_bands(). Read only: the same tables the
    Everything page reads, and nothing is asked of any radio. A source whose page or engine is not there at all
    is None, so it can be shown as not listening rather than as having heard nothing. The Signals screensaver and
    the optional Ghost hunt tab both read through this; the software radio is never read."""
    out = {}
    try:
        panel = getattr(win, "wifi_panel", None)
        out["wifi"] = None if panel is None else wifi_heard(
            getattr(getattr(panel, "survey", None), "ap_list", None),
            (getattr(panel, "scan_data", None) or {}).get("networks"))
    except Exception:
        pass
    try:
        page = (getattr(win, "pages", None) or {}).get("Bluetooth")
        snap = getattr(page, "last_snap", None) or {}
        out["bt"] = None if page is None else [{"id": d.get("addr"), "rssi": d.get("rssi")}
                                               for d in snap.get("devices") or ()]
    except Exception:
        pass
    try:
        engine = getattr(getattr(win, "mesh_hub", None), "engine", None)
        nodes = (engine.snapshot().get("node_info") or {}) if engine is not None else {}
        out["mesh"] = None if engine is None else [{"id": n, "snr": info.get("snr")}
                                                   for n, info in nodes.items() if isinstance(info, dict)]
    except Exception:
        pass
    try:
        gps = getattr(win, "gps_widget", None)
        sats = getattr(getattr(gps, "sky", None), "sats", None) or ()
        out["gps"] = None if gps is None else [{"id": s.get("PRN"), "ss": s.get("ss")}
                                               for s in sats if isinstance(s, dict)]
    except Exception:
        pass
    return out


# ---- system
HISTORY = 180               # readings kept for the graphs: three minutes at one a second


def push(history, value, keep=HISTORY):
    """Add a reading to a graph's history, dropping the oldest past `keep`. A missing reading repeats the last."""
    if value is None:
        value = history[-1] if history else 0.0
    history.append(float(value))
    del history[:-keep]
    return history


def graph_points(values, lo, hi, width, height):
    """[(x, y)] for a graph of `values` in a box, newest at the right edge, y measured down from the top."""
    if not values or hi <= lo:
        return []
    step = width / max(1, HISTORY - 1)
    start = width - step * (len(values) - 1)
    return [(round(start + i * step), round(height - (min(hi, max(lo, v)) - lo) / (hi - lo) * height))
            for i, v in enumerate(values)]


def lit(value, total, segments):
    """How many of a bar's segments are lit."""
    if value is None or total <= 0:
        return 0
    return max(0, min(segments, round(value / total * segments)))


def build(win):
    """The widget that covers the window. Qt is imported here."""
    from PyQt6.QtCore import QPoint, QRect, QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QCursor, QImage, QPainter, QPen
    from PyQt6.QtWidgets import QWidget
    from . import pixel, statusbar, style

    np = numpy_or_none()
    BLOCK = 2 if np is not None else 6                      # screen pixels to each point of the Mandelbrot picture

    class Saver(QWidget):
        def __init__(self):
            super().__init__(win)
            self.hide()
            self.setMouseTracking(True)
            self.setCursor(Qt.CursorShape.BlankCursor)
            # It paints every pixel itself. Saying so stops Qt drawing the whole app underneath on every frame,
            # which was most of the cost: a screensaver should leave the processor nearly idle.
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
            self.setAutoFillBackground(False)
            self.kind, self.shown_at, self.pointer = DEFAULT_KIND, 0.0, None
            self.rng = random.Random()
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self.state = {}

        # ---- showing and hiding
        def start(self, kind):
            self.kind = kind_of(kind)
            self.pal = pixel.palette("dark")                # dark whatever the theme; high contrast when that is on
            self.setGeometry(win.rect())
            self.shown_at, self.pointer = time.monotonic(), None
            self.last = time.monotonic()
            self.reset()
            self.show()
            self.raise_()
            self.timer.start({"mandelbrot": 50, "stars": 66, "rain": 100, "signals": 500}.get(self.kind, 1000))

        def stop(self):
            self.timer.stop()
            self.hide()
            self.give_up()
            self.state = {}

        def give_up(self):
            """Tell any picture still being worked out on its own thread to stop."""
            for flag in self.state.get("flags", ()):
                flag.set()

        def mouseMoveEvent(self, event):
            now = (event.position().x(), event.position().y())
            if self.pointer is None:
                self.pointer = now
            if moved_enough(self.pointer, now, time.monotonic() - self.shown_at):
                win.saver_stop()

        def resizeEvent(self, event):
            if self.isVisible():
                self.reset()

        # ---- each one's state
        def reset(self):
            w, h = max(1, self.width()), max(1, self.height())
            self.give_up()
            s = self.state = {}
            if self.kind == "mandelbrot":
                s["cols"], s["rows"] = max(8, w // BLOCK), max(8, h // BLOCK)
                _tok = style.TOKENS.get("dark", {})     # the fractal's colours come from the user's theme accent, made vivid
                _accent = saturate(_tok.get("accent", self.pal["accent"]), 1.45)
                _accent2 = saturate(_tok.get("accent2", self.pal["accent2"]), 1.45)
                s["colours"] = colour_words(mandel_palette(_accent, _accent2, PALETTE))   # vivid, multi-hue, anchored on the accent
                if np is not None:
                    s["lut"] = np.array(s["colours"], dtype=np.uint32)
                s["flags"] = []
                s["target"], s["zoom"] = self.rng.randrange(len(TARGETS)), 0.0
                s["target_pt"] = tuple(TARGETS[s["target"]])   # the point this dive zooms toward (fixed; a fresh one each hand-off)
                s["shown"], s["fade"] = None, None
                s["look"] = view(0.0, s["target_pt"])
                s["work"] = self.new_picture(0)      # the first dive starts from the whole set; hand-offs start deeper
            elif self.kind == "stars":
                s["stars"] = [new_star(self.rng) for _ in range(240)]
            elif self.kind == "rain":
                s["cell"] = 16
                s["rows"] = h // s["cell"] + 1
                s["drops"] = [new_drop(c, s["rows"], self.rng, anywhere=True) for c in range(0, w // s["cell"] + 1)
                              if c % 3 != 2]
                s["glyphs"] = {}
            elif self.kind == "system":
                s["cpu"], s["temp"], s["sample"], s["stats"] = [], [], None, {}
                self.read_system()
            elif self.kind == "signals":
                s["bands"] = signal_bands(self.heard())

        def heard(self):
            return read_heard(win)

        def read_system(self):
            s = self.state
            stats = statusbar.read_stats(s.get("sample"))
            s["sample"], s["stats"] = stats["sample"], stats
            push(s["cpu"], stats.get("cpu"))
            push(s["temp"], stats.get("temp"))

        # ---- the Mandelbrot dive
        # One picture is on screen and is magnified, steadily, towards the target. Meanwhile the next picture,
        # one step closer, is worked out; when the zoom reaches it, it is faded in over the magnified one, which
        # it matches point for point but is sharper than. So the dive never stops and never jumps.
        def new_picture(self, level):
            s = self.state
            cols, rows = s["cols"], s["rows"]
            pic = {"level": level, "view": view(level, s["target_pt"]), "y": 0, "done": False,
                   "inside": 0, "total": 0, "imin": None, "imax": None}
            if np is not None:
                pic["points"] = np.full((rows, cols), s["colours"][0], dtype=np.uint32)
                pic["counts"] = np.zeros((rows, cols), dtype=np.float32)
                pic["image"] = QImage(pic["points"].data, cols, rows, cols * 4, QImage.Format.Format_RGB32)
                pic["strips"], flag = queue.Queue(), threading.Event()
                pic["flag"] = flag
                s["flags"] = flags_still_needed(s["flags"], (s.get("work"), s.get("shown"))) + [flag]
                threading.Thread(target=work_rows, daemon=True,
                                 args=(np, (cols, rows, pic["view"], limit_for(level)),
                                       lambda y, numbers, strips=pic["strips"]: strips.put((y, numbers)),
                                       lambda flag=flag: not flag.is_set())).start()
            else:
                pic["image"] = QImage(cols, rows, QImage.Format.Format_RGB32)
                pic["image"].fill(QColor(self.pal["bg"]))
            return pic

        def fill(self, pic):
            """Put what has been worked out since last time into the picture."""
            s = self.state
            cols, rows, size = s["cols"], s["rows"], len(s["colours"])
            if np is not None:
                while True:
                    try:
                        y, numbers = pic["strips"].get_nowait()
                    except queue.Empty:
                        break
                    index = np.where(numbers < 0, 0, 1 + (numbers * DENSITY).astype(np.int64) % (size - 1))
                    pic["points"][y:y + len(numbers)] = s["lut"][index]
                    pic["y"] = y + len(numbers)
                    pic["inside"] += int((numbers < 0).sum())
                    pic["total"] += int(numbers.size)
                    lo, hi = int(index.min()), int(index.max())
                    pic["imin"] = lo if pic["imin"] is None else min(pic["imin"], lo)
                    pic["imax"] = hi if pic["imax"] is None else max(pic["imax"], hi)
                    if "counts" in pic:
                        pic["counts"][y:y + len(numbers)] = numbers
            else:
                cx, cy, span = pic["view"]
                limit, until = limit_for(pic["level"]), time.monotonic() + BUDGET
                while pic["y"] < rows and time.monotonic() < until:
                    for x, n in enumerate(smooth_row(pic["y"], cols, rows, cx, cy, span, limit)):
                        pic["image"].setPixel(x, pic["y"], s["colours"][colour_index(n, size)])
                    pic["y"] += 1
            pic["done"] = pic["y"] >= rows

        def closer(self, pic):
            """The picture one step deeper than `pic`, worked out on its own thread. When `pic` has reached the
            precision floor there is no honest 'deeper', so instead a fresh target on another part of the edge is
            chosen and its first, deep-looking picture is made; dive() cross-fades to it. Never None: the dive
            never ends and never jumps back out."""
            s = self.state
            if at_precision_floor(pic["level"]) or picture_is_flat(
                    pic.get("inside", 0), pic.get("total", 0), pic.get("imin"), pic.get("imax")):
                s["target"] = choose_target(s["target"])
                s["target_pt"] = tuple(TARGETS[s["target"]])
                nxt = self.new_picture(HANDOFF_LEVEL)
                nxt["handoff"] = True
                return nxt
            return self.new_picture(pic["level"] + 1)

        def dive(self, now, dt):
            # The zoom and the advance/hand-off decision are in dive_step(), tested on its own; here we only make
            # the pictures and keep no more of them than the view still needs (see live_pictures()).
            s = self.state
            work, shown = s["work"], s["shown"]
            if work is not None and not work["done"]:
                self.fill(work)
            if shown is None:                               # the very first picture is shown as it is worked out
                if work["done"]:
                    s["shown"], s["work"] = work, self.closer(work)
                return
            s["zoom"], action = dive_step(s["zoom"], dt, shown["level"], work["level"],
                                          work["done"], bool(work.get("handoff")))
            if action == "handoff":                         # near the floor: dissolve the deep view into a fresh dive
                s["fade"] = (shown, s["look"], now, HANDOFF_SECONDS)
                s["shown"], s["work"] = work, self.closer(work)
            elif action == "advance":                       # the sharper picture is ready: fade it over the magnified one
                s["fade"] = (shown, None, now, FADE_SECONDS)
                s["shown"], s["work"] = work, self.closer(work)
            s["look"] = view(s["zoom"], s["target_pt"])

        def picture(self, p, pic, look):
            s = self.state
            where = placed(window_in(pic["view"], look, s["cols"], s["rows"]), s["cols"], s["rows"],
                           self.width(), self.height())
            if where:
                p.drawImage(QRectF(*where[1]), pic["image"], QRectF(*where[0]))

        def tick(self):
            now = time.monotonic()
            dt, self.last = min(0.25, now - self.last), now
            s = self.state
            if self.kind == "mandelbrot":
                self.dive(now, dt)
            elif self.kind == "stars":
                for star in s["stars"]:
                    star_step(star, dt, self.rng)
            elif self.kind == "rain":
                rain_step(s["drops"], s["rows"], dt, self.rng)
            elif self.kind == "system":
                self.read_system()
            elif self.kind == "signals":
                s["bands"] = signal_bands(self.heard())
            self.update()

        # ---- drawing
        def words(self, p, x, y, text, px, colour, align="left", width=0):
            p.setFont(style.pixel_font(px))
            p.setPen(QColor(colour))
            w = p.fontMetrics().horizontalAdvance(text)
            if align == "right":
                x = x + width - w
            elif align == "centre":
                x = x + (width - w) // 2
            p.drawText(QPoint(int(x), int(y + px - max(2, px // 8))), text)
            return w

        def bar(self, p, x, y, w, h, on, segments, colour):
            gap = 4
            sw = (w - gap * (segments - 1)) / segments
            for i in range(segments):
                p.fillRect(QRect(int(x + i * (sw + gap)), y, max(2, int(sw)), h),
                           QColor(colour if i < on else self.pal["off"]))

        def paintEvent(self, _event):
            p = QPainter(self)
            pal, s = self.pal, self.state
            w, h = self.width(), self.height()
            p.fillRect(self.rect(), QColor(pal["bg"]))
            if self.kind == "mandelbrot" and "look" in s:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                shown, look = s["shown"], s["look"]
                if shown is None:
                    p.drawImage(self.rect(), s["work"]["image"])
                else:
                    # Draw the current picture first. With a fixed-target dive the view always lies inside it,
                    # so this fills the whole screen - never a bare (background) edge. The outgoing picture then
                    # cross-dissolves out on top of it, so every frame stays fully covered.
                    self.picture(p, shown, look)
                    if s["fade"]:
                        old, where, began, dur = s["fade"]
                        part = (time.monotonic() - began) / dur
                        if part >= 1.0:
                            s["fade"] = None
                        else:
                            p.setOpacity(1.0 - part)
                            self.picture(p, old, where or look)
                            p.setOpacity(1.0)
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                self.words(p, 16, h - 34, f"MANDELBROT  x{ZOOM ** s['zoom']:,.0f}", 16, pal["dim"])
            elif self.kind == "stars":
                for i, star in enumerate(s.get("stars", ())):
                    at = star_at(star, w, h)
                    if at:
                        x, y, size, bright = at
                        ink = star_ink(i, pal["text"], pal["accent"], pal["accent2"])
                        p.fillRect(x, y, size, size, QColor(mix(pal["bg"], ink, bright)))
            elif self.kind == "rain":
                cell = s["cell"]
                p.setFont(style.pixel_font(16))
                for d in s.get("drops", ()):
                    for r, bright in drop_cells(d, s["rows"]):
                        key = (d["col"], r)
                        if key not in s["glyphs"] or self.rng.random() < 0.02:
                            s["glyphs"][key] = self.rng.choice(GLYPHS)
                        colour = pal["text"] if bright > 0.93 else mix(pal["bg"], pal["accent"], 0.15 + 0.85 * bright)
                        p.setPen(QColor(colour))
                        p.drawText(QPoint(d["col"] * cell, r * cell + 14), s["glyphs"][key])
                if len(s["glyphs"]) > 6000:
                    s["glyphs"].clear()
            elif self.kind == "clock":
                now = time.localtime()
                box_w, box_h = 640, 250
                x, y = drift(time.monotonic(), w, h, box_w, box_h)
                p.save()                                    # the largest pixel font, doubled: still sharp
                p.translate(x, y)
                p.scale(2, 2)
                self.words(p, 0, 0, time.strftime("%H:%M", now), 64, pal["text"], "centre", box_w // 2)
                p.restore()
                self.words(p, x, y + 144, time.strftime("%S", now), 32, pal["accent"], "centre", box_w)
                self.words(p, x, y + 198, time.strftime("%a %d %b %Y", now).upper(), 24, pal["label"], "centre", box_w)
            elif self.kind == "system":
                self.paint_system(p, w, h)
            elif self.kind == "signals":
                self.paint_signals(p, w, h)
            p.end()

        def paint_signals(self, p, w, h):
            pal, s = self.pal, self.state
            layout = signal_layout(s.get("bands") or [], w, h, time.monotonic())
            if not layout:
                return
            inks = s.setdefault("inks", {})
            if len(inks) > 4000:
                inks.clear()
            pitch = SIGNAL_SEGMENT + SIGNAL_SEGMENT_GAP
            for band in layout["bands"]:
                dim = band["dim"]
                x, y, text = band["caption"]
                self.words(p, x, y, text, 24, mix(pal["bg"], pal["dim"], 0.6) if dim else pal["label"])
                if band["note"]:
                    x, y, text = band["note"]
                    self.words(p, x, y, text, 16, pal["dim"])
                p.fillRect(*band["baseline"], QColor(pal["off"] if dim else pal["line"]))
                for x, y, sw, text in band["scale"]:
                    self.words(p, x, y, text, 16, pal["off"] if dim else pal["dim"], "right", sw)
                total = band["segments"]
                for x, base, bw, on, k in band["bars"]:
                    for i in range(on):
                        ink = inks.get((i, total, k))
                        if ink is None:
                            ink = inks[(i, total, k)] = QColor(segment_colour(i, total, k, pal["bg"], pal["accent2"],
                                                                              pal["accent"]))
                        p.fillRect(x, base - (i + 1) * pitch + SIGNAL_SEGMENT_GAP, bw, SIGNAL_SEGMENT, ink)
            if layout["message"]:
                x, y, mw, text = layout["message"]
                self.words(p, x, y, text, 24, pal["dim"], "centre", mw)

        def paint_system(self, p, w, h):
            pal, s = self.pal, self.state
            stats = s.get("stats") or {}
            margin = 36
            self.words(p, margin, 24, "SYSTEM", 32, pal["accent"])
            self.words(p, margin, 30, time.strftime("%H:%M:%S"), 24, pal["dim"], "right", w - 2 * margin)
            mem = stats.get("mem")
            rows = (("CPU", stats.get("cpu"), 100, "%", pal["good"]),
                    ("TEMP", stats.get("temp"), 90, "C", pal["data"]),
                    ("RAM", mem[2] if mem else None, 100, "%", pal["warn"]),
                    ("DISK", stats.get("disk"), 100, "%", pal["label"]))
            y = 84
            for name, value, total, unit, colour in rows:
                self.words(p, margin, y, name, 24, pal["label"])
                self.words(p, margin + 110, y, "--" if value is None else f"{value:.0f}{unit}", 24, pal["text"])
                self.bar(p, margin + 210, y + 2, w - 2 * margin - 210, 22, lit(value, total, 40), 40, colour)
                y += 42
            top = y + 14
            gh = max(60, (h - top - 84) // 2 - 22)
            for title, values, lo, hi, colour in (("PROCESSOR, THE LAST THREE MINUTES", s.get("cpu", []), 0, 100, pal["good"]),
                                                  ("TEMPERATURE", s.get("temp", []), 20, 90, pal["data"])):
                self.words(p, margin, top, title, 16, pal["dim"])
                box = QRect(margin, top + 22, w - 2 * margin, gh)
                p.setPen(QPen(QColor(pal["line"]), 2))
                p.drawRect(box)
                pts = graph_points(values, lo, hi, box.width() - 4, box.height() - 4)
                p.setPen(QPen(QColor(colour), 2))
                for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                    p.drawLine(box.x() + 2 + x0, box.y() + 2 + y0, box.x() + 2 + x1, box.y() + 2 + y0)
                    p.drawLine(box.x() + 2 + x1, box.y() + 2 + y0, box.x() + 2 + x1, box.y() + 2 + y1)
                top += gh + 44
            power = (getattr(win, "snap", None) or {}).get("power") or {}
            foot = []
            if stats.get("load") is not None:
                foot.append(f"LOAD {stats['load']:.2f}")
            if stats.get("uptime") is not None:
                foot.append("UP " + statusbar.uptime_text(stats["uptime"]).upper())
            if power.get("capacity") is not None:
                foot.append(f"BATTERY {power['capacity']}%")
            self.words(p, margin, h - 44, "   ".join(foot), 24, pal["dim"])

    return Saver()
