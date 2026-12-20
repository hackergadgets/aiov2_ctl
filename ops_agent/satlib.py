"""
Weather satellites: the orbit data, and the passes over the kit.

Meteor-M LRPT on 137.9 MHz is the one weather picture still worth chasing. NOAA-15, 18 and 19 stopped sending
APT pictures in 2025, so they are not listed. Meteor-M N2-4 works fully; N2-3 is weak because its antenna did not
deploy properly. Orbit data comes from Celestrak's weather group, fetched about once a day and kept in
~/.cache/ops-agent/weather.tle (written atomically, and the old file is kept if a fetch fails). Pass prediction
uses python3-ephem, which is optional: without it pass prediction says so and everything else still works.
Receive only.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
TLE data is Celestrak's. Satellite frequencies and SatDump pipeline names are facts.

Changes from Spectral: passes are cached per orbit file, place and day rather than recomputed on every screen
refresh; a countdown and compass helpers for the screen; a SatDump argv builder that records at a capped sample
rate and runs at nice 10, so the CM4 is not swamped during a pass.
"""
import calendar
import math
import os
import re
import time
import tempfile
import urllib.request

TLE_URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=weather&FORMAT=tle"
TLE_FILE = os.path.expanduser("~/.cache/ops-agent/weather.tle")
TLE_MAX_AGE = 20 * 3600            # fetch again after this many seconds; orbit data ages a day or two well
MAX_DOWNLOAD = 400000
USER_AGENT = "ops-agent/1.0 (weather satellite passes)"

# (shown name, how Celestrak names it, NORAD number, frequency in Hz, SatDump pipeline, a note)
SATS = [
    ("Meteor-M2 4", r"METEOR[- ]?M2[- ]?4\b", 59051, 137900000, "meteor_m2-x_lrpt", ""),
    ("Meteor-M2 3", r"METEOR[- ]?M2[- ]?3\b", 57166, 137900000, "meteor_m2-x_lrpt",
     "weak: its antenna did not deploy"),
]

APT_NOTE = "NOAA APT is no longer sent (NOAA-15, 18 and 19 stopped in 2025); Meteor-M LRPT is what works."

SATDUMP_SAMPLE_RATE = 1_000_000    # capped for the CM4; LRPT needs well under this
SATDUMP_NICE = 10

_JD_UNIX = 2440587.5
_DJD_OFFSET = 2415020.0            # ephem's dates are Dublin Julian days


def have_ephem():
    try:
        import ephem  # noqa: F401
    except ImportError:
        return False
    return True


def fetch_tle(path=TLE_FILE, url=TLE_URL, max_age=TLE_MAX_AGE, timeout=20, opener=None, validate=None):
    """The orbit data file, fetched again when older than max_age; the old one is kept if fetching fails.
    Returns (path or None, age in seconds or None, what happened)."""
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        age = None
    if age is not None and 0 <= age < max_age:
        return path, age, "cached"
    opener = opener or urllib.request.urlopen
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with opener(req, timeout=timeout) as resp:
            data = resp.read(MAX_DOWNLOAD + 1)
        if len(data) > MAX_DOWNLOAD:
            raise ValueError("oversized orbit data")
        text = data.decode("ascii", "replace")
        if validate is not None:
            validate(text)
        elif text.count("\n1 ") < 3 or text.count("\n2 ") < 3:
            raise ValueError("not orbit data")
        folder = os.path.dirname(path) or "."
        os.makedirs(folder, exist_ok=True)
        # A manual refresh and a CLI refresh can overlap. Never share a staging file.
        tmp = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=folder, delete=False, encoding="ascii", errors="replace") as f:
                tmp = f.name
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
        return path, 0.0, "fetched"
    except (OSError, ValueError) as exc:
        if age is not None:
            return path, age, "kept the last (%s)" % exc.__class__.__name__
        return None, None, "no orbit data (%s)" % exc.__class__.__name__


def parse_tle_text(text):
    """{shown name: (title, line1, line2)} for the satellites in SATS found in the text."""
    lines = [ln.rstrip() for ln in text.splitlines()]
    out = {}
    for i in range(len(lines) - 2):
        t, l1, l2 = lines[i], lines[i + 1], lines[i + 2]
        if not (l1.startswith("1 ") and l2.startswith("2 ")) or t.startswith(("1 ", "2 ")):
            continue
        try:
            norad = int(l1[2:7])
        except ValueError:
            continue
        for name, rx, num, _f, _p, _n in SATS:
            if name not in out and (re.search(rx, t.upper()) or norad == num):
                out[name] = (t.strip(), l1, l2)
    return out


def read_tle(path):
    with open(path, encoding="ascii", errors="replace") as f:
        return parse_tle_text(f.read())


def tle_epoch_age(l1, now=None):
    """Days since the orbit data's epoch."""
    now = time.time() if now is None else now
    yy, day = int(l1[18:20]), float(l1[20:32])
    year = 2000 + yy if yy < 57 else 1900 + yy
    epoch = calendar.timegm((year, 1, 1, 0, 0, 0)) + (day - 1) * 86400
    return (now - epoch) / 86400.0


def _to_unix(d):
    return (float(d) + _DJD_OFFSET - _JD_UNIX) * 86400.0


