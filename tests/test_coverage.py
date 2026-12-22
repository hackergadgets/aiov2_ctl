import gc
import math
import os
import time

import pytest

from ops_agent import wardrive16
from ops_gui import coverage, data, gps_track, mapview

LAT, LON = 10.0, 20.0                       # made up, out of the way of anywhere real
M = 180 / (math.pi * gps_track.EARTH_M)     # degrees of latitude in a metre


def walk(n, step=5.0, t0=1_700_000_000, every=5, lat=LAT, lon=LON):
    """Points heading east."""
    k = M / math.cos(math.radians(lat))
    return [(lat, lon + i * step * k, t0 + i * every) for i in range(n)]


def gpx(points):
    return gps_track.gpx_text([{"lat": a, "lon": b, "t": t} for a, b, t in points])


def wigle(points):
    s = wardrive16.Survey()
    for i, (lat, lon, t) in enumerate(points):
        s.gps({"mode": 3, "lat": lat, "lon": lon}, now=t)
        s.heard({"a": f"02:00:00:00:{i // 256:02x}:{i % 256:02x}", "k": "wifi", "r": -50, "f": 2412}, now=t)
    return s.csv_text()


def put(path, text):
    path.write_text(text)
    return str(path)


def test_close_points_join_into_an_unbroken_line():
    a, b = walk(2, step=140, every=30)
    cells = coverage.covered_cells([a, b])
    xs = sorted(x for x, _ in cells)
    assert xs == list(range(xs[0], xs[-1] + 1)) and len(xs) >= 4
    assert {y for _, y in cells} == {int(coverage.cell_of(LAT, LON)[1])}


@pytest.mark.parametrize("b", [
    (LAT, LON + 140 * M, 1_700_000_061),        # too long ago
    (LAT, LON + 160 * M, 1_700_000_030),        # too far
    (LAT, LON + 140 * M, 1_700_000_001),        # too fast
    (LAT, LON + 140 * M, 1_699_999_999),        # back in time
])
def test_unbelievable_steps_are_not_filled_in(b):
    a = walk(1)[0]
    assert len(coverage.covered_cells([a, b])) == 2


def test_breaks_bad_points_and_the_date_line():
    a, b = walk(2, step=140, every=30)
    assert len(coverage.covered_cells([a, None, b])) == 2
    assert len(coverage.covered_cells([a, (float("nan"), 0.0, a[2]), b])) == 2
    assert coverage.covered_cells([(0.0, 0.0, 1), (89.0, 1.0, 1), (float("inf"), 1.0, 1), (1.0, 1.0, float("nan"))]) == set()
    assert coverage.covered_cells([]) == set()
    assert len(coverage.covered_cells([(LAT, 179.9999, 0), (LAT, -179.9999, 5)])) == 2


def test_the_same_ground_twice_counts_once():
    there = walk(50)
    back = [(lat, lon, 1_700_001_000 + i) for i, (lat, lon, _) in enumerate(reversed(there))]
    assert coverage.covered_cells(there) == coverage.covered_cells(there + back)


def test_our_own_files_read_back():
    points = walk(100)
    want = coverage.covered_cells(points)
    got, whole = coverage.gpx_points([gpx(points).encode()])
    assert whole and got[0] is None and len(got) == 101 and coverage.covered_cells(got) == want
    got, whole = coverage.wardrive_points(wigle(points).splitlines(True))
    assert whole and coverage.covered_cells(got) == want


def test_gpx_counts_tracks_only():
    doc = ('<gpx xmlns:g="x"><wpt lat="1" lon="1"><time>2024-01-01T00:00:00Z</time></wpt>'
           '<rte><rtept lat="2" lon="2"><time>2024-01-01T00:00:00Z</time></rtept></rte>'
           '<trk><time>2024-01-01T00:00:00Z</time><g:trkseg><g:trkpt lat="3" lon="3"><g:time>2024-01-01T00:00:00.5+00:00'
           '</g:time></g:trkpt><g:trkpt lat="4" lon="4"/></g:trkseg></trk></gpx>')
    points, whole = coverage.gpx_points([doc.encode()])
    assert whole and [p[:2] for p in points if p] == [(3.0, 3.0)]


