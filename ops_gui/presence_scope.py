# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""The geometry of the Radar page's presence scope: a radar-style dial of what is near the kit.

This is the placement maths from Stephen Paul's scope.cpp in Spectral, lifted out of the painter so it can be
tested without a screen. The painter decides colours, glow and pulse; this module decides only WHERE each thing
sits, so both the PyQt scope and the tests agree on one set of coordinates.

What the scope shows and how it is placed, carried over from Spectral unchanged in spirit:
  - distance is a LOG scale, not linear: radius(m) = log10(1 + m) / log10(61), so the near metre is given as much
    of the dial as the next twenty nine. One metre, three, ten and thirty are the labelled rings. Anything from
    sixty metres out sits on the rim.
  - bearing means NOTHING. A receive chain measuring signal strength has no direction, so each mark is given a
    fixed angle from a hash of its identifier (angle_of). That keeps a tag in the same place on the dial from one
    second to the next without ever claiming to know which way it lies. Spectral's hash is reproduced exactly, so
    a mark lands where it did on his kit.
  - the centre is the kit itself, a place rather than a gap.

Everything here is pure arithmetic, no Qt and no IO. It transmits nothing: the Radar page only listens, and the
one thing it can emit (a tracker beep over Bluetooth) is gated elsewhere and never touches this file.
"""
import math

TAU = 2 * math.pi

# The labelled distance rings, in metres (scope.cpp: {1, 3, 10, 30}).
RING_METRES = (1, 3, 10, 30)

# The log scale's far point. radius(60) == 1, so sixty metres and beyond sit on the rim. log10(1 + 60) == log10(61).
FAR_METRES = 60.0
_LOG_FAR = math.log10(1 + FAR_METRES)

# Mark radii in scope.cpp, as multiples of k (the dial's size over 740). A found tracker is the big one with its
# halo ring; a plain Bluetooth or Wi-Fi device is the small dot; a Monitor Wi-Fi device is drawn as a ring.
DOT_K = {"find-my": 13.0, "wifi": 8.0, "ble": 8.0, "wifi-dev": 7.0}
DEFAULT_DOT_K = 8.0
TAG_HALO_K = 21.0                 # the ring drawn round a found tracker
HASH_SLOTS = 3600                 # the hash is taken modulo this many tenths of a degree


def radius(metres):
    """The fraction of the dial's radius a distance sits at, 0 at the centre and 1 on the rim.

    A log scale (scope.cpp Scope::radius): min(1, log10(1 + m) / log10(61)). Negative or zero metres sit at the
    centre; sixty metres and beyond sit on the rim.
    """
    try:
        m = float(metres)
    except (TypeError, ValueError):
        return 0.0
    if not m > 0:                 # also catches NaN, which is not greater than zero
        return 0.0
    return min(1.0, math.log10(1 + m) / _LOG_FAR)


def angle_of(identifier):
    """The fixed bearing a mark is given, in radians from 0 to TAU.

    Spectral's own hash (scope.cpp Scope::angleOf), reproduced to the bit so a mark lands where it did there:
    h = h * 31 + codepoint over each character, kept to 32 bits, then (h mod 3600) / 3600 of a full turn. The
    angle carries NO directional meaning; it only keeps a mark in one place on the dial.
    """
    h = 0
    for ch in str(identifier):
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return (h % HASH_SLOTS) / float(HASH_SLOTS) * TAU


def layout(width, height):
    """The dial's placement in a widget of this size, as a dict.

    Mirrors the head of scope.cpp Scope::paint: the dial is the largest square that fits, centred in the widget.
      W   the square side (min of width and height)
      k   the scale factor, W / 740, that every pixel measurement in scope.cpp is multiplied by
      R   the radius the distance rings are drawn against (W / 2 - 14 k)
      RB  the glass edge just outside the rings (R + 10 k)
      cx, cy  the centre of the dial, which marks are placed relative to
    """
    w, h = float(width), float(height)
    big = min(w, h)
    k = big / 740.0
    R = big / 2 - 14 * k
    return {"W": big, "k": k, "R": max(0.0, R), "RB": max(0.0, R) + 10 * k, "cx": w / 2.0, "cy": h / 2.0}


def place(identifier, metres, R, cx=0.0, cy=0.0):
    """Where one mark sits, as (x, y), given the dial radius R and its centre.

    The angle is fixed by the identifier, the distance from the centre is the log radius times R. Returned in the
    same screen coordinates scope.cpp paints in: x to the right, y downward, so a mark at angle 0 lies due right.
    """
    a = angle_of(identifier)
    r = radius(metres) * float(R)
    return (cx + math.cos(a) * r, cy + math.sin(a) * r)


def dot_radius(kind, k):
    """The drawn radius of a mark of this kind, in pixels, from scope.cpp's per kind sizes times k."""
    return DOT_K.get(str(kind), DEFAULT_DOT_K) * float(k)


