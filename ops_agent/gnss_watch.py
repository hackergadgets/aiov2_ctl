"""
GNSS jamming and spoofing warnings from what gpsd already reports.

Jamming shows as many satellites losing signal at once: a broad, simultaneous drop of C/N0 against each satellite's
own recent baseline. A single satellite fading is just a tree or a roof; most of the sky fading together is not.
Spoofing is harder to prove, so it is reported as indicators: signals that are too strong and too even across
satellites (a single transmitter on the ground, not a sky full of them at different elevations), a position that
moves faster than anything we could be riding in, and a GNSS time that disagrees with the RTC or system clock.

Pure logic, testable without a screen or a receiver: feed it SKY satellite lists (raw gpsd dicts or the
GPS.sky_data rows) and TPV dicts with a timestamp, then ask for the verdicts. Receive only; nothing here transmits.
"""
import math
import statistics
import time
from dataclasses import dataclass

BASELINE_ALPHA = 0.1            # weight of each new clean reading in a satellite's rolling baseline
BASELINE_MIN_SAMPLES = 5        # readings before a satellite's baseline is trusted
BASELINE_FORGET_S = 600.0       # a satellite not heard for this long starts afresh
DROP_DB = 6.0                   # a fall of this many dB below baseline counts as a drop
JAM_MIN_SATS = 4                # satellites with a baseline needed before judging jamming
JAM_FRACTION = 0.6              # share of those satellites that must drop together
STRONG_DBHZ = 50.0              # open sky rarely gives a median above this
EVEN_SPREAD_DB = 1.5            # real skies spread wider than this across satellites
EVEN_MIN_SATS = 5
MAX_SPEED_MS = 350.0            # faster than an airliner on the ground track is not believable
JUMP_MIN_M = 500.0              # ignore jitter below this when judging position jumps
CLOCK_OFFSET_S = 2.0            # GNSS time this far from the system clock is suspicious
CLOCK_STEP_S = 2.0              # the offset changing by this much between fixes is a time jump
EARTH_RADIUS_M = 6371000.0


@dataclass(frozen=True)
class Verdict:
    kind: str       # "jamming", "spoofing" or "clock"
    level: str      # "warning" or "notice"
    reason: str     # plain words for the GPS tab and notifications


