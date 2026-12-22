"""Sunrise, sunset, moon phase, and saved places by distance and bearing (#532).

Everything is worked out here from the position and the time, with no network and nothing beyond the standard
library. The sun's place comes from the short formula in the Astronomical Almanac (good to about 0.01 degrees)
and the moon's longitude from the largest terms of the usual series (good to about 0.3 degrees), so sunrise and
sunset agree with published tables to a minute or two and the phase to within an hour.

Sunrise is found by looking for the moments the sun's height crosses the horizon during the day, rather than by a
closed formula. That way a day with no sunrise, or with a sunrise and no sunset, needs no special case.
"""
import math
from datetime import datetime, timedelta, timezone

from .foxhunt import bearing_deg, distance_m

# The sun's centre is this far below the horizon when its top edge appears: 34' of refraction and 16' of radius.
HORIZON_DEG = -0.833
STEP = timedelta(minutes=10)
J2000 = datetime(2000, 1, 1, 12, tzinfo=timezone.utc)
POINTS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
SAME_PLACE_M = 1.0          # closer than this a bearing is only rounding in the saved coordinates
# Half a day of the moon's travel round from the sun: a named phase covers the day it falls on.
PHASE_DAY_DEG = 6.1


def _days(when):
    """Days since the J2000 epoch, from an aware datetime."""
    return (when - J2000).total_seconds() / 86400.0


def _sun_longitude(days):
    g = math.radians(357.528 + 0.9856003 * days)
    return (280.460 + 0.9856474 * days + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) % 360.0


def sun_height(lat, lon, when):
    """Height of the sun's centre in degrees above the true horizon, without refraction."""
    days = _days(when)
    along = math.radians(_sun_longitude(days))
    tilt = math.radians(23.439 - 0.0000004 * days)
    right_ascension = math.atan2(math.cos(tilt) * math.sin(along), math.cos(along))
    declination = math.asin(math.sin(tilt) * math.sin(along))
    sidereal = math.radians(280.46062 + 360.98564737 * days + lon)
    p = math.radians(lat)
    s = (math.sin(p) * math.sin(declination)
         + math.cos(p) * math.cos(declination) * math.cos(sidereal - right_ascension))
    return math.degrees(math.asin(max(-1.0, min(1.0, s))))


def _turning_point(height, a, b, sign):
    """The time between a and b when the sun is highest (sign 1) or lowest (sign -1)."""
    while b - a > timedelta(seconds=1):
        third = (b - a) / 3
        if sign * height(a + third) < sign * height(b - third):
            a += third
        else:
            b -= third
    return a


def _crossing(height, a, b):
    """The time between a and b when the sun crosses the horizon."""
    up = height(a) >= HORIZON_DEG
    while b - a > timedelta(seconds=1):
        middle = a + (b - a) / 2
        if (height(middle) >= HORIZON_DEG) == up:
            a = middle
        else:
            b = middle
    return b


def sun_day(lat, lon, start, end):
    """The sun between two aware datetimes, normally one midnight and the next in local time.

    Returns {"state", "rises", "sets", "up"}. The state is "normal" when the sun crosses the horizon, "up" when it
    never sets and "down" when it never rises. `rises` and `sets` are lists of UTC datetimes: usually one of each,
    but near the polar circles a day can have only one of them. `up` is how long the sun is above the horizon."""
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)

    def height(when):
        return sun_height(lat, lon, when)

    times = [start]
    while times[-1] + STEP < end:
        times.append(times[-1] + STEP)
    times.append(end)
    # Near the polar circles the sun can show for a few minutes only, between two steps. Add its highest and
    # lowest moments so a short day or a short night is not missed.
    heights = [height(t) for t in times]
    turns = []
    for i in range(1, len(times) - 1):
        for sign in (1, -1):
            if sign * heights[i] >= sign * heights[i - 1] and sign * heights[i] > sign * heights[i + 1]:
                turns.append(_turning_point(height, times[i - 1], times[i + 1], sign))
    times = sorted(set(times + turns))

    rises, sets, up = [], [], timedelta(0)
    was_up = height(start) >= HORIZON_DEG
    since = start
    for a, b in zip(times, times[1:]):
        is_up = height(b) >= HORIZON_DEG
        if is_up == was_up:
            continue
        when = _crossing(height, a, b)
        if is_up:
            rises.append(when)
            since = when
        else:
            sets.append(when)
            up += when - since
        was_up = is_up
    if was_up:
        up += end - since
    state = "normal" if rises or sets else "up" if was_up else "down"
    return {"state": state, "rises": rises, "sets": sets, "up": up}


def moon_age_deg(when):
    """How far the moon has moved round from the sun, 0 to 360: 0 new, 90 first quarter, 180 full."""
    days = _days(when)
    d = math.radians(297.8502 + 12.19074912 * days)       # mean distance of the moon round from the sun
    m = math.radians(357.5291 + 0.98560028 * days)        # the sun's place in its orbit
    n = math.radians(134.9634 + 13.06499295 * days)       # the moon's place in its orbit
    f = math.radians(93.2721 + 13.22935024 * days)        # the moon's distance from its crossing point
    moon = (218.3165 + 13.17639648 * days
            + 6.289 * math.sin(n) + 1.274 * math.sin(2 * d - n) + 0.658 * math.sin(2 * d)
            + 0.214 * math.sin(2 * n) - 0.186 * math.sin(m) - 0.114 * math.sin(2 * f)
            + 0.059 * math.sin(2 * d - 2 * n) + 0.057 * math.sin(2 * d - m - n)
            + 0.053 * math.sin(2 * d + n) + 0.046 * math.sin(2 * d - m) - 0.041 * math.sin(m - n)
            - 0.035 * math.sin(d) - 0.030 * math.sin(m + n))
    return (moon - _sun_longitude(days)) % 360.0


def moon_phase(when):
    """(name, percent of the disc lit) for an aware datetime."""
    age = moon_age_deg(when)
    lit = round(50.0 * (1.0 - math.cos(math.radians(age))))
    for centre, name in ((0, "New moon"), (90, "First quarter"), (180, "Full moon"), (270, "Last quarter")):
        if abs((age - centre + 180.0) % 360.0 - 180.0) <= PHASE_DAY_DEG:
            return name, lit
    return ("Waxing crescent", "Waxing gibbous", "Waning gibbous", "Waning crescent")[int(age // 90)], lit


def compass_point(bearing):
    """The nearest of the eight compass points."""
    return POINTS[int(((bearing % 360.0) + 22.5) // 45) % 8]


def nearest_first(lat, lon, places):
    """The places, nearest first, as copies with "distance" in metres and "bearing" in degrees from true north.

    The bearing is None for a place we are standing on. Entries without usable coordinates are left out."""
    out = []
    for place in places:
        there = place.get("lat"), place.get("lon")
        if any(type(v) not in (int, float) for v in there):
            continue
        if not (-90 <= there[0] <= 90 and -180 <= there[1] <= 180):
            continue
        distance = distance_m(lat, lon, *there)
        bearing = bearing_deg(lat, lon, *there) if distance >= SAME_PLACE_M else None
        out.append(dict(place, distance=distance, bearing=bearing))
    return sorted(out, key=lambda p: p["distance"])