def ring_radii(R):
    """[(metres, radius_px)] for the labelled distance rings, nearest first."""
    return [(m, radius(m) * float(R)) for m in RING_METRES]


def bearing_ticks(RB, k):
    """The bearing ticks round the rim, as [{'a', 'r0', 'r1', 'major'}] where 'a' is the tick's angle in radians,
    one every fifteen degrees.

    From scope.cpp: a tick runs inward from r1 = RB - 10 k; it is the long one (17 k) on the quarters (every
    ninety degrees) and the short one (8 k) elsewhere. 'major' marks the quarter ticks, which the painter draws
    brighter and thicker.
    """
    out = []
    r1 = float(RB) - 10 * k
    for deg in range(0, 360, 15):
        major = deg % 90 == 0
        r0 = r1 - (17 if major else 8) * float(k)
        out.append({"a": deg * TAU / 360.0, "r0": r0, "r1": r1, "major": major})
    return out


def crosshair(R, cx=0.0, cy=0.0):
    """The two faint axes across the dial, as [((x0, y0), (x1, y1)), ...]: horizontal then vertical."""
    R = float(R)
    return [((cx - R, cy), (cx + R, cy)), ((cx, cy - R), (cx, cy + R))]


def motion_rings(phase0, R, count=3):
    """The expanding rings drawn while something is moving, as [(radius_px, fade)].

    From scope.cpp's motion block: `count` rings share the cycle, each at phase ph = (phase0 + j / count) mod 1,
    carried outward to ph * R * 0.85 and fading as (1 - ph). phase0 runs 0 to 1 over the 1.6 s cycle
    (fmod(t, 1.6) / 1.6). The painter adds the small fixed inner offset (12 k) and the colour; this is the
    travelling part.
    """
    R = float(R)
    out = []
    for j in range(max(1, int(count))):
        ph = math.fmod(float(phase0) + j / float(count), 1.0)
        out.append((ph * R * 0.85, 1.0 - ph))
    return out


# ---------------------------------------------------------------- bands, method colours and the sweep (issue 508)

# Distance is only a guess from signal strength, so the scope names a BAND, never a figure in metres. The bands
# fall on Spectral's labelled rings: up to three metres is near, up to ten is mid, everything further is far.
BANDS = (("near", 3.0), ("mid", 10.0), ("far", float("inf")))

# One colour per receive method, from the Okabe and Ito palette, which stays distinct under the common forms of
# colour blindness. Spectral used blue, magenta and red (scope.cpp methodColour); red against magenta is a pair a
# red-green colour blind eye can lose, so the hues are swapped for these while keeping his one colour per method.
METHOD_COLOURS = {
    "wifi": "#0072B2",            # blue
    "ble": "#E69F00",             # orange
    "other": "#009E73",           # bluish green, for anything heard another way
}
OKABE_ITO = ("#000000", "#E69F00", "#56B4E9", "#009E73", "#F0E442", "#0072B2", "#D55E00", "#CC79A7")

SWEEP_STEP_MS = 125               # eight steps a second (scope.cpp Sweep)
SWEEP_RAD_PER_S = 2.7             # how fast the beam turns
SWEEP_WEDGE = 0.9                 # how wide the trailing wedge is, in radians


def band_of(metres):
    """'near', 'mid' or 'far' for a guessed distance. Bad or missing input is 'far', the least alarming answer."""
    try:
        m = float(metres)
    except (TypeError, ValueError):
        return "far"
    if m != m:                    # NaN
        return "far"
    for name, edge in BANDS:
        if m <= edge:
            return name
    return "far"


