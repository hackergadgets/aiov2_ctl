import pytest

from ops_gui import return_compass as rc


def pt(lat, lon):
    return {"lat": lat, "lon": lon}


@pytest.mark.parametrize("b,want", [((1, 0), 0), ((0, 1), 90), ((-1, 0), 180), ((0, -1), 270)])
def test_bearing_cardinals(b, want):
    got = rc.initial_bearing_deg(pt(0, 0), pt(*b))
    assert abs((got - want + 180) % 360 - 180) < 1e-6


def test_bearing_across_antimeridian_goes_short_way():
    assert abs(rc.initial_bearing_deg(pt(0, 179.9), pt(0, -179.9)) - 90) < 1e-6
    assert abs(rc.initial_bearing_deg(pt(0, -179.9), pt(0, 179.9)) - 270) < 1e-6


def walk(n, dlat=0.0, dlon=0.0):
    return [pt(51.0 + i * dlat, -1.0 + i * dlon) for i in range(n)]


def test_course_from_synthetic_track():
    east = walk(6, dlon=0.0001)          # ~7 m per step
    assert abs(rc.course_from_track(east) - 90) < 0.5
    north = walk(6, dlat=0.0001)
    c = rc.course_from_track(north)
    assert min(c, 360 - c) < 0.5


def test_course_stationary_fallback():
    assert rc.course_from_track([]) is None
    assert rc.course_from_track([pt(51, -1)]) is None
    jitter = [pt(51 + d, -1) for d in (0, 0.00001, -0.00001, 0.00002)]   # a metre or two
    assert rc.course_from_track(jitter) is None


def test_relative_angle_wrap():
    assert rc.relative_arrow(10, 350) == pytest.approx(20)
    assert rc.relative_arrow(350, 10) == pytest.approx(340)
    assert rc.relative_arrow(90, None) == 90
    assert rc.relative_arrow(None, 10) is None
    assert rc.turn_text(5) == "straight ahead"
    assert rc.turn_text(180) == "behind you"
    assert rc.turn_text(40) == "bear right"
    assert rc.turn_text(270) == "turn left"


def test_cardinal():
    assert [rc.cardinal(d) for d in (0, 44, 90, 180, 270, 337.6, 360)] == ["N", "NE", "E", "S", "W", "N", "N"]


def test_targets_with_empty_track():
    places = [{"name": "Car", "lat": 51.1, "lon": -1.1}]
    entries = rc.targets([], places)
    assert entries[0][0] == rc.START and entries[0][2] is None
    assert rc.pick(entries, entries[1][0]) == ("Car", pt(51.1, -1.1))
    assert rc.pick(entries, "place:9")[0] == "Start of this walk"   # vanished key falls back
    g = rc.guidance(pt(51, -1), None, [])
    assert g["arrow"] is None and "No start" in g["caption"]


def test_guidance_modes():
    track = walk(6, dlon=0.0001)
    here = track[-1]
    g = rc.guidance(here, track[0], track, fix_age=1)
    assert g["mode"] == "relative" and g["arrow"] == pytest.approx(180, abs=1)
    assert "direction of travel" in g["caption"] and "behind you" in g["caption"]
    g = rc.guidance(here, track[0], track[-1:], fix_age=1)
    assert g["mode"] == "north" and g["caption"].startswith("From north")
    g = rc.guidance(here, track[0], track, fix_age=60)
    assert g["mode"] == "north" and "old" in g["caption"]
    assert rc.guidance(None, track[0], track)["arrow"] is None


def test_add_place_into_favourites():
    doc = {"groups": [{"id": "fav", "name": "Favourites", "kind": "list", "items": []}]}
    ok, _ = rc.add_place(doc, "Start", 51.5, -0.1)
    assert ok and doc["groups"][0]["items"] == [{"n": "Start", "lat": 51.5, "lon": -0.1}]
    assert rc.add_place(doc, "Bad", 99, 0)[0] is False


