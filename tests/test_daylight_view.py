"""GPS > Sun and places (#532): the wording, and the page with and without a fix."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QCheckBox, QWidget

from ops_agent import daylight
from ops_gui import daylight_view as v
from ops_gui import gps_panel

UTC = timezone.utc
FIX = {"mode": 3, "lat": 53.38, "lon": -1.47, "time": "2026-12-21T12:00:00.000Z"}


def test_sun_wording():
    rise, down = datetime(2026, 12, 21, 8, 18, 40, tzinfo=UTC), datetime(2026, 12, 21, 15, 48, 50, tzinfo=UTC)
    day = {"state": "normal", "rises": [rise], "sets": [down], "up": down - rise}
    assert v.sun_text(day, UTC).split("     ") == ["Sunrise 08:19", "Sunset 15:49", "Daylight 7 h 30 min"]
    assert v.sun_text({"state": "up"}) == "The sun does not set today."
    assert v.sun_text({"state": "down"}) == "The sun does not rise today."
    assert "No sunset today" in v.sun_text(dict(day, sets=[]), UTC)
    assert "No sunrise today" in v.sun_text(dict(day, rises=[]), UTC)


def test_the_receivers_time_is_used_before_the_clock():
    assert v.fix_time(FIX) == datetime(2026, 12, 21, 12, tzinfo=UTC)
    assert abs(v.fix_time(None) - datetime.now(UTC)) < timedelta(seconds=5)
    assert abs(v.fix_time({"time": "rubbish"}) - datetime.now(UTC)) < timedelta(seconds=5)


def test_the_local_day_follows_the_zone_not_utc():
    zone = timezone(timedelta(hours=13))
    start, end = v.local_day(datetime(2026, 3, 19, 20, tzinfo=UTC), zone)
    assert start == datetime(2026, 3, 20, tzinfo=zone) and end == datetime(2026, 3, 21, tzinfo=zone)


def test_small_texts():
    assert v.bearing_text(None) == "Here" and v.bearing_text(359.7) == "0 deg  N"
    assert v.place_name({"time": "2026-12-21T10:00:00+0000"}) == "2026-12-21 10:00:00"
    assert v.place_name({"name": "Home", "time": ""}) == "Home" and v.place_name({}) == "Saved place"
    assert v.places_caption(100, 340, "ok").endswith("(nearest 100 of 340)")
    assert "skipped" in v.places_caption(3, 3, "partial")
    assert "could not be read" in v.places_caption(0, 0, "unreadable")


class Switch(QCheckBox):
    def show_state(self, on):
        self.setChecked(on)


@pytest.fixture
def page(tmp_path, monkeypatch):
    path = tmp_path / "waypoints.csv"
    path.write_text("time,lat,lon,alt_m\n2026-12-01T10:00:00+0000,54.38,-1.47,\n"
                    "2026-12-02T10:00:00+0000,53.39,-1.47,\n")
    monkeypatch.setattr(v.favourites, "load", lambda: {})
    monkeypatch.setattr(v, "favourite_places", lambda doc: [{"time": "", "name": "Hut", "lat": 53.38, "lon": -1.3}])
    live = SimpleNamespace(gps=None)
    page = v.build_view(QWidget(), live, lambda: str(path))
    page.live = live
    yield page
    page.deactivate()
    page.deleteLater()


def names(page):
    return [page.table.item(r, 0).text() for r in range(page.table.rowCount())]


def test_the_page_shows_nothing_stale_without_a_fix(page):
    page.activate()
    assert page.sun.text() == v.NO_FIX_SUN and page.note.text() == v.NO_FIX_PLACES
    assert page.table.rowCount() == 0 and page.moon.text().startswith("Moon: ")

    fix = dict(FIX)
    page.live.gps = SimpleNamespace(current_fix=lambda: fix)
    page.refresh()
    assert page.sun.text().startswith("Sunrise ") and "Sunset" in page.sun.text()
    assert page.moon.text().startswith("Moon: waxing gibbous")
    assert names(page) == ["2026-12-02 10:00:00", "Hut", "2026-12-01 10:00:00"]
    assert page.table.item(0, 1).text() == "1.11 km" and page.table.item(0, 2).text() == "0 deg  N"

    page.live.gps = SimpleNamespace(current_fix=lambda: None)
    page.refresh()
    assert page.sun.text() == v.NO_FIX_SUN and page.note.text() == v.NO_FIX_PLACES
    assert page.table.rowCount() == 0 and "Sunrise" not in page.basis.text()


def test_the_selection_stays_on_the_same_place_as_the_order_changes(page):
    fix = dict(FIX)
    page.live.gps = SimpleNamespace(current_fix=lambda: fix)
    page.activate()
    page.table.selectRow(2)
    fix["lat"] = 54.3
    page.refresh()
    assert names(page)[0] == "2026-12-01 10:00:00" and page.table.currentRow() == 0


def test_the_sun_is_not_worked_out_again_every_tick(page, monkeypatch):
    calls = []
    real = daylight.sun_day
    monkeypatch.setattr(daylight, "sun_day", lambda *a: calls.append(a) or real(*a))
    page.live.gps = SimpleNamespace(current_fix=lambda: dict(FIX))
    page.activate()
    page.refresh()
    assert len(calls) == 1


def test_the_tab_runs_only_while_it_is_showing(offline_layout, monkeypatch):
    win = QWidget()
    panel, _, deactivate = gps_panel.build_panel(win, Switch)
    try:
        names = [panel.tabText(i) for i in range(panel.count())]
        assert "Sun and places" in names
        monkeypatch.setattr(panel.live, "activate", lambda: None)
        panel.activate()
        assert not panel.sun_places.timer.isActive()
        panel.setCurrentWidget(panel.sun_places)
        assert panel.sun_places.timer.isActive()
        panel.setCurrentIndex(0)
        assert not panel.sun_places.timer.isActive()
        panel.setCurrentWidget(panel.sun_places)
        deactivate()
        assert not panel.sun_places.timer.isActive()
    finally:
        panel.deleteLater()
        win.deleteLater()
        QApplication.instance().processEvents()
