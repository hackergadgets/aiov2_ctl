"""The turning globe (ops_gui/globe.py): the world, day and night, the widget and the screensaver."""
import json
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from ops_agent import daylight  # noqa: E402
from ops_gui import globe, pixel, screensaver as ss  # noqa: E402

NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
NP = ss.numpy_or_none()


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_the_sun_is_overhead_where_it_should_be():
    # The solstices and equinoxes of 2026 from the US Naval Observatory: June 21 08:25, September 23 00:05,
    # December 21 20:50 UTC. The Sun is then over a tropic (23.44 degrees) or the equator.
    for when, lat in ((datetime(2026, 6, 21, 8, 25), 23.44), (datetime(2026, 9, 23, 0, 5), 0.0),
                      (datetime(2026, 12, 21, 20, 50), -23.44)):
        assert globe.subsolar(when.replace(tzinfo=timezone.utc))[0] == pytest.approx(lat, abs=0.02)
    # NOAA's equation of time for 3 November is +16.4 minutes, its largest: 4.1 degrees west of Greenwich at noon.
    assert globe.subsolar(datetime(2026, 11, 3, 12, tzinfo=timezone.utc))[1] == pytest.approx(-4.1, abs=0.05)


def test_every_point_of_the_light_map_agrees_with_the_height_of_the_sun():
    cols, rows = 72, 36
    for when in (NOW, NOW + timedelta(hours=7), NOW + timedelta(days=91, hours=13)):
        lit = globe.light_map(bytes(cols * rows), cols, rows, globe.subsolar(when))
        assert len(lit) == 2 * cols * rows
        wrong = 0
        for y in range(rows):
            row = lit[2 * y * cols:2 * (y + 1) * cols]
            assert row[:cols] == row[cols:]
            for x in range(cols):
                height = daylight.sun_height(90 - (y + 0.5) * 5, (x + 0.5) * 5 - 180, when)
                level = sum(height > edge for edge in globe.LIGHT_FROM)
                near = min(abs(height - edge) for edge in globe.LIGHT_FROM) < 5      # half a map point either way
                wrong += row[x] != level and not near
        assert wrong == 0


def test_day_and_night_at_the_poles():
    assert globe.lit_half_width(89, -23, -0.833) == 0 and globe.lit_half_width(-89, -23, -0.833) == 180
    assert globe.lit_half_width(0, 0, 0) == pytest.approx(90)


def test_a_place_goes_where_the_globe_shows_it():
    assert globe.spot(18, 40, 18, 40) == (pytest.approx(0), pytest.approx(0))
    x, y = globe.spot(18, 70, 18, 40)
    assert x > 0 and globe.spot(60, 40, 18, 40)[1] < 0
    assert globe.spot(-18, -140, 18, 40) is None
    for lat in range(-90, 91, 10):
        assert globe.spot(lat, 5, globe.tilt_for(lat), 5) is not None


def test_it_turns_the_way_the_world_does():
    assert globe.middle_at(0, 10) == 10 and globe.middle_at(globe.TURN_SECONDS, 10) == pytest.approx(10)
    assert globe.middle_at(1) < 0 and globe.middle_at(1, -179) > 170


@pytest.mark.skipif(NP is None, reason="needs NumPy")
@pytest.mark.parametrize("tilt", [0, 18, -60])
def test_both_ways_of_working_out_the_globe_agree(tilt):
    plain, quick = (globe.globe_points(60, tilt, 360, 180, np) for np in (None, NP))
    assert [list(part) for part in plain] == [[int(v) for v in part] for part in quick]


