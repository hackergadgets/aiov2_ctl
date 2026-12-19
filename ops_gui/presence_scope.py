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
