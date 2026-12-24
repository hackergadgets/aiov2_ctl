# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Tile cache tests, ported from Spectral's test_tiles368.py and extended."""
import http.server
import os
import sqlite3
import struct
import threading
import zlib

import pytest

from ops_agent import tiles


def png1x1(rgba):
    def ch(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    ihdr = struct.pack('>IIBBBBB', 1, 1, 8, 6, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', ihdr)
            + ch(b'IDAT', zlib.compress(b'\x00' + bytes(rgba), 9)) + ch(b'IEND', b''))


TILE = png1x1([10, 20, 30, 255])
TILE2 = png1x1([40, 50, 60, 255])


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def server():
    st = {'n': 0, 'ua': [], 'ims': [], 'inm': [], 'mode': 'ok', 'tile': TILE, 'ctype': 'image/png'}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            st['n'] += 1
            st['ua'].append(self.headers.get('User-Agent', ''))
            st['ims'].append(self.headers.get('If-Modified-Since'))
            st['inm'].append(self.headers.get('If-None-Match'))
            m = st['mode']
            if m == 'ok':
                t = st['tile']
                self.send_response(200)
                self.send_header('Content-Type', st['ctype'])
                self.send_header('ETag', '"v1"')
                self.send_header('Content-Length', str(len(t)))
                self.end_headers()
                self.wfile.write(t)
            elif m == 'same':
                self.send_response(304)
                self.end_headers()
            elif m == '429':
                self.send_response(429)
                self.send_header('Retry-After', '120')
                self.end_headers()
            else:
                self.send_error(403, 'blocked')

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    st['url'] = 'http://127.0.0.1:%d/{z}/{x}/{y}.png' % srv.server_address[1]
    yield st
    srv.shutdown()


@pytest.fixture
def cache(tmp_path, server):
    return tiles.TileCache(str(tmp_path / 'c'), upstream=server['url'], clock=Clock(), timeout=3)


def test_blank_is_png():
    assert tiles.is_png(tiles.TILE_BLANK)


def test_fetch_cache_and_user_agent(cache, server):
    assert cache.get(2, 1, 3) == TILE
    assert server['n'] == 1
    assert server['ua'][0].startswith('uConsole-Ops/')
    assert server['ims'] == [None] and server['inm'] == [None]
    assert os.path.isfile(cache.path(2, 1, 3))
    assert cache.get(2, 1, 3) == TILE and server['n'] == 1


def test_upstream_down_serves_cached_or_none(cache, server):
    cache.get(2, 1, 3)
    server['mode'] = 'fail'
    assert cache.get(2, 1, 3) == TILE
    assert cache.get(5, 9, 9) is None
    assert not os.path.exists(cache.path(5, 9, 9))


def test_revalidation_with_etag(cache, server):
    cache.get(2, 1, 3)
    cache.clock.t += 6.9 * 86400
    n = server['n']
    assert cache.get(2, 1, 3) == TILE and server['n'] == n
    cache.clock.t += 2 * 86400
    server['mode'] = 'same'
    assert cache.get(2, 1, 3) == TILE
    assert server['inm'][-1] == '"v1"'
    n = server['n']
    assert cache.get(2, 1, 3) == TILE and server['n'] == n   # kept another week
    cache.clock.t += 8 * 86400
    server['mode'], server['tile'] = 'ok', TILE2
    assert cache.get(2, 1, 3) == TILE2
    assert open(cache.path(2, 1, 3), 'rb').read() == TILE2


def test_bounds_rejected_before_disk(cache, server):
    for z, x, y in [(20, 0, 0), (2, 4, 0), (2, 0, 4), (-1, 0, 0), (3, -1, 0)]:
        assert cache.get(z, x, y) is None
    assert server['n'] == 0
    assert not os.path.exists(cache.cache_dir)


def test_html_with_image_header_not_cached(cache, server):
    server['tile'] = b'<html>blocked</html>'
    assert cache.get(1, 0, 0) is None
    assert not os.path.exists(cache.path(1, 0, 0))


def test_offline_backoff(cache, server):
    server['mode'] = 'fail'
    assert cache.get(1, 0, 0) is None
    assert cache.offline
    n = server['n']
    assert cache.get(1, 1, 0) is None and server['n'] == n
    cache.clock.t += 61
    assert cache.offline          # 403 is a policy block: five times longer
    cache.clock.t += 240
    assert not cache.offline


def test_network_error_backs_off(tmp_path):
    c = tiles.TileCache(str(tmp_path), upstream='http://127.0.0.1:9/{z}/{x}/{y}.png', clock=Clock(), timeout=1)
    assert c.get(0, 0, 0) is None
    assert c.offline


def test_429_honours_retry_after(cache, server):
    server['mode'] = '429'
    cache.get(1, 0, 0)
    cache.clock.t += 100
    assert cache.offline
    cache.clock.t += 30
    assert not cache.offline


def test_size_cap_evicts_oldest(tmp_path):
    c = tiles.TileCache(str(tmp_path), max_bytes=10 * len(TILE), clock=Clock())
    for i in range(20):
        assert c.put(5, i, 0, TILE)
        t = 1000 + i
        os.utime(c.path(5, i, 0), (t, t))
    c.trim()
    left = [i for i in range(20) if os.path.isfile(c.path(5, i, 0))]
    assert c.size() <= 10 * len(TILE)
    assert left == list(range(20 - len(left), 20))


def test_area_estimate_and_download(cache, server):
    bbox = (-1.50, 53.37, -1.45, 53.39)   # Sheffield
    est = cache.estimate_area(bbox, [12, 13])
    assert est.tiles == tiles.count_area(bbox, [12, 13]) > 0
    assert est.cached == 0 and est.bytes_estimate == est.tiles * tiles.AVG_TILE_BYTES
    assert 'tiles' in est.describe()
    seen = []
    res = cache.download_area(bbox, [12, 13], progress=lambda d, t: seen.append(d))
    assert res.fetched == est.tiles and seen[-1] == est.tiles
    assert cache.estimate_area(bbox, [12, 13]).cached == est.tiles
    res = cache.download_area(bbox, [12, 13])
    assert res.cached == est.tiles and res.fetched == 0


def test_download_refuses_osm(tmp_path):
    c = tiles.TileCache(str(tmp_path))
    assert not c.bulk_allowed()
    with pytest.raises(PermissionError):
        c.download_area((-1, 53, -0.9, 53.1), [10])


def test_download_size_limit(cache):
    with pytest.raises(ValueError):
        cache.download_area((-10, 49, 2, 61), [16])


def test_import_mbtiles(tmp_path):
    db = tmp_path / 'a.mbtiles'
    con = sqlite3.connect(db)
    con.execute('CREATE TABLE tiles (zoom_level int, tile_column int, tile_row int, tile_data blob)')
    con.execute('INSERT INTO tiles VALUES (2, 1, 0, ?)', (TILE,))       # TMS row 0 = XYZ y 3
    con.execute('INSERT INTO tiles VALUES (2, 1, 1, ?)', (b'not a png',))
    con.execute('INSERT INTO tiles VALUES (25, 1, 1, ?)', (TILE,))
    con.commit()
    con.close()
    c = tiles.TileCache(str(tmp_path / 'c'))
    assert c.import_mbtiles(str(db)) == 1
    assert c.cached(2, 1, 3) == TILE


def test_import_folder(tmp_path):
    src = tmp_path / 's' / '3' / '2'
    src.mkdir(parents=True)
    (src / '5.png').write_bytes(TILE)
    (src / '9.png').write_bytes(TILE)   # out of range at z3
    c = tiles.TileCache(str(tmp_path / 'c'))
    assert c.import_folder(str(tmp_path / 's')) == 1
    assert c.cached(3, 2, 5) == TILE


def test_lonlat_round_trip():
    x, y = tiles.lonlat_to_tile(-1.47, 53.38, 14)
    lon, lat = tiles.tile_to_lonlat(x + 0.5, y + 0.5, 14)
    assert abs(lon + 1.47) < 0.02 and abs(lat - 53.38) < 0.02


def test_area_server_rules(tmp_path):
    for url in ('https://A.tile.openstreetmap.org./{z}/{x}/{y}', 'file:///tmp/{z}', 'https://[broken'):
        assert not tiles.TileCache(str(tmp_path), upstream=url).bulk_allowed()
    req = tiles.urllib.request.Request('https://example.org/1/2/3.png')
    with pytest.raises(tiles.urllib.error.HTTPError):
        tiles._AreaRedirect().redirect_request(req, None, 302, 'Found', {},
                                               'https://tile.openstreetmap.org/1/2/3.png')


def test_area_does_not_claim_a_failed_write(cache, monkeypatch):
    monkeypatch.setattr(cache, '_store', lambda *args: None)
    result = cache.download_area((0, 0, 0, 0), [0])
    assert result.failed == 1 and result.fetched == 0


def test_walk_renders_saved_zoom_without_network(tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from types import SimpleNamespace
    from ops_gui import mapview, walkmap

    def unexpected(*a, **kw):
        pytest.fail('walk playback must never request a network tile')

    monkeypatch.setattr(tiles.TileCache, 'get', unexpected)
    win = SimpleNamespace(theme='dark', settings={'map_cache_dir': str(tmp_path)})
    cache = mapview.shared_cache(win.settings)
    view = walkmap.build_view(win)
    view.resize(640, 360)
    track = [{'lat': 53.38, 'lon': -1.47, 't': 1}]
    view.show_walk(track, [])
    blank = view.grab().toImage()
    x, y = tiles.lonlat_to_tile(-1.47, 53.38, 12)
    assert cache.put(12, x, y, png1x1([250, 30, 50, 255]))
    view.show_walk(track, [])
    saved = view.grab().toImage()
    assert saved.pixelColor(280, 150) != blank.pixelColor(280, 150)
    assert saved.pixelColor(280, 150).red() > 100
    view.close()


def test_changed_area_requires_a_fresh_estimate(tmp_path):
    pytest.importorskip("PyQt6.QtWidgets")
    from types import SimpleNamespace
    from ops_gui import tiles_panel

    scroll, activate, deactivate = tiles_panel.build_panel(
        SimpleNamespace(settings={'map_cache_dir': str(tmp_path)}))
    panel = scroll.panel
    activate()
    try:
        before = panel.estimate.text()
        panel.z1.setValue(4)
        panel.download_btn.click()
        assert panel._thread is None
        assert panel.estimate.text() != before
        assert 'Estimate updated' in panel.status.text()
    finally:
        deactivate()
        scroll.close()
