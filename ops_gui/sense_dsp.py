"""
The signal processing behind Wi-Fi sensing, in plain numpy so it stays cheap enough for a battery.

The ideas come from reading wifisense-pi (a motion score as dB over a self measured noise floor, hysteresis with
minimum on and off times), and from WiFi-Sense
(a robust, simple, always on filter). The pose and heart rate claims of RuView are not used: they do not hold up.

Everything here takes numbers and returns numbers, so it is tested with synthetic signals, no radio needed.
A "link" is any series of signal strength readings: the connected access point, one access point heard in monitor
mode, or the motion score from a Marauder board.
"""
import math

import numpy as np

RATE = 20.0                         # every link is resampled to this many readings a second
MOTION_BAND = (0.5, 9.0)            # Hz: walking, gesturing, a door opening
MOTION_ON_DB, MOTION_OFF_DB = 6.0, 3.5
MOTION_MIN_ON, MOTION_MIN_OFF = 0.6, 2.0          # seconds
PRESENCE_ON_DB, PRESENCE_OFF_DB = 5.0, 2.5
PRESENCE_MIN_ON, PRESENCE_MIN_OFF = 4.0, 10.0
CLASS_EDGES = ((18.0, "vigorous"), (10.0, "active"), (0.0, "subtle"))
QUIET_DB = 3.0                     # readings below this count as quiet and may nudge the floor


def resample(times, values, rate=RATE, end=None, span=None):
    """Uniform readings from irregular ones: (grid of times, values). Gaps longer than a second keep the last value."""
    t = np.asarray(times, dtype=float)
    v = np.asarray(values, dtype=float)
    ok = ~np.isnan(v)
    t, v = t[ok], v[ok]
    if len(t) < 2:
        return np.zeros(0), np.zeros(0)
    stop = t[-1] if end is None else end
    start = t[0] if span is None else max(t[0], stop - span)
    grid = np.arange(start, stop, 1.0 / rate)
    if len(grid) == 0:
        return grid, np.zeros(0)
    return grid, np.interp(grid, t, v)


def hampel(x, half=3, sigmas=3.0):
    """Replace readings that are far from their neighbours (spikes) with the neighbourhood median."""
    x = np.asarray(x, dtype=float)
    if len(x) < 2 * half + 1:
        return x.copy()
    padded = np.pad(x, half, mode="reflect")
    win = np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1)
    med = np.median(win, axis=1)
    mad = 1.4826 * np.median(np.abs(win - med[:, None]), axis=1)
    mad = np.maximum(mad, 1e-6)
    out = x.copy()
    bad = np.abs(x - med) > sigmas * mad
    out[bad] = med[bad]
    return out


def band_power(x, rate, lo, hi):
    """Power of the signal between lo and hi Hz (the mean is removed first, so a steady level reads zero)."""
    x = np.asarray(x, dtype=float)
    if len(x) < 8:
        return 0.0
    x = x - np.mean(x)
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2 / len(x)
    freqs = np.fft.rfftfreq(len(x), 1.0 / rate)
    sel = (freqs >= lo) & (freqs <= hi)
    return float(np.sum(spec[sel])) if sel.any() else 0.0


def to_db(power, floor):
    return 10.0 * math.log10(max(power, 1e-12) / max(floor, 1e-12))


def noise_floor(history, floor_min=0.02, percentile=50):
    """The quiet level: the median of band powers measured while the room was still."""
    vals = [h for h in history if h is not None]
    if not vals:
        return floor_min
    return max(float(np.percentile(vals, percentile)), floor_min)


def classify(db):
    for edge, name in CLASS_EDGES:
        if db >= edge:
            return name
    return "still"


class Gate:
    """On above one level, off below a lower one, and only after staying there for a minimum time."""

    def __init__(self, on_db, off_db, min_on, min_off):
        self.on_db, self.off_db, self.min_on, self.min_off = on_db, off_db, min_on, min_off
        self.state, self.held = False, 0.0

    def update(self, db, dt):
        if not self.state:
            self.held = self.held + dt if db >= self.on_db else 0.0
            if self.held >= self.min_on:
                self.state, self.held = True, 0.0
        else:
            self.held = self.held + dt if db <= self.off_db else 0.0
            if self.held >= self.min_off:
                self.state, self.held = False, 0.0
        return self.state