def band_radii(R):
    """[(name, inner_px, outer_px)] for the three bands, so the painter can label each by name, not metres."""
    out, inner = [], 0.0
    for name, edge in BANDS:
        outer = float(R) if edge == float("inf") else radius(edge) * float(R)
        out.append((name, inner, outer))
        inner = outer
    return out


def method_colour(kind):
    """The colour-blind safe hex colour for a receive method: 'wifi', 'ble', or 'other' for anything else
    (a Monitor Wi-Fi device counts as Wi-Fi)."""
    kind = str(kind)
    if kind.startswith("wifi"):
        kind = "wifi"
    return METHOD_COLOURS.get(kind, METHOD_COLOURS["other"])


def sweep_angle(elapsed_ms):
    """The beam's angle after this many milliseconds, as in scope.cpp Sweep::step."""
    return math.fmod(max(0.0, float(elapsed_ms)) / 1000.0 * SWEEP_RAD_PER_S, TAU)


def wedge_rect(angle, R, cx=0.0, cy=0.0, wedge=SWEEP_WEDGE, pad=2):
    """The bounding box (x, y, w, h) of the wedge trailing behind the beam at `angle`, padded a little.

    This is the trick from Spectral's Sweep: only this box is painted again on each step, not the whole scope, so
    the processor is not redrawing every ring and mark eight times a second. The centre is always inside it.
    """
    R = float(R)
    xs, ys = [0.0], [0.0]
    for i in range(13):
        a = angle - wedge + wedge * i / 12.0
        xs.append(math.cos(a) * R)
        ys.append(math.sin(a) * R)
    x0, x1 = math.floor(min(xs)) - pad, math.ceil(max(xs)) + pad
    y0, y1 = math.floor(min(ys)) - pad, math.ceil(max(ys)) + pad
    return (int(cx + x0), int(cy + y0), int(x1 - x0), int(y1 - y0))


def sweep_phase_step():
    """How far round (as a fraction of a full turn) the beam moves in one SWEEP_STEP_MS timer step."""
    return SWEEP_STEP_MS / 1000.0 * SWEEP_RAD_PER_S / TAU


def sweep_wedge_rect(phase, R, cx=0.0, cy=0.0):
    """The box (x, y, w, h) to repaint for one sweep step: the union of the wedge at `phase` (0 to 1 of a turn)
    and the wedge one step earlier, so the old wedge is wiped and the new one drawn in a single partial update."""
    a = math.fmod(float(phase), 1.0) * TAU
    now = wedge_rect(a, R, cx, cy)
    before = wedge_rect(a - sweep_phase_step() * TAU, R, cx, cy)
    x0, y0 = min(now[0], before[0]), min(now[1], before[1])
    x1 = max(now[0] + now[2], before[0] + before[2])
    y1 = max(now[1] + now[3], before[1] + before[3])
    return (x0, y0, x1 - x0, y1 - y0)


def scope_mark(identifier, dbm, kind, sure):
    """Reduce a held reading to display geometry. No device names or addresses are retained.

    The -50 and -70 dBm boundaries are broad visual hints. Interpolate between
    the original dial rings, using their log radius only for drawing.
    """
    if not identifier or type(dbm) not in (int, float) or not -127 <= dbm < 0:
        return None
    loss = min(60, max(0, -dbm - 30))
    inner, outer, start = ((1, 3, 0) if loss <= 20 else
                           (3, 10, 20) if loss <= 40 else (10, FAR_METRES, 40))
    scale = inner + (outer - inner) * (loss - start) / 20
    x, y = place(identifier, scale, 1)
    method = {"ble": "BLE", "wifi": "Wi-Fi"}.get(kind, "Other")
    return (x, y, kind, f"{method} {band_of(scale)}", bool(sure))


def sweep_alpha(u):
    """The wedge's brightness at fraction u behind the beam (0 at the beam, 1 at the tail), from scope.cpp: a
    bright spike over the first 5 % and (1 - u)^2.2 falling away for the rest."""
    u = min(1.0, max(0.0, float(u)))
    tail = 0.30 * (1.0 - u) ** 2.2
    return tail + (0.62 - tail) * (1.0 - u / 0.05) if u < 0.05 else tail
