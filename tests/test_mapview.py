import json

from ops_agent import aircraft, maplayer
from ops_gui import data, mapview


def test_aircraft_feed_and_cut_off():
    doc = {"now": 1, "aircraft": [
        {"hex": "4ca1b2", "flight": "RYR12  ", "lat": 53.4, "lon": -1.5, "alt_baro": 3000, "track": 90, "gs": 200,
         "squawk": "7700", "seen": 1, "seen_pos": 2},
        {"hex": "400abc", "lat": 53.0, "lon": -1.0, "alt_baro": "ground", "seen": 70},
        {"hex": "400def", "alt_baro": 30000},
        "junk"]}
    store = maplayer.TrackStore()
    assert aircraft.feed(store, json.dumps(doc), now=100) == 1
    rec = store.records(now=100)[0]
    assert rec["key"] == "adsb:4ca1b2" and rec["label"] == "RYR12" and rec["kind"] == "aircraft"
    assert rec["details"]["emergency"] == "Emergency" and rec["altitude_m"] == 914
    assert aircraft.feed(store, "not json") is None
    assert aircraft.read_file(store, "/nonexistent/aircraft.json") is None


def test_altitude_colour_and_fade():
    assert aircraft.colour("ground") == "#c8c8c8" and aircraft.colour(4000) == "#ffb21e"
    assert aircraft.colour(40000) == "#b8a9ff"
    assert aircraft.fade(0) == 1.0 and aircraft.fade(100) == aircraft.FAINTEST
    assert aircraft.FAINTEST < aircraft.fade(30) < 1.0


def test_projection_round_trip_and_tiles():
    x, y = mapview.world_px(53.38, -1.47, 10)
    lat, lon = mapview.lonlat_of(x, y, 10)
    assert abs(lat - 53.38) < 1e-9 and abs(lon + 1.47) < 1e-9
    view = {"lat": 0.0, "lon": 179.9, "z": 2}
    got = mapview.visible_tiles(view, 640, 400)
    assert all(0 <= tx < 4 and 0 <= ty < 4 for tx, ty, _, _ in got)
    assert {tx for tx, _, _, _ in got} >= {0, 3}          # wraps round the date line
    assert mapview.to_screen(0.0, 179.9, view, 640, 400) == (320.0, 200.0)


def test_pan_zoom_bbox():
    v = mapview.load_view({})
    assert v == mapview.DEFAULT_VIEW
    moved = mapview.pan(v, 100, 0)
    assert moved["lon"] < v["lon"]
    assert mapview.zoom(v, 50)["z"] == mapview.MAX_ZOOM and mapview.zoom(v, -50)["z"] == mapview.MIN_ZOOM
    w, s, e, n = mapview.view_bbox(v, 640, 400)
    assert w < v["lon"] < e and s < v["lat"] < n
    assert mapview.load_view({"map_view": {"lat": 0, "lon": 0, "z": 5}}) == mapview.DEFAULT_VIEW


def test_look_and_plane_shape():
    base = {"source": "adsb", "age_s": 1.0, "details": {"altitude_ft": 3000, "seen_pos": 0}}
    assert mapview.look(base) == ("#ffb21e", 1.0, "plane")
    assert mapview.look(dict(base, age_s=99)) is None
    assert mapview.look({"source": "ais", "kind": "distress", "stale": False})[0] == mapview.DISTRESS
    assert mapview.look({"source": "aprs", "kind": "station", "stale": True}) == ("#d98aff", 0.5, "dot")
    east = mapview.plane_points(90)
    assert abs(east[0][0] - 11) < 1e-9 and abs(east[0][1]) < 1e-9


def test_tile_settings_and_switch():
    kw = mapview.tile_settings({"map_cache_mb": 64, "map_contact": "me@example.org"})
    assert kw["max_bytes"] == 64 * 1024 * 1024 and kw["user_agent"].endswith("me@example.org")
    assert not mapview.wanted({}) and mapview.wanted({"map_tab": True})
    assert "Map" not in data.tab_names({}, False)
    assert "Map" in data.tab_names({}, False, map_tab=True)


def test_no_dashes_in_wording():
    import inspect
    src = inspect.getsource(mapview) + inspect.getsource(aircraft)
    assert "–" not in src and "—" not in src