def fusion_db(window):
    """Multi-link motion from a T x K matrix of readings: how much of the variation is one shared wobble.

    The first singular component carries what all links share, which is what a body moving through the room does,
    while the rest is each link's own noise. Returns (energy of the first component, energy of the rest), per
    sample, so the caller can turn the ratio into dB against a floor."""
    m = np.asarray(window, dtype=float)
    if m.ndim != 2 or m.shape[0] < 16 or m.shape[1] < 1:
        return 0.0, 0.0
    m = m - m.mean(axis=0, keepdims=True)
    s = np.linalg.svd(m, compute_uv=False)
    total = float(np.sum(s ** 2))
    first = float(s[0] ** 2)
    return first / m.shape[0], (total - first) / m.shape[0]


SHARED_SPAN, SHARED_SLOW_SPAN = 6.0, 30.0        # seconds of readings the shared measure looks at
SHARED_STALE = 1.5                               # a link not heard for this long is left out, never held


def shared_window(links, now, span=SHARED_SPAN, rate=RATE, stale=SHARED_STALE):
    """The last `span` seconds of every link that is still being heard, on one grid, as a T x K matrix for
    fusion_db(). A link that has gone silent or has too little history is left out, so nothing is held or made up
    for it. None when fewer than two links are left: one link has nothing to agree with."""
    cols = []
    for link in links:
        if not link.times or now - link.times[-1] > stale:
            continue
        clean = hampel(link.values) if len(link.values) >= 7 else link.values
        _g, v = resample(link.times, clean, rate, end=now, span=span)
        if len(v) >= int(span * rate * 0.8):
            cols.append(v)
    if len(cols) < 2:
        return None
    n = min(len(c) for c in cols)
    return np.column_stack([c[-n:] for c in cols])


def agreement_ratio(window):
    """(shared wobble over each link's own, how many links took part) from a T x K matrix.

    Every link is first scaled to its own spread, so one loud link cannot pass for agreement: only links rising
    and falling together raise the ratio. A link that did not vary at all has nothing to share and is dropped.
    (None, links) when fewer than two links varied."""
    m = np.asarray(window, dtype=float)
    if m.ndim != 2 or m.shape[0] < 16:
        return None, 0
    m = m - m.mean(axis=0, keepdims=True)
    spread = m.std(axis=0)
    keep = spread > 1e-9
    k = int(keep.sum())
    if k < 2:
        return None, k
    first, rest = fusion_db(m[:, keep] / spread[keep])
    if first <= 0.0:
        return None, k
    return min(1e6, first / max(rest, 1e-9)), k


class SharedSense:
    """How much more the links vary together than they do in a quiet room, in dB.

    It is a measure of agreement between links and nothing else: it cannot say where anything is, and with one
    link there is nothing to measure, so it reads None."""

    def __init__(self):
        self.ratios, self.floor = [], None
        self.db, self.links = None, 0

    def update(self, links, now, quiet=True):
        """Recompute from the links' recent readings. `quiet` says the room reads quiet now, so this ratio may
        nudge the baseline. Returns dB over the baseline, or None when it cannot be measured."""
        links = list(links)
        slow = any(link.native < 2.0 for link in links)
        window = shared_window(links, now, SHARED_SLOW_SPAN if slow else SHARED_SPAN)
        ratio, self.links = agreement_ratio(window) if window is not None else (None, 0)
        if ratio is None:
            self.db = None
            return None
        if self.floor is None:
            self.ratios = (self.ratios + [ratio])[-1200:]
            floor = noise_floor(self.ratios, floor_min=1e-3)
        else:
            floor = self.floor
            if quiet:
                self.ratios = (self.ratios + [ratio])[-900:]
                if len(self.ratios) >= 30:
                    self.floor = noise_floor(self.ratios, floor_min=1e-3)
        self.db = to_db(ratio, floor)
        return self.db

    def freeze(self):
        """Learning is over: fix the baseline from what was measured, if anything was."""
        if self.ratios:
            self.floor = noise_floor(self.ratios, floor_min=1e-3)
            self.ratios = self.ratios[-300:]