@pytest.mark.parametrize("np", [None] + ([NP] if NP is not None else []))
def test_the_picture_has_land_sea_day_and_night_in_the_right_places(app, np):
    pal = pixel.palette("dark")
    g = globe.Globe(pal, ss.mix, np)

    def at(lat, lon, side=100):
        image = g.frame(side, 0, lon, NOW)
        _x, y = globe.spot(lat, lon, 0, lon)
        return g.inks.index(image.pixelColor(side // 2, int((y + 1) * side / 2)).name())

    assert at(10, 10) == globe.LAND * globe.LEVELS + 3             # Nigeria at noon
    assert at(-24, 134) == globe.LAND * globe.LEVELS               # Australia, night
    assert at(-10, -25) == globe.SEA * globe.LEVELS + 3            # the South Atlantic, day
    assert at(20, -170) == globe.SEA * globe.LEVELS                # the Pacific, night
    assert at(-75, 0, 200) == globe.LAND * globe.LEVELS + 3             # Antarctica in December
    image = g.frame(100, 0, 0, NOW)
    assert image.pixelColor(0, 0).name() == pal["bg"]


def test_the_date_line_is_not_drawn_as_a_coast(app):
    g = globe.Globe(pixel.palette("dark"), ss.mix)
    kinds = g.draw_map()
    row = (90 - 67) * g.rows // 180                                # through Chukotka, which crosses it
    assert kinds[row * g.cols] == kinds[(row + 1) * g.cols - 1] == globe.LAND


def test_night_is_darker_than_day_in_every_theme():
    from PyQt6.QtGui import QColor
    for theme in ("dark", "light"):
        inks = [QColor(c).lightness() for c in globe.colours(pixel.palette(theme), ss.mix)]
        for kind in range(3):
            shades = inks[kind * globe.LEVELS:(kind + 1) * globe.LEVELS]
            assert shades == sorted(shades) and shades[0] < shades[-1]


def test_the_light_is_worked_out_once_a_minute(app, monkeypatch):
    g, calls, real = globe.Globe(pixel.palette("dark"), ss.mix), [], globe.light_map
    monkeypatch.setattr(globe, "light_map", lambda *a: calls.append(1) or real(*a))
    for seconds in (0, 1, 59, 60, 61, 0):
        g.light(NOW + timedelta(seconds=seconds))
    assert len(calls) == 3                                          # new, a minute on, and the clock put back


def test_damaged_and_missing_files(app, tmp_path, monkeypatch):
    good, path = json.loads(globe.WORLD_FILE.read_text()), tmp_path / "w.json"
    for doc in ({}, [], dict(good, version=2), dict(good, land=[]), dict(good, land=[[1, 2, 3]]), dict(good, scale=0),
                dict(good, land=[[1, 2, "a", 4, 5, 6]]), dict(good, land=[[1790, 0, 20, 0, 0, 5]]),
                dict(good, lakes=3)):
        path.write_text(json.dumps(doc))
        with pytest.raises(ValueError):
            globe.read_world(path)
    path.write_text(globe.WORLD_FILE.read_text()[:-40])
    for where in (path, tmp_path / "absent"):
        with pytest.raises(ValueError):
            globe.read_world(where)
    empty = globe.Globe(pixel.palette("dark"), ss.mix, land={"land": [], "lakes": []})
    assert not empty.frame(40, 0, 0, NOW).isNull()
    assert good["attribution"] == globe.credit()


def test_the_widget_turns_only_while_it_is_seen(app):
    from PyQt6.QtWidgets import QVBoxLayout, QWidget
    win = QWidget()
    win.theme, win.settings = "dark", {}
    QVBoxLayout(win)
    view = globe.build_view(win)
    win.layout().addWidget(view)
    win.resize(500, 400)
    assert not view.timer.isActive()
    win.show()
    try:
        assert view.timer.isActive() and view.timer.interval() >= ss.TICK_MS["globe"]
        view.set_time(NOW)
        view.set_place(53.4, -1.5, "Sheffield")
        assert view.middle == -1.5
        first = view.grab().toImage()
        view.last -= 5
        view.tick()
        assert view.middle < -1.5 and view.grab().toImage() != first
        view.set_place(None, None)
        assert view.place is None
        win.presentation_suspended = True
        still = view.middle
        view.tick()
        assert view.middle == still
        win.presentation_suspended = False
        win.settings["reduce_motion"] = True
        view.tick()
        assert view.pacer is None and view.timer.interval() == globe.RELIGHT_SECONDS * 1000
        view.set_turning(False)
        win.settings.clear()
        assert not view.moving()
        win.hide()
        assert not view.timer.isActive()
    finally:
        win.close()


def test_it_is_a_screensaver_with_a_desktop_launcher(app, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QWidget
    from ops_gui import desktop_saver
    assert dict(ss.KINDS)["globe"] == "World globe"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    desktop_saver.register()
    assert "Name=AIO World globe" in (tmp_path / "applications/aiov2-screensaver-globe.desktop").read_text()
    win = QWidget()
    win.resize(1280, 480)
    win.sync_presentation = lambda: None
    win.show()
    saver = ss.build(win)
    saver.start("globe")
    try:
        assert saver.pacer is not None and saver.timer.interval() == saver.pacer.interval >= ss.TICK_MS["globe"]
        first, turned = saver.grab().toImage(), saver.state["turned"]
        saver.last -= 0.25
        saver.tick()
        assert saver.state["turned"] > turned and saver.grab().toImage() != first
        assert saver.paint_ms > 0
    finally:
        saver.stop()
        win.close()
