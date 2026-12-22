"""The night sky chart (ops_gui/night_sky.py): the sums against published positions, the files, and the widget."""
import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from ops_agent import daylight  # noqa: E402
from ops_gui import night_sky as ns  # noqa: E402

NOW = datetime(2026, 12, 22, 21, tzinfo=timezone.utc)


def apart(a, b):
    """Degrees between two (right ascension, declination) places."""
    return math.degrees(math.acos(min(1.0, ns.dot(ns.vector(*a), ns.vector(*b)))))


# ---- published positions. "Meeus" is Jean Meeus, Astronomical Algorithms, 2nd edition.
def test_sidereal_time():
    # Meeus, example 12.a: 1987 April 10, 0h UT, at Greenwich 13h 10m 46.3668s.
    when = datetime(1987, 4, 10, tzinfo=timezone.utc)
    assert ns.sidereal_deg(when) == pytest.approx((13 + 10 / 60 + 46.3668 / 3600) * 15, abs=0.001)
    assert ns.sidereal_deg(when, -10) == pytest.approx(ns.sidereal_deg(when) - 10)


def test_height_and_bearing():
    # Meeus, example 13.b: Venus from the US Naval Observatory. His azimuth, 68.0337, is counted from the south.
    when = datetime(1987, 4, 10, 19, 21, tzinfo=timezone.utc)
    alt, az = ns.alt_az(347.3193375, -6.719892, 38.921389, -77.065556, when)
    assert alt == pytest.approx(15.1249, abs=0.01) and az == pytest.approx(248.0337, abs=0.01)


def test_precession():
    # Meeus, example 21.b: theta Persei from J2000 to 2028 November 13.19.
    when = datetime(2028, 11, 13, 4, 33, 36, tzinfo=timezone.utc)
    now = ns.ra_dec(ns.precess(ns.vector(41.054063, 49.227750), when))
    assert now == (pytest.approx(41.547214, abs=1e-4), pytest.approx(49.348483, abs=1e-4))
    back = ns.ra_dec(ns.precess(ns.vector(*now), when, back=True))
    assert back == (pytest.approx(41.054063, abs=1e-6), pytest.approx(49.227750, abs=1e-6))


def test_the_sun():
    # Meeus, example 25.a: 1992 October 13, 0h.
    assert apart(ns.sun_place(datetime(1992, 10, 13, tzinfo=timezone.utc)), (198.38083, -7.78507)) < 0.02


def test_the_moon():
    # Meeus, example 47.a: 1992 April 12, 0h.
    assert apart(ns.moon_place(datetime(1992, 4, 12, tzinfo=timezone.utc)), (134.688470, 13.768368)) < 0.3


def test_the_sun_agrees_with_the_daylight_page():
    for hours in range(0, 48, 5):
        when = NOW + timedelta(hours=hours)
        assert ns.alt_az(*ns.sun_place(when), 53.4, -1.5, when)[0] == pytest.approx(
            daylight.sun_height(53.4, -1.5, when), abs=0.01)


def test_the_moon_is_opposite_the_sun_when_full():
    # Full moon 2026 January 3, 10:03 UTC (US Naval Observatory, phases of the Moon).
    when = datetime(2026, 1, 3, 10, 3, tzinfo=timezone.utc)
    ra, dec = ns.sun_place(when)
    assert apart(ns.moon_place(when), ((ra + 180) % 360, -dec)) < 5.5
    assert daylight.moon_phase(when)[1] == 100


@pytest.mark.parametrize("name,ra,dec,mag", [            # J2000 places from SIMBAD (CDS, Strasbourg)
    ("Sirius", 101.2872, -16.7161, -1.46), ("Vega", 279.2347, 38.7837, 0.03), ("Polaris", 37.9546, 89.2641, 2.02),
    ("Betelgeuse", 88.7929, 7.4071, 0.42), ("Acrux", 186.6496, -63.0991, 0.76)])
def test_shipped_stars_are_where_the_catalogue_says(name, ra, dec, mag):
    found = min(ns.load()[0], key=lambda star: -ns.dot(star[0], ns.vector(ra, dec)))
    assert apart(ns.ra_dec(found[0]), (ra, dec)) < 0.02, name
    assert found[1] == pytest.approx(mag, abs=0.2), name


# ---- the chart
def test_the_chart_has_north_up_and_east_to_the_left():
    assert ns.chart_xy(90, 123) == (pytest.approx(0), pytest.approx(0))
    assert ns.chart_xy(0, 0) == (pytest.approx(0), pytest.approx(-1))
    assert ns.chart_xy(0, 90) == (pytest.approx(-1), pytest.approx(0))
    assert ns.chart_xy(45, 180) == (pytest.approx(0), pytest.approx(0.5))


@pytest.mark.parametrize("lat,lon", [(53.4, -1.5), (-33.9, 151.2), (0, 180), (89.9, 0), (-90, 0)])
def test_the_quick_sums_agree_with_the_slow_ones(lat, lon):
    stars = ns.load()[0][:300]
    fast = ns.sky(lat, lon, NOW, stars)["stars"]
    slow = []
    for v, _mag, _colour in stars:
        alt, az = ns.alt_az(*ns.ra_dec(ns.precess(v, NOW)), lat, lon, NOW)
        if alt > 0:
            slow.append(ns.chart_xy(alt, az))
    assert len(fast) == len(slow)
    for (x, y, *_), there in zip(fast, slow):
        assert (x, y) == (pytest.approx(there[0], abs=1e-6), pytest.approx(there[1], abs=1e-6))


