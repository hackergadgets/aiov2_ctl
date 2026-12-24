import json

from ops_agent import aircraft, maplayer
from ops_gui import data, mapview


def _dispose_page(page):
    # processEvents() in subsequent tests can still fire this page's timer:
    # there is no app.exec() loop here to deliver deferred deletes for us.
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QEvent, QTimer

    for timer in page.findChildren(QTimer):
        timer.stop()
    page.deleteLater()
    QCoreApplication.sendPostedEvents(page, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(page)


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
    assert mapview.wanted({"offline_tiles": True})              # Offline maps alone was on: it is in the Map now
    assert not mapview.wanted({"offline_tiles": True, "map_tab": False})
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
    _dispose_page(page)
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
    _dispose_page(page)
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
    scroll, activate, deactivate = tiles_panel.build_panel(win)
    offline = scroll.panel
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
        next(b for b in settings.findChildren(qt.QPushButton) if b.text() == "Save offline area").click()
        assert len(seen) == 1
        page.offline_btn.click()                    # on the Map tab the same controls take the place of the map
        assert page.currentWidget().isAncestorOf(page.offline) and page.offline.timer.isActive()
        assert page.offline._area() == offline._area()
        assert page.offline.coverage.text() == offline.coverage.text() == seen[0]
        page.canvas.view = dict(page.canvas.view, lat=10.0)
        assert page.offline._area() != offline._area()          # it follows the map, saved or not
        page.back_btn.click()
        assert page.currentIndex() == 0 and not page.offline.timer.isActive() and page.offline._stop.is_set()
    finally:
        deactivate()
        page.canvas.shutdown()
        _dispose_page(page)
        settings.deleteLater()
        scroll.deleteLater()
        app.processEvents()


def test_track_row_formatting():
    rec = {"key": "ais:123", "label": "WAVERLEY", "speed_kn": 11.3, "course": 92, "age_s": 12.9}
    assert mapview.track_row(rec) == "WAVERLEY\n11.3 kn  92°  12s ago"
    assert mapview.track_row(dict(rec, speed_kn=0, course=0, age_s=60)) == "WAVERLEY\n0 kn  0°  1m ago"
    assert mapview.track_row(dict(rec, label=None, speed_kn=None, course=None, age_s=3600)) == "ais:123\n1h ago"
    assert mapview.track_row(dict(rec, speed_kn=None, age_s=-1)) == "WAVERLEY\n92°  0s ago"


def test_track_list_filters_and_orders_visible_contacts():
    records = [
        {"key": "ais:z", "source": "ais", "label": "Zulu", "age_s": 2},
        {"key": "aprs:b", "source": "aprs", "label": "alpha", "age_s": 3},
        {"key": "aprs:a", "source": "aprs", "label": "Alpha", "age_s": 4},
        {"key": "adsb:old", "source": "adsb", "label": "Old", "age_s": 999},
        {"key": "hfdl:1", "source": "hfdl", "label": None, "age_s": 5},
    ]
    assert [r["key"] for r in mapview.track_list(records, {"ais": False})] == [
        "aprs:a", "aprs:b", "hfdl:1"]


def test_track_selection_walks_and_clamps_by_key():
    keys = ["ais:a", "aprs:b", "hfdl:c"]
    assert mapview.step_selection([], "ais:a", 1) is None
    assert mapview.step_selection(keys, None, 1) == "ais:a"
    assert mapview.step_selection(keys, "expired", -1) == "hfdl:c"
    assert mapview.step_selection(keys, "ais:a", -1) == "ais:a"
    assert mapview.step_selection(keys, "aprs:b", -1) == "ais:a"
    assert mapview.step_selection(keys, "aprs:b", 1) == "hfdl:c"
    assert mapview.step_selection(keys, "hfdl:c", 1) == "hfdl:c"
    assert mapview.step_selection(keys[1:], "aprs:b", 1) == "hfdl:c"


def test_available_views(tmp_path):
    from ops_agent import tiles
    from tests.test_tiles import TILE

    assert mapview.available_views(tmp_path) == ("map",)
    assert tiles.TileCache(str(tmp_path)).put(2, 1, 1, TILE)
    assert mapview.available_views(tmp_path) == ("map",)
    sat = tiles.TileCache(str(tmp_path / "satellite"))
    assert sat.put(2, 1, 1, tiles.TILE_BLANK)
    bad = tmp_path / "aerial" / "2" / "4" / "1.png"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(TILE)
    assert mapview.available_views(tmp_path) == ("map",)
    aerial = tiles.TileCache(str(tmp_path / "aerial"))
    assert aerial.put(2, 1, 1, TILE)
    assert mapview.available_views(tmp_path) == ("map", "satellite")
    assert mapview.satellite_tile(tmp_path, 2, 1, 1) == TILE
    assert mapview.satellite_tile(tmp_path, 2, 2, 2) is None
    assert sat.put(2, 1, 1, TILE)
    (tmp_path / "aerial" / "2" / "1" / "1.png").unlink()
    assert mapview.available_views(tmp_path) == ("map", "satellite")
    (tmp_path / "satellite" / "2" / "1" / "1.png").unlink()
    assert mapview.available_views(tmp_path) == ("map",)


def test_sidebar_collapse_state():
    assert not mapview.sidebar_expanded(None)
    assert not mapview.sidebar_expanded({})
    assert not mapview.sidebar_expanded({"map_sidebar_expanded": False})
    assert not mapview.sidebar_expanded({"map_sidebar_expanded": "false"})
    assert mapview.sidebar_expanded({"map_sidebar_expanded": True})


def test_optional_map_controls_offscreen(tmp_path, monkeypatch):
    import time
    import pytest
    from ops_agent import tiles
    from ops_gui import style, spectral_style
    from tests.test_tiles import TILE

    qt = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import Qt, QTimer

    app = qt.QApplication.instance()
    if app is not None and not isinstance(app, qt.QApplication):
        pytest.skip("another test left a non-widget Qt application running")
    app = app or qt.QApplication([])
    monkeypatch.setattr(data, "save_settings", lambda s: None)
    monkeypatch.setattr(data, "load_settings", lambda: {})
    monkeypatch.setattr(aircraft, "read_file", lambda store: None)
    calls = []
    monkeypatch.setattr(tiles.TileCache, "get", lambda self, *xyz: calls.append(xyz))

    class Win:
        settings = {"map_cache_dir": str(tmp_path)}
        theme = "dark"

    win = Win()
    page = mapview.build(win)
    sidebar = page.findChild(qt.QListWidget)
    contacts = next(b for b in page.findChildren(qt.QPushButton) if b.text() == "Show contacts")
    satellite = next(b for b in page.findChildren(qt.QPushButton) if b.text() == "Satellite")
    timer = page.findChild(QTimer)
    timer.stop()
    previous_skin = style.SPECTRAL
    try:
        page.resize(1000, 500)
        assert sidebar.isHidden() and not contacts.isChecked()
        assert not satellite.isEnabled() and page.canvas.mode == "map"
        page.store.update("ais:123", {"source": "ais", "label": "WAVERLEY", "lat": 53.4, "lon": -1.5})
        contacts.click()
        assert not sidebar.isHidden() and sidebar.count() == 1
        sidebar.setCurrentRow(0)
        assert page.canvas.selected_key == "ais:123"
        assert page.canvas.view["lat"] == 53.4 and page.canvas.view["lon"] == -1.5
        page.store.update("aprs:ABC", {"source": "aprs", "label": "ABC", "lat": 53.3, "lon": -1.4})
        view = page.canvas.view
        z = view["z"]
        x, y = tiles.lonlat_to_tile(view["lon"], view["lat"], z)
        assert tiles.TileCache(str(tmp_path / "satellite")).put(z, x, y, TILE)
        page.show()
        timer.timeout.emit()
        assert satellite.isEnabled() and sidebar.count() == 2
        assert sidebar.currentItem().data(Qt.ItemDataRole.UserRole) == "ais:123"
        assert page.canvas.view == view
        contacts.click()
        assert sidebar.isHidden() and not win.settings["map_sidebar_expanded"]
        contacts.click()
        assert sidebar.currentItem().data(Qt.ItemDataRole.UserRole) == "ais:123"
        satellite.click()
        assert page.canvas.mode == "satellite"
        for look_id, depth in ((None, False), (spectral_style.look_ids()[0], False), (None, True)):
            style.set_depth_controls(depth)
            style.set_spectral(look_id)
            for win.theme in ("light", "dark"):
                page.setStyleSheet(style.stylesheet(win.theme))
                timer.timeout.emit()
                assert style.TOKENS[win.theme]["accent"] in sidebar.styleSheet()
                assert not page.canvas.grab().isNull()
        deadline = time.monotonic() + 2
        while ("satellite", z, x, y) not in page.canvas.pixmaps and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert ("satellite", z, x, y) in page.canvas.pixmaps
        calls.clear()
        page.canvas.grab()
        app.processEvents()
        assert not calls
        satellite.click()
        assert page.canvas.mode == "map"
        satellite.click()
        (tmp_path / "satellite" / str(z) / str(x) / f"{y}.png").unlink()
        timer.timeout.emit()
        assert not satellite.isEnabled() and page.canvas.mode == "map"
    finally:
        style.set_depth_controls(False)
        style.set_spectral(previous_skin)
        page.stop_all()
        page.canvas.shutdown()
        _dispose_page(page)
        app.processEvents()


def test_track_list_keyboard_and_radio_offscreen(tmp_path, monkeypatch):
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QListWidget, QPushButton
    from ops_agent import ais, tiles

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(data, "save_settings", lambda settings: None)
    monkeypatch.setattr(aircraft, "read_file", lambda store: None)
    monkeypatch.setattr(tiles.TileCache, "get", lambda *args: None)
    calls = []

    class Runner:
        def __init__(self, feed):
            pass

        def start(self):
            calls.append("start")
            return True, "Listening"

        def stop(self):
            calls.append("stop")

    monkeypatch.setattr(ais, "AisRunner", Runner)

    class Win:
        settings = {"map_cache_dir": str(tmp_path)}

    page = mapview.build(Win())
    timer = page.findChild(QTimer)
    timer.stop()
    sidebar = page.findChild(QListWidget)
    contacts = next(b for b in page.findChildren(QPushButton) if b.text() == "Show contacts")
    radio = next(b for b in page.findChildren(QPushButton) if b.text() == "Start")
    try:
        page.store.update("ais:a", {"source": "ais", "label": "Alpha", "lat": 53.4, "lon": -1.5})
        page.store.update("aprs:b", {"source": "aprs", "label": "Bravo", "lat": 53.2, "lon": -1.4})
        page.show()
        contacts.click()
        sidebar.setCurrentRow(0)
        initial = dict(page.canvas.view)
        QTest.keyClick(sidebar, Qt.Key.Key_Down)
        assert page.canvas.selected_key == "aprs:b"
        assert page.canvas.view == initial
        QTest.keyClick(sidebar, Qt.Key.Key_A)
        assert page.canvas.view["lat"] == 53.2
        QTest.keyClick(sidebar, Qt.Key.Key_Right)
        assert page.canvas.view["z"] == initial["z"] + 1
        QTest.keyClick(sidebar, Qt.Key.Key_Left)
        assert page.canvas.view["z"] == initial["z"]
        QTest.keyClick(sidebar, Qt.Key.Key_Up)
        assert page.canvas.selected_key == "ais:a"
        QTest.keyClick(sidebar, Qt.Key.Key_Space)
        assert radio.text() == "Stop" and calls == ["start"]
        radio.click()
        assert radio.text() == "Start" and calls == ["start", "stop"]
        page.store.remove("ais:a")
        timer.timeout.emit()
        assert page.canvas.selected_key is None and not radio.isEnabled()
        QTest.keyClick(sidebar, Qt.Key.Key_Down)
        assert page.canvas.selected_key == "aprs:b"
        view = dict(page.canvas.view)
        QTest.keyClick(page.canvas, Qt.Key.Key_Left)
        assert page.canvas.view["lon"] < view["lon"] and page.canvas.view["z"] == view["z"]
    finally:
        page.stop_all()
        page.canvas.shutdown()
        page.close()
        _dispose_page(page)
        app.processEvents()


def test_hfdl_tracks_use_decoder_snapshot_and_existing_card_offscreen(tmp_path, monkeypatch):
    import time
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication, QListWidget, QPushButton
    from ops_agent import sdr, tiles
    monkeypatch.setattr(sdr, "load_upconverter_mhz", lambda: 125.0)
    from ops_gui import decoders_panel as dp

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(data, "save_settings", lambda settings: None)
    monkeypatch.setattr(aircraft, "read_file", lambda store: None)
    monkeypatch.setattr(tiles.TileCache, "get", lambda *args: None)
    monkeypatch.setattr(dp, "decoder_status", lambda spec, which=None: (True, []))

    class Runner:
        on = False

        def running(self):
            return self.on

        def start(self, freqs, offset_khz=0, direct_sampling=False):
            self.tuning = (tuple(freqs), offset_khz, direct_sampling)
            self.on = True
            return True, "Listening"

        def stop(self):
            self.on = False

    class Win:
        settings = {"map_cache_dir": str(tmp_path), "map_sidebar_expanded": True}
        theme = "dark"

    win = Win()
    win.dec_widget, _, deactivate = dp.build_panel(win)
    card = next(c for c in win.dec_widget.cards if c.spec.key == "hfdl")
    card.adapter = dp.HfdlAdapter(Runner())
    heard = time.time() - 20
    card.adapter.tracker.add_frame({"kind": "lpdu", "flight": "BAW1", "lat": 53.4, "lon": -1.5}, heard)
    page = mapview.build(win)
    timer = page.findChild(QTimer)
    timer.stop()
    try:
        page.show()
        timer.timeout.emit()
        sidebar = page.findChild(QListWidget)
        sidebar.setCurrentRow(0)
        assert page.canvas.selected_key == "hfdl:flt:BAW1"
        record = page.store.records()[0]
        assert abs(record["last_seen"] - heard) < 0.001
        timer.timeout.emit()
        assert page.store.records()[0]["count"] == 1
        radio = next(b for b in page.findChildren(QPushButton) if b.text() == "Start")
        radio.click()
        assert card.running() and radio.text() == "Stop"
        assert card.adapter.runner.tuning == (tuple(card.adapter.freqs), 125000, False)
        radio.click()
        assert not card.running() and radio.text() == "Start"
    finally:
        page.stop_all()
        page.canvas.shutdown()
        deactivate()
        page.close()
        win.dec_widget.close()
        _dispose_page(page)
        app.processEvents()


def test_sidebar_click_centres_only_on_primary_or_explicit_choice(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtGui import QContextMenuEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QListWidget, QPushButton
    from ops_agent import tiles

    app = QApplication.instance() or QApplication([])
    saves, offers = [], []
    monkeypatch.setattr(data, "load_settings", lambda: {})
    monkeypatch.setattr(data, "save_settings", lambda values: saves.append(values) or True)
    monkeypatch.setattr(aircraft, "read_file", lambda store: None)
    monkeypatch.setattr(tiles.TileCache, "get", lambda *args: None)
    win = SimpleNamespace(settings={"map_cache_dir": str(tmp_path)})
    page = mapview.build(win)
    page.findChild(QTimer).stop()
    sidebar = page.findChild(QListWidget)
    viewport = sidebar.viewport()

    def context(choose=False, remove=False):
        def offer(widget, point, items):
            offers.append((items, sidebar.currentRow(), len(saves)))
            if remove:
                page.store.remove("adsb:b")
            if choose:
                widget.menu_do("centre")

        win._show_context_menu = offer
        point = sidebar.visualItemRect(sidebar.item(1)).center()
        QTest.mouseClick(viewport, Qt.MouseButton.RightButton, pos=point)
        assert sidebar.currentRow() == 0 and not saves
        app.sendEvent(viewport, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point,
                                                  viewport.mapToGlobal(point)))

    try:
        for key, name, lat in (("adsb:a", "Alpha", 53.4), ("adsb:b", "Bravo", 53.2)):
            page.store.update(key, {"source": "adsb", "label": name, "lat": lat, "lon": -1.5})
        page.show()
        next(b for b in page.findChildren(QPushButton) if b.text() == "Show contacts").click()
        app.processEvents()
        sidebar.setCurrentRow(0)
        original = dict(page.canvas.view)
        saves.clear()
        context()
        assert offers == [([("centre", "Centre map on track")], 0, 0)]
        assert sidebar.currentRow() == 0 and page.canvas.view == original and not saves
        context(choose=True)
        assert page.canvas.selected_key == "adsb:b" and page.canvas.view["lat"] == 53.2
        assert len(saves) == 1
        QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=sidebar.visualItemRect(sidebar.item(0)).center())
        assert page.canvas.selected_key == "adsb:a" and page.canvas.view["lat"] == 53.4
        QTest.keyClick(sidebar, Qt.Key.Key_Down)
        assert page.canvas.view["lat"] == 53.4
        QTest.keyClick(sidebar, Qt.Key.Key_Return)
        assert page.canvas.view["lat"] == 53.2
        sidebar.setCurrentRow(0)
        saves.clear()
        context(choose=True, remove=True)
        assert sidebar.currentRow() == 0 and not saves
    finally:
        page.canvas.shutdown()
        page.close()
        _dispose_page(page)
        app.processEvents()


def test_map_aprs_setup_preserves_a_running_receiver(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from PyQt6.QtWidgets import QApplication, QPushButton
    from ops_agent import ais, aprs, tiles
    from ops_gui import decoders_panel as dp

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(dp, "decoder_status", lambda spec: (False, ["direwolf"]))
    monkeypatch.setattr(tiles.TileCache, "get", lambda *a: None)
    ships = Mock()
    ships.start.return_value = (True, "Listening")
    monkeypatch.setattr(ais, "AisRunner", lambda feed: ships)
    monkeypatch.setattr(aprs, "AprsRunner", Mock())
    win = SimpleNamespace(settings={"map_cache_dir": str(tmp_path)}, show_decoder_feature=Mock())
    page = mapview.build(win)
    try:
        buttons = {b.text(): b for b in page.findChildren(QPushButton)}
        buttons["Listen for ships"].click()
        buttons["Set up APRS"].click()
        ships.stop.assert_not_called()
        win.show_decoder_feature.assert_not_called()
        buttons["Listen for ships"].click()
        buttons["Set up APRS"].click()
        win.show_decoder_feature.assert_called_once_with("aprs")
        aprs.AprsRunner.assert_not_called()
    finally:
        _dispose_page(page)
        app.processEvents()