def test_page_and_settings_build_offscreen(tmp_path, monkeypatch):
    import pytest
    qt = pytest.importorskip("PyQt6.QtWidgets")
    app = qt.QApplication.instance()
    if app is not None and not isinstance(app, qt.QApplication):
        pytest.skip("another test left a non-widget Qt application running")
    app = app or qt.QApplication([])
    monkeypatch.setattr(data, "save_settings", lambda s: None)
    monkeypatch.setattr(data, "load_settings", lambda: {})

    class Win:
        settings = {"map_cache_dir": str(tmp_path), "map_tile_url": "http://127.0.0.1:9/{z}/{x}/{y}.png"}
        rebuilt = 0

        def rebuild_tabs(self):
            Win.rebuilt += 1

    win = Win()
    page = mapview.build(win)
    page.resize(400, 300)
    page.canvas.grab()                         # paints tiles, attribution and records without raising
    page.canvas.step(1)
    assert win.settings["map_view"]["z"] == mapview.DEFAULT_VIEW["z"] + 1
    page.stop_all()
    page.canvas.shutdown()                     # do not leak the tile worker thread (#17)
    sett = mapview.build_settings(win)
    sett.findChildren(qt.QCheckBox)[0].setChecked(True)
    assert win.settings["map_tab"] is True and Win.rebuilt == 1
    page.deleteLater()
    sett.deleteLater()
    app.processEvents()


def test_map_worker_shuts_down(tmp_path):
    import pytest
    qt = pytest.importorskip("PyQt6.QtWidgets")
    app = qt.QApplication.instance()
    if app is not None and not isinstance(app, qt.QApplication):
        pytest.skip("another test left a non-widget Qt application running")
    app = app or qt.QApplication([])

    class Win:
        settings = {"map_cache_dir": str(tmp_path), "map_tile_url": "http://127.0.0.1:9/{z}/{x}/{y}.png"}

    page = mapview.build(Win())
    canvas = page.canvas
    assert canvas.worker_thread.is_alive()
    canvas.shutdown()                              # sentinel + join, so no daemon worker leaks (#17)
    assert not canvas.worker_thread.is_alive()
    page.stop_all()
    page.deleteLater()
    app.processEvents()


def test_shared_offline_download_controls(tmp_path, monkeypatch):
    import pytest
    from ops_agent import tiles
    from ops_gui import tiles_panel

    qt = pytest.importorskip("PyQt6.QtWidgets")
    app = qt.QApplication.instance()
    if app is not None and not isinstance(app, qt.QApplication):
        pytest.skip("another test left a non-widget Qt application running")
    app = app or qt.QApplication([])

    class Win:
        settings = {"map_cache_dir": str(tmp_path)}

    win = Win()
    cache = mapview.shared_cache(win.settings)
    offline, activate, deactivate = tiles_panel.build_panel(win)
    activate()
    page = mapview.build(win)
    settings = mapview.build_settings(win)
    seen = []

    def inspect_dialog(dialog):
        panel = dialog.layout().itemAt(0).widget()
        assert panel._area() == offline._area()
        assert panel.coverage.text() == offline.coverage.text()
        assert panel.estimate.text() == offline.estimate.text()
        panel.download_btn.click()
        panel._thread.join(timeout=2)
        assert not panel._thread.is_alive()
        app.processEvents()
        assert "does not allow bulk downloads" in panel.status.text()
        seen.append(panel.coverage.text())
        return 0

    monkeypatch.setattr(qt.QDialog, "exec", inspect_dialog)
    try:
        view = mapview.load_view(win.settings)
        x, y = tiles.lonlat_to_tile(view["lon"], view["lat"], 10)
        assert cache.put(10, x, y, tiles.TILE_BLANK)
        offline._refresh_coverage()
        offline._do_estimate()
        assert offline.coverage.text().startswith(tiles_panel.format_size(len(tiles.TILE_BLANK)))
        assert "1 already cached" in offline.estimate.text()
        for host in (page, settings):
            button = next(b for b in host.findChildren(qt.QPushButton)
                          if b.text() == "Save offline area")
            button.click()
        assert len(seen) == 2
        assert seen[0] == seen[1]
    finally:
        deactivate()
        page.canvas.shutdown()
        page.deleteLater()
        settings.deleteLater()
        offline.deleteLater()
        app.processEvents()