def test_the_pole_star_is_as_high_as_the_latitude():
    polaris = [(ns.vector(37.9546, 89.2641), 2.0, 0.6)]
    x, y, *_ = ns.sky(53.4, -1.5, NOW, polaris)["stars"][0]
    assert 90 - 90 * math.hypot(x, y) == pytest.approx(53.4, abs=0.8) and y < 0
    assert ns.sky(-20, 0, NOW, polaris)["stars"] == []


def test_only_what_is_up_and_bright_enough_is_listed():
    stars, shapes = ns.load()
    picture = ns.sky(53.4, -1.5, NOW, stars, shapes)
    assert 500 < len(picture["stars"]) < 1200
    assert all(math.hypot(x, y) <= 1 and mag <= ns.FAINTEST for x, y, mag, _ in picture["stars"])
    names = [name for *_, name in picture["names"]]
    assert "Orion" in names and "Crux" not in names
    assert "Crux" in [n for *_, n in ns.sky(-33.9, 151.2, NOW, stars, shapes)["names"]]
    assert all(min(math.hypot(*a), math.hypot(*b)) <= 1 for a, b in picture["lines"])


def test_the_moon_is_left_out_when_it_is_down():
    seen = {ns.sky(53.4, -1.5, NOW + timedelta(hours=h), ())["moon"] is not None for h in range(0, 24, 2)}
    assert seen == {True, False}
    moon = ns.sky(53.4, -1.5, NOW, ())["moon"]
    assert moon["phase"] and 90 < moon["lit"] <= 100


def test_words():
    assert ns.light_words(10) == "Daylight now" and ns.light_words(-5) == "Twilight now" and ns.light_words(-30) == ""
    assert "Moon" in ns.spoken(ns.sky(53.4, -1.5, NOW, ()))
    assert ns.star_size(-1.4, 260) > ns.star_size(3, 260) >= 1 == ns.star_size(6, 260)


# ---- the files
def test_damaged_and_missing_files(tmp_path, monkeypatch):
    star, line = ns.STARS_FILE.read_text(), ns.LINES_FILE.read_text()
    path = tmp_path / "x.json"
    for text in ("", "[]", "{}", star[:-9], json.dumps(dict(json.loads(star), count=5)),
                 json.dumps(dict(json.loads(star), stars="@@"))):
        path.write_text(text)
        with pytest.raises(ValueError):
            ns.read_stars(path)
    for text in ("", "[]", "{}", line[:-9], line.replace("[14.54,36.43]", "[14.54]"), line.replace("14.54", '"a"')):
        path.write_text(text)
        with pytest.raises(ValueError):
            ns.read_constellations(path)
    for read in (ns.read_stars, ns.read_constellations):
        with pytest.raises(ValueError):
            read(tmp_path / "absent")
    monkeypatch.setattr(ns, "read_constellations", lambda: (_ for _ in ()).throw(ValueError("damaged")))
    ns.load.cache_clear()
    try:
        assert len(ns.load()[0]) == 8920 and ns.load()[1] == []          # one bad file does not take the other with it
    finally:
        ns.load.cache_clear()


def test_the_licences_travel_with_the_files():
    root = Path(ns.__file__).resolve().parent.parent
    for note in (root / "CREDITS.md", ns.DATA / "THIRD_PARTY.md"):
        text = note.read_text(encoding="utf-8")
        for words in ("GeoNames", "licenses/by/4.0", "astronexus", "Stellarium", "licenses/by-sa/4.0", "Natural Earth",
                      "public domain", ns.STARS_FILE.name, ns.LINES_FILE.name, "places-v1.json", "world-110m-v1.json"):
            assert words in text, (note.name, words)
    assert "CC BY-SA 4.0" in json.loads(ns.STARS_FILE.read_text())["credit"]
    assert all("CC BY-SA 4.0" in line for line in ns.credits()) and len(ns.credits()) == 2


# ---- the widget
def test_the_widget():
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget

    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.theme = "dark"
    QVBoxLayout(win)
    view = ns.build_view(win)
    win.layout().addWidget(view)
    win.resize(600, 420)
    win.show()
    try:
        empty = view.chart.grab().toImage()
        view.set_time(NOW)
        view.set_position(53.4, -1.5)
        full = view.chart.grab().toImage()
        assert full != empty and "Moon" in view.chart.accessibleDescription()
        assert view.toggle.focusPolicy() == Qt.FocusPolicy.StrongFocus
        view.toggle.click()
        plain = view.chart.grab().toImage()
        assert plain != full and not view.chart.constellations
        view.set_constellations(True)
        assert view.toggle.isChecked() and view.chart.grab().toImage() == full
        win.theme = "light"
        assert view.chart.grab().toImage() != full
        assert view.timer.isActive()
        win.hide()
        assert not view.timer.isActive()
        for bad in ((None, 1), (95, 0), (0, 200)):
            view.set_position(*bad)
            assert view.chart.position is None
    finally:
        win.close()
    assert app is not None