@pytest.mark.parametrize("cut", range(1, 90, 7))
def test_cut_off_files_keep_only_what_is_whole(cut):
    points = walk(40)
    want = coverage.covered_cells(points)
    got, whole = coverage.gpx_points([gpx(points).encode()[:-60 - cut]])
    assert not whole and 30 < len(got) and coverage.covered_cells(got) <= want
    got, whole = coverage.wardrive_points(wigle(points)[:-1 - cut].splitlines(True))
    assert len(got) >= 37 and coverage.covered_cells(got) <= want


@pytest.mark.parametrize("raw", [b"", b"\x00\xff\xfe junk", b"<gpx><trk>" + b"\x00" * 50,
                                 b'<!DOCTYPE g [<!ENTITY a "aa">]><gpx><trk><trkseg><trkpt lat="1" lon="1"/></trkseg></trk></gpx>'])
def test_bad_files_give_nothing_and_say_so(tmp_path, raw):
    paths = [str(tmp_path / "a.gpx"), str(tmp_path / "wardrive-x.wigle.csv")]
    for path in paths:
        with open(path, "wb") as f:
            f.write(raw)
    ground = coverage.Reader(lambda: paths).read()
    assert ground.files == 2 and ground.partial == 2 and not ground.levels[coverage.CELL_Z]
    assert "2 files could not be read in full" in coverage.words(ground, mapview.DEFAULT_VIEW, 400, 300)


def test_reader_caches_by_size_and_time(tmp_path, monkeypatch):
    a, b = put(tmp_path / "a.gpx", gpx(walk(20))), put(tmp_path / "b.gpx", gpx(walk(20, lat=11.0)))
    paths, opened, real = [a, b], [], coverage.read_file
    monkeypatch.setattr(coverage, "read_file", lambda p: (opened.append(p), real(p))[1])
    reader = coverage.Reader(lambda: paths)
    first = reader.read()
    assert opened == [a, b] and reader.read() is first and opened == [a, b]
    put(tmp_path / "a.gpx", gpx(walk(60)))
    second = reader.read()
    assert opened == [a, b, a] and second is not first
    os.utime(b, ns=(1, 1))
    reader.read()
    assert opened == [a, b, a, b]
    paths.remove(b)
    os.remove(a)
    assert reader.read().files == 0
    paths.append(b)
    assert reader.read(lambda: True) is None


def test_links_pipes_and_large_files(tmp_path, monkeypatch):
    real = put(tmp_path / "real.gpx", gpx(walk(200)))
    os.symlink(real, tmp_path / "link.gpx")
    os.mkfifo(tmp_path / "pipe.gpx")
    reader = coverage.Reader(lambda: [str(tmp_path / n) for n in ("real.gpx", "link.gpx", "pipe.gpx")])
    assert reader.read().files == 1
    monkeypatch.setattr(coverage, "MAX_FILE_BYTES", 5000)
    cells, whole = coverage.read_file(real)
    assert cells and not whole


def test_default_files_are_the_owners_tracks(tmp_path, monkeypatch):
    from ops_gui import everything
    monkeypatch.setenv("HOME", str(tmp_path))
    caps = tmp_path / "aiov2-captures"
    (caps / "gps").mkdir(parents=True)
    (tmp_path / "state").mkdir()
    monkeypatch.setattr(everything, "session_dir", lambda: str(tmp_path / "state"))
    want = [put(caps / "wardrive-20240101-000000.wigle.csv", ""), put(caps / "gps" / "track-1.gpx", ""),
            put(tmp_path / "state" / "session-1.gpx", "")]
    put(caps / "bluetooth-20240101-000000.wigle.csv", "")
    put(caps / "gps" / "waypoints.csv", "")
    assert coverage.default_files() == sorted(want)


