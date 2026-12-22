"""Sunrise, sunset, moon phase and distances (#532), against published values.

Reference: US Naval Observatory, Astronomical Applications Department, "Complete Sun and Moon Data for One Day"
(aa.usno.navy.mil/api/rstt/oneday) and "Phases of the Moon" (aa.usno.navy.mil/api/moon/phases/year), read in
December 2026. Its times are to the minute, so the tolerance here is two minutes for the sun. The moon's place is
checked to 0.5 degrees at each published phase, which is about an hour of its travel.
"""
from datetime import datetime, timedelta, timezone

import pytest

from ops_agent import daylight

UTC = timezone.utc
SHEFFIELD = (53.38, -1.47)
TROMSO = (69.65, 18.96)
AUCKLAND = (-36.85, 174.76)


def day(place, date, hours=0):
    start = datetime(*date, tzinfo=timezone(timedelta(hours=hours)))
    return daylight.sun_day(*place, start, start + timedelta(days=1))


@pytest.mark.parametrize("place, date, hours, rise, down", [
    (SHEFFIELD, (2026, 6, 21), 0, (3, 37), (20, 38)),
    (SHEFFIELD, (2026, 12, 21), 0, (8, 19), (15, 49)),
    (AUCKLAND, (2026, 3, 20), 13, (7, 23), (19, 33)),
])
def test_sunrise_and_sunset_match_the_published_times(place, date, hours, rise, down):
    got = day(place, date, hours)
    zone = timezone(timedelta(hours=hours))
    assert got["state"] == "normal" and len(got["rises"]) == len(got["sets"]) == 1
    for when, (h, m) in ((got["rises"][0], rise), (got["sets"][0], down)):
        assert abs(when - datetime(*date, h, m, tzinfo=zone)) <= timedelta(minutes=2)
    assert got["up"] == got["sets"][0] - got["rises"][0]


def test_high_latitude_solstices_have_no_sunrise_or_sunset():
    assert day(TROMSO, (2026, 6, 21)) == {"state": "up", "rises": [], "sets": [], "up": timedelta(days=1)}
    assert day(TROMSO, (2026, 12, 21)) == {"state": "down", "rises": [], "sets": [], "up": timedelta(0)}


@pytest.mark.parametrize("lat, june, december", [(90.0, "up", "down"), (-90.0, "down", "up")])
def test_the_poles(lat, june, december):
    assert day((lat, 0.0), (2026, 6, 21))["state"] == june
    assert day((lat, 0.0), (2026, 12, 21))["state"] == december


def test_the_change_to_and_from_polar_night_is_never_skipped():
    """Around the edges the sun shows for minutes. Every day must still be self-consistent, and the short days
    must be found rather than stepped over."""
    lengths = []
    for n in range(365):
        start = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=n)
        got = daylight.sun_day(*TROMSO, start, start + timedelta(days=1))
        assert (got["state"] == "normal") == bool(got["rises"] or got["sets"])
        assert timedelta(0) <= got["up"] <= timedelta(days=1)
        lengths.append(got)
    states = [g["state"] for g in lengths]
    assert {"up", "down", "normal"} == set(states)
    changes = sum(a != b for a, b in zip(states, states[1:]))
    assert changes == 4         # out of polar night, into midnight sun, out of it, and back


def test_a_day_of_a_few_minutes_is_found_between_steps():
    found = []
    for tenth in range(400):
        lat = 67.0 + tenth / 400
        got = day((lat, 0.0), (2026, 12, 21))
        if got["state"] == "normal":
            found.append(got["up"])
    assert found and min(found) < daylight.STEP


# Published phases for 2026, UTC.
PHASES = [
    (0, "New moon", [(1, 18, 19, 52), (4, 17, 11, 52), (8, 12, 17, 37), (12, 9, 0, 52)]),
    (90, "First quarter", [(1, 26, 4, 47), (6, 21, 21, 55), (9, 18, 20, 44), (12, 17, 5, 42)]),
    (180, "Full moon", [(1, 3, 10, 3), (5, 31, 8, 45), (8, 28, 4, 18), (12, 24, 1, 28)]),
    (270, "Last quarter", [(1, 10, 15, 48), (6, 8, 10, 0), (10, 3, 13, 25), (12, 30, 18, 59)]),
]


@pytest.mark.parametrize("angle, name, date", [(a, n, d) for a, n, dates in PHASES for d in dates])
def test_moon_phases_match_the_published_times(angle, name, date):
    when = datetime(2026, *date, tzinfo=UTC)
    assert abs((daylight.moon_age_deg(when) - angle + 180) % 360 - 180) < 0.5
    assert daylight.moon_phase(when)[0] == name


def test_moon_between_phases():
    name, lit = daylight.moon_phase(datetime(2026, 12, 21, 12, tzinfo=UTC))
    assert name == "Waxing gibbous" and abs(lit - 90) <= 3       # published: waxing gibbous, 90%
    assert daylight.moon_phase(datetime(2026, 12, 27, 12, tzinfo=UTC))[0] == "Waning gibbous"
    assert daylight.moon_phase(datetime(2026, 12, 5, tzinfo=UTC))[0] == "Waning crescent"
    assert daylight.moon_phase(datetime(2026, 12, 13, tzinfo=UTC))[0] == "Waxing crescent"


def test_nearest_first_gives_distance_and_bearing():
    """One degree of a great circle on a sphere of 6371.0088 km is 111.195 km."""
    rows = daylight.nearest_first(0.0, 0.0, [
        {"name": "east", "lat": 0.0, "lon": 2.0}, {"name": "north", "lat": 1.0, "lon": 0.0},
        {"name": "here", "lat": 0.0, "lon": 0.0}, {"name": "south", "lat": -3.0, "lon": 0.0},
        {"name": "bad", "lat": float("nan"), "lon": 0.0}, {"name": "none", "lat": None, "lon": 0.0},
        {"name": "far", "lat": 91.0, "lon": 0.0}])
    assert [r["name"] for r in rows] == ["here", "north", "east", "south"]
    assert rows[0]["bearing"] is None
    assert [r["bearing"] for r in rows[1:]] == pytest.approx([0.0, 90.0, 180.0])
    assert [r["distance"] for r in rows[1:]] == pytest.approx([111195, 222390, 333585], abs=2)


def test_the_short_way_over_the_date_line():
    row, = daylight.nearest_first(0.0, 179.5, [{"lat": 0.0, "lon": -179.5}])
    assert row["distance"] == pytest.approx(111195, abs=2) and row["bearing"] == pytest.approx(90.0)


def test_compass_points():
    assert [daylight.compass_point(b) for b in (0, 22, 23, 180, 337, 338, 360)] == [
        "N", "N", "NE", "S", "NW", "N", "N"]
