"""Space weather for HF propagation (#472): solar flux, K-index and the grey line.

Pure Python, no Qt. Fetches NOAA SWPC's public JSON when online, keeps the last good reading in a small
cache so the panel still has something to show offline, and turns the numbers into a rough band summary
using the usual SFI/Kp rule of thumb. The grey line comes from the NOAA solar-position formula.
"""
import json
import math
import os
import tempfile
import time
import urllib.request
from datetime import datetime, timezone

KP_3H_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
KP_1M_URL = "https://services.swpc.noaa.gov/json/planetary_k_index_1m.json"
F107_URL = "https://services.swpc.noaa.gov/json/f107_cm_flux.json"
TIMEOUT = 10
STALE_SECONDS = 3 * 3600          # older than this, an online panel fetches again on opening
BANDS = ("80/40 m", "30/20 m", "17-10 m")
GREY_LOW, GREY_HIGH = -6.0, 6.0   # civil twilight either side of the horizon


def cache_path(home=None):
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "spaceweather.json")


def fetch_json(url, timeout=TIMEOUT):
    """GET a URL and decode its JSON body. Raises on network or decode errors."""
    req = urllib.request.Request(url, headers={"User-Agent": "aiov2_ctl spaceweather"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _num(value):
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _rows(data):
    """Rows as dicts, whether SWPC sent a list of dicts or a header row followed by lists."""
    if not isinstance(data, list) or not data:
        return []
    if isinstance(data[0], list):
        header = [str(h) for h in data[0]]
        return [dict(zip(header, row)) for row in data[1:] if isinstance(row, list)]
    return [row for row in data if isinstance(row, dict)]


def _reading(rows, *keys):
    """The value of the first present key in the newest row (by time_tag) that has one."""
    best = None
    for row in rows:
        for key in keys:
            v = _num(row.get(key))
            if v is not None:
                tag = str(row.get("time_tag") or "")
                if best is None or tag >= best[0]:
                    best = (tag, v)
                break
    if best is None:
        return None, None
    try:
        stamp = datetime.fromisoformat(best[0].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return best[1], stamp.timestamp()
    except (ValueError, OSError, OverflowError):
        return best[1], None


def _latest(rows, *keys):
    return _reading(rows, *keys)[0]


def parse_kp_3h(data):
    """(kp, a) from the planetary K-index 3-hour product."""
    rows = _rows(data)
    return _latest(rows, "Kp", "kp", "kp_index"), _latest(rows, "a_running", "a")


def parse_kp_1m(data):
    """The latest estimated Kp from the 1-minute product."""
    return _latest(_rows(data), "estimated_kp", "kp_index", "kp")


def parse_f107(data):
    """The latest 10.7 cm solar flux (SFI)."""
    return _latest(_rows(data), "flux", "f107")


def parse(kp_3h, kp_1m, f107, now=None):
    """Combine the three products into {sfi, kp, a, fetched_at}. The 1-minute Kp wins when present."""
    rows = _rows(kp_3h)
    kp, kp_at = _reading(_rows(kp_1m), "estimated_kp", "kp_index", "kp")
    kp3, at3 = _reading(rows, "Kp", "kp", "kp_index")
    if kp is None or (at3 is not None and (kp_at is None or kp_at < at3)):
        kp, kp_at = kp3, at3
    sfi, sfi_at = _reading(_rows(f107), "flux", "f107")
    if sfi is None or sfi <= 0 or kp is None or not 0 <= kp <= 9:
        raise ValueError("no complete space weather reading")
    return {"sfi": sfi, "kp": kp, "a": _latest(rows, "a_running", "a"),
            "sfi_at": sfi_at, "kp_at": kp_at, "fetched_at": time.time() if now is None else now}


def fetch(fetcher=fetch_json, timeout=TIMEOUT, now=None):
    """Fetch and parse all three products. Either Kp feed can supply the reading."""
    try:
        kp_3h = fetcher(KP_3H_URL, timeout)
    except (OSError, ValueError):
        kp_3h = None
    try:
        kp_1m = fetcher(KP_1M_URL, timeout)
    except Exception:
        kp_1m = None
    f107 = fetcher(F107_URL, timeout)
    return parse(kp_3h, kp_1m, f107, now=now)


def save_cache(data, path=None):
    """Write the reading atomically (temp file then rename) so a crash never leaves half a cache."""
    path = path or cache_path()
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".spaceweather.", dir=folder)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def load_cache(path=None, now=None):
    """(data, age_seconds) from the cache, or (None, None) when there is none or it is unreadable."""
    try:
        with open(path or cache_path()) as fh:
            data = json.load(fh)
        fetched = _num(data["fetched_at"])
        if fetched is None or not (_num(data["sfi"]) > 0 and 0 <= _num(data["kp"]) <= 9):
            return None, None
        for key in ("sfi", "kp", "a", "kp_at", "sfi_at"):
            if key in data:
                data[key] = _num(data[key])
    except (OSError, ValueError, KeyError, TypeError):
        return None, None
    now = time.time() if now is None else now
    return data, max(0.0, now - fetched)


def age_text(seconds):
    if seconds is None:
        return "no data yet"
    s = int(max(0, seconds))
    if s < 60:
        return "just now"
    if s < 3600:
        return "%d min old" % (s // 60)
    if s < 48 * 3600:
        return "%dh old" % (s // 3600)
    return "%d days old" % (s // 86400)


def is_online(route_file="/proc/net/route"):
    """True when the kernel has a default route; cheap and never touches the network."""
    try:
        with open(route_file) as fh:
            next(fh, None)
            for line in fh:
                parts = line.split()
                if len(parts) > 3 and parts[1] == "00000000" and int(parts[3], 16) & 2:
                    return True
    except (OSError, ValueError):
        return False
    return False


_LEVELS = ("poor", "fair", "good")


def _down(rating, steps):
    return _LEVELS[max(0, _LEVELS.index(rating) - steps)]


def band_summary(sfi, kp, is_day):
    """Rough rating for each band in BANDS. Low bands favour night and quiet geomagnetics; high bands need
    flux and daylight. A disturbed field (Kp 5+) costs one step, a storm (Kp 7+) two."""
    sfi = sfi or 0
    kp = 0 if kp is None else kp
    if is_day:
        low = "fair"
        mid = "good" if sfi >= 90 else "fair" if sfi >= 70 else "poor"
        high = "good" if sfi >= 150 else "fair" if sfi >= 110 else "poor"
    else:
        low = "good"
        mid = "fair" if sfi >= 120 else "poor"
        high = "fair" if sfi >= 180 else "poor"
    penalty = 2 if kp >= 7 else 1 if kp >= 5 else 0
    if kp >= 4 and not penalty:
        low = _down(low, 1)            # the low bands get noisy first
    return dict(zip(BANDS, (_down(low, penalty), _down(mid, penalty), _down(high, penalty))))


def solar_elevation(lat, lon, utc):
    """Solar elevation in degrees (no refraction) from the NOAA general solar position formula."""
    if utc.tzinfo is not None:
        utc = utc.astimezone(timezone.utc).replace(tzinfo=None)
    year_days = 366 if (utc.year % 4 == 0 and (utc.year % 100 != 0 or utc.year % 400 == 0)) else 365
    doy = utc.timetuple().tm_yday
    hour = utc.hour + utc.minute / 60 + utc.second / 3600
    g = 2 * math.pi / year_days * (doy - 1 + (hour - 12) / 24)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    tst = hour * 60 + eqtime + 4 * lon
    ha = math.radians(tst / 4 - 180)
    la = math.radians(lat)
    cz = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, cz))))


def greyline(lat, lon, utc=None):
    """{elevation, in_grey_line, text} for a position at a UTC time (now when None)."""
    utc = utc or datetime.now(timezone.utc)
    el = solar_elevation(lat, lon, utc)
    grey = GREY_LOW <= el <= GREY_HIGH
    if grey:
        text = "In grey line (sun %+.1f deg)" % el
    elif el > 0:
        text = "Daylight (sun %+.1f deg)" % el
    else:
        text = "Night (sun %+.1f deg)" % el
    return {"elevation": el, "in_grey_line": grey, "is_day": el > 0, "text": text}