def test_tiles_match_the_cells_at_every_zoom():
    cells = coverage.covered_cells(walk(300))
    ground = coverage.Ground(cells)
    for z in range(mapview.MIN_ZOOM, mapview.MAX_ZOOM + 1):
        level = min(coverage.CELL_Z, z + coverage.SHIFT)
        drawn = set()
        for x, y in {(cx >> (coverage.CELL_Z - z), cy >> (coverage.CELL_Z - z)) for cx, cy in cells}:
            across, got = ground.tile(z, x, y)
            assert got and all(0 <= a < across and 0 <= b < across for a, b in got)
            drawn |= {(x * across + a, y * across + b) for a, b in got}
        assert drawn == {(cx >> (coverage.CELL_Z - level), cy >> (coverage.CELL_Z - level)) for cx, cy in cells}
    assert ground.tile(12, 0, 0) == (64, [])


def test_area_in_view():
    x, y = (int(v) for v in coverage.cell_of(LAT, LON))
    full = coverage.Ground({(x + i, y + j) for i in range(-40, 40) for j in range(-40, 40)})
    view = {"lat": LAT, "lon": LON, "z": 18}                  # 64 px a cell
    covered, area = full.in_view(view, 640, 640)
    across = 10 * 2 * math.pi * gps_track.EARTH_M * math.cos(math.radians(LAT)) / coverage.CELLS
    assert area == pytest.approx(across ** 2, rel=1e-3) and covered == pytest.approx(area, rel=1e-3)
    half = coverage.Ground({(x + i, y + j) for i in range(-40, 0) for j in range(-40, 40)})
    covered, area = half.in_view(view, 1280, 640)
    assert 0.4 < covered / area < 0.6
    assert full.in_view(dict(view, lat=-10.0), 640, 640)[0] == 0
    globe = 4 * math.pi * gps_track.EARTH_M ** 2
    covered, area = full.in_view({"lat": 0.0, "lon": 100.0, "z": 2}, 1280, 1100)
    assert area == pytest.approx(globe * math.sin(math.radians(coverage.MAX_LAT)), rel=1e-6)
    assert covered == pytest.approx(6400 * (across / 10) ** 2, rel=2e-3)


def test_area_over_the_date_line():
    ground = coverage.Ground(coverage.covered_cells([(LAT, 179.9995, 0), (LAT, -179.9995, 500)]))
    one = ground.in_view({"lat": LAT, "lon": 179.99, "z": 18}, 320, 320)[0]
    for lon in (179.9999, -179.9999):
        both = ground.in_view({"lat": LAT, "lon": lon, "z": 17}, 640, 400)[0]
        assert one == 0 and both == pytest.approx(2 * 37.6 ** 2, rel=0.05)


def test_words_are_plain_and_honest():
    assert coverage.figure_text(0, 100) == "None of the area in view is covered"
    assert coverage.figure_text(1, 1e6) == "Less than 0.1% of the area in view covered (1 m²)"
    assert coverage.figure_text(4e5, 1e7) == "4.0% of the area in view covered (0.4 km²)"
    assert coverage.figure_text(6e4, 1e5) == "60% of the area in view covered (60,000 m²)"
    assert coverage.words(None, {}, 1, 1) == "Reading saved tracks..."
    assert coverage.words(coverage.Ground(), {}, 1, 1) == "No saved wardrive logs or GPS tracks yet"
    assert "not of its streets" in coverage.TOOLTIP
    with open(coverage.__file__, encoding="utf-8") as f:
        src = f.read()
    assert "print(" not in src and "logging" not in src and "urllib" not in src and "socket" not in src


def big_ground():
    """100,000 points up and down 100 streets."""
    points = []
    for row in range(100):
        points += [None] + walk(1000, t0=row * 10_000, every=2, lat=LAT + row * 60 * M)
    return coverage.Ground(coverage.covered_cells(points), files=1)


def test_a_view_of_100000_points_is_quick():
    ground = big_ground()
    start = time.perf_counter()
    for z in range(mapview.MIN_ZOOM, mapview.MAX_ZOOM + 1):
        view = {"lat": LAT + 0.02, "lon": LON + 0.02, "z": z}
        for x, y, _, _ in mapview.visible_tiles(view, 1280, 720):
            ground.tile(z, x % (1 << z), y)
        ground.in_view(view, 1280, 720)
    assert time.perf_counter() - start < 2           # 18 whole views, with room for a slow test machine


# ---- the map page