def test_back_page_builds_offscreen(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(rc.favourites, "load", lambda: {"groups": []})

    class Live:
        gps = None
        tpv = {"lat": 51.0, "lon": -1.0, "mode": 3}

    class Win:
        theme = "dark"
        gps_track_page = type("T", (), {"track": [pt(51.001, -1.0)]})()

    page = rc.build_page(Win(), Live())
    page.entering()
    assert page.target.count() == 1 and page.distance.text() == "111 m"
    assert "From north" in page.caption.text() and not page.mark.isEnabled()
    page.grab()
    page.leaving()
    assert app is not None


def test_destination_survives_reordering_and_does_not_follow_a_deleted_slot():
    car = dict(pt(51.1, -1.1), name="Car")
    gate = dict(pt(51.2, -1.2), name="Gate")
    key = rc.targets([], [car, gate])[1][0]
    assert rc.pick(rc.targets([], [gate, car]), key) == ("Car", pt(51.1, -1.1))
    assert rc.pick(rc.targets([], [gate]), key) == ("Start of this walk", None)


def test_fresh_fix_after_stopping_does_not_reuse_old_course(monkeypatch):
    from ops_gui.gps_track import add_point

    track = []
    for i in range(5):
        assert add_point(track, dict(pt(51, -1 + i * 0.0001), mode=3), now=100 + i * 5)
    here = track[-1]
    monkeypatch.setattr(rc.time, "time", lambda: 121)
    assert rc.guidance(here, track[0], track, fix_age=1)["mode"] == "relative"
    assert not add_point(track, dict(here, mode=3), now=160)
    monkeypatch.setattr(rc.time, "time", lambda: 160)
    assert rc.guidance(here, track[0], track, fix_age=0)["mode"] == "north"
    assert add_point(track, dict(pt(51.00004, here["lon"]), mode=3), now=160)
    assert rc.guidance(track[-1], track[0], track, fix_age=0)["mode"] == "north"


def test_at_start_no_arbitrary_north_arrow():
    here = pt(51, -1)
    assert rc.guidance(here, here, [here], fix_age=0)["arrow"] is None


@pytest.mark.parametrize("bad", [None, {}, [], {"lat": True, "lon": 0}, pt("x", 2),
                                 pt(float("nan"), 0), pt(0, float("inf")), pt(-91, 0), pt(0, 181)])
def test_bad_positions_never_produce_an_arrow_or_enter_the_track(bad):
    from ops_gui import gps_track

    good = pt(51, -1)
    assert rc.guidance(bad, good, [], 0)["arrow"] is None
    assert rc.guidance(good, bad, [], 0)["arrow"] is None
    assert rc.course_from_track([good, bad]) is None
    assert rc.targets([bad], [bad]) == [(rc.START, "Start of this walk", None)]
    assert not gps_track.add_point([], dict(bad, mode=3) if isinstance(bad, dict) else bad)


@pytest.mark.parametrize("age", [None, True, -1, "old", float("inf"), float("nan"), rc.FIX_TTL + .01])
def test_unconfirmed_age_uses_last_position_not_course(age):
    track = walk(6, dlon=.0001)
    result = rc.guidance(track[-1], track[0], track, age)
    assert result["mode"] == "north" and "last known" in result["caption"]
    assert rc.guidance(track[-1], track[0], track, rc.FIX_TTL)["mode"] == "relative"


def test_back_page_rechecks_on_mark_and_survives_bad_readings(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    save = Mock()
    monkeypatch.setattr(rc.favourites, "load", lambda: {"groups": []})
    monkeypatch.setattr(rc.favourites, "save", save)
    track = walk(5, dlat=.0001)
    fix = dict(track[-1], mode=3)
    gps = SimpleNamespace(last_valid_tpv=fix, current_fix=Mock(return_value=fix), fix_age=lambda: 1)
    win = SimpleNamespace(theme="dark", gps_track_page=SimpleNamespace(track=track))
    page = rc.build_page(win, SimpleNamespace(gps=gps, tpv=None))
    page.reload_targets()
    page.refresh()
    assert page.mark.isEnabled() and "Relative" in page.caption.text()
    gps.current_fix.return_value = None
    page.mark_start()
    save.assert_not_called()
    page.refresh()
    assert not page.mark.isEnabled() and "last known" in page.caption.text()
    for bad in (dict(fix, lat=float("nan")), dict(fix, mode="3"), dict(fix, lon=200)):
        gps.current_fix.return_value = gps.last_valid_tpv = bad
        page.refresh()
        assert page.arrow.angle is None and not page.mark.isEnabled()
    assert app and not page.grab().isNull()
    page.close()


def test_mark_selects_persisted_precision_and_keeps_destination_on_failure(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    path = tmp_path / "places.json"
    load, save = rc.favourites.load, rc.favourites.save
    save({"v": 1, "seq": 1, "groups": [{"id": "fav", "name": "Favourites", "kind": "list",
                                        "items": [{"n": "Old", "lat": 10, "lon": 20}]}]}, path=path)
    monkeypatch.setattr(rc.favourites, "load", lambda: load(path=path))
    monkeypatch.setattr(rc.favourites, "save", lambda doc: save(doc, path=path))
    monkeypatch.setattr(rc, "start_name", lambda: "Start fixture")
    fix = dict(pt(11.12345678, -21.87654321), mode=3)
    gps = SimpleNamespace(current_fix=lambda: fix.copy(), fix_age=lambda: 0)
    win = SimpleNamespace(theme="dark", gps_track_page=SimpleNamespace(track=[], load_waypoints=Mock()))
    page = rc.build_page(win, SimpleNamespace(gps=gps, tpv=None))
    try:
        page.reload_targets()
        page.target.setCurrentIndex(1)
        page.mark_start()
        assert page.target.currentText() == "Start fixture"
        saved = rc.favourites.places(load(path=path))
        assert saved[-1] == dict(pt(11.123457, -21.876543), n="Start fixture")
        page.reload_targets()
        page.refresh()
        assert page.target.currentText() == "Start fixture"
        assert page.distance.text() == "0 m" and page.arrow.angle is None
        fix["lat"] += .001
        page.refresh()
        assert page.distance.text() == "111 m"
        before = path.read_bytes()
        monkeypatch.setattr(rc.favourites, "save", Mock(side_effect=OSError("storage full")))
        page.mark_start()
        page.refresh()
        assert "storage full" in page.save_status.text()
        assert path.read_bytes() == before and page.distance.text() == "111 m"

        # A failed read after publication must not silently select the walk start.
        monkeypatch.setattr(rc.favourites, "save", lambda doc: save(doc, path=path))
        monkeypatch.setattr(page, "places", lambda: [])
        page.mark_start()
        page.refresh()
        assert path.read_bytes() != before
        assert "Target unchanged" in page.save_status.text()
        assert page.target.currentText() == "Start fixture" and page.distance.text() == "111 m"
        win.gps_track_page.load_waypoints.assert_called_once()
        assert app is not None
    finally:
        page.close()


def test_saved_destination_tracks_heading_without_recording(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    now = [100.0]
    monkeypatch.setattr(rc.time, "time", lambda: now[0])
    fix = dict(pt(51, -1), mode=3)
    gps = SimpleNamespace(current_fix=lambda: fix.copy(), fix_age=lambda: 0, last_valid_tpv=fix)
    track = SimpleNamespace(track=[], recording=False)
    page = rc.build_page(SimpleNamespace(gps_track_page=track), SimpleNamespace(gps=gps, tpv=None))
    save = Mock()
    monkeypatch.setattr(rc.favourites, "save", save)
    monkeypatch.setattr(page, "places", lambda: [dict(pt(51, -1.001), name="Gate")])
    try:
        page.entering()
        assert not page.recent
        page.target.setCurrentIndex(1)
        for i in range(1, 12):
            now[0] += 3
            gps.last_fix_time = now[0]
            fix["lon"] = -1 + i * .00005
            page.refresh()
        assert "behind you" in page.caption.text()
        assert page.arrow.angle == pytest.approx(180, abs=1)
        assert len(page.recent) == rc.COURSE_POINTS
        assert not track.track and not track.recording
        save.assert_not_called()
        gps.current_fix = lambda: None
        page.refresh()
        assert "last known" in page.caption.text()
        gps.current_fix = lambda: fix.copy()
        page.refresh()
        assert page.caption.text().startswith("From north")
        page.leaving()
        assert not page.recent
        page.entering()
        assert page.caption.text().startswith("From north")
        assert app is not None
    finally:
        page.leaving()
        page.close()


def test_recorded_walk_does_not_bridge_fix_loss(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    now = [100.0]
    monkeypatch.setattr(rc.time, "time", lambda: now[0])
    track = [dict(pt(51, -1), t=97), dict(pt(51, -0.9997), t=100)]
    gps = SimpleNamespace(current_fix=Mock(return_value=dict(track[-1], mode=3)),
                          fix_age=lambda: 0, last_valid_tpv=dict(track[-1], mode=3))
    recorder = SimpleNamespace(track=track, recording=True)
    page = rc.build_page(SimpleNamespace(gps_track_page=recorder), SimpleNamespace(gps=gps, tpv=None))
    monkeypatch.setattr(page, "places", lambda: [])
    try:
        page.entering()
        assert "behind you" in page.caption.text()
        now[0] += 1
        gps.current_fix.return_value = None
        page.refresh()
        assert "last known" in page.caption.text() and not page.mark.isEnabled()
        now[0] += 1
        gps.current_fix.return_value = gps.last_valid_tpv
        page.refresh()
        assert page.caption.text().startswith("From north") and page.mark.isEnabled()
        for i in (1, 2):
            now[0] += 1
            fix = dict(pt(51 + i * .0002, -0.9997), mode=3)
            assert rc.add_point(track, fix, now=now[0])
            gps.current_fix.return_value = fix
            page.refresh()
            if i == 1:
                assert page.caption.text().startswith("From north")
        assert "Relative" in page.caption.text()
        assert app and len(track) == 4 and track[0]["t"] == 97
    finally:
        page.leaving()
        page.close()
