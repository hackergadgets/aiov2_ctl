"""
Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.

Fox hunt helper: turns the receiver's signal level into a direction finder.

Spectral worked this out in QML (a peak hold and a warmer or colder trend from the last 24 levels, comparing the
newer half's mean with the older half's and calling a change of 1.5 dB either way). That logic lives here now as
a pure class the app and the CLI can share, with smoothing, a pitch for an audible level tone, a hint to step the
attenuator in before the receiver saturates near the transmitter, a heading from GPS movement, and a trail of
level against position for a heat map. Receive only: nothing here transmits.
"""
import collections
import math
import time

HIST = 24                     # levels kept for the trend, as Spectral
TREND_DB = 1.5                # newer half against older half, as Spectral
MIN_TREND = 6
SMOOTH = 0.3                  # exponential smoothing of the level, 0 to 1 (1 = none)
SATURATE_DB = -3.0            # within this of full scale: step the attenuator in
TONE_LO_HZ, TONE_HI_HZ = 300.0, 1500.0
LEVEL_LO_DB, LEVEL_HI_DB = -100.0, 0.0
MIN_MOVE_M = 5.0              # GPS moves shorter than this give no heading (fix jitter)
TRAIL = 2000


def distance_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360.0


class FoxHunt:
    """Feed it levels in dB (and positions when there is a fix); read state() for the meter."""

    def __init__(self, smooth=SMOOTH, clock=time.time):
        self.smooth = float(smooth)
        self.clock = clock
        self.reset()

    def reset(self):
        """Clear the peak, the trend and the heading. The trail is kept; clear_trail() drops it."""
        self.level = None
        self.peak = None
        self.peak_at = None
        self.hist = collections.deque(maxlen=HIST)
        self.saturating = False
        self.heading = None
        self._last_fix = None
        self.attenuation_db = getattr(self, "attenuation_db", 0.0)
        if not hasattr(self, "trail"):
            self.trail = collections.deque(maxlen=TRAIL)

    def clear_trail(self):
        self.trail.clear()

    def set_attenuation(self, db):
        """The attenuator step now in use; levels are reported with it added back, so the trend stays honest."""
        self.attenuation_db = float(db)

    def feed(self, level_db, lat=None, lon=None, t=None):
        t = self.clock() if t is None else t
        raw = float(level_db)
        corrected = raw + self.attenuation_db
        self.level = corrected if self.level is None else self.level + self.smooth * (corrected - self.level)
        self.hist.append(self.level)
        if self.peak is None or self.level > self.peak:
            self.peak, self.peak_at = self.level, (lat, lon) if lat is not None and lon is not None else None
        self.saturating = raw > SATURATE_DB
        if lat is not None and lon is not None:
            lat, lon = float(lat), float(lon)
            self.trail.append((t, lat, lon, round(self.level, 1)))
            if self._last_fix is None:
                self._last_fix = (lat, lon)
            elif distance_m(self._last_fix[0], self._last_fix[1], lat, lon) >= MIN_MOVE_M:
                self.heading = round(bearing_deg(self._last_fix[0], self._last_fix[1], lat, lon), 0)
                self._last_fix = (lat, lon)
        return self.state()

    def feed_snr(self, snr, fix):
        """Spectrum values are dB above noise. They cannot indicate full-scale clipping."""
        if fix is None:
            self.heading = self._last_fix = None
        if snr is not None and math.isfinite(snr):
            lat, lon = fix or (None, None)
            self.feed(snr, lat, lon)
            self.saturating = False
        return self.state()

    def trend(self):
        h = list(self.hist)
        if len(h) < MIN_TREND:
            return "steady"
        mid = len(h) // 2
        d = sum(h[mid:]) / (len(h) - mid) - sum(h[:mid]) / mid
        return "warmer" if d > TREND_DB else "colder" if d < -TREND_DB else "steady"

    def tone_hz(self):
        """A pitch that rises with the level, for an audible meter you can hunt by ear."""
        if self.level is None:
            return None
        f = (self.level - LEVEL_LO_DB) / (LEVEL_HI_DB - LEVEL_LO_DB)
        f = min(1.0, max(0.0, f))
        return round(TONE_LO_HZ + f * (TONE_HI_HZ - TONE_LO_HZ), 0)

    def state(self):
        lv = None if self.level is None else round(self.level, 1)
        pk = None if self.peak is None else round(self.peak, 1)
        return {"level_db": lv, "peak_db": pk, "below_peak_db": None if lv is None else round(pk - lv, 1),
                "peak_at": self.peak_at, "trend": self.trend(), "tone_hz": self.tone_hz(),
                "heading": self.heading, "attenuation_db": self.attenuation_db,
                "saturating": bool(getattr(self, "saturating", False)), "trail_points": len(self.trail)}
