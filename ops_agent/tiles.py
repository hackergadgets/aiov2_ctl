# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Offline map tiles: a disk cache of slippy-map PNG tiles shared by the CLI and the app.

Based on tile_fetch from Spectral's radio_hub.py. A cached tile is used as is for
7 days, then asked about again with a conditional request (If-None-Match or
If-Modified-Since); a 304 keeps it another week and an unreachable server serves
the old tile. On top of that this module adds bounds checks, a PNG magic-byte
check, an offline backoff so a missing network never stalls the map, Retry-After
handling, a size cap with oldest-first eviction, "save this area" downloads with a
size estimate, and import of MBTiles files or z/x/y folders.

Map data (c) OpenStreetMap contributors, ODbL. Show ATTRIBUTION wherever tiles are
drawn. The OSMF tile usage policy (operations.osmfoundation.org/policies/tiles)
needs a User-Agent that names the app and forbids bulk downloads, so download_area
refuses tile.openstreetmap.org and needs a tile server of your own or one that
allows it. Receive only: nothing here transmits on radio.

Standard library only (urllib, sqlite3, threading, json).
"""
from __future__ import annotations

import email.utils
import json
import math
import os
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

DEFAULT_UPSTREAM = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
DEFAULT_CACHE = os.path.expanduser('~/.cache/uconsole-ops/tiles')
USER_AGENT = 'uConsole-Ops/1.0 (+https://github.com/hackergadgets/aiov2_ctl)'
ATTRIBUTION = '© OpenStreetMap contributors'
MAX_ZOOM = 19
KEEP_SECS = 7 * 86400
OFFLINE_BACKOFF_SECS = 60.0
DEFAULT_MAX_BYTES = 512 * 1024 * 1024
MAX_TILE_BYTES = 1 << 20
AVG_TILE_BYTES = 15 * 1024          # rough mean of an OSM raster tile, for estimates
MAX_AREA_TILES = 50000              # refuse silly downloads
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
# The 1x1 transparent PNG from Spectral, served when there is no tile at all.
TILE_BLANK = bytes.fromhex('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
                           '0000000d4944415478da63606060600000000500017aa857500000000049454e44ae426082')
# Hosts whose policy forbids bulk or offline downloads.
NO_BULK_HOSTS = ('tile.openstreetmap.org',)


def valid_tile(z: int, x: int, y: int) -> bool:
    """True when z/x/y name a real tile (checked before the disk is touched)."""
    try:
        z, x, y = int(z), int(x), int(y)
    except (TypeError, ValueError):
        return False
    if not 0 <= z <= MAX_ZOOM:
        return False
    n = 1 << z
    return 0 <= x < n and 0 <= y < n


def is_png(data: bytes | None) -> bool:
    return bool(data) and data[:8] == PNG_MAGIC


def lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    lat = max(-85.05112878, min(85.05112878, lat))
    n = 1 << z
    x = int((lon + 180.0) / 360.0 * n)
    r = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(r)) / math.pi) / 2.0 * n)
    return min(max(x, 0), n - 1), min(max(y, 0), n - 1)


def tile_to_lonlat(x: float, y: float, z: int) -> tuple[float, float]:
    """North-west corner of tile x/y (fractional values allowed)."""
    n = 1 << z
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lon, lat


def area_tiles(bbox: tuple[float, float, float, float], zooms):
    """Yield (z, x, y) for bbox = (west, south, east, north) at each zoom."""
    w, s, e, n = bbox
    for z in zooms:
        x0, y0 = lonlat_to_tile(w, n, z)
        x1, y1 = lonlat_to_tile(e, s, z)
        for x in range(min(x0, x1), max(x0, x1) + 1):
            for y in range(min(y0, y1), max(y0, y1) + 1):
                yield z, x, y


def count_area(bbox, zooms) -> int:
    w, s, e, n = bbox
    total = 0
    for z in zooms:
        x0, y0 = lonlat_to_tile(w, n, z)
        x1, y1 = lonlat_to_tile(e, s, z)
        total += (abs(x1 - x0) + 1) * (abs(y1 - y0) + 1)
    return total


@dataclass
class AreaEstimate:
    tiles: int
    cached: int
    bytes_estimate: int

    @property
    def to_fetch(self) -> int:
        return self.tiles - self.cached

    def describe(self) -> str:
        mib = self.bytes_estimate / (1024 * 1024)
        return '%d tiles (%d already cached), about %.1f MiB to download' % (self.tiles, self.cached, mib)


@dataclass
class DownloadResult:
    fetched: int = 0
    cached: int = 0
    failed: int = 0
    stopped: bool = False
    errors: list = field(default_factory=list)


class _AreaRedirect(urllib.request.HTTPRedirectHandler):
    """Permission to download an area from one server does not extend to another."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
            raise urllib.error.HTTPError(newurl, 403, 'Area redirected to another host', headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class TileCache:
    """Disk tile cache. Thread safe; safe to call from a Qt worker thread."""

    def __init__(self, cache_dir: str = DEFAULT_CACHE, upstream: str = DEFAULT_UPSTREAM,
                 user_agent: str = USER_AGENT, max_bytes: int = DEFAULT_MAX_BYTES,
                 keep_secs: float = KEEP_SECS, timeout: float = 8.0,
                 backoff_secs: float = OFFLINE_BACKOFF_SECS, concurrency: int = 2,
                 clock=time.time):
        self.cache_dir = cache_dir
        self.upstream = upstream
        self.user_agent = user_agent
        self.max_bytes = max_bytes
        self.keep_secs = keep_secs
        self.timeout = timeout
        self.backoff_secs = backoff_secs
        self.clock = clock
        self._sem = threading.Semaphore(max(1, concurrency))
        self._lock = threading.Lock()
        self._blocked_until = 0.0
        self._writes_since_trim = 0

    # paths
    def path(self, z, x, y) -> str:
        return os.path.join(self.cache_dir, str(int(z)), str(int(x)), '%d.png' % int(y))

    def _meta_path(self, fp: str) -> str:
        return fp[:-4] + '.json'

    # state
    @property
    def offline(self) -> bool:
        return self.clock() < self._blocked_until

    def _back_off(self, secs: float | None = None):
        with self._lock:
            self._blocked_until = max(self._blocked_until, self.clock() + (secs or self.backoff_secs))

    def reset_backoff(self):
        with self._lock:
            self._blocked_until = 0.0

    # reading
    def cached(self, z, x, y) -> bytes | None:
        if not valid_tile(z, x, y):
            return None
        try:
            with open(self.path(z, x, y), 'rb') as fh:
                data = fh.read()
        except OSError:
            return None
        return data if is_png(data) else None

    def _read_meta(self, fp: str) -> dict:
        try:
            with open(self._meta_path(fp), encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def get(self, z, x, y, network: bool = True, *, opener=None) -> bytes | None:
        """One tile's PNG bytes, or None when there is none (draw TILE_BLANK).

        Fresh cached tiles come from disk. Stale ones are revalidated unless the
        cache is backing off, in which case the old tile is returned at once.
        """
        if not valid_tile(z, x, y):
            return None
        fp = self.path(z, x, y)
        data = self.cached(z, x, y)
        meta = self._read_meta(fp) if data else {}
        fetched = meta.get('fetched')
        if fetched is None and data:
            try:
                fetched = os.stat(fp).st_mtime
            except OSError:
                fetched = 0.0
        if data and self.clock() - (fetched or 0.0) < self.keep_secs:
            return data
        if not network or self.offline:
            return data
        return self._fetch(z, x, y, fp, data, meta, opener)

    def _fetch(self, z, x, y, fp, cached, meta, opener=None):
        url = self.upstream.format(z=int(z), x=int(x), y=int(y))
        headers = {'User-Agent': self.user_agent, 'Accept': 'image/png,image/*;q=0.8'}
        if cached:
            if meta.get('etag'):
                headers['If-None-Match'] = meta['etag']
            if meta.get('last_modified'):
                headers['If-Modified-Since'] = meta['last_modified']
            elif not meta.get('etag'):
                try:
                    headers['If-Modified-Since'] = email.utils.formatdate(os.stat(fp).st_mtime, usegmt=True)
                except OSError:
                    pass
        # Bounded wait: never queue the map behind a hung fetch.
        if not self._sem.acquire(timeout=self.timeout):
            return cached
        try:
            req = urllib.request.Request(url, headers=headers)
            with (opener or urllib.request.urlopen)(req, timeout=self.timeout) as r:
                status = getattr(r, 'status', 200)
                ctype = r.headers.get('Content-Type', '') or ''
                etag = r.headers.get('ETag')
                lastmod = r.headers.get('Last-Modified')
                data = r.read(MAX_TILE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and cached:
                meta['fetched'] = self.clock()
                self._write_meta(fp, meta)
            elif exc.code in (429, 403, 503):
                self._back_off(_retry_after(exc.headers.get('Retry-After') if exc.headers else None,
                                            self.backoff_secs * (5 if exc.code == 403 else 1)))
            return cached
        except Exception:
            self._back_off()
            return cached
        finally:
            self._sem.release()
        if status != 200 or not ctype.startswith('image/') or len(data) > MAX_TILE_BYTES or not is_png(data):
            return cached
        self._store(fp, data, {'fetched': self.clock(), 'etag': etag, 'last_modified': lastmod})
        return data

    # writing
    def _atomic_write(self, fp: str, data: bytes):
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.tile-', suffix='.tmp', dir=os.path.dirname(fp))
        try:
            with os.fdopen(fd, 'wb') as fh:
                fh.write(data)
            os.replace(tmp, fp)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _write_meta(self, fp, meta):
        try:
            self._atomic_write(self._meta_path(fp), json.dumps(
                {k: v for k, v in meta.items() if v is not None}).encode())
        except OSError:
            pass

    def _store(self, fp, data, meta):
        try:
            self._atomic_write(fp, data)
        except OSError:
            return
        self._write_meta(fp, meta)
        with self._lock:
            self._writes_since_trim += 1
            due = self._writes_since_trim >= 200
            if due:
                self._writes_since_trim = 0
        if due:
            self.trim()

    def put(self, z, x, y, data: bytes) -> bool:
        """Store a tile from elsewhere (imports). Rejects bad coordinates and non-PNG data."""
        if not valid_tile(z, x, y) or not is_png(data) or len(data) > MAX_TILE_BYTES:
            return False
        fp = self.path(z, x, y)
        self._store(fp, data, {'fetched': self.clock(), 'source': 'import'})
        return os.path.isfile(fp)

    # size
    def _files(self):
        for root, _dirs, files in os.walk(self.cache_dir):
            for name in files:
                if name.endswith('.png'):
                    fp = os.path.join(root, name)
                    try:
                        st = os.stat(fp)
                    except OSError:
                        continue
                    yield fp, st.st_size, max(st.st_atime, st.st_mtime)

    def size(self) -> int:
        return sum(s for _fp, s, _t in self._files())

    def trim(self, max_bytes: int | None = None) -> int:
        """Evict oldest-used tiles until the cache is under 90% of the cap. Returns bytes freed."""
        cap = self.max_bytes if max_bytes is None else max_bytes
        if not cap:
            return 0
        files = list(self._files())
        total = sum(s for _fp, s, _t in files)
        if total <= cap:
            return 0
        target = int(cap * 0.9)
        freed = 0
        for fp, s, _t in sorted(files, key=lambda f: f[2]):
            if total - freed <= target:
                break
            for p in (fp, self._meta_path(fp)):
                try:
                    os.unlink(p)
                except OSError:
                    pass
            freed += s
        return freed

    # areas
    def estimate_area(self, bbox, zooms) -> AreaEstimate:
        zooms = [z for z in zooms if 0 <= z <= MAX_ZOOM]
        total = count_area(bbox, zooms)
        cached = 0
        if total <= MAX_AREA_TILES * 4:
            cached = sum(1 for z, x, y in area_tiles(bbox, zooms) if os.path.isfile(self.path(z, x, y)))
        return AreaEstimate(total, cached, (total - cached) * AVG_TILE_BYTES)

    def bulk_allowed(self) -> bool:
        try:
            url = urllib.parse.urlsplit(self.upstream.format(z=0, x=0, y=0))
            host = (url.hostname or '').rstrip('.')
            if not host or url.scheme not in ('http', 'https'):
                return False
        except (ValueError, KeyError, IndexError, AttributeError):
            return False
        return not any(host == h or host.endswith('.' + h) for h in NO_BULK_HOSTS)

    def download_area(self, bbox, zooms, progress=None, stop=None, delay: float = 0.0) -> DownloadResult:
        """Save an area for offline use. progress(done, total) is called per tile;
        stop() returning True ends early. Raises PermissionError for a server whose
        policy forbids bulk downloads and ValueError for an oversized area."""
        if not self.bulk_allowed():
            raise PermissionError('This tile server does not allow bulk downloads. '
                                  'Set a tile server of your own, or one that allows it, in Settings.')
        zooms = [z for z in zooms if 0 <= z <= MAX_ZOOM]
        total = count_area(bbox, zooms)
        if total > MAX_AREA_TILES:
            raise ValueError('That area is %d tiles; the limit is %d. Pick a smaller area or fewer zoom levels.'
                             % (total, MAX_AREA_TILES))
        res = DownloadResult()
        opener = urllib.request.build_opener(_AreaRedirect()).open
        for i, (z, x, y) in enumerate(area_tiles(bbox, zooms), 1):
            if stop and stop():
                res.stopped = True
                break
            if self.cached(z, x, y) is not None:
                res.cached += 1
            else:
                if self.offline:
                    res.stopped = True
                    res.errors.append('tile server unreachable or asked us to wait')
                    break
                if self.get(z, x, y, opener=opener) is not None and self.cached(z, x, y) is not None:
                    res.fetched += 1
                    if delay:
                        time.sleep(delay)
                else:
                    res.failed += 1
            if progress:
                progress(i, total)
        return res

    # imports
    def import_mbtiles(self, path: str, progress=None) -> int:
        """Copy PNG tiles from an MBTiles file (TMS y is flipped). Returns tiles imported."""
        con = sqlite3.connect('file:%s?mode=ro' % urllib.parse.quote(os.path.abspath(path)), uri=True)
        n = 0
        try:
            rows = con.execute('SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles')
            for z, x, tms_y, data in rows:
                y = (1 << int(z)) - 1 - int(tms_y)
                if self.put(z, x, y, bytes(data)):
                    n += 1
                    if progress and n % 100 == 0:
                        progress(n)
        finally:
            con.close()
        self.trim()
        return n

    def import_folder(self, root: str) -> int:
        """Copy tiles from a z/x/y.png folder tree. Returns tiles imported."""
        n = 0
        for dirpath, _dirs, files in os.walk(root):
            rel = os.path.relpath(dirpath, root).split(os.sep)
            if len(rel) != 2:
                continue
            for name in files:
                if not name.endswith('.png'):
                    continue
                try:
                    z, x, y = int(rel[0]), int(rel[1]), int(name[:-4])
                    with open(os.path.join(dirpath, name), 'rb') as fh:
                        data = fh.read(MAX_TILE_BYTES + 1)
                except (ValueError, OSError):
                    continue
                if self.put(z, x, y, data):
                    n += 1
        self.trim()
        return n


def _retry_after(value, default: float) -> float:
    if not value:
        return default
    try:
        return max(1.0, min(3600.0, float(value)))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value).timestamp()
        return max(1.0, min(3600.0, when - time.time()))
    except (TypeError, ValueError):
        return default