@pytest.fixture
def make_page(tmp_path, monkeypatch):
    qt = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QEvent, QTimer
    app = qt.QApplication.instance() or qt.QApplication([])
    saved, pages = {}, []
    monkeypatch.setattr(data, "save_settings", saved.update)
    monkeypatch.setattr(data, "load_settings", lambda: dict(saved))
    track = put(tmp_path / "t.gpx", gpx(walk(200)))
    monkeypatch.setattr(coverage.Reader.__init__, "__defaults__", (lambda: [track],))

    def make(**settings):
        class Win:
            theme = "dark"
        win = Win()
        win.settings = {"map_cache_dir": str(tmp_path), "map_tile_url": "http://127.0.0.1:9/{z}/{x}/{y}.png",
                        "map_view": {"lat": LAT, "lon": LON, "z": 16}, **settings}
        page = mapview.build(win)
        pages.append(page)
        page.resize(900, 500)
        page.button = next(b for b in page.findChildren(qt.QPushButton) if b.text() == "Covered ground")
        page.saved, page.win = saved, win
        return page

    def settle(page):
        if page.canvas.reading is not None:
            page.canvas.reading.join(timeout=5)
        app.processEvents()
    make.settle = settle
    yield make
    for page in pages:
        for timer in page.findChildren(QTimer):
            timer.stop()
        page.canvas.shutdown()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(page, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(page)
    gc.collect()


def test_off_by_default_and_remembered(make_page):
    page = make_page()
    assert not page.button.isChecked() and page.canvas.reading is None and page.canvas.ground is None
    page.button.click()
    assert page.saved["map_coverage"] is True
    again = make_page(map_coverage=page.saved["map_coverage"])
    assert again.button.isChecked() and again.canvas.covering
    again.button.click()
    assert again.saved["map_coverage"] is False
    assert not make_page(map_coverage="yes").button.isChecked()


def test_the_track_is_shaded_where_it_went(make_page):
    page = make_page()
    before = page.canvas.grab().toImage()
    page.button.click()
    make_page.settle(page)
    after = page.canvas.grab().toImage()
    w, h = page.canvas.width(), page.canvas.height()
    on = [after.pixel(x, h // 2) != before.pixel(x, h // 2) for x in range(w)]
    assert all(on[w // 2 + 20:w // 2 + 200])             # east of the start, where the track went
    assert not any(on[:w // 2 - 20])                     # and nothing to the west
    assert all(after.pixel(x, h // 2 + 60) == before.pixel(x, h // 2 + 60) for x in range(w))
    assert "of the area in view covered" in page.canvas.ground_note()
    page.button.click()
    # The credit strip along the bottom is left out: it gains a word when the map finds it is offline.
    assert page.canvas.grab().toImage().copy(0, 0, w, h - 40) == before.copy(0, 0, w, h - 40)


def test_drawing_reuses_tiles_and_drops_them_when_the_tracks_change(make_page):
    page = make_page(map_coverage=True)
    make_page.settle(page)
    page.canvas.grab()
    kept = dict(page.canvas.ground_tiles)
    page.canvas.grab()
    assert kept and all(page.canvas.ground_tiles[k] is v for k, v in kept.items())
    page.canvas.got_ground(page.canvas.ground)
    assert page.canvas.ground_tiles
    page.canvas.got_ground(coverage.Ground())
    assert not page.canvas.ground_tiles
    page.canvas.grab()
    assert page.canvas.ground_note() == "No saved wardrive logs or GPS tracks yet"


def test_every_zoom_draws_and_the_controls_fit(make_page):
    from PyQt6.QtCore import Qt
    page = make_page(map_coverage=True)
    page.canvas.got_ground(big_ground())
    for z in range(mapview.MIN_ZOOM, mapview.MAX_ZOOM + 1):
        page.canvas.view = {"lat": LAT + 0.02, "lon": LON + 0.02, "z": z}
        page.canvas.grab()
    assert len(page.canvas.ground_tiles) <= mapview.PIXMAPS_KEPT
    assert page.button.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert page.minimumSizeHint().width() <= 1280 and page.minimumSizeHint().height() <= 400