def haversine_m(lat1, lon1, lat2, lon2):
    """Great circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def parse_gps_time(value):
    """Seconds since the epoch from a gpsd ISO 8601 time string, or None."""
    if not isinstance(value, str) or not value:
        return None
    from datetime import datetime
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _sat_key(sat):
    for key in ("PRN", "prn", "svid"):
        if sat.get(key) is not None:
            return (sat.get("gnssid"), sat.get(key))
    return None


def _ss(sat):
    ss = sat.get("ss")
    if isinstance(ss, (int, float)) and not isinstance(ss, bool) and ss > 0:
        return float(ss)
    return None


class GnssWatch:
    """Rolling C/N0 baselines plus position and clock history, giving jamming and spoofing verdicts."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.baselines = {}       # key -> [mean, samples, last_seen]
        self.sky_verdicts = []
        self.tpv_verdicts = []
        self._last_fix = None     # (lat, lon, gnss_time or receipt time)
        self._last_offset = None

    def feed_sky(self, satellites, now=None):
        """Take one SKY satellite list and update the sky verdicts."""
        now = self.clock() if now is None else now
        current = {}
        for sat in satellites or []:
            if isinstance(sat, dict):
                key, ss = _sat_key(sat), _ss(sat)
                if key is not None and ss is not None:
                    current[key] = ss
        for key, entry in list(self.baselines.items()):
            if now - entry[2] > BASELINE_FORGET_S:
                del self.baselines[key]

        trusted = {k: v for k, v in self.baselines.items() if v[1] >= BASELINE_MIN_SAMPLES}
        dropped = []
        for key, entry in trusted.items():
            ss = current.get(key)
            if ss is None or entry[0] - ss >= DROP_DB:
                dropped.append(entry[0] - (ss or 0.0) if ss is not None else None)
        verdicts = []
        jammed = len(trusted) >= JAM_MIN_SATS and len(dropped) >= JAM_FRACTION * len(trusted)
        if jammed:
            falls = [d for d in dropped if d is not None]
            lost = len(dropped) - len(falls)
            parts = []
            if falls:
                parts.append(f"{len(falls)} fell by a median {statistics.median(falls):.0f} dB")
            if lost:
                parts.append(f"{lost} lost entirely")
            verdicts.append(Verdict("jamming", "warning",
                                    f"Likely jamming: {len(dropped)} of {len(trusted)} satellites dropped at once "
                                    f"({', '.join(parts)})."))

        values = list(current.values())
        if len(values) >= JAM_MIN_SATS and statistics.median(values) > STRONG_DBHZ:
            verdicts.append(Verdict("spoofing", "notice",
                                    f"Possible spoofing: signals are unusually strong "
                                    f"(median {statistics.median(values):.0f} dB-Hz)."))
        if len(values) >= EVEN_MIN_SATS:
            spread = max(values) - min(values)
            if spread < EVEN_SPREAD_DB:
                verdicts.append(Verdict("spoofing", "notice",
                                        f"Possible spoofing: {len(values)} satellites all within {spread:.1f} dB "
                                        f"of each other, real skies vary more."))
        self.sky_verdicts = verdicts

        # Only learn from readings that look normal, so a jammer or spoofer does not become the baseline.
        if not jammed and not verdicts:
            for key, ss in current.items():
                entry = self.baselines.get(key)
                if entry is None:
                    self.baselines[key] = [ss, 1, now]
                else:
                    entry[0] += BASELINE_ALPHA * (ss - entry[0]) if entry[1] >= BASELINE_MIN_SAMPLES \
                        else (ss - entry[0]) / (entry[1] + 1)
                    entry[1] += 1
                    entry[2] = now
        else:
            for key in current:
                if key in self.baselines:
                    self.baselines[key][2] = now
        return verdicts

    def feed_tpv(self, tpv, now=None):
        """Take one TPV report and update the position and clock verdicts."""
        now = self.clock() if now is None else now
        verdicts = []
        if not isinstance(tpv, dict):
            self.tpv_verdicts = verdicts
            return verdicts
        gnss_t = parse_gps_time(tpv.get("time"))
        if gnss_t is not None:
            offset = gnss_t - now
            if abs(offset) > CLOCK_OFFSET_S:
                verdicts.append(Verdict("clock", "notice",
                                        f"GNSS time is {offset:+.0f} s from the system clock."))
            if self._last_offset is not None and abs(offset - self._last_offset) > CLOCK_STEP_S:
                verdicts.append(Verdict("spoofing", "warning",
                                        f"Possible spoofing: GNSS time jumped {offset - self._last_offset:+.0f} s "
                                        f"against the system clock."))
            self._last_offset = offset

        speed = tpv.get("speed")
        if isinstance(speed, (int, float)) and speed > MAX_SPEED_MS:
            verdicts.append(Verdict("spoofing", "warning",
                                    f"Possible spoofing: reported speed {speed:.0f} m/s is not believable."))
        lat, lon = tpv.get("lat"), tpv.get("lon")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (tpv.get("mode") or 0) >= 2:
            # time the hop by the system clock, so a faked GNSS time cannot hide a jump
            if self._last_fix is not None:
                plat, plon, pt = self._last_fix
                dist = haversine_m(plat, plon, lat, lon)
                dt = max(now - pt, 1.0)
                if dist > JUMP_MIN_M and dist / dt > MAX_SPEED_MS:
                    verdicts.append(Verdict("spoofing", "warning",
                                            f"Possible spoofing: position jumped {dist / 1000:.1f} km in {dt:.0f} s "
                                            f"({dist / dt:.0f} m/s)."))
            self._last_fix = (lat, lon, now)
        self.tpv_verdicts = verdicts
        return verdicts

    def verdicts(self):
        """Every current verdict, warnings first."""
        allv = self.sky_verdicts + self.tpv_verdicts
        return sorted(allv, key=lambda v: v.level != "warning")