def passes(tles, lat, lon, start=None, hours=24.0, min_el=10.0, alt=10.0):
    """The passes of the satellites over the place in the next `hours`, highest point at least min_el degrees,
    in time order: dicts with sat, aos, tca, los (Unix times), max_el, az_aos, az_los, secs, dir, day, freq,
    pipeline, note, id. Raises ImportError without python3-ephem."""
    import ephem
    start = time.time() if start is None else start
    end = start + hours * 3600
    out = []
    sun = ephem.Sun()
    for name, _rx, _num, freq, pipe, note in SATS:
        if name not in tles:
            continue
        t, l1, l2 = tles[name]
        sat = ephem.readtle(t, l1, l2)
        obs = ephem.Observer()
        obs.lat, obs.lon, obs.elevation = str(lat), str(lon), alt
        obs.pressure = 0                         # no refraction: the radio horizon is what matters
        obs.date = ephem.Date(start / 86400.0 + _JD_UNIX - _DJD_OFFSET)
        for _guard in range(60):
            try:
                aos, az_a, tca, alt_max, los, az_l = obs.next_pass(sat)
            except (ValueError, TypeError):
                break
            if aos is None or los is None or tca is None:
                break
            ta, tl, tc = _to_unix(aos), _to_unix(los), _to_unix(tca)
            if ta > end:
                break
            el = math.degrees(float(alt_max))
            if el >= min_el and tl > start:
                o2 = obs.copy()
                o2.date = tca
                sun.compute(o2)
                a1, a2 = math.degrees(float(az_a)), math.degrees(float(az_l))
                north_first = math.cos(math.radians(a1)) > 0
                out.append({"sat": name, "aos": round(ta), "tca": round(tc), "los": round(tl),
                            "max_el": round(el, 1), "az_aos": round(a1), "az_los": round(a2),
                            "secs": round(tl - ta),
                            "dir": "north to south" if north_first else "south to north",
                            "day": math.degrees(float(sun.alt)) > -6, "freq": freq, "pipeline": pipe,
                            "note": note, "id": "%s-%d" % (name.replace(" ", "").lower(), round(ta))})
            obs.date = ephem.Date(los + ephem.minute)
    out.sort(key=lambda p: p["aos"])
    return out


class PassCache:
    """Passes worked out once per orbit file, place (to about 1 km) and UTC day, not on every refresh.
    The window runs from the start of the day for `hours`, so passes already over are filtered on read."""

    def __init__(self, hours=36.0, min_el=10.0, compute=None, clock=time.time):
        self.hours = hours
        self.min_el = min_el
        self.compute = compute or passes
        self.clock = clock
        self._key = None
        self._passes = []

    def get(self, tles, lat, lon, tle_stamp=None, now=None):
        now = self.clock() if now is None else now
        day = int(now // 86400)
        key = (tle_stamp, round(float(lat), 2), round(float(lon), 2), day, self.min_el)
        if key != self._key:
            self._passes = self.compute(tles, lat, lon, start=day * 86400.0,
                                        hours=self.hours + 24.0, min_el=self.min_el)
            self._key = key
        limit = now + self.hours * 3600
        return [p for p in self._passes if p["los"] > now and p["aos"] < limit]


def compass(az):
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int((az % 360) / 45.0 + 0.5) % 8]


def countdown(seconds):
    """'in 1 h 05 min', 'in 4 min', 'now' for the screen."""
    s = int(seconds)
    if s <= 0:
        return "now"
    h, m = divmod((s + 59) // 60, 60)
    return "in %d h %02d min" % (h, m) if h else "in %d min" % m


def pass_words(p, now=None):
    """One line for the screen or the CLI."""
    now = time.time() if now is None else now
    when = countdown(p["aos"] - now) if p["aos"] > now else "on now"
    line = "%s %s: up to %.0f deg, %s to %s, %d min, %s" % (
        p["sat"], when, p["max_el"], compass(p["az_aos"]), compass(p["az_los"]), round(p["secs"] / 60.0),
        "daylight" if p["day"] else "dark (infrared only)")
    return line + ("; " + p["note"] if p.get("note") else "")


def satdump_command(pipeline, out_dir, freq_hz=137900000, samplerate=SATDUMP_SAMPLE_RATE, gain_db=None,
                    ppm=0, nice=SATDUMP_NICE):
    """argv for a live SatDump LRPT decode at a capped sample rate and nice 10. Never a shell string."""
    if not re.fullmatch(r"[a-z0-9_\-]+", pipeline or ""):
        raise ValueError("bad SatDump pipeline name")
    rate = min(int(samplerate), SATDUMP_SAMPLE_RATE)
    argv = ["nice", "-n", str(int(nice)), "satdump", "live", pipeline, str(out_dir),
            "--source", "rtlsdr", "--samplerate", str(rate), "--frequency", str(int(freq_hz))]
    if gain_db is not None:
        argv += ["--gain", str(float(gain_db))]
    if ppm:
        argv += ["--ppm_correction", str(int(ppm))]
    return argv


def tle_checksum(line):
    s = 0
    for ch in line[:68]:
        if ch.isdigit():
            s += int(ch)
        elif ch == "-":
            s += 1
    return s % 10


def made_up_tle(name, norad, epoch_unix, incl=98.7, raan=120.0, ecc=0.0005, argp=90.0, ma=0.0, mm=14.21):
    """A made-up orbit (for the tests): two TLE lines with right checksums."""
    tm = time.gmtime(epoch_unix)
    day = tm.tm_yday + (tm.tm_hour * 3600 + tm.tm_min * 60 + tm.tm_sec) / 86400.0
    l1 = "1 %05dU 24001A   %02d%012.8f  .00000000  00000-0  00000-0 0  999" % (norad, tm.tm_year % 100, day)
    l2 = "2 %05d %8.4f %8.4f %07d %8.4f %8.4f %11.8f%5d" % (norad, incl, raan, int(round(ecc * 1e7)), argp, ma, mm, 1)
    l1, l2 = l1[:68], l2[:68]
    return name, l1 + str(tle_checksum(l1)), l2 + str(tle_checksum(l2))