class LinkSense:
    """One link's time series and its running motion score."""

    def __init__(self, name, native_rate=5.0, keep_s=120):
        self.name, self.native = name, native_rate
        self.times, self.values = [], []
        self.keep = keep_s
        self.powers = []                  # band powers measured while learning the room
        self.quiet = []                   # band powers measured while it was quiet, to follow slow drift
        self.floor, self.smooth = None, None
        self.db = 0.0
        self.total = 0                    # readings ever added, so a caller can tell how many are new
        hi = min(MOTION_BAND[1], 0.45 * native_rate)          # never ask for a band the source cannot see
        if native_rate < 2.0:
            # A slow source (one reading a second from monitor mode) only shows the slow wobble, so listen to
            # that part of the spectrum, over a longer window to get enough cycles of it.
            self.band, self.window = (0.03, max(0.2, hi)), 30.0
        else:
            self.band, self.window = (MOTION_BAND[0], max(MOTION_BAND[0] + 0.5, hi)), 6.0

    def add(self, t, value):
        if value is None:
            return
        self.times.append(t)
        self.values.append(value)
        self.total += 1
        cut = t - self.keep
        while self.times and self.times[0] < cut:
            self.times.pop(0)
            self.values.pop(0)

    def grid(self, seconds):
        # Remove spikes at the rate the readings really arrive, before resampling stretches them into ramps.
        clean = hampel(self.values) if len(self.values) >= 7 else self.values
        return resample(self.times, clean, span=seconds)

    def update(self, window_s=None):
        """Recompute the motion score in dB from the last few seconds. Returns it."""
        window_s = window_s or self.window
        g, v = self.grid(window_s)
        if len(v) < int(window_s * RATE * 0.8):
            return self.db
        power = band_power(v, RATE, *self.band)
        # Smooth the power a little before comparing it: one window of noisy readings jumps around by several dB.
        self.smooth = power if self.smooth is None else 0.6 * self.smooth + 0.4 * power
        if self.floor is None:
            self.powers = (self.powers + [self.smooth])[-1200:]
            self.db = to_db(self.smooth, noise_floor(self.powers))
        else:
            self.db = to_db(self.smooth, self.floor)
            if self.db < QUIET_DB:
                self.quiet = (self.quiet + [self.smooth])[-900:]
                if len(self.quiet) >= 30:
                    self.floor = noise_floor(self.quiet)
        return self.db

    def freeze(self):
        """Learning is over: fix the quiet level from what was measured, then only quiet readings may move it."""
        if self.powers:
            self.floor = noise_floor(self.powers)
            self.quiet = list(self.powers[-300:])

    def quiet_range(self, low=10, high=90):
        """(low, high) in dB over the quiet level: where the score normally sits while the room is still, from
        the same history the quiet level is learned from. None until there is enough of it."""
        vals = self.powers if self.floor is None else self.quiet
        if len(vals) < 5:
            return None
        floor = noise_floor(self.powers) if self.floor is None else self.floor
        return to_db(float(np.percentile(vals, low)), floor), to_db(float(np.percentile(vals, high)), floor)

    def reliability(self, seconds=10.0, now=None):
        """0 to 1: how steadily readings are arriving compared with what the source should deliver."""
        if not self.times:
            return 0.0
        now = self.times[-1] if now is None else now
        recent = [t for t in self.times if t > now - seconds]
        expected = self.native * seconds
        return float(min(1.0, len(recent) / expected)) if expected else 0.0


class SharpChange:
    """Notices one shape in the motion score: a sharp burst that drops straight to stillness and stays still.

    That is all it is, a shape in a signal. Signal strength cannot tell what made it, so it is only ever written
    in the page's log as "a sharp change, then still", with no guess at a cause and no notification."""

    def __init__(self, burst_db=16.0, still_db=3.0, drop_s=4.0, still_s=25.0, cooldown_s=180.0):
        self.burst_db, self.still_db, self.drop_s, self.still_s, self.cooldown_s = burst_db, still_db, drop_s, still_s, cooldown_s
        self.peak_at = None          # when the last burst was highest
        self.still_since = None
        self.quiet_until = -1e9

    def update(self, db, now):
        """Returns 'sharp_then_still' once, when the pattern completes, else None."""
        if now < self.quiet_until:
            return None
        if db >= self.burst_db:
            self.peak_at, self.still_since = now, None
            return None
        if self.peak_at is None:
            return None
        if db > self.still_db:
            # still disturbed after the burst: it only counts if it settles quickly, so give up once the drop time passes
            if now - self.peak_at > self.drop_s:
                self.peak_at, self.still_since = None, None
            self.still_since = None
            return None
        if self.still_since is None:
            if now - self.peak_at > self.drop_s * 2:
                self.peak_at = None
                return None
            self.still_since = now
        if now - self.still_since >= self.still_s:
            self.peak_at, self.still_since = None, None
            self.quiet_until = now + self.cooldown_s
            return "sharp_then_still"
        return None
