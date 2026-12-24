"""
The SDR tab: a spectrum and waterfall with the frequency drawn over it, and rows of big keys below for
tuning, modes, seek and scan, listening, volume, squelch and Bias-T.

It drives the same engine as the ops console (ops_agent.sdr.SDR), so both share one backend. The dongle
has a single owner, so the engine only runs while this tab is on screen and is stopped as soon as you
leave it. Receive only: nothing here can transmit.

Everything above build_panel is pure (layout sums, wording, squelch and seek logic), so it can be tested
without a screen or a dongle.
"""
import math
from functools import lru_cache
import os

import numpy as np

from . import antenna_ab, sdr_owner


class _FmStations:
    """The FM station names, loaded on first use so the panel imports nothing from the engine at load."""

    def __getattr__(self, name):
        import importlib
        return getattr(importlib.import_module("ops_agent.fm_stations"), name)


fm_stations = _FmStations()

AB_CELL_CHARS = 27              # one station cell of the A/B table: '  88.100 +12.3 +14.0  +1.7'

# The radio engine loads NumPy on its worker when a receiver is constructed.
# tests/test_upconverter.py checks this matches the engine.
UPCONVERTER_PRESETS = (("None", 0.0), ("Ham It Up (+125 MHz)", 125.0),
                       ("Ham It Up Nano (+125 MHz)", 125.0))
NANO = 2                        # the one that may take its power up the antenna lead

TICK_MS = 100
SCHEDULE_TICK_MS = 1000        # #480: how often the capture schedule is checked, whichever tab is showing
SCHEDULE_WAKE_S = 15.0         # #480: how long to wait before asking a sleeping receiver to start again for a capture
WATERFALL_ROWS = 180            # the most history kept; a short screen shows fewer (waterfall_rows)
WATERFALL_COLS = 600
MODES = ("WFM", "FM", "NFM", "AM", "USB", "LSB", "CW")



SPECTRUM_STALE_AFTER = 2.0       # receipt age, on the GUI's monotonic clock


class SpectrumFrames:
    """Keep actual input arrivals separate from repeated FFTs of the engine's retained IQ tail.

    Strong references identify the capture and the last delivered list, including identical-valued new
    spectra. Neither list equality nor a recycled integer object id is a delivery sequence.
    """
    def __init__(self):
        self.capture = None
        self.delivery = None
        self.pending_input = False
        self.input_at = None
        self.last_frame_at = None
        self.current = False

    def bind(self, capture, spectrum):
        if capture is not self.capture:
            self.capture = capture
            self.delivery = spectrum      # old spectrum may remain while a replacement capture starts
            self.pending_input = False
            self.input_at = None
            self.current = False

    def received(self, now):
        self.pending_input = True
        self.input_at = now

    def accept(self, capture, spectrum):
        self.bind(capture, spectrum)
        if spectrum is self.delivery:
            return False
        self.delivery = spectrum
        if not spectrum:
            # A newly delivered empty/reset spectrum retires any input credited before that reset.
            # A repeated unchanged empty list may still be accumulating a first partial input window.
            self.pending_input = False
            self.input_at = None
            self.current = False
            return False
        if capture is None or not self.pending_input:
            return False
        self.pending_input = False
        self.last_frame_at = self.input_at
        self.current = True
        return True

    def label(self, now):
        if self.last_frame_at is None:
            return "WAITING FOR SPECTRUM"
        age = max(0.0, now - self.last_frame_at)
        if not self.current:
            return f"WAITING: last frame {int(age)}s ago"
        if age >= SPECTRUM_STALE_AFTER:
            return f"STALE: last frame {int(age)}s ago"
        return ""


class PanadapterReadObserver:
    """A transparent, temporary view of the existing input: record arrival, never change a byte.

    The engine keeps full ownership of reads, sizes, exceptions, descriptors and cleanup. Attribute access
    (including fileno/close) delegates to the same file object; no extra read or readiness probe is made.
    """
    def __init__(self, source):
        self.source = source
        self.received = False

    def read(self, *args, **kwargs):
        value = self.source.read(*args, **kwargs)
        if value:
            self.received = True
        return value

    def __getattr__(self, name):
        return getattr(self.source, name)


def read_spectrum_input(engine, frames, clock):
    """Observe the engine's existing read without changing its radio/audio processing or ownership."""
    source = engine.panadapter_fd
    frames.bind(source, engine.spectrum)
    observer = PanadapterReadObserver(source) if source is not None else None
    if observer is not None:
        engine.panadapter_fd = observer
    try:
        engine.read_panadapter()
    finally:
        if observer is not None and engine.panadapter_fd is observer:
            engine.panadapter_fd = source
        # A restart inside read_panadapter owns a different FD: never restore or credit the old one.
        frames.bind(engine.panadapter_fd, engine.spectrum)
        if observer is not None and engine.panadapter_fd is source and observer.received:
            frames.received(clock())


def format_freq(mhz):
    """'98.000 000' style readout: MHz with the kHz and Hz groups split, easy to read at a glance."""
    if mhz is None:
        return "--- . --- ---"
    hz = int(round(mhz * 1e6))
    return f"{hz // 1_000_000}.{(hz // 1000) % 1000:03d} {hz % 1000:03d}"


def x_to_mhz(fraction, center_mhz, sample_rate):
    """Frequency under a click, `fraction` (0 to 1) across the displayed window."""
    fraction = min(1.0, max(0.0, fraction))
    return round(center_mhz + (fraction - 0.5) * sample_rate / 1e6, 5)


def mhz_to_x(mhz, center_mhz, sample_rate):
    return (mhz - center_mhz) / (sample_rate / 1e6) + 0.5


# ---- the Ham face's scope (Transmit tab). It reads this panel's one shared engine and the remembered stations
# (ops_gui.sdr_stations), never a second receiver or a second memory store. Read only: nothing here tunes.
def shared_engine(win):
    """The SDR panel's engine, or None when the SDR page has not been built."""
    panel = (getattr(win, "pages", None) or {}).get("SDR")
    return getattr(panel, "sdr", None)


def scope_snapshot(engine):
    """(spectrum list, centre MHz, sample rate) from the engine's last read, or None when there is nothing."""
    if engine is None:
        return None
    try:
        spectrum = list(getattr(engine, "spectrum", None) or [])
        center = float(getattr(engine, "center_mhz", 0.0) or 0.0)
        rate = float(getattr(engine, "sample_rate", 0) or 0)
    except (TypeError, ValueError):
        return None
    if not spectrum or rate <= 0:
        return None
    return spectrum, center, rate


def memory_marks(stations, center_mhz, sample_rate):
    """The remembered stations that fall in the shown window, as (fraction 0..1, label, mhz), lowest first."""
    out = []
    if not sample_rate or sample_rate <= 0:
        return out
    for st in stations or ():
        try:
            mhz = float(st.get("mhz"))
        except (AttributeError, TypeError, ValueError):
            continue
        x = mhz_to_x(mhz, center_mhz, sample_rate)
        if 0.0 <= x <= 1.0:
            out.append((x, str(st.get("name") or "%.4f" % mhz), mhz))
    out.sort(key=lambda m: m[2])
    return out


# ---- keyboard tuning: with the chart focused, the arrow keys step the tuned frequency. Left/Right take
# the same fine per-mode step as the on-screen < > keys (the engine's fine_tune_step_mhz); Up/Down take a
# coarser jump for moving across a band. Steps are worked out in whole Hz so a long run of them never drifts.
FINE_STEP_HZ = {"WFM": 100_000, "FM": 100_000, "NFM": 10_000, "AM": 10_000,
                "DSB": 10_000, "USB": 1_000, "LSB": 1_000, "CW": 500}
COARSE_STEP_HZ = {"WFM": 1_000_000, "FM": 1_000_000, "NFM": 100_000, "AM": 100_000,
                  "DSB": 100_000, "USB": 10_000, "LSB": 10_000, "CW": 5_000}
# A finer step for netting SSB voice and zero-beating CW, where the 1 kHz / 0.5 kHz fine step is coarse
# (#242). Held with Shift so the plain arrows and the < > buttons stay in step; only SSB/CW have one.
FINER_STEP_HZ = {"USB": 100, "LSB": 100, "DSB": 100, "CW": 10}


def tuning_step_hz(mode, coarse=False, finer=False):
    """The keyboard tuning step in whole Hz. Fine (Left/Right) matches the < > keys; coarse (Up/Down) is a
    bigger per-mode jump; finer (Shift+Left/Right) is a smaller step on the modes that have one (SSB, CW),
    for netting and zero-beating. An unknown mode falls back to the broadcast-FM step."""
    if finer and not coarse and mode in FINER_STEP_HZ:
        return FINER_STEP_HZ[mode]
    table = COARSE_STEP_HZ if coarse else FINE_STEP_HZ
    return table.get(mode, table["WFM"])


def has_finer_step(mode):
    """Whether this mode offers a finer Shift step (SSB and CW only)."""
    return mode in FINER_STEP_HZ


def band_raster_hz(profile, mode):
    """The channel raster in whole Hz for a band that sits on a known grid, else None. CB plans snap to
    10 kHz, PMR446 to 12.5 kHz, broadcast FM to the 100 kHz grid. SSB, CW and DSB are never snapped: the
    exact value is the point there (#241)."""
    if mode in ("USB", "LSB", "CW", "DSB"):
        return None
    if not profile:
        return None
    plan = profile.get("channel_plan")
    if plan in ("UK", "CEPT"):
        return 10_000
    if plan == "PMR446":
        return 12_500
    if mode == "WFM":                       # broadcast FM on the 100 kHz grid
        return 100_000
    return None


def raster_grid(profile, mode, channels=None):
    """`(origin_hz, raster_hz)` for the snapping grid of a band that has one, else None. A channelised
    plan is anchored on its first channel so a 12.5 kHz raster lands on the real channels; a plain grid
    (broadcast FM) is anchored on zero. Pure, so the maths is tested without a dongle."""
    raster = band_raster_hz(profile, mode)
    if raster is None:
        return None
    if channels:
        origin = int(round(channels[0]["freq_mhz"] * 1e6))
    else:
        origin = 0
    return origin, raster


def snap_to_raster_hz(freq_hz, origin_hz, raster_hz, direction):
    """The next grid point from `freq_hz` in `direction` (+1 up, -1 down). Already on the grid, it moves
    one whole cell; off the grid, it lands on the next grid point that way, so a step off a channel pulls
    you back onto one instead of staying off by the same offset."""
    n = (freq_hz - origin_hz) / raster_hz
    nearest = round(n)
    if abs(n - nearest) < 1e-6:
        target = nearest + (1 if direction > 0 else -1)
    else:
        target = math.ceil(n) if direction > 0 else math.floor(n)
    return origin_hz + int(target) * raster_hz


def stepped_freq_mhz(current_mhz, mode, direction, limits, coarse=False, finer=False, grid=None):
    """Step `current_mhz` by one per-mode step (`direction` +1 up, -1 down), clamped to the tuner `limits`
    (low, high) in MHz. Done in whole Hz so repeated steps stay on an exact raster. With `grid` set to an
    `(origin_hz, raster_hz)` pair the fine step snaps to the channel grid instead; the coarse step keeps
    its plain jump so it can still cross a band quickly."""
    cur_hz = int(round(current_mhz * 1e6))
    if grid is not None and not coarse:
        origin_hz, raster_hz = grid
        hz = snap_to_raster_hz(cur_hz, origin_hz, raster_hz, direction)
    else:
        step_hz = tuning_step_hz(mode, coarse, finer)
        hz = cur_hz + (1 if direction > 0 else -1) * step_hz
    lo_hz, hi_hz = int(round(limits[0] * 1e6)), int(round(limits[1] * 1e6))
    hz = max(lo_hz, min(hi_hz, hz))
    return round(hz / 1e6, 6)


def format_step(hz):
    """A tuning step for the on-screen hint: '500 Hz', '10 kHz', '100 kHz', '1 MHz'."""
    if hz < 1_000:
        return f"{hz:g} Hz"
    if hz < 1_000_000:
        return f"{hz / 1_000:g} kHz"
    return f"{hz / 1_000_000:g} MHz"


def tuning_hint(mode):
    """The one-line key hint shown over the spectrum while the chart has keyboard focus. On SSB and CW it
    also names the finer Shift step; the snapping note is added by the view when a raster is active."""
    parts = [f"< > {format_step(tuning_step_hz(mode))}",
             f"^ v {format_step(tuning_step_hz(mode, coarse=True))}"]
    if has_finer_step(mode):
        parts.append(f"shift {format_step(tuning_step_hz(mode, finer=True))}")
    parts.append("Home centres")
    return "   ".join(parts)


# ---- the trackball guard (#274): a left press only tunes when it lands in the plot (not over the
# readout, meter or axis) and is a click rather than a drag, so an accidental trackball nudge cannot yank
# the frequency. The geometry and the click test are pure so they are checked without a screen.
TUNE_MOVE_PX = 6                # a press that moves more than this before release is a drag, not a tune


def _in_rect(x, y, rect):
    if not rect:
        return False
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


def tune_hit(x, y, w, h):
    """True when a pointer position (x, y) in a w×h spectrum widget is inside the area where a tune should be
    taken: the trace and the waterfall, but not the readout strip, the signal meter or the frequency
    axis. A stray press on the readouts or outside the widget never tunes."""
    if w <= 0 or h <= 0 or not (0 <= x < w and 0 <= y < h):
        return False
    lay = view_layout(int(w), int(h))
    ax_x, ax_y, ax_w, ax_h = lay["axis"]
    if ax_y <= y < ax_y + ax_h:                 # the thin frequency-label strip
        return False
    if _in_rect(x, y, lay["strip"]) or _in_rect(x, y, lay["meter"]):
        return False
    return True


def edge_hit_zone(y, w, h):
    """Whether a press at height `y` is in the trace, where a passband-edge drag may start. Keeps the
    edge check from grabbing an edge off a press down in the waterfall at the same x (#274)."""
    if h <= 0:
        return False
    return 0 <= y < view_layout(int(w), int(h))["plot_h"]


def is_tune_click(press_xy, release_xy, threshold=TUNE_MOVE_PX):
    """True when press and release are close enough to count as a click rather than a drag."""
    if press_xy is None or release_xy is None:
        return False
    dx = release_xy[0] - press_xy[0]
    dy = release_xy[1] - press_xy[1]
    return (dx * dx + dy * dy) <= threshold * threshold


def downsample(spectrum, width):
    """Average a long FFT down to `width` columns."""
    arr = np.asarray(spectrum, dtype=np.float32)
    if arr.size == 0 or width <= 0:
        return np.zeros(0, dtype=np.float32)
    if arr.size <= width:
        return arr
    edges = np.linspace(0, arr.size, width + 1).astype(int)
    return np.array([arr[a:b].mean() for a, b in zip(edges[:-1], edges[1:])], dtype=np.float32)


# The waterfall colour ramps, quiet end first, as (position, (r, g, b)). "classic" is this app's own map
# (unchanged, the default); the rest are Spectral's (native/src/waterfall.cpp), so the two can look alike.
RAMPS = {
    "classic": [(0.0, (8, 10, 40)), (0.35, (20, 80, 170)), (0.65, (30, 190, 190)),
                (0.85, (240, 220, 60)), (1.0, (255, 80, 40))],
    "spectral": [(0.0, (2, 5, 4)), (0.1, (4, 14, 11)), (0.22, (9, 38, 27)), (0.36, (17, 92, 58)),
                 (0.5, (31, 174, 104)), (0.66, (61, 255, 154)), (0.8, (255, 178, 30)), (0.92, (255, 92, 60)),
                 (1.0, (255, 242, 222))],
    "grey": [(0.0, (0, 0, 0)), (0.5, (120, 120, 120)), (1.0, (255, 255, 255))],
    "amber": [(0.0, (6, 3, 0)), (0.3, (60, 22, 0)), (0.6, (180, 90, 0)), (0.85, (255, 180, 40)),
              (1.0, (255, 246, 214))],
    "ice": [(0.0, (2, 4, 10)), (0.3, (10, 40, 90)), (0.6, (40, 130, 200)), (0.85, (140, 215, 245)),
            (1.0, (255, 255, 255))],
}
RAMP_NAMES = (("classic", "Classic"), ("spectral", "Spectral"), ("grey", "Grey"), ("amber", "Amber"), ("ice", "Ice"))
DEFAULT_RAMP = "classic"
RAMP_KEY = "waterfall_ramp"     # where the choice is kept in the settings


def ramp_name(name):
    """A known ramp name, or the default for anything else (None, a typo, a ramp since removed)."""
    return name if name in RAMPS else DEFAULT_RAMP


def _build_lut(name=DEFAULT_RAMP):
    stops = RAMPS[ramp_name(name)]
    lut = np.zeros((256, 3), dtype=np.uint8)
    for i in range(256):
        f = i / 255
        for (a, ca), (b, cb) in zip(stops[:-1], stops[1:]):
            if a <= f <= b:
                k = (f - a) / (b - a)
                lut[i] = [int(ca[j] + (cb[j] - ca[j]) * k) for j in range(3)]
                break
    return lut


LUT = _build_lut()
_ramp = {"name": DEFAULT_RAMP, "lut": LUT}


def waterfall_ramp():
    """The name of the ramp new waterfall lines are painted with."""
    return _ramp["name"]


def set_waterfall_ramp(name):
    """Paint new waterfall lines with this ramp (unknown names fall back to classic). Lines already on screen
    keep the colours they were drawn in and scroll away. Returns the name used."""
    name = ramp_name(name)
    if name != _ramp["name"]:
        _ramp["name"], _ramp["lut"] = name, _build_lut(name)
    return name


def waterfall_row(spectrum, width, floor_db, ceil_db):
    """One waterfall line as (width, 3) uint8 colours."""
    cols = downsample(spectrum, width)
    if 0 < cols.size < width:
        # Short FFTs still need to fill one fixed-width history row.
        cols = cols[np.arange(width) * cols.size // width]
    span = max(1.0, ceil_db - floor_db)
    idx = np.clip(((cols - floor_db) / span) * 255, 0, 255).astype(np.uint8)
    return _ramp["lut"][idx]


def display_range(spectrum, previous=None, locked=False):
    """A steady floor and ceiling for the plot: noise floor minus a little, peak plus a little.

    `locked` freezes the scale: once a range has been found it is kept, so the same waterfall colour
    means the same level from one minute to the next. Until a first range exists (no `previous`) a
    locked range still measures one, so the plot is never left with nothing to draw against."""
    arr = np.asarray(spectrum, dtype=np.float32)
    if arr.size == 0:
        return previous or (0.0, 60.0)
    if locked and previous:
        return previous
    floor = float(np.percentile(arr, 10)) - 3
    ceil = max(float(arr.max()) + 3, floor + 20)
    if previous:
        floor = previous[0] * 0.9 + floor * 0.1
        ceil = previous[1] * 0.9 + ceil * 0.1
    return floor, ceil


def level_legend(floor_db, ceil_db, segments=4, calibrated=False):
    """The spectrum level scale, marked honestly. An RTL-SDR runs automatic gain, so these dB are a
    level over the display floor, not a calibrated power: the caption says so. Returns the tick labels
    (fraction up the scale, text) low to high, and a caption naming what the numbers are."""
    floor_db, ceil_db = float(floor_db), float(ceil_db)
    span = max(1.0, ceil_db - floor_db)
    segments = max(1, int(segments))
    ticks = []
    for i in range(segments + 1):
        frac = i / segments
        db = floor_db + span * frac
        ticks.append((frac, f"{db:+.0f}"))
    caption = "dB over floor" if not calibrated else "dBFS"
    return {"ticks": ticks, "caption": caption,
            "note": "relative, uncalibrated" if not calibrated else "calibrated"}


def age_ticks(row_times, now, count=4):
    """Age labels for the waterfall's time axis, newest first. `row_times` is the capture time of each
    drawn row (newest at index 0), `now` the clock. Returns (row_fraction down the picture, label) for a
    few evenly spaced rows, so you can read how far back a line was heard: '0s', '12s', '1m'."""
    rows = [t for t in row_times if t is not None]
    n = len(rows)
    if n == 0 or now is None:
        return []
    count = max(1, int(count))
    out = []
    seen = set()
    for i in range(count + 1):
        r = min(n - 1, round(i / count * (n - 1)))
        if r in seen:
            continue
        seen.add(r)
        out.append((r / max(1, n - 1), format_age(max(0.0, now - rows[r]))))
    return out


def format_age(seconds):
    """A short age for the waterfall time axis: '0s', '45s', '2m', '1h'."""
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{int(round(seconds))}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    return f"{int(seconds // 3600)}h"


def waterfall_retuned(old_center, old_rate, center, rate):
    """True when the capture window has moved: a new centre or sample rate. The waterfall rows below this
    point were drawn against the old axis, so they no longer belong at the frequencies now on screen. While
    tuning stays inside the same window (centre and rate unchanged) the history is still good and is kept."""
    if old_center is None or old_rate is None:
        return False
    return abs(center - old_center) > 1e-9 or rate != old_rate


def snr_fraction(snr_db, full_db=40.0):
    if snr_db is None:
        return 0.0
    return min(1.0, max(0.0, snr_db / full_db))


def fit(text, chars):
    """Cut text to a width in characters, ending in ~ when it was too long."""
    text = text or ""
    return text if len(text) <= chars else text[:max(1, chars - 1)] + "~"


# ---- colours: every painted colour comes from the theme, asked for at paint time

@lru_cache(maxsize=128)
def _plot_ink(ink, base, text):
    """Preserve a custom accent unless it fades into the plotting surface."""
    from .pixel import blend
    if contrast(ink, base) >= 3:
        return ink
    for step in range(1, 10):
        candidate = blend(ink, text, step / 10)
        if contrast(candidate, base) >= 3:
            return candidate
    return text


def contrast(a, b):
    """WCAG contrast ratio of two hex colours, 1 (the same) to 21 (black on white)."""
    from .colour import luminance
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def fox_meter_fill(base, text, accent):
    """Keep the label readable across both sides of the moving fill."""
    from .pixel import blend
    for step in range(10, 0, -1):
        fill = blend(base, accent, step / 10)
        if contrast(text, fill) >= 4.5:
            return fill
    return base


def colours(mode):
    """The colours the spectrum is painted with on this theme. The waterfall keeps its own colour ramp, picked
    in Settings and not tied to the theme (it is data, dark at the quiet end on both themes and every ramp), so the marker drawn over it is always the pale one."""
    from . import style
    from .pixel import blend
    m = "light" if mode == "light" else "dark"
    t = style.TOKENS[m]
    base = t["card"] if m == "light" else t["field"]
    trace = _plot_ink(t["accent"], base, t["text"])
    peak = _plot_ink(t["accent2"], base, t["text"])
    return {"base": base, "grid": blend(base, t["text"], 0.14), "text": t["text"], "muted": style.MUTED[m],
            "trace": trace, "peak": peak, "tuned": t["text"], "strip": base, "strip_edge": t["border"],
            "meter_on": style.good_colour(m), "meter_off": blend(base, t["text"], 0.18),
            "waterfall_marker": style.TOKENS["dark"]["text"],
            # the antenna aid: better, worse, and the highlighted quarter wave
            "good": style.good_colour(m), "warn": peak, "accent": trace}


# ---- wording: every sentence the page can show

PLACEHOLDER = "Freq or CB: 98.8  cb 19"
ENTRY_TIP = "Type a frequency in MHz (98.8, 145.5, 27.185) or a CB channel (cb 19) and press Enter. Type test ab to compare antennas."
BIAS_WARNING = "Bias-T puts voltage on the antenna lead. Keep it off unless an amplified antenna or LNA needs it."
BIAS_TIP = ("Bias-T feeds a few volts up the antenna lead to power an amplified antenna, LNA or upconverter. "
            "It can damage an antenna that is a DC short. It is never switched on for you, and it is switched "
            "off when you leave this tab.")
SEEK_TIP = "Seek: move {way} to the next signal in this band and stop there."
SCAN_TIP = ("Scan: keep seeking through this band, waiting a few seconds on each signal. It goes the way of the last "
            "seek (up at first). Press again, or tune, to stop.")
SQUELCH_TIP = "Squelch mutes the speaker until a signal is stronger than the level. Higher is stricter."
VOLUME_TIP = ("Audio volume of the decoded sound only. It cannot recover a signal that was lost to too "
              "little RF gain: for a weak signal, set RF gain to Manual or Weak as well.")
RF_GAIN_TIP = ("RF gain is the tuner's own gain, set before anything is decoded. Auto lets the dongle choose. "
               "Manual holds a fixed gain. Weak uses the maximum, for faint signals such as CB. Too much gain "
               "on a strong signal overloads and adds noise, so back off if a loud band sounds rough.")
UPCONVERTER_TIP = ("An upconverter such as the Nooelec Ham It Up lets the dongle hear short wave. "
                   "Frequencies are then the real ones, and the setting belongs to the receiver it is plugged into. "
                   "The Ham It Up and Plus are powered over USB, so Bias-T stays off. The Nano can use Bias-T.")
STARTING = "Starting the SDR..."
NO_DONGLE = "No RTL-SDR found. Is the SDR rail on?"


def signal_text(snr_db, peak_db=None):
    """The signal meter line: the live level, plus a peak-hold in brackets when there is one, so a brief
    signal that came and went while the antenna was moved still shows its best."""
    live = "-- dB over noise" if snr_db is None else f"{snr_db:+.0f} dB over noise"
    if peak_db is None:
        return live
    return f"{live}  (peak {peak_db:+.0f})"


def freq_help(limits):
    """The accepted example and the current tuner limits, for when a typed frequency is rejected."""
    low, high = limits
    return f"Try 98.8 or cb 19. Allowed {low:g} to {high:g} MHz."


def reject_freq_message(text, limits):
    """Kept with the rejected text so a typo can be corrected: what was wrong and the allowed range."""
    return f"'{fit(text, 20)}' will not tune. {freq_help(limits)}"


def freq_readout(freq_mhz, pending_freq):
    """The big readout, and whether it is only requested. While a tune is on its way the requested
    frequency is shown but flagged, so a pending request is not read as confirmed tuning."""
    if pending_freq is not None:
        return format_freq(pending_freq), True
    return format_freq(freq_mhz), False


def no_radio_message(reason):
    """The empty-state card for when the radio will not start: the reported reason and the next step
    for this case. A missing dongle, a rail that is off, missing tools and a busy radio each differ."""
    reason = (reason or NO_DONGLE).strip()
    low = reason.lower()
    if "not installed" in low or "apt install" in low:
        step = "Install the tools: apt install rtl-sdr, then Retry."
    elif "busy" in low:
        step = "Another tool has the radio. Close it, then Retry, or choose who gets it."
    elif "unavailable" in low or "numpy" in low:
        step = "An engine dependency failed to load. Retry, or check the logs."
    else:
        step = "Check the dongle is plugged in and the SDR rail is on, then Retry."
    return f"{reason}\n\n{step}"


def band_summary(profile, freq_mhz, channel=None, in_band=True):
    """A compact, always-on summary of the band you are tuned into: the profile and its frequency
    limits, with the CB channel where a plan has one. Shown whether or not the band was picked from the
    list, so you always know what you are in. Outside every band's range it says so plainly."""
    if not profile or not in_band:
        return "Free tune (no band)"
    lo, hi = profile["range_low_mhz"], profile["range_high_mhz"]
    if channel is not None:
        return f"{profile['name']} ch {channel['channel']} · {lo:g} to {hi:g} MHz"
    return f"{profile['name']} · {lo:g} to {hi:g} MHz"


def band_detail(profile, step_hz, channel=None):
    """The fuller band line for a detail view (the band picker's tooltip): the profile, its mode, the
    frequency limits, the channel plan where there is one, and the tuning step in use."""
    if not profile:
        return "No band profile: free tuning across the whole tuner range."
    lo, hi = profile["range_low_mhz"], profile["range_high_mhz"]
    parts = [profile["name"], profile.get("modulation", ""), f"{lo:g} to {hi:g} MHz"]
    if channel is not None:
        parts.append(f"ch {channel['channel']}")
    elif profile.get("channel_plan"):
        parts.append(f"{profile['channel_plan']} plan")
    parts.append(f"step {format_step(int(step_hz))}")
    return " · ".join(p for p in parts if p)


SQUELCHED_TEXT = "Squelched: signal below threshold"     # the engine's own wording (ops_agent.sdr.SQUELCHED_TEXT)


def status_line(modulation, if_bw_khz, listening=False, squelch_level=0, squelch_open=True, bias_on=False,
                upconverter_mhz=0.0, seeking=None, problem=None, band=None):
    """The small line under the frequency: what the radio is set to right now. A problem replaces it.
    `band`, when given, leads the line with the always-on band summary so the plan is never lost."""
    if problem:
        return problem
    parts = [band] if band else []
    parts += [modulation, f"IF {format_if_bw(if_bw_khz)} kHz"]
    if seeking:
        parts.append(seeking)
    squelched = bool(listening and squelch_level > 0 and not squelch_open)
    # A shut squelch is said in words, so a quiet speaker is not taken for a lost radio or a dead output.
    parts.append(SQUELCHED_TEXT if squelched else "Listening" if listening else "Muted")
    if squelch_level > 0:
        # whether the squelch is open is only measured while the sound is being decoded
        parts.append(f"Sq {squelch_level} {'open' if squelch_open else 'shut'}" if listening else f"Sq {squelch_level}")
    else:
        parts.append("Sq off")
    if bias_on:
        parts.append("Bias-T ON")
    if upconverter_mhz:
        parts.append(f"Upconv +{upconverter_mhz:g} MHz")
    return " | ".join(parts)


def bias_result_text(wanted, ok, error=None):
    """What to say after asking the dongle to switch Bias-T."""
    if ok:
        return "Bias-T is ON: voltage on the antenna lead." if wanted else "Bias-T is off."
    reason = (error or "unknown error").strip().splitlines()[-1][:60] if (error or "").strip() else "unknown error"
    return f"Could not switch Bias-T {'on' if wanted else 'off'}: {reason}"


def upconverter_text(mhz, usb_powered=False):
    if not mhz:
        return "Upconverter off."
    if usb_powered:
        return (f"Upconverter +{mhz:g} MHz. Tune the real frequency, for example 7.1 for 40m. "
                "Power it over USB. Bias-T stays off.")
    return (f"Upconverter +{mhz:g} MHz. Tune the real frequency, for example 7.1 for 40m. "
            "If it is powered from the dongle, turn on Bias-T.")


# ---- squelch and volume: the engine only has a level (0 means off), so the page remembers the level
# while the switch is off

SQUELCH_MIN, SQUELCH_MAX, SQUELCH_STEP, SQUELCH_DEFAULT = 5, 60, 5, 30
VOLUME_LEVELS = (0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 49)      # dB, the same span the console uses


def squelch_engine_level(on, level):
    """What to store in the engine: the level when the switch is on, 0 (off) when it is not."""
    return clamp_squelch(level) if on else 0


def clamp_squelch(level):
    return min(SQUELCH_MAX, max(SQUELCH_MIN, int(level)))


def squelch_step(level, direction):
    return clamp_squelch(level + (SQUELCH_STEP if direction > 0 else -SQUELCH_STEP))


def squelch_from_engine(engine_level, remembered):
    """(switch on, level to show) from the engine's value, keeping the remembered level while it is off."""
    if engine_level and engine_level > 0:
        return True, clamp_squelch(engine_level)
    return False, clamp_squelch(remembered)


def volume_step(gain_db, direction):
    """The next volume up or down the ladder from wherever the engine is now."""
    if direction > 0:
        higher = [v for v in VOLUME_LEVELS if v > gain_db]
        return higher[0] if higher else VOLUME_LEVELS[-1]
    lower = [v for v in VOLUME_LEVELS if v < gain_db]
    return lower[-1] if lower else VOLUME_LEVELS[0]


# ---- RF (tuner) gain: Auto / Manual / Weak. The engine holds the mode and a manual dB; the
# button cycles the three and shows the current one. This is the radio's own gain, distinct
# from the audio volume above.
RF_GAIN_ORDER = ("auto", "manual", "weak")
RF_GAIN_LABELS = {"auto": "RF Auto", "manual": "RF Man", "weak": "RF Weak"}


def rf_gain_cycle(mode):
    """The next RF gain mode when the button is pressed: Auto -> Manual -> Weak -> Auto."""
    try:
        i = RF_GAIN_ORDER.index(mode)
    except ValueError:
        return RF_GAIN_ORDER[0]
    return RF_GAIN_ORDER[(i + 1) % len(RF_GAIN_ORDER)]


def rf_gain_label(mode, gain_db=None):
    """Button text for an RF gain mode (Manual shows the chosen dB when known)."""
    if mode == "manual" and gain_db is not None:
        return f"RF {gain_db:g}"
    return RF_GAIN_LABELS.get(mode, "RF Auto")


# ---- IF bandwidth: the shaded passband drawn on the spectrum, dragged to fine-tune per mode
#
# Per-mode IF bandwidth in kHz as (default, min, max). The spectrum shades this width around the
# carrier and dragging an edge changes it, clamped to the mode's range. The numbers are tuned from
# the band profiles and ordinary practice: wide for broadcast, a few kHz for voice, sub-kHz for CW.
BW_LIMITS = {
    "WFM": (200.0, 80.0, 250.0),
    "FM":  (50.0, 20.0, 120.0),
    "NFM": (12.5, 6.0, 25.0),
    "AM":  (9.0, 3.0, 25.0),
    "USB": (2.7, 1.5, 4.0),
    "LSB": (2.7, 1.5, 4.0),
    "CW":  (0.5, 0.1, 2.0),
}
_BW_FALLBACK = (12.0, 3.0, 25.0)

# Which side of the carrier the passband sits on: USB above it, LSB below it, CW a narrow band just
# above the zero-beat carrier. 0 means symmetric about the carrier (WFM, FM, NFM, AM).
ONE_SIDED = {"USB": 1, "LSB": -1, "CW": 1}


def bw_limits(mode):
    """(default, min, max) IF bandwidth in kHz for a mode."""
    return BW_LIMITS.get(mode, _BW_FALLBACK)


def bw_default(mode):
    return bw_limits(mode)[0]


def clamp_bw(mode, khz):
    """Keep an IF bandwidth within the mode's min and max."""
    default, lo, hi = bw_limits(mode)
    try:
        v = float(khz)
    except (TypeError, ValueError):
        v = default
    return min(hi, max(lo, v))


def format_if_bw(khz):
    """A tidy IF bandwidth for the readout: '200', '12.5', '2.7', '0.5', with no trailing '.0'."""
    try:
        v = float(khz)
    except (TypeError, ValueError):
        return str(khz)
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:g}"


def passband_mhz(mode, tuned_mhz, if_bw_khz):
    """(low, high) edges of the passband in MHz: symmetric about the carrier, or one-sided for USB
    (above), LSB (below) and CW (a narrow band above the zero-beat carrier)."""
    bw = max(0.0, float(if_bw_khz)) / 1000.0
    side = ONE_SIDED.get(mode, 0)
    if side > 0:
        return tuned_mhz, tuned_mhz + bw
    if side < 0:
        return tuned_mhz - bw, tuned_mhz
    return tuned_mhz - bw / 2.0, tuned_mhz + bw / 2.0


def draggable_edges(mode):
    """Which edges respond to a drag: both for symmetric modes, only the outer one for a one-sided
    mode (its inner edge is pinned to the carrier)."""
    side = ONE_SIDED.get(mode, 0)
    if side > 0:
        return ("hi",)
    if side < 0:
        return ("lo",)
    return ("lo", "hi")


def passband_px(mode, tuned_mhz, if_bw_khz, center_mhz, sample_rate, width):
    """The passband edges as pixel x across a view `width` wide."""
    lo, hi = passband_mhz(mode, tuned_mhz, if_bw_khz)
    return (mhz_to_x(lo, center_mhz, sample_rate) * width,
            mhz_to_x(hi, center_mhz, sample_rate) * width)


def pick_edge(x_px, lo_px, hi_px, mode, tol_px=9):
    """Which draggable edge a press at `x_px` grabs, or None. The nearer edge wins, within `tol_px`."""
    edges = draggable_edges(mode)
    best, best_d = None, float(tol_px) + 1.0
    for name, ex in (("lo", lo_px), ("hi", hi_px)):
        if name in edges:
            d = abs(x_px - ex)
            if d <= tol_px and d < best_d:
                best, best_d = name, d
    return best


def bw_from_edge(mode, tuned_mhz, edge, pointer_mhz):
    """New IF bandwidth in kHz (unclamped) when `edge` is dragged to `pointer_mhz`. Symmetric modes
    widen both sides from the carrier; one-sided modes measure from the carrier to the pointer."""
    side = ONE_SIDED.get(mode, 0)
    if side > 0:
        width_mhz = pointer_mhz - tuned_mhz
    elif side < 0:
        width_mhz = tuned_mhz - pointer_mhz
    else:
        width_mhz = 2.0 * abs(pointer_mhz - tuned_mhz)
    return max(0.0, width_mhz) * 1000.0


# ---- measuring: the level at the tuned frequency and the next signal along, from the spectrum itself

SMOOTH_BINS = 9                 # about 10 kHz: one raw FFT is too noisy to call any single bin a signal
SIGNAL_DB = 10.0                # this far over the noise floor counts as a signal
EDGE = 0.05                     # the outer 5% of the window is the dongle's filter skirt, not trusted
MIN_RUN = 3
WIDE_SIGNAL_DB = 6.0            # the threshold once the spectrum is smoothed over a wide channel: far less noisy
DIP_DB = 6.0                    # two humps are two signals only when the level dips this far between them
TOP_DB = 6.0                    # a signal's frequency is the middle of its top this many dB


DC_SPIKE_RATIO = 4.0            # ~6 dB: how far the centre bin must stand over its near neighbours to be a spike


_ENGINE_MODULE = None


def _measurement_engine():
    """The engine's shared channel-power-above-noise measurement, resolved on first use. Deferred on
    purpose: the engine module must load only after numpy is set up (see build_panel), and the panel must
    not pull it in at import time."""
    global _ENGINE_MODULE
    if _ENGINE_MODULE is None:
        import importlib
        _ENGINE_MODULE = importlib.import_module("ops_agent.sdr")
    return _ENGINE_MODULE


def smooth_db(spectrum, bins=SMOOTH_BINS):
    """The spectrum with power averaged over a few neighbouring bins, in dB. A narrow DC spike at the very
    centre (the dongle's own, not a station) is bridged out - but only when it really is a one-bin spike.
    A genuinely centred signal (a CB carrier tuned dead on) is wide, so its near neighbours are raised too
    and it is left alone."""
    arr = np.asarray(spectrum, dtype=np.float64)
    bins = max(1, int(bins)) | 1
    if arr.size < max(SMOOTH_BINS, bins) * 2:
        return arr
    power = 10.0 ** (arr / 10.0)
    c = arr.size // 2
    side = (power[c - 3:c - 1].mean() + power[c + 2:c + 4].mean()) / 2.0
    if power[c] > side * DC_SPIKE_RATIO:
        power[c - 1:c + 2] = side
    kernel = np.ones(bins) / bins
    padded = np.concatenate((np.full(bins // 2, power[0]), power, np.full(bins // 2, power[-1])))
    return 10.0 * np.log10(np.convolve(padded, kernel, mode="valid") + 1e-12)


def noise_floor(smoothed):
    arr = np.asarray(smoothed, dtype=np.float64)
    return float(np.percentile(arr, 20)) if arr.size else None


def signal_db(spectrum, center_mhz, sample_rate, mhz, if_bw_khz):
    """How far the channel power at `mhz` stands over the estimated local noise, in dB. None when there is
    no spectrum or the frequency is outside the window that was measured. Uses the engine's shared
    channel_above_noise_db so the meter and the antenna comparison read the same way: the noise reference
    is taken from bins beside the channel, not the whole span."""
    n = len(spectrum) if spectrum is not None else 0
    if n < SMOOTH_BINS * 2 or center_mhz is None or mhz is None:
        return None
    bin_mhz = sample_rate / 1e6 / n
    i = int(round((mhz - center_mhz) / bin_mhz)) + n // 2
    half = max(1, int(if_bw_khz / 1000.0 / bin_mhz) // 2)
    if i < 0 or i >= n:
        return None
    power = 10.0 ** (np.asarray(spectrum, dtype=np.float64) / 10.0)
    return float(_measurement_engine().channel_above_noise_db(np, power, i, half))


def local_floor(spectrum, center_mhz, sample_rate, mhz, if_bw_khz):
    """Use exactly the same adjacent reference bins as signal_db."""
    n = len(spectrum) if spectrum is not None else 0
    if n < SMOOTH_BINS * 2 or center_mhz is None or mhz is None:
        return None
    bin_mhz = sample_rate / 1e6 / n
    i = int(round((mhz - center_mhz) / bin_mhz)) + n // 2
    if not 0 <= i < n:
        return None
    half = max(1, int(if_bw_khz / 1000.0 / bin_mhz) // 2)
    power = 10.0 ** (np.asarray(spectrum, dtype=np.float64) / 10.0)
    return float(10 * np.log10(_measurement_engine().local_noise_power(np, power, i, half) + 1e-12))


def _signals(level, hot, gap, lo_i, hi_i):
    """Runs of hot bins between lo_i and hi_i as (first, last) pairs, with gaps of up to `gap` bins closed so
    one ragged wide signal is one run, then split where the level dips DIP_DB between two real peaks."""
    runs = []
    i = lo_i
    while i <= hi_i:
        if not hot[i]:
            i += 1
            continue
        j = i
        while j + 1 <= hi_i and hot[j + 1]:
            j += 1
        if runs and i - runs[-1][1] - 1 <= gap:
            runs[-1][1] = j
        else:
            runs.append([i, j])
        i = j + 1
    out = []
    for a, b in runs:
        start, peak, valley, valley_i = a, level[a], None, None
        for k in range(a, b + 1):
            v = level[k]
            if valley is None:
                if v > peak:
                    peak = v
                elif v < peak - DIP_DB:
                    valley, valley_i = v, k
            elif v < valley:
                valley, valley_i = v, k
            elif v > valley + DIP_DB:
                out.append((start, valley_i))      # a real second peak: split at the bottom of the dip
                start, peak, valley, valley_i = valley_i + 1, v, None, None
        out.append((start, b))
    return out


def _top_middle(level, a, b):
    """Index of the middle of the top TOP_DB of the signal between a and b: its peak, steadied against a
    ragged or flat top."""
    k = a + int(np.argmax(level[a:b + 1]))
    edge = level[k] - TOP_DB
    lo = k
    while lo - 1 >= a and level[lo - 1] >= edge:
        lo -= 1
    hi = k
    while hi + 1 <= b and level[hi + 1] >= edge:
        hi += 1
    return (lo + hi) / 2.0


def next_signal(spectrum, center_mhz, sample_rate, direction, from_mhz=None, low=None, high=None,
                channel_khz=None, leave=True):
    """The next signal in this window going `direction` (+1 up, -1 down) from `from_mhz`, or from the window's
    near edge when that is None. Returns (MHz where the signal is strongest, dB over noise) or None.

    `channel_khz` is the width of a channel in the mode in use (200 for broadcast FM, the IF bandwidth
    otherwise). The spectrum is smoothed and gaps closed on that scale, so a wide station with a ragged top
    and rippling skirts is one signal, and a weak shoulder beside a strong station is only its own signal
    when the level dips between them. The whole signal the search starts on, skirts and all, is left first,
    so seeking from a station finds the next one, not the same one again; `leave=False` turns that off for a
    search that starts from the band's edge rather than a station. A signal that runs off the far
    edge is left for the next window, where all of it can be seen.
    """
    n = len(spectrum) if spectrum is not None else 0
    if n < SMOOTH_BINS * 4 or center_mhz is None:
        return None
    bin_mhz = sample_rate / 1e6 / n
    channel_bins = int(channel_khz / 1000.0 / bin_mhz) if channel_khz else 0
    wide_bins = min(max(SMOOTH_BINS, channel_bins // 4), n // 8)
    gap = channel_bins // 2
    sm = smooth_db(spectrum)
    level = smooth_db(spectrum, wide_bins) if wide_bins > SMOOTH_BINS else sm
    floor = noise_floor(sm)
    wide_floor = noise_floor(level)
    threshold = WIDE_SIGNAL_DB if wide_bins >= SMOOTH_BINS * 3 else SIGNAL_DB
    hot = level > (wide_floor + threshold)
    lo_i, hi_i = int(n * EDGE), n - 1 - int(n * EDGE)
    step = 1 if direction > 0 else -1

    def freq(i):
        return center_mhz + (i - n // 2) * bin_mhz

    signals = [(a, b) for a, b in _signals(level, hot, gap, lo_i, hi_i) if b - a + 1 >= MIN_RUN]
    if step < 0:
        signals.reverse()
    if from_mhz is None:
        start = None
    else:
        start = int(round((from_mhz - center_mhz) / bin_mhz)) + n // 2
        if (step > 0 and start > hi_i) or (step < 0 and start < lo_i):
            return None
    for a, b in signals:
        if start is not None:
            if leave and a <= start <= b:
                continue                            # the signal we start on, skirts and all
            if (step > 0 and b < start) or (step < 0 and a > start):
                continue                            # behind us
        if (step > 0 and b >= hi_i) or (step < 0 and a <= lo_i):
            continue                                # runs off the far edge: the next window sees all of it
        mid = freq(_top_middle(level, a, b))
        if (low is not None and mid < low) or (high is not None and mid > high):
            continue
        return round(mid, 5), float(sm[a:b + 1].max() - floor)
    return None


def tidy_hit(mhz, modulation, channels=()):
    """A found signal's frequency put on the grid its band uses: the channel plan when the band has one,
    50 kHz for broadcast FM, otherwise the nearest kHz. The middle of a measured signal is only near right."""
    if channels:
        nearest = min(channels, key=lambda c: abs(c["freq_mhz"] - mhz))
        if abs(nearest["freq_mhz"] - mhz) <= 0.007:
            return nearest["freq_mhz"]
    if modulation == "WFM":
        return round(round(mhz / 0.05) * 0.05, 3)
    return round(mhz, 3)


def seek_band(freq_mhz, profile, limits):
    """(low, high) MHz a seek stays inside: the band you are in, or 10 MHz either side when you are in none."""
    if profile and profile["range_low_mhz"] <= freq_mhz <= profile["range_high_mhz"]:
        return profile["range_low_mhz"], profile["range_high_mhz"]
    return max(limits[0], freq_mhz - 10.0), min(limits[1], freq_mhz + 10.0)


def needs_retune(new_mhz, center_mhz, sample_rate):
    """The engine's own rule: the dongle is only moved when the new frequency is outside the middle 90%
    of what it already sees."""
    return center_mhz is None or abs((new_mhz - center_mhz) * 1e6) > (sample_rate / 2) * 0.90


class Seeker:
    """Seek and scan, done honestly with what the engine gives: look along the measured spectrum for the next
    signal, and when this window has none, move the dongle one window along and look again.

    `step` is called on the page's existing tick and returns None or (frequency to tune or None, message
    or None). A seek stops on the first signal. A scan waits DWELL seconds on it and carries on, until a
    whole pass of the band finds nothing or it is stopped. Receive only.
    """
    DWELL = 5.0                 # seconds a scan waits on each signal
    SETTLE = 0.8                # after moving the dongle, before its spectrum is believed
    FRESH = 0.4                 # two more spectra after the first one from the new place
    STALL = 8.0                 # give up when the radio stops answering

    def __init__(self):
        self.active = False
        self.scanning = False
        self.direction = 1
        self.reset()

    def reset(self):
        self.active = False
        self.scanning = False
        self.from_mhz = None
        self.from_edge = False
        self.expect_center = None
        self.wait_until = 0.0
        self.dwell_until = None
        self.deadline = 0.0
        self.windows_left = 0
        self.wrapped = False

    def begin(self, direction, freq_mhz, low, high, sample_rate, now, scanning=False, modulation="WFM",
              channels=(), channel_khz=None):
        self.reset()
        self.active = True
        self.scanning = bool(scanning)
        self.direction = 1 if direction > 0 else -1
        self.low, self.high = low, high
        self.sample_rate = sample_rate
        self.modulation = modulation
        self.channels = tuple(channels or ())
        if modulation == "WFM":
            channel_khz = 200
        self.channel_khz = channel_khz
        self.from_mhz = freq_mhz
        self._new_pass(now)

    def _new_pass(self, now):
        step = 0.8 * self.sample_rate / 1e6
        self.windows_left = int((self.high - self.low) / step) + 2
        self.deadline = now + self.STALL

    def stop(self):
        self.reset()

    def describe(self):
        """A few words for the status line, or None when idle."""
        if not self.active:
            return None
        way = "up" if self.direction > 0 else "down"
        if self.scanning:
            return f"Scan {way}: holding" if self.dwell_until is not None else f"Scanning {way}"
        return f"Seeking {way}"

    def step(self, now, spectrum, spec_center, busy):
        if not self.active:
            return None
        if self.dwell_until is not None:
            if now < self.dwell_until:
                return None
            self.dwell_until = None
            self._new_pass(now)
        if now > self.deadline:
            self.reset()
            return None, "Stopped: no fresh spectrum from the radio."
        if busy or now < self.wait_until or not len(spectrum or ()) or spec_center is None:
            return None
        if self.expect_center is not None:
            if abs(spec_center - self.expect_center) > 1e-4:
                return None                                 # still the picture from the old place
            self.expect_center = None
            self.wait_until = now + self.FRESH
            return None
        found = next_signal(spectrum, spec_center, self.sample_rate, self.direction, self.from_mhz,
                            self.low, self.high, channel_khz=self.channel_khz, leave=not self.from_edge)
        if found:
            mhz = tidy_hit(found[0], self.modulation, self.channels)
            words = f"Signal at {mhz:.3f} MHz, {signal_text(found[1])}"
            if not self.scanning:
                self.reset()
                return mhz, words
            self.from_mhz = found[0]
            self.from_edge = False
            self.dwell_until = now + self.DWELL
            return mhz, f"{words}. Scan holds here {self.DWELL:.0f} s"
        return self._move_on(now, spec_center)

    def _move_on(self, now, spec_center):
        """Nothing in this window: go one window along, or round to the other end of the band."""
        self.windows_left -= 1
        if self.windows_left <= 0:
            what = "Scan" if self.scanning else "Seek"
            self.reset()
            return None, f"{what} found nothing in this band."
        span = self.sample_rate / 1e6
        usable = span * (0.5 - EDGE)
        if self.direction > 0:
            at_end = spec_center + usable >= self.high
            new = self.low + 0.4 * span if at_end else spec_center + 0.8 * span
            edge = self.low
        else:
            at_end = spec_center - usable <= self.low
            new = self.high - 0.4 * span if at_end else spec_center - 0.8 * span
            edge = self.high
        new = round(new, 5)
        self.deadline = now + self.STALL
        if not needs_retune(new, spec_center, self.sample_rate):
            if abs(edge - spec_center) <= usable:
                # The band's other end is already on screen (a narrow band such as CB): look again from
                # there without moving the dongle.
                self.from_mhz = edge
                self.from_edge = True
                return None
            # Too near for the engine to move the dongle, too far to see: step back half a window, which
            # it will do, and that brings the band's other end into view.
            new = round(spec_center - self.direction * 0.5 * span, 5)
        self.from_mhz = edge if at_end else None
        self.from_edge = at_end
        self.expect_center = new
        self.wait_until = now + self.SETTLE
        return new, None


def start_seek(seeker, engine, direction, now, scanning=False):
    """Begin a seek or scan from where the engine is tuned, inside the band it is in."""
    freq = engine.pending_freq if engine.pending_freq is not None else engine.freq_mhz
    low, high = seek_band(freq, engine.active_band_profile(), engine.tune_limits())
    profile = engine.active_band_profile()
    in_band = bool(profile) and profile["range_low_mhz"] <= freq <= profile["range_high_mhz"]
    seeker.begin(direction, freq, low, high, engine.sample_rate, now, scanning=scanning,
                 modulation=engine.modulation, channels=engine.channel_plan(profile) if in_band else (),
                 channel_khz=getattr(engine, "if_bw_khz", None))


def run_seek(seeker, engine, now, fresh=True):
    """One tick of an active seek. Tunes the engine when the seeker says so; returns a message or None."""
    if not seeker.active:
        return None
    busy = bool(engine.changing_freq) or engine.pending_freq is not None
    # Advance the stall and dwell clocks even when no new spectrum arrived.
    action = seeker.step(now, engine.spectrum if fresh else None,
                         getattr(engine, "spectrum_center_mhz", None), busy)
    if not action:
        return None
    mhz, message = action
    if mhz is not None:
        engine.request_tune(mhz, recenter=True)
    engine.dirty = True
    return message


# ---- the scan strip (#277): a steady read of what the seeker is doing, so the direction, the band being
# searched, the frequency and the hold countdown stop fighting the one status line that truncates. Reads the
# seeker's own state only; it changes nothing about the search, the dwell timing or the thresholds.


def scan_hold_left(dwell_until, now):
    """Whole seconds left on a scan's hold, rounded up, or None when it is not holding."""
    if dwell_until is None:
        return None
    return max(0, int(math.ceil(dwell_until - now)))


def scan_strip(active, scanning, direction, low, high, freq_mhz, dwell_until, now):
    """The compact scan strip as ready display strings, or None when no seek or scan is running. `scanning`
    tells a scan (which holds on each signal) from a one-shot seek. Nothing here is written back."""
    if not active:
        return None
    way = "up" if direction > 0 else "down"
    hold = scan_hold_left(dwell_until, now) if scanning else None
    band = f"{low:.3f}-{high:.3f} MHz" if low is not None and high is not None else ""
    at = f"{freq_mhz:.3f}" if freq_mhz is not None else ""
    heading = f"Scan {way}" if scanning else f"Seek {way}"
    state = f"holding {hold}s" if hold is not None else "searching"
    parts = [heading] + [p for p in (band, f"at {at}" if at else "", state) if p]
    return {"scanning": bool(scanning), "heading": heading, "way": way, "band": band,
            "at": at, "hold_left": hold, "state": state, "line": "   ".join(parts)}


def scan_strip_from(seeker, freq_mhz, now):
    """The scan strip read straight off a Seeker and the frequency the radio is on."""
    return scan_strip(seeker.active, seeker.scanning, seeker.direction,
                      getattr(seeker, "low", None), getattr(seeker, "high", None),
                      freq_mhz, seeker.dwell_until, now)


def scan_button_label(scanning):
    """The seek/scan key reads STOP while a scan runs, so there is always a clearly labelled stop."""
    return "STOP" if scanning else "SCAN"


# ---- the preset browser (#278): the built-in FM presets as searchable rows. The narrow combo stays the
# quick route; this just gives a wider, filterable view of the same list, picked through the same tuning path.


def band_for_freq(mhz, profiles):
    """The name of the band `mhz` falls in, from the engine's band profiles, or '' when none covers it."""
    if mhz is None:
        return ""
    for profile in profiles or ():
        try:
            if profile["range_low_mhz"] <= mhz <= profile["range_high_mhz"]:
                return profile["name"]
        except (KeyError, TypeError):
            continue
    return ""


def fm_preset_text(name, mhz):
    """A combo row for an FM preset: the name and frequency, or just the frequency when no name is known."""
    return name if fm_stations.is_frequency_label(name, mhz) else f"{name}  {mhz:g}"


def builtin_set_text(enabled):
    """The combo row that turns the optional built-in station set on or off (#524)."""
    return ("Hide " if enabled else "Show ") + fm_stations.BUILTIN_SET["label"]


def preset_rows(fm_presets, profiles=()):
    """The FM presets as browser rows (name, frequency, band). The engine's order is kept, so a row's
    `index` maps straight back to FM_PRESETS for the existing pick_preset path."""
    rows = []
    for i, item in enumerate(fm_presets or ()):
        mhz = float(item[1])
        rows.append({"index": i, "name": item[0], "mhz": mhz,
                     "band": band_for_freq(mhz, profiles), "modulation": "WFM"})
    return rows


def preset_matches(row, query):
    terms = (query or "").strip().lower().split()
    if not terms:
        return True
    hay = f"{row['name']} {row['mhz']:.4f} {row['band']} {row['modulation']}".lower()
    return all(term in hay for term in terms)


def filter_preset_rows(rows, query=""):
    return [row for row in rows if preset_matches(row, query)]


def preset_row_label(row):
    band = f"   {row['band']}" if row["band"] else ""
    return f"{row['name']}   {row['mhz']:.1f} MHz{band}"


def set_squelch(engine, on, level):
    engine.squelch_level = squelch_engine_level(on, level)
    engine.dirty = True


def close_engine(engine):
    """Give the dongle back. If Bias-T was switched on here it is switched off first, so no voltage is left
    on the antenna lead by a tab nobody is looking at."""
    try:
        engine.stop_audio()
        engine.stop_scan()
        if getattr(engine, "bias_t_enabled", False):
            engine.set_bias_t(False)
    except Exception:
        pass
    try:
        engine.shutdown()
    except Exception:
        pass


# ---- layout: real pixels from the size of the page, so nothing depends on how Qt feels that day

SWITCH_W, SWITCH_H = 76, 36     # ops_gui/slideswitch.py; a test checks these still match
COLS = 12
MARGIN = GAP = 8
HINT_H = 20
EXTRA_H = 20                    # butts onto the waterfall with no gap, so the spectrum keeps its share


def key_height(height):
    """Touch sized keys: 48 px, or 40 px on a short window so the spectrum keeps some room."""
    return 48 if height >= 520 else 40


DEPTH_FACE_MIN = 26             # the compact 34 px keys spend 8 px on their rim and travel
TUNER_KEY_WIDTH = 76            # leave four-letter captions room without stretching to a full column


def depth_key_height(base):
    """How tall a depth key must be so its face is still a finger target: the painted keys spend part of
    their height on the drop and floor (ace_controls.depth_metrics), so the row grows by that much."""
    from .ace_controls import depth_metrics
    h, face = base, min(28, base - 4)  # full-size keys retain their original face
    while True:
        u, _r, depth, _t = depth_metrics(h)
        if h - depth - u >= face or h >= base + 40:
            return h
        h += 1


# Match recognised services conservatively. A suggestion identifies the service; each external
# decoder still uses its own receiver configuration and existing Start/take-over workflow.
DECODER_BANDS = (
    ("ais", 161.960, 162.040),
    ("same", 162.400, 162.550),
    ("aprs", 144.785, 144.815),
    ("aprs", 144.375, 144.405),
    ("sensors", 433.05, 434.79),
    ("sensors", 868.0, 870.0),
    ("adsb", 1089.5, 1090.5),
    ("dab", 174.0, 240.0),
    ("navtex", 0.489, 0.491),
    ("navtex", 0.517, 0.519),
    ("epirb", 406.0, 406.1),
    ("sonde", 400.0, 406.0),
    ("hfdl", 8.940, 8.944),
    ("hfdl", 8.955, 8.959),
    ("hfdl", 8.975, 8.979),
    ("acars", 131.715, 131.735),
    ("vdl2", 136.965, 136.985),
)


def decoder_for_frequency(mhz, mode=None):
    """Return a decoder key for a recognised tuned service, or None."""
    if mhz is None:
        return None
    for key, low, high in DECODER_BANDS:
        if low <= mhz <= high:
            return key
    if 87.5 <= mhz <= 108.0 and mode == "WFM":
        return "rds"
    if mode == "CW":
        return "morse"
    return None


def decoder_choices(suggestion=None):
    """Menu entries with the applicable service first, followed by the existing decoder cards."""
    from .decoders_panel import DECODERS, EXTRAS
    entries = [("rds", "RDS (FM)"), ("morse", "Morse (CW)")]
    entries.extend((spec.key, spec.title) for spec in DECODERS + EXTRAS)
    return sorted(entries, key=lambda entry: entry[0] != suggestion)


def open_decoder(win, key):
    """Reveal the decoder card through normal tab navigation; Start retains radio arbitration."""
    panel = getattr(win, "pages", {}).get("Decoders")
    if panel is None or not hasattr(panel, "focus_decoder"):
        return False
    if "Decoders" not in win.names:
        win.set_flag("decoders_tab", True)
    if "Decoders" not in win.names:
        return False
    win.goto(win.names.index("Decoders"))
    return win.current_name() == "Decoders" and panel.focus_decoder(key)


def layout(width, height, depth=False, extra_h=EXTRA_H):
    """Rectangles (x, y, w, h) for the spectrum and every control. Twelve equal columns; three rows of keys
    and one line of small print fill the bottom, the spectrum and waterfall take everything above. With the
    depth controls on the key rows are as tall as the painted keys need, so no row sits on the next."""
    m, g, kh = MARGIN, GAP, key_height(height)
    if depth:
        kh = depth_key_height(kh)
    inner = width - 2 * m

    def span(i, n=1):
        x0 = m + (i * (inner + g)) // COLS
        return x0, m + ((i + n) * (inner + g)) // COLS - g - x0

    hint_y = height - m - HINT_H
    y3 = hint_y - g - kh
    tuner_h = kh
    if depth:
        from .ace_controls import COMPACT_HEIGHT
        tuner_h = COMPACT_HEIGHT
    y2 = y3 - g - tuner_h
    y1 = y2 - g - tuner_h
    eh = max(EXTRA_H, int(extra_h))
    if depth:
        eh = depth_key_height(eh)
    ye = y1 - g - eh              # the band plan strip, decoder line and record keys, under the waterfall

    def key(y, i, n=1):
        x, w = span(i, n)
        if depth and y == y3 and n == 1:
            return (x, y + (kh - COMPACT_HEIGHT) // 2, w, COMPACT_HEIGHT)
        return (x, y, w, kh if y == y3 else tuner_h)

    # Keep three distinct groups at wide sizes. Distribute the spare width
    # between the strips rather than stretching seven short mode labels.
    tuner_w = min(TUNER_KEY_WIDTH, (inner + g) // COLS - g)
    spare = inner - COLS * tuner_w - (COLS - 1) * g

    def strip(start, count):
        x = m + start * (tuner_w + g) + (spare // 2 if start else 0)
        if not depth:
            return [(x + i * (tuner_w + g), y2, tuner_w, tuner_h) for i in range(count)]
        width = count * (tuner_w + g) - g
        cuts = [x + i * width // count for i in range(count + 1)]
        return [(left, y2, right - left, tuner_h) for left, right in zip(cuts, cuts[1:])]

    def end_key(y):
        return (width - m - tuner_w, y, tuner_w, tuner_h)

    def extra(i, n):
        x, w = span(i, n)
        return (x, ye, w, eh)

    def switched(y, i, n=2):
        x, _y, w, h = key(y, i, n)
        return {"label": (x, y, w - SWITCH_W - 4, h),
                "switch": (x + w - SWITCH_W, y + (h - SWITCH_H) // 2, SWITCH_W, SWITCH_H)}

    # Give both volume keys the same single-column width, even when the grid rounds unevenly.
    vol_width = (inner + g) // COLS - g

    def volume_key(i):
        x, y, w, h = key(y3, i)
        return (x + (w - vol_width) // 2, y, vol_width, h)

    return {
        "key_h": kh,
        "view": (m, m, inner, max(1, ye - m)),
        "plan": extra(0, 3), "hunt": extra(3, 2), "decode": extra(5, 2), "decoder": extra(7, 1), "rec_iq": extra(8, 2), "rec_audio": extra(10, 2),
        "entry": key(y1, 0, 3), "band": key(y1, 3, 2), "cb": key(y1, 5, 2), "preset": key(y1, 7, 2),
        "upconv": key(y1, 9, 2), "ant": end_key(y1),
        "modes": strip(0, 7),
        "steps": strip(7, 4),
        "scan": end_key(y2),
        "listen": switched(y3, 0),
        "vol_down": volume_key(2), "vol_value": key(y3, 3), "vol_up": volume_key(4),
        "squelch": switched(y3, 5),
        "sq_down": key(y3, 7), "sq_up": key(y3, 8), "gain": key(y3, 9),
        "bias": switched(y3, 10),
        "hint": (m, hint_y, inner, HINT_H),
    }


def all_rects(lay):
    """Every rectangle in a layout, flattened, for fit and overlap checks."""
    out = []
    for value in lay.values():
        if isinstance(value, tuple):
            out.append(value)
        elif isinstance(value, dict):
            out.extend(value.values())
        elif isinstance(value, list):
            out.extend(value)
    return out


def caption(options, pixels, char_px=8):
    """The longest wording that fits: options run from the full word to its shortest form."""
    for text in options:
        if len(text) * char_px <= pixels:
            return text
    return options[-1]


CAPTIONS = {"listen": ("Listen",), "squelch": ("Squelch", "Sql"), "bias": ("Bias-T",)}
STEP_KEYS = (("<<", -1, "seek"), ("<", -1, "nudge"), (">", 1, "nudge"), (">>", 1, "seek"))


def waterfall_rows(height):
    """How many history lines a waterfall this tall shows: about 4 px each, so the picture stays chunky."""
    return min(WATERFALL_ROWS, max(20, height // 4))


def rows_to_draw(filled, height):
    """Lines of real history to stretch over the waterfall. Until enough has arrived the few lines there are
    fill the whole area, so there is never an empty band under it."""
    return min(filled, waterfall_rows(height))


WATERFALL_ROW_PX = 4            # one history line this many pixels tall in the fixed-time view


def fixed_time_plan(filled, height, row_px=WATERFALL_ROW_PX):
    """The opt-in fixed-time view: each history line keeps a fixed pixel height instead of stretching to
    fill, so the time scale never shifts as rows arrive and unfilled history is left blank at the bottom.
    Returns (rows to draw, pixels per row). The rows fill from the top, newest first."""
    row_px = max(1, int(row_px))
    fits = max(0, int(height) // row_px)
    return min(filled, waterfall_rows(height), fits), row_px


def empty_state_layout(width, height, retry=False, owner=False):
    """Use the chart area for the reason and next step, with room beside it for Retry, and for the button left of
    it that hands the dongle over when it is busy."""
    pad = 8
    button_w = min(140, width // 3)
    button_h = min(48, max(1, height - 2 * pad))
    button = (width - pad - button_w, (height - button_h) // 2, button_w, button_h)
    right = button[0] - pad if retry else width - pad
    if owner:
        right -= button_w + pad
    return (pad, pad, max(1, right - pad), max(1, height - 2 * pad)), button


def view_layout(width, height, freq_chars=12, status_chars=0):
    """Where everything inside the spectrum widget goes: the trace on top, a thin line of frequency labels,
    the waterfall filling the rest, and the readout drawn over the top left of the trace on a backing strip
    with the signal meter top right."""
    axis_h = 20
    plot_h = max(70, int(height * 0.45))
    big = 64 if (plot_h >= 150 and width >= 900) else 32
    pad = 8
    meter_w = 216 if width >= 640 else 0
    freq_w = freq_chars * (big // 2)
    unit_w = 4 * 8                                             # " MHz" in the small font
    room = width - 12 - (meter_w + 8 if meter_w else 0)        # the widest the strip may be
    strip_w = min(room, max(freq_w + unit_w, status_chars * 8) + 2 * pad)
    strip = (6, 6, strip_w, big + 16 + 2 * pad)
    out = {
        "plot_h": plot_h, "axis": (0, plot_h, width, axis_h),
        "waterfall": (0, plot_h + axis_h, width, max(0, height - plot_h - axis_h)),
        "big": big, "strip": strip,
        "freq": (6 + pad, 6 + pad, freq_w, big),
        "unit": (6 + pad + freq_w, 6 + pad + big - 16, unit_w, 16),
        "status": (6 + pad, 6 + pad + big, strip_w - 2 * pad, 16),
        "status_chars": max(1, (strip_w - 2 * pad) // 8),
        "meter": None, "meter_text": None, "meter_bar": None,
    }
    if meter_w:
        mx = width - 6 - meter_w
        out["meter"] = (mx, 6, meter_w, 16 + 12 + 2 * pad + 4)
        out["meter_text"] = (mx + pad, 6 + pad, meter_w - 2 * pad, 16)
        out["meter_bar"] = (mx + pad, 6 + pad + 16 + 4, meter_w - 2 * pad, 12)
    return out


METER_SEGMENTS = 20


def meter_segments(fraction, segments=METER_SEGMENTS):
    return int(round(min(1.0, max(0.0, fraction)) * segments))


CHAMFER_CUT = 6                 # the diagonal cut on the readout and meter frames, in pixels


def chamfer_points(x, y, w, h, cut=CHAMFER_CUT):
    """The app's one cut-corner shape as a list of integer (x, y) points: the top-left and bottom-right
    corners sliced off by `cut` pixels, the same geometry as sense.label_chip and the Home panels. The
    cut is held to under half the shorter side so a tiny box never folds in on itself."""
    x, y, w, h = int(x), int(y), int(round(w)), int(round(h))
    c = max(0, min(int(cut), (min(w, h) - 1) // 2))
    return [(x + c, y), (x + w - 1, y), (x + w - 1, y + h - 1 - c),
            (x + w - 1 - c, y + h - 1), (x, y + h - 1), (x, y + c)]


def wf_order(write_index, count, capacity):
    """Row indices of a circular waterfall buffer, newest first. The buffer is written in place and the
    write head steps backwards, so the newest row is at `write_index` and older rows run forward (mod
    `capacity`). Returns at most `count` indices, so a hover repaint reads the same rows without the whole
    buffer being rolled on every new line."""
    capacity = max(1, int(capacity))
    count = max(0, min(int(count), capacity))
    return [(write_index + i) % capacity for i in range(count)]


def hover_region(fraction, width, plot_h, label_px=0):
    """The rectangle a hover line and its label cover, so only that strip is repainted when the pointer
    moves rather than the whole chart. Clamped to the widget width."""
    if fraction is None:
        return None
    width = max(1, int(width))
    hx = int(fraction * width)
    left = max(0, hx - 2)
    right = min(width, hx + 2 + max(0, int(label_px)) + 12)
    return (left, 0, right - left, int(plot_h))


HELP_LINES = (
    ("Click / tap", "Tune on release. Drag to cancel."),
    ("< > / << >>", "Step / seek the next signal"),
    ("Arrows", "Left/right fine, up/down coarse"),
    ("Shift + Left/Right", "Finer SSB and CW steps"),
    ("PgUp / PgDn", "Named list, also Shift + Up/Down"),
    ("Home", "Recentre on the tuned frequency"),
    ("G", "Snap to a grid where available"),
    ("Drag edge", "Set the IF bandwidth"),
    ("L / T", "Lock level range / fixed-time waterfall"),
    ("? / H / F1", "Show help. Esc closes it."),
)


def help_lines():
    """The keyboard and pointer help for the spectrum, as (keys, what it does) rows. Kept pure so the
    wording is tested without a screen; the sheet is drawn over the chart and dismissed with Esc."""
    return list(HELP_LINES)


# ---- the antenna aid: lengths worked out from the frequency, and the measured signal over noise
#
# An RTL-SDR cannot measure an antenna: not its resonance, its SWR or its length. All it can measure is how far
# a signal stands over the noise at a frequency. The tuner's gain is automatic, so absolute levels are not
# comparable from one moment to the next; signal over noise is. So the aid shows two things, each labelled for
# what it is: lengths CALCULATED from the frequency, and the signal over noise MEASURED now.

QUARTER_WAVE_K = 71.25          # metres times MHz: a quarter of 300 / f, with the usual 0.95 shortening factor
FIVE_EIGHTHS_K = 178.1
HALF_WAVE_K = 142.5
HAND_ANTENNA_M = 1.3            # about the longest a hand-held telescopic antenna goes
ANT_MIN_CM, ANT_MAX_CM = 1.0, 500.0
ANT_TIP = ("Antenna aid: lengths worked out for the tuned frequency, and the measured signal over noise while "
           "you slide the antenna. Type 'ant 70' to mark where a 70 cm antenna is a quarter wave, 'ant off' to clear.")


def antenna_lengths(mhz):
    """Ideal lengths in metres for a frequency in MHz: {'quarter', 'five_eighths', 'half'}, or None."""
    if not mhz or mhz <= 0:
        return None
    return {"quarter": QUARTER_WAVE_K / mhz, "five_eighths": FIVE_EIGHTHS_K / mhz, "half": HALF_WAVE_K / mhz}


def length_text(metres):
    """A length the way you would measure it: cm under 10 m (a decimal under 10 cm), metres above."""
    if metres >= 10.0:
        return f"{metres:.1f} m"
    cm = metres * 100.0
    if cm < 10.0:
        return f"{cm:.1f} cm"
    return f"{cm:.0f} cm"


def too_long_for_hand(mhz):
    lengths = antenna_lengths(mhz)
    return bool(lengths) and lengths["quarter"] > HAND_ANTENNA_M


def aid_frequency(engine):
    """The frequency the antenna is working at: the one shown to the user. With an upconverter that is
    already the real on-air frequency (the engine adds the offset only for the dongle, see hw_mhz), and
    the antenna hears the real frequency, never the offset one."""
    return engine.pending_freq if engine.pending_freq is not None else engine.freq_mhz


def parse_antenna_command(text):
    """'ant 70' or 'ant 70 cm' -> ('set', 70.0); 'ant off' -> ('off', None); 'ant' with anything else ->
    ('bad', None); text that is not an antenna command at all -> None.
    (Not '70cm' on its own: that is the name of a ham band.)"""
    words = (text or "").strip().lower().replace("cm", " cm").split()
    if not words or words[0] not in ("ant", "antenna"):
        return None
    rest = [w for w in words[1:] if w != "cm"]
    if rest == ["off"]:
        return "off", None
    if len(rest) != 1:
        return "bad", None
    try:
        cm = float(rest[0])
    except ValueError:
        return "bad", None
    if not (ANT_MIN_CM <= cm <= ANT_MAX_CM):
        return "bad", None
    return "set", cm


def parse_test_command(text):
    """Typed band-test / antenna A/B commands (#488):
    'test' -> ('toggle', None); 'test save whip' -> ('save', 'whip'); 'test cmp whip dipole' ->
    ('cmp', ('whip', 'dipole')); 'test list' -> ('list', None); 'test off' -> ('off', None) closes the table;
    'test' with anything else -> ('bad', None). Not a test command -> None."""
    from .antenna_ab import valid_name
    words = (text or "").strip().split()
    if not words or words[0].lower() != "test":
        return None
    rest = words[1:]
    if not rest:
        return "toggle", None
    verb = rest[0].lower()
    if verb == "ab" and len(rest) == 1:
        return "ab", None
    if verb == "save" and len(rest) == 2 and valid_name(rest[1]):
        return "save", rest[1]
    if verb in ("cmp", "compare") and len(rest) == 3 and valid_name(rest[1]) and valid_name(rest[2]):
        return "cmp", (rest[1], rest[2])
    if verb in ("list", "ls") and len(rest) == 1:
        return "list", None
    if verb in ("off", "close") and len(rest) == 1:
        return "off", None
    return "bad", None


TEST_CMD_HELP = "test ab, test save <name>, test cmp <A> <B>, test list, test off"


def parse_ppm_command(text):
    """Typed oscillator-correction commands:
    'ppm 12' / 'ppm -8' / 'ppm 0' -> ('set', n); 'ppm' -> ('show', None);
    'cal' or 'ppm cal' -> ('cal', None). Not a ppm command -> None."""
    words = (text or "").strip().lower().split()
    if not words:
        return None
    if words[0] == "cal" and len(words) == 1:
        return "cal", None
    if words[0] != "ppm":
        return None
    rest = words[1:]
    if not rest:
        return "show", None
    if rest == ["cal"]:
        return "cal", None
    try:
        return "set", int(round(float(rest[0])))
    except ValueError:
        return "bad", None


def resonances(length_cm, low_mhz, high_mhz):
    """Where an antenna `length_cm` long is a quarter wave, and three and five quarters, between low and high:
    [(MHz, '1/4'), ...]. Calculated from the length the user typed, with the same 0.95 factor."""
    if not length_cm or length_cm <= 0:
        return []
    metres = length_cm / 100.0
    out = []
    for k in (1, 3, 5):
        mhz = k * QUARTER_WAVE_K / metres
        if low_mhz <= mhz <= high_mhz:
            out.append((mhz, f"{k}/4"))
    return out


def resonance_label(fraction, length_cm):
    return f"{fraction} wave for {length_cm:g} cm"


CB_PLAN_PREFIX = {"UK": "UK", "CEPT": "CEPT"}


def cb_plan_items(engine, profile_name):
    """Explicit CB picker rows for a named plan: (label, profile_name, channel, freq_mhz).
    e.g. ('UK19 - 27.781250 - FM', 'UK CB FM', 19, 27.78125). [] when the plan is not a CB plan."""
    profile = engine._cb_profile(profile_name) if engine else None
    if not profile or not profile.get("channel_plan"):
        return []
    prefix = CB_PLAN_PREFIX.get(profile["channel_plan"], "CB")
    mod = "FM" if profile["modulation"] in ("NFM", "FM", "WFM") else profile["modulation"]
    rows = []
    for ch in engine.channel_plan(profile):
        rows.append((f"{prefix}{ch['channel']} - {ch['freq_mhz']:.6f} - {mod}",
                     profile_name, ch["channel"], ch["freq_mhz"]))
    return rows


def active_cb_plan_name(engine):
    """The CB plan the picker should show: the active band if it is a CB plan, else the last CB plan used
    (defaulting to UK). So an unambiguous UK19 is one tap away by default."""
    current = engine.active_band_profile() if engine else None
    if current and current.get("channel_plan") in ("UK", "CEPT"):
        return current["name"]
    name = getattr(engine, "last_cb_profile", "UK CB FM")
    return name if name in ("UK CB FM", "CEPT CB") else "UK CB FM"


def named_tuning_choices(engine):
    """Only a selected CB plan or FM broadcast profile enables named stepping."""
    profile = engine.active_band_profile() if engine else None
    if not profile or getattr(engine, "band_profile_name", None) != profile["name"]:
        return []
    if profile.get("channel_plan") in CB_PLAN_PREFIX:
        return [(label.split(" - ", 1)[0], freq, (plan, channel))
                for label, plan, channel, freq in cb_plan_items(engine, profile["name"])]
    if profile["name"] == "FM BC" and engine.modulation == "WFM":
        return [(name, mhz, index) for index, (name, mhz) in enumerate(engine.FM_PRESETS)]
    return []


def next_named_tuning(choices, frequency, direction):
    if not choices:
        return None
    current = min(range(len(choices)), key=lambda i: abs(choices[i][1] - frequency))
    return choices[(current + direction) % len(choices)]


class PeakHold:
    """Time-windowed maximum of a value (channel power above noise). Older samples age out of the window,
    so after the user stops moving the antenna the peak falls back rather than sticking forever. Pure: no
    Qt, nothing saved."""
    WINDOW = 45.0                    # seconds: long enough that a brief CB over still shows its best

    def __init__(self, window=None):
        self.window = float(window or self.WINDOW)
        self.reset()

    def reset(self):
        self._samples = []           # [(time, value)]
        self.peak = None

    def push(self, now, value):
        if value is None:
            return
        self._samples.append((now, float(value)))
        cut = now - self.window
        while self._samples and self._samples[0][0] < cut:
            self._samples.pop(0)
        self.peak = max(v for _t, v in self._samples) if self._samples else None

    def value(self):
        return self.peak


def noise_rise_db(floor_with_antenna_db, reference_floor_db):
    """How far the antenna raises the noise floor over a no-antenna reference, in dB. None when either is
    missing. Only meaningful at a fixed manual gain; under AGC absolute floor levels mean nothing."""
    if floor_with_antenna_db is None or reference_floor_db is None:
        return None
    return float(floor_with_antenna_db - reference_floor_db)


class NoiseRise:
    """Tracks how much the antenna raises the dongle's noise floor, at a fixed gain. The reference is the
    quietest smoothed floor seen since the gain / tuning signature last changed - an implied no-antenna
    floor for the chain - and the rise is how far the current floor sits above it. Resets on any signature
    change, because an absolute floor comparison is only valid at one fixed gain. Pure; nothing saved."""

    def __init__(self):
        self.reset(None)

    def reset(self, signature):
        self.signature = signature
        self.reference = None
        self.current = None

    def push(self, signature, floor_db, fixed_gain):
        """Feed the latest smoothed noise floor. `fixed_gain` is False under AGC, when the rise is not
        meaningful. Returns the rise in dB, or None."""
        if signature != self.signature:
            self.reset(signature)
        if floor_db is None or not fixed_gain:
            self.current = floor_db
            return None
        self.current = float(floor_db)
        if self.reference is None or self.current < self.reference:
            self.reference = self.current
        return noise_rise_db(self.current, self.reference)


class AntennaMeter:
    """The measured half of the aid: signal over noise at the tuned frequency, kept for WINDOW seconds.

    A single reading wanders a dB or two on its own, so the level shown is the average of the last SHORT
    seconds, the best mark is the best of those averages, and the trend only changes after a real move:
    it goes to better or worse when the last SHORT seconds differ from the SHORT seconds before them by
    ENTER_DB, and only goes back to steady when the difference falls under EXIT_DB.
    Nothing is saved anywhere; it starts again on a retune and when the tab is left."""
    WINDOW = 30.0
    SHORT = 1.5
    MIN_SIGNAL_DB = 6.0          # under this there is no steady signal to measure
    ENTER_DB = 3.0
    EXIT_DB = 1.0

    def __init__(self):
        self.freq = None
        self.signature = None
        self.reset()

    def reset(self):
        self.history = []        # [(time, dB over noise)]
        self.best = None
        self.state = "steady"

    def follow(self, mhz, channel_khz, signature=None):
        """Start again when the tuned frequency moves by more than a channel, OR when the capture signature
        (bandwidth, gain, ppm, converter) changes - all of which move the absolute levels, so a comparison
        must never be carried across one. True when it started again."""
        if mhz is None:
            return False
        width = max(1.0, float(channel_khz or 0)) / 1000.0
        moved = self.freq is None or abs(mhz - self.freq) > width
        changed = signature != self.signature
        if moved or changed:
            self.freq = mhz
            self.signature = signature
            self.reset()
            return True
        return False

    def _mean(self, start, end):
        vals = [v for t, v in self.history if start < t <= end]
        return sum(vals) / len(vals) if vals else None

    def push(self, now, snr_db):
        if snr_db is None:
            return
        self.history.append((now, float(snr_db)))
        cut = now - self.WINDOW
        while self.history and self.history[0][0] < cut:
            self.history.pop(0)
        level = self.level()
        if level is not None and level >= self.MIN_SIGNAL_DB and (self.best is None or level > self.best):
            self.best = level
        self._update_trend(now)

    def now(self):
        return self.history[-1][0] if self.history else None

    def level(self):
        """The average of the last SHORT seconds, or None with nothing measured."""
        if not self.history:
            return None
        t = self.history[-1][0]
        return self._mean(t - self.SHORT, t)

    def has_signal(self):
        level = self.level()
        return level is not None and level >= self.MIN_SIGNAL_DB

    def _update_trend(self, t):
        recent = self._mean(t - self.SHORT, t)
        before = self._mean(t - 2 * self.SHORT, t - self.SHORT)
        if recent is None or before is None or self.history[0][0] > t - 2 * self.SHORT + 0.2:
            return                                  # not enough history yet to say
        diff = recent - before
        if diff >= self.ENTER_DB:
            self.state = "better"
        elif diff <= -self.ENTER_DB:
            self.state = "worse"
        elif abs(diff) < self.EXIT_DB:
            self.state = "steady"

    def trend(self):
        """'better', 'worse' or 'steady'; None when there is no steady signal to judge."""
        return self.state if self.has_signal() else None


def reading_text(meter):
    """(big number, dimmed) for zone A: the steadied level, or '--' dimmed when there is no steady signal."""
    if meter.has_signal():
        return f"{meter.level():+.0f}", False
    return "--", True


def best_text(meter):
    return f"best {meter.best:+.0f}" if meter.best is not None and meter.has_signal() else ""


def trend_glyph(trend):
    """(glyph, word, colour name) for the trend: a filled triangle up or down, or a flat bar."""
    if trend == "better":
        return "up", "BETTER", "good"
    if trend == "worse":
        return "down", "WORSE", "warn"
    if trend == "steady":
        return "flat", "STEADY", "muted"
    return None, "No steady signal here", "muted"


AID_UNIT = ("dB over noise", "dB")
AID_NO_SIGNAL_NOTE = "Tune to a steady station to measure"
AID_CAPTION = "Lengths are calculated. The meter is measured."
GRAPH_GAP_S = 1.0               # readings further apart than this are a gap in the line, not a slope
GRAPH_MIN_SPAN_DB = 12.0        # the graph's y axis never spans less than this, so noise is not blown up
GRAPH_MARGIN_DB = 3.0
ZONE_C_MIN_W = 760              # under this view width the antenna ruler is dropped first
ZONE_B_MIN_W = 400              # then the graph
SMALL_PX, LARGE_PX = 16, 24     # the tab's two pixel fonts: 8 and 12 px a character


def antenna_strip_layout(width, height):
    """Rectangles for the aid inside the spectrum widget: a full-width strip across the bottom of the waterfall,
    about 70% of its height (never under 92 px), cut into zone A (the reading, 24%), B (the last 30 s as a
    graph, 44%) and C (the antenna ruler, 32%, wide enough for its caption). A narrow widget drops C first,
    then B. Absent zones and rows are None. 'font' is the pixel font size for the larger text."""
    view = view_layout(width, height)
    wf_h = view["waterfall"][3]
    strip_h = min(height, max(92, int(wf_h * 0.70)))
    sy = height - strip_h
    strip = (0, sy, width, strip_h)
    pad = 6
    if width >= ZONE_C_MIN_W:
        shares = (0.24, 0.44, 0.32)
    elif width >= ZONE_B_MIN_W:
        shares = (0.34, 0.66)
    else:
        shares = (1.0,)
    widths = [int(width * s) for s in shares[:-1]]
    widths.append(width - sum(widths))
    zones, x = [], 0
    for zw in widths:
        zones.append((x, sy, zw, strip_h))
        x += zw
    a, b, c = (zones + [None, None])[:3]
    big = 64 if strip_h >= 140 and a[2] >= 280 else 32
    font = LARGE_PX if strip_h >= 120 else SMALL_PX
    out = {"strip": strip, "zone_a": a, "zone_b": b, "zone_c": c, "big": big, "font": font, "rules": [],
           "graph": None, "x_labels": None, "y_labels": None, "title": None, "labels_row": None,
           "bar": None, "scale": None, "under_bar": None, "caption": None,
           "test_note": None, "test_plot": None, "test_labels": None}
    ax, ay, aw, _ah = a
    num_w = 4 * (big // 2)                                  # "+43" and room for "+100"
    out["number"] = (ax + pad, ay + pad, min(num_w, aw - 2 * pad), big)
    unit_x = out["number"][0] + out["number"][2] + 4
    out["unit"] = (unit_x, ay + pad + big - 16 - (big // 8), max(0, ax + aw - pad - unit_x), 16)
    out["trend"] = (ax + pad, ay + pad + big + 4, aw - 2 * pad, font)
    out["best"] = (ax + pad, ay + pad + big + 6 + font, aw - 2 * pad, font)
    for z in (b, c):
        if z:
            out["rules"].append((z[0], sy + 1, 1, strip_h - 2))
    if b:
        bx, by, bw, bh = b
        out["graph"] = (bx + 30, by + pad + 4, bw - 30 - pad, bh - 2 * pad - 4 - 18)
        g = out["graph"]
        out["y_labels"] = (bx + 4, by + pad, 24, g[3] + 8)
        out["x_labels"] = (g[0], g[1] + g[3] + 2, g[2], 16)
        # the band test draws in zone B instead of the graph: a line of words on top, the bars under it
        out["test_note"] = (bx + 8, by + pad, bw - 16, 16)
        out["test_plot"] = (bx + 8, by + pad + 20, bw - 16, bh - 2 * pad - 20 - 18)
        out["test_labels"] = (bx + 8, by + bh - pad - 16, bw - 16, 16)
    # the TEST tab sits on the strip's top edge over the waterfall, so it can be seen and tapped
    tab_zone = b or a
    tab_w = max(len(t) for t in TEST_TAB) * (LARGE_PX // 2) + 16
    out["test_tab"] = (tab_zone[0] + 8, max(0, sy - 26), tab_w, 26)
    out["test_tab_note"] = (tab_zone[0] + 8 + tab_w + 8, max(0, sy - 22), max(0, width - (tab_zone[0] + tab_w + 24)), 16)
    if c:
        cx, cy, cw, ch = c
        ix, iw = cx + 6, cw - 12
        y = cy + pad
        out["title"] = (ix, y, iw, font)
        y += font + 2
        out["labels_row"] = (ix, y, iw, font)
        y += font + 8
        out["bar"] = (ix + 14, y, iw - 14 - 20, 4)
        y += 4 + 6
        out["caption"] = (ix, cy + ch - pad - 16, iw, 16)
        scale = (ix, y, iw, 16)
        under = (ix, y + 18, iw, 16)
        if under[1] + under[3] + 6 <= out["caption"][1]:
            out["under_bar"] = under
        if scale[1] + scale[3] <= out["caption"][1]:
            out["scale"] = scale
    return out


def aid_rects(lay):
    """Every rectangle of an antenna strip layout, for fit checks."""
    names = ("number", "unit", "trend", "best", "graph", "x_labels", "y_labels", "title", "labels_row", "bar",
             "scale", "under_bar", "caption")
    return [lay[n] for n in names if lay.get(n)]


def graph_range(history, best=None, previous=None, margin=GRAPH_MARGIN_DB, min_span=GRAPH_MIN_SPAN_DB):
    """The graph's y axis (low, high) in dB over noise, fitted to the readings and the best mark: lowest minus
    `margin` to highest plus `margin`, widened to `min_span`, snapped outward to whole 2 dB steps. So that it
    does not jump every frame, the previous range is kept unless the data has left it or it is more than
    twice as wide as the data needs."""
    values = [v for _t, v in history]
    if best is not None:
        values.append(best)
    if not values:
        return previous or (0.0, min_span)
    lo, hi = min(values) - margin, max(values) + margin
    if hi - lo < min_span:
        mid = (lo + hi) / 2.0
        lo, hi = mid - min_span / 2.0, mid + min_span / 2.0
    lo, hi = float(np.floor(lo / 2.0) * 2.0), float(np.ceil(hi / 2.0) * 2.0)
    if previous:
        plo, phi = previous
        inside_it = plo <= min(values) and max(values) <= phi
        if inside_it and (phi - plo) <= 2 * (hi - lo):
            return previous
    return lo, hi


def grid_lines(rng, plot_h, label_px=18):
    """[(dB, labelled)] for the graph's grid: every 2 dB on a narrow axis, 5 dB on a wider one. The top and
    bottom lines are always labelled, the others when there is room."""
    lo, hi = rng
    step = 2.0 if hi - lo <= 16 else 5.0
    first = np.ceil(lo / step) * step
    values = [float(v) for v in np.arange(first, hi + 1e-9, step)]
    if not values:
        return []
    room = plot_h / max(1, len(values) - 1) >= label_px if len(values) > 1 else True
    return [(v, room or i in (0, len(values) - 1)) for i, v in enumerate(values)]


def graph_y(db, plot, rng):
    px, py, pw, ph = plot
    lo, hi = rng
    return py + ph - min(1.0, max(0.0, (db - lo) / max(1e-9, hi - lo))) * ph


def graph_points(history, now, plot, rng, span_s=AntennaMeter.WINDOW, gap_s=GRAPH_GAP_S):
    """The last `span_s` seconds of (time, dB) readings as polylines of (x, y) inside `plot`: oldest at the
    left, `now` at the right edge, the y axis from `rng`. A gap of more than `gap_s` between readings (a
    retune, say) starts a new line rather than drawing a slope through nothing."""
    px, py, pw, ph = plot
    lines, line, last_t = [], [], None
    for t, v in history:
        if t < now - span_s or t > now:
            continue
        if last_t is not None and t - last_t > gap_s and line:
            lines.append(line)
            line = []
        x = px + (1.0 - (now - t) / span_s) * pw
        line.append((min(px + pw, max(px, x)), graph_y(v, plot, rng)))
        last_t = t
    if line:
        lines.append(line)
    return lines


def fill_colour_name(trend):
    """The colour under the graph's line: good when better, warn when worse, the trace colour otherwise."""
    return {"better": "good", "worse": "warn"}.get(trend, "trace")


def ruler_ticks(mhz, bar, typed_cm=None, ruler_m=HAND_ANTENNA_M):
    """What the antenna ruler shows. The bar's full width stands for `ruler_m`. Returns
    {'ticks': [{'x', 'cm', 'name', 'label', 'hi', 'px'}] ordered left to right, 'off_end': words or None,
    'typed': {'x', 'label'} or None}. 'px' is the label's pixel font size: the quarter wave gets the larger
    one. A length longer than the ruler gets no tick; when the quarter wave is one of those, 'off_end' says
    fully out is best."""
    bx, _by, bw, _bh = bar
    out = {"ticks": [], "off_end": None, "typed": None}

    def x_for(metres):
        return bx + metres / ruler_m * bw

    lengths = antenna_lengths(mhz)
    if lengths:
        for name, frac in (("quarter", "1/4"), ("half", "1/2"), ("five_eighths", "5/8")):
            m = lengths[name]
            if m <= ruler_m:
                hi = name == "quarter"
                out["ticks"].append({"x": x_for(m), "cm": m * 100, "name": name, "hi": hi,
                                     "px": LARGE_PX if hi else SMALL_PX,
                                     "label": f"1/4 wave  {length_text(m)}" if hi else f"{frac} {length_text(m)}"})
        if lengths["quarter"] > ruler_m:
            out["off_end"] = f"Fully out: 1/4 wave is {length_text(lengths['quarter'])}"
        out["ticks"].sort(key=lambda t: t["x"])
    if typed_cm:
        out["typed"] = {"x": x_for(min(typed_cm / 100.0, ruler_m)), "label": f"yours {typed_cm:g} cm"}
    return out


def ruler_scale(ruler_m=HAND_ANTENNA_M):
    return "0", f"{ruler_m * 100:.0f} cm"


def place_labels(ticks, row):
    """Label rectangles in `row` for the ticks, the highlighted one first; a label that would overlap one
    already placed is left out (its tick is still drawn). Each label is as wide as its font needs (half its
    pixel size a character). Returns [(tick, rect or None)] in tick order."""
    rx, ry, rw, rh = row
    taken, rects = [], {}
    for t in sorted(ticks, key=lambda t: not t["hi"]):
        px = t.get("px", SMALL_PX)
        lw = len(t["label"]) * (px // 2)
        x = min(max(rx, t["x"] - lw / 2), rx + rw - lw)
        rect = (x, ry + rh - px, lw, px)
        if lw <= rw and not any(x < o[0] + o[2] + 6 and o[0] < x + lw + 6 for o in taken):
            taken.append(rect)
            rects[id(t)] = rect
    return [(t, rects.get(id(t))) for t in ticks]


# ---- the band test: the same steady stations measured again and again while the antenna is moved
#
# One reading at one frequency says little about an antenna across a band, because every station has its own
# strength. What can honestly be measured is how the signal over noise of the same few steady stations changes
# over time. So the test surveys the band once, picks up to six steady stations spread along it, measures them
# once (the start), then keeps measuring them and shows each one's change since the start.

NO_CHANGE_DB = 1.5              # stations fade a dB or two by themselves: smaller changes are called no change
SPLIT_DB = 2.0                  # the two halves of the band differ by more than this: say so
TEST_MAX_SPREAD_DB = 3.0        # a station that moved more than this during the survey is not steady
TEST_NOTE = ("Change in signal over noise since the test started, on {n} stations. Measured.",
             "Change since the test started, on {n} stations. Measured.",
             "Change since the start. Measured.")
TEST_PAUSED = "Listening paused during the test"
TEST_TOO_FEW = "Not enough steady signals in this band to test"
TEST_UNIT = ("dB vs start", "dB")
TEST_TAB = ("TEST", "TEST ON")


def zone_a_text(meter, test=None):
    """What zone A shows: the live reading, or while the band test runs its average change since the start.
    {'number', 'dim', 'unit', 'trend', 'glyph', 'word', 'colour', 'third'}."""
    if test is not None and test.active:
        s = test.summary()
        out = {"number": s["number"], "dim": s["avg"] is None, "unit": TEST_UNIT, "trend": test.trend}
        if test.trend:
            out["glyph"], out["word"], out["colour"] = trend_glyph(test.trend)
            if test.trend == "steady":
                out["word"] = "NO CHANGE"
        else:
            out["glyph"], out["word"], out["colour"] = None, "Measuring" if test.state == "running" else "Starting", "muted"
        out["third"] = s["split"] or test.progress()
        return out
    number, dim = reading_text(meter)
    glyph, word, colour = trend_glyph(meter.trend())
    return {"number": number, "dim": dim, "unit": AID_UNIT, "trend": meter.trend(), "glyph": glyph, "word": word,
            "colour": colour, "third": best_text(meter)}


def aid_hit(lay, x, y):
    """What a tap at (x, y) on the spectrum widget means while the aid is shown: 'test' on the TEST tab,
    'reset' on zone A (a new start reading while the test runs), 'strip' anywhere else on the strip (taken,
    so it does not tune), None off the strip (the spectrum's own tap to tune)."""
    def hit(r):
        return r is not None and r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]
    if hit(lay["test_tab"]):
        return "test"
    if hit(lay["zone_a"]):
        return "reset"
    if hit(lay["strip"]):
        return "strip"
    return None


def usable_half(sample_rate):
    """How far either side of the window's centre a station can be read: the trusted part, less a margin."""
    return sample_rate / 1e6 * (0.5 - EDGE) - 0.05


def receive_metrics(engine, frames, now):
    """Read the current RF window without starting a receiver or changing its candidate picker."""
    from .ghost_tools import noise_floor
    if (not engine or not engine.active or not frames.current or frames.label(now)
            or frames.capture is not engine.panadapter_fd or engine.pending_freq is not None
            or engine.spectrum_center_mhz is None
            or engine.spectrum_center_mhz != engine.center_mhz):
        return {}
    floor = noise_floor(engine.spectrum)
    if floor is None:
        return {}
    half = usable_half(engine.sample_rate)
    candidates = engine.station_scan_candidates(limit=max(len(engine.peaks), 256), remember=False)
    stations = sum(candidate["db"] > floor + engine.peak_threshold_db
                   and abs(candidate["freq_mhz"] - engine.spectrum_center_mhz) <= half for candidate in candidates)
    return {"mhz": engine.freq_mhz, "noise_db": round(floor, 1), "stations": stations}


def survey_segments(low, high, sample_rate):
    """The band cut into pieces that each fit in one capture window: [(lo, hi)], low to high."""
    width = 2 * usable_half(sample_rate) - 0.2
    out, lo = [], low
    while lo < high - 1e-9:
        hi = min(high, lo + width)
        out.append((round(lo, 5), round(hi, 5)))
        lo = hi
    return out


def plan_tune(lo, hi, center, sample_rate, limits=None):
    """Where to tune so the whole of lo..hi is in view: None when it already is, else (MHz, final). The engine
    only moves the dongle when the new frequency is outside the middle 90% of what it sees (needs_retune), so
    the target is the end of the range of good centres furthest from where it is now. When no good centre is
    far enough to move it, step away first (final False) and plan again from there."""
    u = usable_half(sample_rate)
    if center is not None and lo >= center - u and hi <= center + u:
        return None
    candidates = [hi - u, lo + u] if hi - lo <= 2 * u else [(lo + hi) / 2.0]
    if limits is not None:
        candidates = [max(limits[0], min(limits[1], t)) for t in candidates]
    good = [t for t in candidates if needs_retune(t, center, sample_rate)]
    if good:
        best = max(good, key=lambda t: abs(t - center)) if center is not None else good[0]
        return round(best, 5), True
    away = -1 if (lo + hi) / 2.0 > center else 1
    target = center + away * 0.6 * sample_rate / 1e6
    if limits is not None:
        if not limits[0] <= target <= limits[1]:
            target = center - away * 0.6 * sample_rate / 1e6
        target = max(limits[0], min(limits[1], target))
    return round(target, 5), False


def signals_between(spectrum, center, sample_rate, lo, hi, channel_khz):
    """Every signal whose middle is between lo and hi in one spectrum: [(MHz, dB over noise)], low to high."""
    out, start, leave = [], lo, False
    for _ in range(64):
        found = next_signal(spectrum, center, sample_rate, 1, start, lo, hi, channel_khz=channel_khz, leave=leave)
        if not found or found[0] <= start - 1e-9:
            break
        out.append(found)
        start, leave = found[0], True
    return out


def merge_frames(frames, tol_mhz):
    """Signals seen in every one of several spectra, as [{'mhz', 'db', 'spread'}]: the mean level and how
    far it moved between them. A signal missing from any one is not steady and is left out."""
    if not frames:
        return []
    out = []
    for mhz, db in frames[0]:
        levels = [db]
        for other in frames[1:]:
            near = [d for m, d in other if abs(m - mhz) <= tol_mhz]
            if not near:
                break
            levels.append(near[0])
        else:
            out.append({"mhz": mhz, "db": sum(levels) / len(levels), "spread": max(levels) - min(levels)})
    return out


def pick_test_stations(found, low, high, limit=6, max_spread=TEST_MAX_SPREAD_DB):
    """Up to `limit` steady stations spread along the band: the band is cut into `limit` equal parts and the
    strongest steady station in each is taken, then any places left go to the strongest of the rest.
    Returned low to high."""
    steady = sorted((f for f in found if f["spread"] <= max_spread), key=lambda f: -f["db"])
    picked = []
    part = (high - low) / max(1, limit)
    for i in range(limit):
        a, b = low + i * part, low + (i + 1) * part
        inside_part = [f for f in steady if a <= f["mhz"] < b or (i == limit - 1 and f["mhz"] == high)]
        if inside_part:
            picked.append(inside_part[0])
    for f in steady:
        if len(picked) >= limit:
            break
        if f not in picked:
            picked.append(f)
    return sorted(picked, key=lambda f: f["mhz"])


def group_stations(stations, sample_rate):
    """Stations put in groups that one capture window can read together, so a pass needs as few retunes as
    possible: [[station, ...]], low to high."""
    width = 2 * usable_half(sample_rate) - 0.2
    groups = []
    for s in sorted(stations, key=lambda s: s["mhz"]):
        if groups and s["mhz"] - groups[-1][0]["mhz"] <= width:
            groups[-1].append(s)
        else:
            groups.append([s])
    return groups


def test_trend(avg, previous="steady"):
    """better, worse or steady from the average change, with hysteresis: it moves to better or worse past
    NO_CHANGE_DB, and back to steady only under half that."""
    if avg is None:
        return None
    if avg >= NO_CHANGE_DB:
        return "better"
    if avg <= -NO_CHANGE_DB:
        return "worse"
    if abs(avg) < NO_CHANGE_DB / 2:
        return "steady"
    return previous or "steady"


def band_change_summary(stations, low, high):
    """The change since the start across the stations: {'avg', 'low', 'high', 'n', 'number', 'split', 'words'}.
    'low' and 'high' are the averages of the stations in each half of the band; 'split' is the wording when
    they differ by more than SPLIT_DB, else ''."""
    changes = [(s["mhz"], s["now"] - s["baseline"]) for s in stations
               if s.get("baseline") is not None and s.get("now") is not None]
    out = {"avg": None, "low": None, "high": None, "n": len(changes), "number": "--", "split": "",
           "words": "Measuring the start"}
    if not changes:
        return out
    avg = sum(c for _m, c in changes) / len(changes)
    mid = (low + high) / 2.0
    lows = [c for m, c in changes if m < mid]
    highs = [c for m, c in changes if m >= mid]
    out.update(avg=avg, number=f"{avg:+.1f}")
    if lows:
        out["low"] = sum(lows) / len(lows)
    if highs:
        out["high"] = sum(highs) / len(highs)
    if lows and highs and abs(out["low"] - out["high"]) > SPLIT_DB:
        out["split"] = f"low end {out['low']:+.0f}, high end {out['high']:+.0f}"
    if abs(avg) < NO_CHANGE_DB:
        out["words"] = "No real change since the start"
    else:
        out["words"] = f"{'Better' if avg > 0 else 'Worse'} by {abs(avg):.1f} dB on average"
    return out


def test_span(stations, least=6.0):
    """The bars' scale either side of zero in dB: the biggest change or best seen, at least `least`, in 2s."""
    biggest = least
    for s in stations:
        if s.get("baseline") is None:
            continue
        for v in (s.get("now"), s.get("best")):
            if v is not None:
                biggest = max(biggest, abs(v - s["baseline"]))
    return float(np.ceil(biggest / 2.0) * 2.0)


def test_bars(stations, plot, low, high, span_db=None):
    """One bar per station along a frequency axis across `plot` (low end left), each the change since the
    start: up from the middle line when better, down when worse. Returns (bars, zero y), each bar
    {'x', 'y', 'w', 'h', 'colour', 'best_y', 'label', 'centre'}; 'colour' is good, warn, or muted for a change
    under NO_CHANGE_DB. Stations with no start reading yet get no bar."""
    px, py, pw, ph = plot
    zero = py + ph / 2.0
    span = span_db or test_span(stations)
    n = max(1, len(stations))
    bw = max(4.0, min(24.0, pw / (n * 2.5)))
    bars = []
    for s in stations:
        frac = (s["mhz"] - low) / max(1e-9, high - low)
        cx = px + bw / 2 + min(1.0, max(0.0, frac)) * (pw - bw)
        bar = {"centre": cx, "x": cx - bw / 2, "w": bw, "label": f"{s['mhz']:.1f}", "y": zero, "h": 0.0,
               "colour": "muted", "best_y": None}
        if s.get("baseline") is not None and s.get("now") is not None:
            change = s["now"] - s["baseline"]
            size = min(1.0, abs(change) / span) * (ph / 2.0)
            bar["h"] = size
            bar["y"] = zero - size if change > 0 else zero
            if abs(change) >= NO_CHANGE_DB:
                bar["colour"] = "good" if change > 0 else "warn"
            if s.get("best") is not None:
                b = max(-1.0, min(1.0, (s["best"] - s["baseline"]) / span))
                bar["best_y"] = zero - b * (ph / 2.0)
        bars.append(bar)
    return bars, zero


class BandTest:
    """The band test, stepped on the page's existing tick like the Seeker. `step` returns None or
    (frequency to tune or None, message or None). States: idle, survey, baseline, running.

    Survey: each piece of the band is brought into view and read from a few fresh spectra; steady stations are
    picked (pick_test_stations). Baseline: one pass reads each station for READ_S seconds. Running: passes
    repeat; each reading moves that station's 'now' half way towards it and raises its best. Stations that
    share a window are read from the same spectra. A reading is never taken from the old window: after a retune
    it waits for a spectrum from the new centre and FRESH seconds more, as the Seeker does. Receive only."""
    FRESH = 0.4
    SURVEY_S = 0.8
    SURVEY_FRAMES = 3
    READ_S = 1.0
    STALL = 8.0
    LIMIT = 6
    MIN_STATIONS = 2

    def __init__(self):
        self.reset()

    def reset(self):
        self.state = "idle"
        self.ended = False          # the test stopped by itself: the page restores the radio
        self.stations = []
        self.groups = []
        self.segments = []
        self.found = []
        self.task = None
        self.index = 0
        self.passes = 0
        self.pass_started = None
        self.pass_s = None
        self.trend = None
        self.home_mhz = None
        self.tune_bounds = None
        self.modulation = None
        self.was_listening = False

    @property
    def active(self):
        return self.state != "idle"

    def begin(self, home_mhz, low, high, sample_rate, now, channel_khz=200, modulation="WFM", was_listening=False):
        self.reset()
        self.home_mhz, self.low, self.high = home_mhz, low, high
        self.sample_rate = sample_rate
        self.channel_khz = 200 if modulation == "WFM" else (channel_khz or 12)
        self.modulation = modulation
        self.was_listening = bool(was_listening)
        self.segments = survey_segments(low, high, sample_rate)
        self.state = "survey"
        self.index = 0
        self.deadline = now + self.STALL
        self._new_task(*self.segments[0])

    def stop(self):
        self.reset()

    def new_baseline(self, now):
        """Take a fresh start reading of the same stations (the RESET tap)."""
        if self.state != "running":
            return False
        for s in self.stations:
            s["baseline"] = s["now"] = s["best"] = s["floor"] = None
        self.trend = None
        self._start_pass("baseline", now)
        return True

    def summary(self):
        return band_change_summary(self.stations, self.low, self.high) if self.active else None

    def progress(self):
        if self.state == "survey":
            return f"Finding steady stations: {self.index + 1} of {len(self.segments)}"
        if self.state == "baseline":
            return f"Measuring the start: {self.index + 1} of {len(self.groups)}"
        if self.state == "running":
            return f"Pass {self.passes}, {self.pass_s:.1f} s each" if self.pass_s else "Measuring"
        return ""

    def _new_task(self, lo, hi, group=None):
        self.task = {"lo": lo, "hi": hi, "group": group, "phase": "tune", "expect": None, "final": True,
                     "wait_until": 0.0, "last": None, "started": None, "frames": []}

    def _start_pass(self, state, now):
        self.state = state
        self.index = 0
        self.pass_started = now
        g = self.groups[0]
        self._new_task(g[0]["mhz"], g[-1]["mhz"], g)

    def _fail(self, message):
        saved = (self.home_mhz, self.modulation, self.was_listening)
        self.reset()
        self.ended = True                           # kept so the page can put the radio back
        self.home_mhz, self.modulation, self.was_listening = saved
        return None, message

    def step(self, now, spectrum, spec_center, busy):
        if not self.active:
            return None
        if now > self.deadline:
            return self._fail("Test stopped: no fresh spectrum from the radio.")
        if busy or not len(spectrum or ()) or spec_center is None:
            return None
        t = self.task
        if t["phase"] == "tune":
            plan = plan_tune(t["lo"], t["hi"], spec_center, self.sample_rate, self.tune_bounds)
            if plan is None:
                t["phase"], t["wait_until"], t["last"] = "read", now, None
            else:
                t["expect"], t["final"] = plan
                t["phase"] = "wait"
                self.deadline = now + self.STALL
                return plan[0], None
        if t["phase"] == "wait":
            if abs(spec_center - t["expect"]) > 1e-4:
                return None                             # still the picture from the old place
            if not t["final"]:
                t["phase"] = "tune"
                return None
            t["phase"], t["wait_until"], t["last"] = "read", now + self.FRESH, spectrum
            return None
        if now < t["wait_until"] or spectrum is t["last"]:
            return None
        t["last"] = spectrum
        self.deadline = now + self.STALL
        if t["started"] is None:
            t["started"] = now
        t["frames"].append((spectrum, spec_center))
        need_s, need_n = (self.SURVEY_S, self.SURVEY_FRAMES) if self.state == "survey" else (self.READ_S, 1)
        if now - t["started"] < need_s or len(t["frames"]) < need_n:
            return None
        return self._finish_task(now)

    def survey_hits(self):
        t = self.task
        lists = [signals_between(sp, c, self.sample_rate, t["lo"], t["hi"], self.channel_khz)
                 for sp, c in t["frames"]]
        return merge_frames(lists, self.channel_khz / 2000.0)

    def _finish_task(self, now):
        t = self.task
        if self.state == "survey":
            tol = self.channel_khz / 1000.0 / 2.0
            for f in self.survey_hits():
                if not any(abs(f["mhz"] - g["mhz"]) <= tol for g in self.found):   # seen in two pieces
                    self.found.append(f)
            self.index += 1
            if self.index < len(self.segments):
                self._new_task(*self.segments[self.index])
                return None
            picked = pick_test_stations(self.found, self.low, self.high, self.LIMIT)
            if len(picked) < self.MIN_STATIONS:
                return self._fail(TEST_TOO_FEW)
            self.stations = [{"mhz": tidy_hit(f["mhz"], self.modulation), "baseline": None, "now": None,
                              "best": None, "found_db": f["db"]} for f in picked]
            self.groups = group_stations(self.stations, self.sample_rate)
            self._start_pass("baseline", now)
            return None, f"Testing on {len(self.stations)} stations. Slide the antenna."
        for s in t["group"]:
            floors = [local_floor(sp, c, self.sample_rate, s["mhz"], self.channel_khz)
                      for sp, c in t["frames"]]
            floors = [f for f in floors if f is not None]
            floor = sum(floors) / len(floors) if floors else None
            vals = [v for v in (signal_db(sp, c, self.sample_rate, s["mhz"], self.channel_khz)
                                for sp, c in t["frames"]) if v is not None]
            if not vals:
                continue
            reading = sum(vals) / len(vals)
            if floor is not None:           # the channel's local floor, kept for the A/B comparison (#488)
                s["floor"] = floor if s.get("floor") is None else 0.5 * s["floor"] + 0.5 * floor
            if self.state == "baseline":
                s["baseline"] = s["now"] = s["best"] = reading
            else:
                s["now"] = reading if s["now"] is None else 0.5 * s["now"] + 0.5 * reading
                s["best"] = max(s["best"], s["now"]) if s["best"] is not None else s["now"]
        self.index += 1
        if self.index < len(self.groups):
            g = self.groups[self.index]
            self._new_task(g[0]["mhz"], g[-1]["mhz"], g)
            return None
        self.pass_s = now - self.pass_started
        self.passes += 1
        if self.state == "running":
            self.trend = test_trend(self.summary()["avg"], self.trend)
        self._start_pass("running", now)
        return None


class HuntSweep(BandTest):
    """Repeat the existing fresh-spectrum survey across all supported band profiles."""

    def begin_hunt(self, engine, now):
        from .sdr_extras import sweep_bands
        self.reset()
        self.tune_bounds = engine.tune_limits()
        self.bands = sweep_bands(engine.BAND_PROFILES, self.tune_bounds)
        self.channel_plans = {p["name"]: engine.channel_plan(p) for p in self.bands}
        if not self.bands:
            return False
        self.home_mhz = aid_frequency(engine)
        self.modulation = engine.modulation
        self.was_listening = bool(engine.audio_enabled)
        self.sample_rate = engine.sample_rate
        self.band_index = 0
        self.hits = {}
        self.above = {}
        self.threshold = None
        self.alerts = []
        self.passes = 0
        self.state = "survey"
        self._begin_band(now)
        if self.was_listening:
            engine.stop_audio()
        return True

    def _begin_band(self, now):
        self.profile = self.bands[self.band_index]
        self.low = self.profile["range_low_mhz"]
        self.high = self.profile["range_high_mhz"]
        self.channel_khz = self.profile["if_bw_khz"]
        self.segments = survey_segments(self.low, self.high, self.sample_rate)
        self.index = 0
        self.deadline = now + self.STALL
        self._new_task(*self.segments[0])

    def progress(self):
        if not self.active:
            return "Sweep stopped"
        return (f"Pass {self.passes + 1} | {self.profile['name']} "
                f"({self.band_index + 1}/{len(self.bands)}) | Window {self.index + 1}/{len(self.segments)}")

    def _finish_task(self, now):
        from .sdr_extras import threshold_crossed
        key = (self.band_index, self.index)
        band, mode = self.profile["name"], self.profile["modulation"]
        lo, hi = self.tune_bounds
        hits = []
        for hit in self.survey_hits():
            mhz = tidy_hit(hit["mhz"], mode, self.channel_plans[band])
            hits.append(dict(hit, band=band, mode=mode, if_bw_khz=self.channel_khz,
                             mhz=max(lo, min(hi, mhz))))
        self.hits[key] = hits
        if self.threshold is not None:
            strongest = max(self.hits[key], key=lambda hit: hit["db"], default=None)
            self.above[key], alert = threshold_crossed(
                self.above.get(key, False), strongest["db"] if strongest else None, self.threshold)
            if alert:
                self.alerts.append(strongest)
        self.index += 1
        if self.index < len(self.segments):
            self._new_task(*self.segments[self.index])
        else:
            self.band_index += 1
            if self.band_index == len(self.bands):
                self.band_index = 0
                self.passes += 1
            self._begin_band(now)
        return None

    def watch(self, threshold):
        if threshold != self.threshold:
            self.above.clear()
            self.threshold = threshold

    def results(self):
        unique = {}
        for hit in sorted((hit for hits in self.hits.values() for hit in hits),
                          key=lambda hit: -hit["db"]):
            unique.setdefault((hit["band"], hit["mhz"]), hit)
        return list(unique.values())


def start_band_test(test, engine, now):
    """Begin the band test from where the engine is tuned, inside the band it is in. Listening is paused
    (a test hops the receiver round the band) and remembered so finish_band_test can put it back."""
    home = aid_frequency(engine)
    low, high = seek_band(home, engine.active_band_profile(), engine.tune_limits())
    listening = bool(engine.audio_enabled)
    if listening:
        engine.stop_audio()
    test.begin(home, low, high, engine.sample_rate, now, channel_khz=getattr(engine, "if_bw_khz", None),
               modulation=engine.modulation, was_listening=listening)
    engine.dirty = True


def run_band_test(test, engine, now, fresh=True):
    """One tick of the band test. Tunes the engine when it says so; returns a message or None."""
    if not test.active:
        return None
    busy = bool(engine.changing_freq) or engine.pending_freq is not None
    action = test.step(now, engine.spectrum if fresh else None,
                       getattr(engine, "spectrum_center_mhz", None), busy)
    if not action:
        return None
    mhz, message = action
    if mhz is not None:
        engine.request_tune(mhz, recenter=True)
    engine.dirty = True
    return message


def finish_band_test(test, engine, home=None, modulation=None, listening=None):
    """Put the radio back as it was before the test: the frequency, the mode and listening. Squelch and Bias-T
    are never touched. Safe to call when the test has already stopped by itself (pass what it remembered)."""
    home = test.home_mhz if home is None else home
    modulation = test.modulation if modulation is None else modulation
    listening = test.was_listening if listening is None else listening
    test.reset()
    if home is not None:
        engine.request_tune(home, recenter=True)
    if modulation and engine.modulation != modulation:
        engine.set_modulation(modulation)
    if listening and not engine.audio_enabled:
        engine.start_audio()
    engine.dirty = True


def build_panel(win, Switch):
    """Return (widget, activate, deactivate). Qt is imported here so the helpers load without it."""
    import threading
    import time
    from dataclasses import replace as copy_job
    from PyQt6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal, QObject
    from PyQt6.QtGui import QColor, QImage, QPainter, QPalette, QPen, QPixmap, QPolygonF
    from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListView,
                                 QListWidget, QListWidgetItem, QMenu, QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget)
    from ops_agent import capture_schedule, decode_capture
    from . import style
    from . import sdr_stations, waterfall_fps

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

    class Signals(QObject):
        ready = pyqtSignal(object)
        bias = pyqtSignal(object)

    class TuningPicker(QComboBox):
        def showPopup(self):
            # Leave room for the scrollbar beside long channel labels.
            view = self.view()
            screen = self.screen()
            limit = screen.availableGeometry().width() if screen else self.window().width()
            view.setMinimumWidth(min(limit, max(self.width(), view.sizeHintForColumn(0) + 32)))
            # Budget complete rows on the roomier side of the picker. Qt clips
            # the last row on a short screen if it has to shrink the popup.
            height = 0
            rows = 0
            room = self.window().height() // 2
            if screen:
                area = screen.availableGeometry()
                top = self.mapToGlobal(self.rect().topLeft()).y()
                room = max(top - area.top(), area.bottom() + 1 - top - self.height())
            for i in range(min(self.count(), 8)):
                row = view.sizeHintForRow(i)
                if height + row > room - 32:  # borders and style-specific scroll arrows
                    break
                rows += 1
                height += row
            self.setMaxVisibleItems(max(1, rows))
            view.setMinimumHeight(height + 2 * view.frameWidth())
            super().showPopup()
            # Qt's popup filter can commit a row on a secondary release.
            # Install last so it only receives primary clicks and keyboard input.
            view.viewport().installEventFilter(self)

        def eventFilter(self, obj, event):
            if (event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                                 QEvent.Type.MouseButtonDblClick)
                    and event.button() != Qt.MouseButton.LeftButton):
                return True
            return super().eventFilter(obj, event)

        def wheelEvent(self, event):
            # A closed combo emits activated on wheel input, even when the
            # frequency field has focus. Leave scrolling to the open list.
            event.ignore()

    class Entry(QLineEdit):
        """The frequency box. The app hands every widget a plain palette when the theme changes, which leaves
        the hint text dark grey on the dark field, so the hint colour is put back each time."""

        def changeEvent(self, e):
            super().changeEvent(e)
            if e.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
                self.fix_hint()

        def fix_hint(self):
            want = QColor(style.MUTED[theme()])
            pal = self.palette()
            if pal.color(QPalette.ColorRole.PlaceholderText) != want:
                pal.setColor(QPalette.ColorRole.PlaceholderText, want)
                self.setPalette(pal)

    class SpectrumView(QWidget):
        def __init__(self, parent):
            super().__init__(parent)
            self.setMouseTracking(True)
            # A click or Tab gives the chart keyboard focus, so the arrow keys can tune it.
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.focused = False
            self.on_named_tune = None
            self.named_keys = False
            self.on_key_tune = None      # the Panel's handler: (direction, coarse) -> step the frequency
            self.on_recenter = None      # the Panel's handler: Home recentres the window on the tuned freq
            self.spectrum = []
            self.center = 98.0
            self.sample_rate = 2_400_000
            self.tuned = 98.0
            self.modulation = "WFM"      # drives the passband: its side of the carrier and limits
            self.if_bw_khz = bw_default("WFM")
            self.on_bw_change = None     # the Panel's handler: a dragged edge sets the IF bandwidth
            self._bw_drag = None         # which edge is being dragged ("lo"/"hi"), or None
            self.peaks = []
            self.range = (0.0, 60.0)
            self.range_locked = False    # L: freeze the display level range so colours keep their meaning
            self.fixed_time = False      # T: each history line keeps a fixed height, blank below
            self.show_help = False       # ? / H: the keyboard help sheet over the chart
            self.snap = False            # G: snap arrow tuning to the channel grid (#241)
            self.snap_hz = None          # the active band's raster, set by the panel; None where there is none
            self.on_snap = None          # the Panel's handler: (on) -> recompute and say what changed
            # a pending click-to-tune (#274): a left press records the candidate; the tune commits on
            # release only if it was a click and not a drag, so a trackball nudge cannot yank the frequency
            self._press = None           # (x, y) of the press being held, or None
            self.pending_mhz = None      # the candidate frequency shown under the press until it commits
            # a circular waterfall buffer: new rows overwrite in place and the head steps back, so the
            # whole buffer is never rolled on every line (see wf_order)
            self.rows = np.zeros((WATERFALL_ROWS, WATERFALL_COLS, 3), dtype=np.uint8)
            self.seams = np.zeros(WATERFALL_ROWS, dtype=bool)   # rows that start a fresh segment after a retune
            self.row_times = [None] * WATERFALL_ROWS            # capture time of each row, for the age axis
            self._wf_head = 0            # index of the newest row in the circular buffer
            self.filled = 0
            self._wf_center = None       # the centre and rate the waterfall history was captured at
            self._wf_rate = None
            self.fps = waterfall_fps.Comparison()
            self._frame = 0              # bumped on every fresh frame, so caches know a new spectrum arrived
            self._trace_key = None       # cache the downsampled trace geometry: rebuilt per fresh frame/resize
            self._trace_pts = None
            self._bg = None              # the static grid/background drawn once into a pixmap per size/theme
            self._bg_key = None
            self.requested = False       # the readout is a requested frequency, not yet confirmed
            self.on_click = None
            self.hover = None
            self.freq_text = format_freq(None)
            self.status = ""
            self.message = ""           # shown in the middle while there is no radio to draw
            self.snr = None
            self.snr_peak = None        # peak-hold of the signal meter over the last PeakHold.WINDOW seconds
            self.ant_on = False         # the antenna aid: drawn over the waterfall while on
            self.ant_meter = None       # the Panel's AntennaMeter
            self.ant_mhz = None         # the frequency the lengths are worked out for
            self.ant_length_cm = None   # what the user typed with 'ant 70', for the marks on the spectrum
            self.ant_range = None       # the graph's current y axis (low, high) dB, kept between paints
            self.band_test = None       # the Panel's BandTest, drawn in zone B while it runs
            self.ab_result = None       # an antenna A/B comparison (#488), drawn in zone B until 'test off'
            self.on_aid_tap = None      # the Panel's handler for taps on the strip
            self.scan = None            # the scan strip (#277): a dict from scan_strip while a seek/scan runs

        def clear(self):
            self._press = self.pending_mhz = self._bw_drag = None
            self.spectrum = []
            self.peaks = []
            self.filled = 0
            self.seams[:] = False
            self.row_times = [None] * self.rows.shape[0]
            self._wf_head = 0
            self._wf_center = None
            self._wf_rate = None
            self.requested = False
            self.snr = None
            self.snr_peak = None
            self._trace_key = None
            self.freq_text = format_freq(None)
            self.update()

        def sync_controls(self, sdr):
            """Retune/mode overlays may change without a spectrum delivery or a new history row."""
            self.tuned = sdr.freq_mhz
            self.modulation = getattr(sdr, "modulation", self.modulation)
            if self._bw_drag is None:
                self.if_bw_khz = getattr(sdr, "if_bw_khz", self.if_bw_khz)

        def push(self, sdr, captured_at=None):
            """Ingest one accepted frame; control-only refreshes never call this."""
            if not sdr.spectrum:
                return
            center = getattr(sdr, "spectrum_center_mhz", None)
            center = sdr.freq_mhz if center is None else center
            # A held click or edge drag belongs to the frequency axis visible at press time.
            if not self.spectrum or waterfall_retuned(self.center, self.sample_rate, center, sdr.sample_rate):
                self._press = self.pending_mhz = self._bw_drag = None
            self.spectrum = sdr.spectrum
            self.center = center
            self.sample_rate = sdr.sample_rate
            self.sync_controls(sdr)
            self.peaks = list(getattr(sdr, "peaks", []) or [])
            self._frame += 1
            self.range = display_range(self.spectrum, self.range, locked=self.range_locked)
            retuned = waterfall_retuned(self._wf_center, self._wf_rate, self.center, self.sample_rate)
            self._wf_center, self._wf_rate = self.center, self.sample_rate
            row = waterfall_row(self.spectrum, self.rows.shape[1], *self.range)
            cap = self.rows.shape[0]
            self._wf_head = (self._wf_head - 1) % cap
            self.rows[self._wf_head] = row
            self.seams[self._wf_head] = retuned
            self.row_times[self._wf_head] = time.monotonic() if captured_at is None else captured_at
            self.filled = min(cap, self.filled + 1)
            self.update()

        def owns_tuning_arrows(self):
            return bool(self.spectrum) and self.hasFocus()

        def event(self, event):
            # Qt shortcuts run before keyPressEvent. Claim only the plot's own keys.
            if event.type() == QEvent.Type.ShortcutOverride and self.owns_tuning_arrows():
                key, mods = event.key(), event.modifiers()
                plain = mods == Qt.KeyboardModifier.NoModifier
                if ((plain and key in (Qt.Key.Key_H, Qt.Key.Key_F1, Qt.Key.Key_L, Qt.Key.Key_T, Qt.Key.Key_G))
                        or (plain and key == Qt.Key.Key_Escape and self.show_help)
                        or (key == Qt.Key.Key_Question and mods in (
                            Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier))):
                    event.accept()
                    return True
            return super().event(event)

        def resizeEvent(self, event):
            # A pixel no longer represents the same frequency on the resized plot.
            self._press = self.pending_mhz = self._bw_drag = None
            super().resizeEvent(event)

        def mousePressEvent(self, e):
            if self.show_help:
                return
            # Left button only: right-click is the context menu (handled on release by the window), and
            # the trackball feature replays a left press/release for its own clicks.
            if e.button() != Qt.MouseButton.LeftButton:
                return
            x, y = e.position().x(), e.position().y()
            w, h = self.width(), self.height()
            if self.ant_on and self.on_aid_tap and w:
                hit = aid_hit(antenna_strip_layout(w, h), x, y)
                if hit:
                    self.on_aid_tap(hit)
                    return
            # A passband-edge drag only starts from inside the trace, so a press at the same x down in the
            # waterfall no longer grabs an edge by accident.
            if self.spectrum and self.on_bw_change and tune_hit(x, y, w, h) and edge_hit_zone(y, w, h):
                lo_px, hi_px = passband_px(self.modulation, self.tuned, self.if_bw_khz,
                                           self.center, self.sample_rate, w)
                edge = pick_edge(x, lo_px, hi_px, self.modulation)
                if edge:
                    self._bw_drag = edge            # a press on an edge handle starts a bandwidth drag
                    return
            # Click-to-tune: hold the candidate and show it; it commits on release, not here, and only if
            # the press was a click rather than a drag (#274).
            if self.on_click and w and tune_hit(x, y, w, h):
                self._press = (x, y)
                self.pending_mhz = x_to_mhz(x / w, self.center, self.sample_rate)
                self.update()

        def mouseMoveEvent(self, e):
            if self._bw_drag and self.width():
                pointer = x_to_mhz(e.position().x() / self.width(), self.center, self.sample_rate)
                khz = clamp_bw(self.modulation,
                               bw_from_edge(self.modulation, self.tuned, self._bw_drag, pointer))
                self.if_bw_khz = khz
                if self.on_bw_change:
                    self.on_bw_change(khz)
                self.update()
                return
            w, h = max(1, self.width()), self.height()
            # A pending click that moves too far is a drag (a trackball nudge), so drop the candidate.
            if self._press is not None and not is_tune_click(self._press, (e.position().x(), e.position().y())):
                self._press = None
                self.pending_mhz = None
                self.update()
            old = self.hover
            self.hover = e.position().x() / w
            # repaint only the hover strip (old and new), not the whole chart, on every pointer move
            plot_h = view_layout(w, h)["plot_h"]
            self._invalidate_hover(old, plot_h, w)
            self._invalidate_hover(self.hover, plot_h, w)

        def invalidate_readouts(self):
            """Repaint both old and new readout widths, including the scan strip, without the waterfall."""
            w, h = self.width(), self.height()
            _, y, _, height = view_layout(w, h)["strip"]
            self.update(QRect(0, 0, w, min(h, y + height + 40)))

        def overlay_geometry(self):
            return (self.tuned, self.modulation, self.if_bw_khz, self.snap_hz, self.named_keys)

        def _invalidate_hover(self, fraction, plot_h, w):
            region = hover_region(fraction, w, plot_h, label_px=14 * 8)
            if region:
                self.update(QRect(*region))
            else:
                self.update()

        def mouseReleaseEvent(self, e):
            if e.button() != Qt.MouseButton.LeftButton:
                return
            if self._bw_drag:
                self._bw_drag = None
                if self.on_bw_change:
                    self.on_bw_change(self.if_bw_khz)
                self.update()
                return
            # A click must end on the plot, even when it moved less than the drag threshold.
            if self._press is not None:
                release = (e.position().x(), e.position().y())
                w, h = self.width(), self.height()
                valid = (is_tune_click(self._press, release)
                         and tune_hit(*self._press, w, h)
                         and tune_hit(*release, w, h))
                commit = self.pending_mhz if valid else None
                self._press = None
                self.pending_mhz = None
                if commit is not None and self.on_click:
                    self.on_click(commit)
                self.update()

        def leaveEvent(self, _):
            self.hover = None
            self._press = None          # a press that leaves the widget is not a click
            self.pending_mhz = None
            self.update()

        def focusInEvent(self, _):
            self.focused = True
            self.update()

        def focusOutEvent(self, _):
            self.focused = False
            self.update()

        def keyPressEvent(self, e):
            # Arrow keys tune only while the chart has focus and there is a radio drawing; everything else
            # (Tab away, typing) is left to Qt. Nothing here touches how audio is produced.
            key = e.key()
            steps = {Qt.Key.Key_Left: (-1, False), Qt.Key.Key_Right: (1, False),
                     Qt.Key.Key_Down: (-1, True), Qt.Key.Key_Up: (1, True)}
            if e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier |
                                Qt.KeyboardModifier.MetaModifier):
                return super().keyPressEvent(e)
            if self.show_help and (key in steps or key in (Qt.Key.Key_Home, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown)):
                e.accept()
                return
            shifted_list = (key in (Qt.Key.Key_Up, Qt.Key.Key_Down)
                            and e.modifiers() == Qt.KeyboardModifier.ShiftModifier)
            page_list = key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown)
            if self.spectrum and (shifted_list or page_list):
                if self.on_named_tune:
                    self.on_named_tune(1 if key in (Qt.Key.Key_Up, Qt.Key.Key_PageUp) else -1)
                # No list must never turn Shift+Up/Down into a coarse frequency jump.
                e.accept()
                return
            if self.spectrum and key in steps and self.on_key_tune:
                direction, coarse = steps[key]
                # Shift on the fine Left/Right asks for the finer SSB/CW step (#242).
                finer = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier) and not coarse
                self.on_key_tune(direction, coarse, finer)
                e.accept()
                return
            if self.spectrum and key == Qt.Key.Key_Home and self.on_recenter:
                self.on_recenter()
                e.accept()
                return
            # display-only toggles: the level-range lock, the fixed-time waterfall and the help sheet.
            # None of these touch the engine or how audio is produced.
            if key in (Qt.Key.Key_Question, Qt.Key.Key_H, Qt.Key.Key_F1):
                self._press = self.pending_mhz = self._bw_drag = None
                self.show_help = not self.show_help
                self.update()
                e.accept()
                return
            if key == Qt.Key.Key_Escape and self.show_help:
                self.show_help = False
                self.update()
                e.accept()
                return
            if key == Qt.Key.Key_L:
                self.range_locked = not self.range_locked
                self.update()
                e.accept()
                return
            if key == Qt.Key.Key_T:
                self.fixed_time = not self.fixed_time
                self.update()
                e.accept()
                return
            # Grid snap (#241): a display/tuning preference, off by default. The panel recomputes the raster
            # and says what changed; snapping only bites on a band that has a grid.
            if key == Qt.Key.Key_G:
                self.snap = not self.snap
                if self.on_snap:
                    self.on_snap(self.snap)
                self.update()
                e.accept()
                return
            super().keyPressEvent(e)

        def _background(self, w, h, plot_h, col):
            """The base fill and the plot grid, drawn once into a pixmap and reused until the widget size
            or the theme changes. Keeps every frame and every hover off the per-line grid drawing."""
            key = (w, h, plot_h, theme())
            if self._bg_key == key and self._bg is not None:
                return self._bg
            pix = QPixmap(max(1, w), max(1, h))
            pix.fill(QColor(col["base"]))
            g = QPainter(pix)
            g.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            g.setPen(QPen(QColor(col["grid"]), 1))
            for i in range(1, 8):
                g.drawLine(int(w * i / 8), 0, int(w * i / 8), plot_h)
            for i in range(1, 4):
                g.drawLine(0, int(plot_h * i / 4), w, int(plot_h * i / 4))
            g.end()
            self._bg, self._bg_key = pix, key
            return pix

        def _trace_geometry(self, w, plot_h):
            """The spectrum trace as screen points, cached per fresh frame and per size/range so a hover
            repaint reuses the last downsample and polygon instead of redoing them."""
            key = (self._frame, w, plot_h, self.range)
            if self._trace_key == key and self._trace_pts is not None:
                return self._trace_pts
            cols = downsample(self.spectrum, max(2, w // 2))
            lo, hi = self.range
            span = max(1.0, hi - lo)
            denom = max(1, len(cols) - 1)
            pts = [QPointF(i * w / denom, plot_h - 2 - ((v - lo) / span) * (plot_h - 6))
                   for i, v in enumerate(cols)]
            self._trace_key, self._trace_pts = key, pts
            return pts

        def paintEvent(self, event):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            w, h = self.width(), self.height()
            col = colours(theme())                  # asked for now, so a theme change shows on the next paint
            if self.message and not self.spectrum:
                # An empty receiver has no frequency axis or signal meter to draw. Give the
                # message the whole chart height, including on the short depth-control layout.
                rect, _ = empty_state_layout(w, h, self.parentWidget().retry_btn.isVisible(),
                                             self.parentWidget().owner_btn.isVisible())
                p.fillRect(self.rect(), QColor(col["strip"]))
                p.setPen(QColor(col["text"]))
                p.setFont(style.pixel_font(16))
                p.drawText(QRectF(*rect), Qt.AlignmentFlag.AlignCenter.value | Qt.TextFlag.TextWordWrap.value,
                           self.message)
                p.end()
                return
            lay = view_layout(w, h, max(10, len(self.freq_text)), len(self.status))
            plot_h = lay["plot_h"]
            text = QColor(col["text"])
            small = style.pixel_font(16)
            p.setFont(small)
            # the base fill and the static grid are drawn once into a pixmap and reused until the size
            # or theme changes, rather than line by line on every frame and every hover
            p.drawPixmap(0, 0, self._background(w, h, plot_h, col))
            tx = None
            if self.spectrum:
                pts = self._trace_geometry(w, plot_h)
                trace = QColor(col["trace"])
                fill = QColor(trace)
                fill.setAlpha(60)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(fill)
                p.drawPolygon(QPolygonF(pts + [QPointF(w, plot_h), QPointF(0, plot_h)]))
                p.setPen(QPen(trace, 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPolyline(QPolygonF(pts))
                n = len(self.spectrum)
                p.setPen(QPen(QColor(col["peak"]), 2))
                for b in self.peaks[:12]:               # ticks along the bottom, clear of the readout
                    x = int(b / n * w)
                    p.drawLine(x, plot_h - 8, x, plot_h)
                tx = int(mhz_to_x(self.tuned, self.center, self.sample_rate) * w)
                # the passband: a shaded band the width of the IF bandwidth, with two edge handles to drag
                lo_px, hi_px = passband_px(self.modulation, self.tuned, self.if_bw_khz,
                                           self.center, self.sample_rate, w)
                band = QColor(col["accent"])
                band.setAlpha(70 if self._bw_drag else 48)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(band)
                p.drawRect(QRectF(min(lo_px, hi_px), 0, abs(hi_px - lo_px), plot_h))
                handles = draggable_edges(self.modulation)
                edge_pen = QPen(QColor(col["accent"]), 2)
                for name, ex in (("lo", lo_px), ("hi", hi_px)):
                    if name not in handles:
                        continue
                    thick = 3 if self._bw_drag == name else 2
                    p.setPen(QPen(QColor(col["accent"]), thick))
                    exi = int(round(ex))
                    p.drawLine(exi, 0, exi, plot_h)
                    grip = 1 if name == "lo" else -1          # a short tab marking the handle, grown inward
                    p.drawLine(exi, 6, exi + grip * 5, 6)
                    p.drawLine(exi, plot_h - 6, exi + grip * 5, plot_h - 6)
                p.setPen(QPen(QColor(col["tuned"]), 2))
                p.drawLine(tx, 0, tx, plot_h)
                # the candidate tune held under a left press (#274): a dashed marker and its frequency,
                # shown until the click commits on release so you see where you are about to land
                if self.pending_mhz is not None:
                    cx = int(mhz_to_x(self.pending_mhz, self.center, self.sample_rate) * w)
                    p.setPen(QPen(QColor(col["peak"]), 1, Qt.PenStyle.DashLine))
                    p.drawLine(cx, 0, cx, plot_h)
                    label = format_freq(self.pending_mhz)
                    lw = len(label) * 8 + 8
                    lx = min(max(2, cx + 4), w - lw - 2)
                    p.setPen(QColor(col["peak"]))
                    p.drawText(QRectF(lx, 2, lw, 18), LEFT, label)
                if self.ant_on and self.ant_length_cm:
                    half_span = self.sample_rate / 2e6
                    p.setPen(QPen(QColor(col["peak"]), 1, Qt.PenStyle.DashLine))
                    for mhz, frac in resonances(self.ant_length_cm, self.center - half_span,
                                                self.center + half_span):
                        mx = int(mhz_to_x(mhz, self.center, self.sample_rate) * w)
                        p.drawLine(mx, 0, mx, plot_h)
                        label = resonance_label(frac, self.ant_length_cm)
                        lw = len(label) * 8 + 8
                        lx = min(max(2, mx + 4), w - lw - 2)
                        p.drawText(QRectF(lx, plot_h - 52, lw, 20), LEFT, label)

            # the level legend: an honest scale up the right of the plot, marked relative/uncalibrated
            # because an RTL-SDR runs automatic gain and its dB are not a calibrated power
            if self.spectrum:
                self.paint_legend(p, col, w, plot_h, small)

            p.setPen(QColor(col["muted"]))
            half = self.sample_rate / 2e6
            ax = lay["axis"]
            fm = p.fontMetrics()            # measured, not guessed: the pixel font is wider than 8 px a glyph
            for frac, mhz in ((0.0, self.center - half), (0.5, self.center), (1.0, self.center + half)):
                label = f"{mhz:.3f}"
                lw = fm.horizontalAdvance(label) + 2
                x = max(2, min(w - lw - 2, int(frac * w) - lw // 2))
                p.drawText(QRectF(x, ax[1], lw, max(ax[3], fm.height())), LEFT, label)

            wx, wy, ww, wh = lay["waterfall"]
            cap = self.rows.shape[0]
            if self.fixed_time:
                n, row_px = fixed_time_plan(self.filled, wh)
                draw_h = n * row_px          # each line keeps a fixed height; blank below until history fills
            else:
                n = rows_to_draw(self.filled, wh)
                draw_h = wh
            if n and wh > 0:
                order = wf_order(self._wf_head, n, cap)
                shown = np.ascontiguousarray(self.rows[order])
                img = QImage(shown.data, shown.shape[1], n, shown.shape[1] * 3, QImage.Format.Format_RGB888)
                p.drawImage(QRectF(wx, wy, ww, draw_h), img)
                if self.fps.running and event.region().intersects(QRect(wx, wy, ww, 1)):
                    self.fps.paint(self._frame)
                # a line across each retune seam: rows below it were captured at the old frequency
                seam_pen = QPen(QColor(col["waterfall_marker"]), 1, Qt.PenStyle.DashLine)
                p.setPen(seam_pen)
                for r, src in enumerate(order):
                    # The flag belongs to the first new row. Older rows begin below it.
                    if self.seams[src] and r + 1 < n:
                        sy = int(wy + (r + 1) * draw_h / n)
                        p.drawLine(int(wx), sy, int(wx + ww), sy)
                if tx is not None:
                    p.setPen(QPen(QColor(col["waterfall_marker"]), 2))
                    p.drawLine(tx, wy, tx, h)
                # age ticks down the left edge, read from the row timestamps
                ticks = age_ticks([self.row_times[src] for src in order], time.monotonic())
                if ticks:
                    p.setPen(QColor(col["muted"]))
                    for frac, label in ticks:
                        ty = int(wy + frac * draw_h)
                        yy = min(int(wy + draw_h) - 16, max(int(wy), ty - 8))
                        p.fillRect(QRectF(wx, ty, 6, 1), QColor(col["waterfall_marker"]))
                        p.drawText(QRectF(wx + 3, yy, 40, 16), LEFT, label)

            if self.hover is not None:
                hx = int(self.hover * w)
                p.setPen(QPen(QColor(col["muted"]), 1, Qt.PenStyle.DashLine))
                p.drawLine(hx, 0, hx, plot_h)
                label = f"{x_to_mhz(self.hover, self.center, self.sample_rate):.4f} MHz"
                lw = len(label) * 8 + 8
                lx = min(max(2, hx + 6), w - lw - 2)
                back = QColor(col["strip"])
                back.setAlpha(220)
                p.fillRect(QRectF(lx, plot_h - 30, lw, 20), back)
                p.setPen(text)
                p.drawText(QRectF(lx, plot_h - 30, lw, 20), Qt.AlignmentFlag.AlignCenter, label)

            # The readout sits over the trace on a see-through strip of the page colour, so it reads on either
            # theme. Its frame carries the app's cut corners (chamfer_points), not a plain rectangle.
            back = QColor(col["strip"])
            back.setAlpha(170)
            edge = QPen(QColor(col["strip_edge"]), 1)

            def chamfer_frame(rect):
                p.setPen(edge)
                p.setBrush(back)
                p.drawPolygon(QPolygonF([QPointF(px, py) for px, py in chamfer_points(*rect)]))

            chamfer_frame(lay["strip"])
            p.setPen(text)
            p.setFont(style.pixel_font(lay["big"]))
            p.drawText(QRectF(*lay["freq"]), LEFT,
                       self.freq_text)
            p.setFont(small)
            p.setPen(QColor(col["muted"]))
            fx = lay["freq"][0]
            unit = " MHz (requested)" if self.requested else " MHz"
            ufm = p.fontMetrics()
            ux = fx + len(self.freq_text) * (lay["big"] // 2)
            uw = max(lay["unit"][2], ufm.horizontalAdvance(unit) + 2)
            uh = max(16, ufm.height())
            p.drawText(QRectF(ux, lay["unit"][1] + 16 - uh, uw, uh), LEFT, unit)
            p.setPen(text)
            p.drawText(QRectF(*lay["status"]), LEFT,
                       fit(self.status, lay["status_chars"]))
            # the scan strip (#277): its own framed line under the readout while a seek or scan runs, so the
            # direction, band, frequency and hold countdown read at a glance instead of truncating in the
            # status line. The whole line is painted; a narrow window simply clips it at the strip edge.
            if self.scan:
                p.setFont(small)
                sx, sy, sw, sh = lay["strip"]
                line = self.scan["line"]
                scan_w = min(max(60, w - 12), max(sw, len(line) * 8 + 16))
                scan_top = sy + sh + 6
                chamfer_frame((sx, scan_top, scan_w, 16 + 16))
                head = self.scan["heading"]
                p.setPen(QColor(col["tuned"] if self.scan["scanning"] else col["accent"]))
                p.drawText(QRectF(sx + 8, scan_top + 8, scan_w - 16, 16), LEFT, head)
                rest = line[len(head):].lstrip()
                head_px = len(head) * 8 + 8
                p.setPen(text)
                p.drawText(QRectF(sx + 8 + head_px, scan_top + 8, max(0, scan_w - 16 - head_px), 16),
                           LEFT, rest)
            if lay["meter"]:
                chamfer_frame(lay["meter"])
                p.setPen(text)
                p.drawText(QRectF(*lay["meter_text"]), LEFT,
                           signal_text(self.snr, self.snr_peak))
                bx, by, bw, bh = lay["meter_bar"]
                lit = meter_segments(snr_fraction(self.snr))
                seg = bw / METER_SEGMENTS
                for i in range(METER_SEGMENTS):
                    p.fillRect(QRectF(bx + i * seg, by, max(2.0, seg - 2), bh),
                               QColor(col["meter_on"] if i < lit else col["meter_off"]))
            if self.ant_on and self.ant_meter is not None:
                self.paint_aid(p, col, w, h)
            if self.focused:
                self.paint_focus(p, col, w, h, plot_h)
            if self.show_help:
                self.paint_help(p, col, w, h)
            p.end()

        def paint_legend(self, p, col, w, plot_h, small):
            """The spectrum level scale up the right edge, marked relative/uncalibrated so the dB readout
            is never read as a calibrated power."""
            legend = level_legend(*self.range)
            p.setFont(small)
            x = w - 8 * 5
            for frac, label in legend["ticks"]:
                y = int((plot_h - 6) - frac * (plot_h - 12))
                p.setPen(QPen(QColor(col["grid"]), 1))
                p.drawLine(w - 6, y, w, y)
                p.setPen(QColor(col["muted"]))
                p.drawText(QRectF(x, y - 8, 8 * 4, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
            note = legend["note"] + (" · locked" if self.range_locked else " · auto")
            p.setPen(QColor(col["muted"]))
            p.drawText(QRectF(w - 8 * (len(note) + 1), 2, 8 * len(note), 16),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, note)

        def help_layout(self, w, h):
            """Size both columns using the active font, including desktop font overrides."""
            from PyQt6.QtGui import QFontMetrics
            rows = help_lines()
            pad = 8
            for size in (16, 14, 12, 10):
                font = style.pixel_font(size)
                metrics = QFontMetrics(font)
                line_h = metrics.height() + 2
                key_w = max(metrics.horizontalAdvance(key) for key, _ in rows) + 2
                text_w = max(metrics.horizontalAdvance(desc) for _, desc in rows) + 2
                for columns in (1, 2):
                    count = (len(rows) + columns - 1) // columns
                    width = columns * (key_w + text_w + 2 * pad) + pad
                    height = (count + 1) * line_h + 2 * pad
                    if width <= w and height <= h:
                        break
                else:
                    continue
                break
            x, y = (w - width) // 2, (h - height) // 2
            labels = [("SPECTRUM KEYS", "accent", QRectF(x + pad, y + pad, width - 2 * pad, line_h))]
            for i, (key, desc) in enumerate(rows):
                column, row = divmod(i, count)
                left = x + pad + column * (key_w + text_w + 2 * pad)
                top = y + pad + (row + 1) * line_h
                labels.append((key, "peak", QRectF(left, top, key_w, line_h)))
                labels.append((desc, "text", QRectF(left + key_w + pad, top, text_w, line_h)))
            return font, (x, y, width, height), labels

        def paint_help(self, p, col, w, h):
            font, rect, labels = self.help_layout(w, h)
            # Very small split windows can be shorter than even the two-column sheet.
            p.save()
            scale = min(1.0, w / rect[2], h / rect[3])
            if scale < 1:
                p.translate(w / 2, h / 2)
                p.scale(scale, scale)
                p.translate(-w / 2, -h / 2)
            back = QColor(col["strip"])
            back.setAlpha(240)
            p.setPen(QPen(QColor(col["strip_edge"]), 1))
            p.setBrush(back)
            p.drawPolygon(QPolygonF([QPointF(a, b) for a, b in chamfer_points(*rect)]))
            p.setFont(font)
            for text, colour, box in labels:
                p.setPen(QColor(col[colour]))
                p.drawText(box, LEFT, text)
            p.restore()

        def paint_focus(self, p, col, w, h, plot_h):
            """An orange border plus the arrow-key hint, shown while the chart has keyboard focus. Orange is
            the app's focus colour (style sheets use accent2); the step sizes read in the bright text colour."""
            orange = QColor(col["peak"])
            p.setPen(QPen(orange, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(1, 1, w - 2, h - 2))
            if not self.spectrum:
                return
            p.setFont(style.pixel_font(16))
            hint = tuning_hint(self.modulation)
            if self.named_keys:
                hint += "   PgUp/PgDn: list"
            if self.snap and self.snap_hz:          # say on screen that arrow tuning is snapping (#241)
                hint = f"{hint}   SNAP {format_step(self.snap_hz)}"
            tw = min(w - 8, len(hint) * 8 + 10)
            tx = (w - tw) // 2
            ty = plot_h - 24
            back = QColor(col["strip"])
            back.setAlpha(200)
            p.setPen(QPen(QColor(col["strip_edge"]), 1))
            p.setBrush(back)
            p.drawRect(QRectF(tx, ty, tw, 20))
            p.setPen(orange)
            p.drawText(QRectF(tx, ty, tw, 20), Qt.AlignmentFlag.AlignCenter, hint)

        def paint_aid(self, p, col, w, h):
            """The antenna aid across the bottom of the waterfall. Only draws what the pure helpers give."""
            meter = self.ant_meter
            lay = antenna_strip_layout(w, h)
            large, small = style.pixel_font(lay["font"]), style.pixel_font(SMALL_PX)
            cw_large = lay["font"] // 2
            back = QColor(col["strip"])
            back.setAlpha(230)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setPen(QPen(QColor(col["strip_edge"]), 1))
            p.setBrush(back)
            p.drawRect(QRectF(*lay["strip"]))
            for rule in lay["rules"]:
                p.fillRect(QRectF(*rule), QColor(col["strip_edge"]))

            # zone A: the reading, or the band test's average change
            test = self.band_test if (self.band_test is not None and self.band_test.active) else None
            za = zone_a_text(meter, test)
            number = za["number"]
            p.setFont(style.pixel_font(lay["big"]))
            p.setPen(QColor(col["muted"] if za["dim"] else col["text"]))
            p.drawText(QRectF(*lay["number"]), LEFT, number)
            p.setFont(small)
            p.setPen(QColor(col["muted"]))
            ux, uy, uw, uh = lay["unit"]
            unit_x = lay["number"][0] + len(number) * (lay["big"] // 2) + 6
            p.drawText(QRectF(unit_x, uy, max(0, ux + uw - unit_x), uh), LEFT,
                       caption(za["unit"], max(0, ux + uw - unit_x)))
            trend = za["trend"]
            glyph, word, colour = za["glyph"], za["word"], za["colour"]
            tx, ty, tw, th = lay["trend"]
            c = QColor(col[colour])
            text_x = tx
            g0 = ty + (th - 14) // 2
            if glyph:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c)
                if glyph == "up":
                    p.drawPolygon(QPolygonF([QPointF(tx, g0 + 14), QPointF(tx + 16, g0 + 14), QPointF(tx + 8, g0)]))
                elif glyph == "down":
                    p.drawPolygon(QPolygonF([QPointF(tx, g0), QPointF(tx + 16, g0), QPointF(tx + 8, g0 + 14)]))
                else:
                    p.fillRect(QRectF(tx, g0 + 5, 16, 4), c)
                text_x = tx + 22
            p.setFont(large)
            p.setPen(c)
            p.drawText(QRectF(text_x, ty, tx + tw - text_x, th), LEFT,
                       fit(word, max(1, int(tx + tw - text_x) // cw_large)))
            p.setPen(QColor(col["muted"]))
            p.drawText(QRectF(*lay["best"]), LEFT, fit(za["third"], max(1, lay["best"][2] // cw_large)))

            # the TEST tab on the strip's top edge
            tab = lay["test_tab"]
            p.setPen(QPen(QColor(col["accent"] if test else col["strip_edge"]), 1))
            p.setBrush(QColor(col["accent"]) if test else back)
            p.drawRect(QRectF(*tab))
            p.setFont(large)
            p.setPen(QColor(col["base"] if test else col["text"]))
            p.drawText(QRectF(*tab), Qt.AlignmentFlag.AlignCenter, TEST_TAB[1] if test else TEST_TAB[0])
            if test and test.was_listening and lay["test_tab_note"][2] > 0:
                p.setFont(small)
                p.setPen(QColor(col["text"]))
                note = lay["test_tab_note"]
                p.drawText(QRectF(*note), LEFT, fit(TEST_PAUSED, max(1, note[2] // 8)))

            if test and lay["test_plot"]:
                self.paint_test(p, col, lay, test, small)

            if lay["graph"] and not test and self.ab_result is not None:
                self.paint_ab(p, col, lay, small)
            # zone B: the last 30 seconds, on an axis fitted to them
            elif lay["graph"] and not test:
                g = lay["graph"]
                gx, gy, gw, gh = g
                rng = graph_range(meter.history, meter.best if meter.has_signal() else None,
                                  self.ant_range if meter.history else None)
                self.ant_range = rng if meter.history else None
                p.setFont(small)
                lx, _ly, lw, _lh = lay["y_labels"]
                for db, labelled in grid_lines(rng, gh):
                    y = int(graph_y(db, g, rng))
                    p.setPen(QPen(QColor(col["grid"]), 1))
                    p.drawLine(int(gx), y, int(gx + gw), y)
                    if labelled:
                        p.setPen(QColor(col["muted"]))
                        p.drawText(QRectF(lx, y - 8, lw, 16), LEFT, f"{db:.0f}")
                p.setPen(QColor(col["muted"]))
                xl = lay["x_labels"]
                p.drawText(QRectF(xl[0], xl[1], 40, 16), LEFT, "30 s")
                p.drawText(QRectF(xl[0] + xl[2] - 24, xl[1], 24, 16), LEFT, "now")
                now = meter.now()
                if now is not None:
                    trace = QColor(col["trace"])
                    fill = QColor(col[fill_colour_name(trend)])
                    fill.setAlpha(70)
                    lines = graph_points(meter.history, now, g, rng)
                    for line in lines:
                        pts = [QPointF(x, y) for x, y in line]
                        if len(pts) > 1:
                            p.setPen(Qt.PenStyle.NoPen)
                            p.setBrush(fill)
                            p.drawPolygon(QPolygonF(pts + [QPointF(pts[-1].x(), gy + gh), QPointF(pts[0].x(), gy + gh)]))
                        p.setPen(QPen(trace, 2))
                        p.setBrush(Qt.BrushStyle.NoBrush)
                        p.drawPolyline(QPolygonF(pts))
                    if lines:
                        x, y = lines[-1][-1]
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(trace)
                        p.drawRect(QRectF(x - 3, y - 3, 6, 6))
                    if meter.best is not None and meter.has_signal():
                        by = int(graph_y(meter.best, g, rng))
                        p.setPen(QPen(QColor(col["peak"]), 1, Qt.PenStyle.DashLine))
                        p.drawLine(int(gx), by, int(gx + gw), by)
                        p.setPen(QColor(col["peak"]))
                        p.drawText(QRectF(gx + 4, max(gy, by - 17), 40, 16), LEFT, "best")
                if not meter.has_signal():
                    p.setPen(QColor(col["muted"]))
                    p.drawText(QRectF(*g), Qt.AlignmentFlag.AlignCenter,
                               fit(AID_NO_SIGNAL_NOTE, max(1, int(gw) // 8)))

            # zone C: the antenna ruler
            if lay["bar"]:
                chars = max(1, lay["title"][2] // cw_large)
                p.setFont(large)
                p.setPen(QColor(col["muted"]))
                where = f"{self.ant_mhz:.3f} MHz" if self.ant_mhz else "this frequency"
                p.drawText(QRectF(*lay["title"]), LEFT, fit(f"ANTENNA FOR {where}", chars))
                bx, by, bw, bh = lay["bar"]
                ruler = ruler_ticks(self.ant_mhz, lay["bar"], self.ant_length_cm)
                p.fillRect(QRectF(bx - 12, by + bh / 2 - 7, 10, 14), QColor(col["muted"]))   # the base
                p.fillRect(QRectF(bx, by, bw, bh), QColor(col["text"]))                       # the whip
                if ruler["off_end"]:
                    end = bx + bw
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(col["accent"]))
                    p.drawPolygon(QPolygonF([QPointF(end + 2, by - 5), QPointF(end + 14, by + bh / 2),
                                             QPointF(end + 2, by + bh + 5)]))
                    p.setPen(QColor(col["accent"]))
                    p.drawText(QRectF(*lay["labels_row"]), LEFT, fit(ruler["off_end"], chars))
                for tick, rect in place_labels(ruler["ticks"], lay["labels_row"]):
                    c = QColor(col["accent"] if tick["hi"] else col["muted"])
                    x = int(tick["x"])
                    if tick["hi"]:
                        p.fillRect(QRectF(x - 1, by - 8, 3, bh + 12), c)
                        p.fillRect(QRectF(x - 4, by - 2, 9, bh + 4), c)
                    else:
                        p.fillRect(QRectF(x - 1, by - 5, 2, bh + 6), c)
                    if rect:
                        p.setFont(style.pixel_font(tick["px"]))
                        p.setPen(c)
                        p.drawText(QRectF(*rect), LEFT, tick["label"])
                p.setFont(small)
                if lay["scale"]:
                    zero, tip = ruler_scale()
                    sx, sy, sw, sh = lay["scale"]
                    p.setPen(QColor(col["muted"]))
                    p.drawText(QRectF(bx - 4, sy, 16, sh), LEFT, zero)
                    p.drawText(QRectF(bx + bw - len(tip) * 8, sy, len(tip) * 8, sh), LEFT, tip)
                if ruler["typed"]:
                    tx = ruler["typed"]["x"]
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(col["peak"]))
                    p.drawPolygon(QPolygonF([QPointF(tx, by + bh), QPointF(tx - 5, by + bh + 7),
                                             QPointF(tx + 5, by + bh + 7)]))
                    ub = lay["under_bar"]
                    if ub:
                        label = ruler["typed"]["label"]
                        lw = len(label) * 8
                        lx = min(max(ub[0], tx - lw / 2), ub[0] + ub[2] - lw)
                        p.setPen(QColor(col["peak"]))
                        p.drawText(QRectF(lx, ub[1], lw, 16), LEFT, label)
                p.setPen(QColor(col["muted"]))
                p.drawText(QRectF(*lay["caption"]), LEFT, fit(AID_CAPTION, max(1, lay["caption"][2] // 8)))

        def paint_test(self, p, col, lay, test, small):
            """Zone B while the band test runs: one bar per station along the band, the change since the start."""
            plot = lay["test_plot"]
            px, py, pw, ph = plot
            s = test.summary()
            note = lay["test_note"]
            p.setFont(small)
            p.setPen(QColor(col["muted"]))
            options = tuple(t.format(n=s["n"] or len(test.stations)) for t in TEST_NOTE)
            p.drawText(QRectF(*note), LEFT, caption(options, note[2]))
            if test.state == "survey" or not test.stations:
                p.drawText(QRectF(*plot), Qt.AlignmentFlag.AlignCenter, fit(test.progress(), max(1, pw // 8)))
                return
            bars, zero = test_bars(test.stations, plot, test.low, test.high)
            p.setPen(QPen(QColor(col["grid"]), 1))
            p.drawLine(int(px), int(zero), int(px + pw), int(zero))
            lab = lay["test_labels"]
            taken = []
            for bar in bars:
                if bar["h"] >= 1:
                    p.fillRect(QRectF(bar["x"], bar["y"], bar["w"], max(1.0, bar["h"])), QColor(col[bar["colour"]]))
                else:
                    p.fillRect(QRectF(bar["x"], zero - 1, bar["w"], 2), QColor(col["muted"]))
                if bar["best_y"] is not None:
                    p.fillRect(QRectF(bar["x"] - 2, bar["best_y"] - 1, bar["w"] + 4, 2), QColor(col["peak"]))
                lw = len(bar["label"]) * 8
                lx = min(max(lab[0], bar["centre"] - lw / 2), lab[0] + lab[2] - lw)
                if not any(lx < a + b + 4 and a < lx + lw + 4 for a, b in taken):
                    taken.append((lx, lw))
                    p.setPen(QColor(col["muted"]))
                    p.drawText(QRectF(lx, lab[1], lw, 16), LEFT, bar["label"])

        def paint_ab(self, p, col, lay, small):
            """Zone B showing an antenna A/B comparison: station rows, then the summary and any warning."""
            bx, by, bw, bh = lay["zone_b"]
            x, y0, w = bx + 8, by + 6, bw - 16
            result = self.ab_result
            footer = 1 + min(1, len(result["warnings"]))
            rows_fit = max(1, (bh - 12) // 16 - 1 - footer)
            columns = max(1, (w // 8 + 3) // (AB_CELL_CHARS + 3))
            lines, summary, warnings = antenna_ab.table_lines(result, rows_fit, columns)
            chars = max(1, w // 8)
            p.setFont(small)
            for i, line in enumerate(lines):
                p.setPen(QColor(col["muted"] if i == 0 else col["text"]))
                p.drawText(QRectF(x, y0 + 16 * i, w, 16), LEFT, fit(line, chars))
            y = by + bh - 6 - 16 * footer
            p.setPen(QColor(col["accent"]))
            p.drawText(QRectF(x, y, w, 16), LEFT, fit(summary, chars))
            if warnings:
                p.setPen(QColor(col["peak"]))
                p.drawText(QRectF(x, y + 16, w, 16), LEFT, fit(warnings[0], chars))

    PIXEL_16 = 'font-family: "Spleen 8x16"; font-size: 16px;'
    PIXEL_24 = 'font-family: "Spleen 12x24"; font-size: 24px;'
    ROW_SHEET = PIXEL_24 + ' QListView::item { min-height: 44px; }'   # comfortable finger-sized rows

    class CardDialog(QDialog):
        """The shell every browser here shares: a frameless dialog with the app's chamfered 'card' skin and
        the Spleen font, the same look as ops_gui/dialogs.py and the walkmap cluster list. Subclasses build
        their widgets into `self.card_layout` and call `self.finish()` once everything is in."""

        def __init__(self, panel, title):
            super().__init__(panel)
            self.panel = panel
            self.setModal(True)
            self.setWindowTitle(title)
            self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            self.card = QFrame(self)
            self.card.setObjectName("card")
            outer.addWidget(self.card)
            self.card_layout = QVBoxLayout(self.card)
            self.card_layout.setContentsMargins(16, 14, 16, 14)
            self.card_layout.setSpacing(10)

        def finish(self):
            try:
                style.crisp_fonts(self)
            except Exception:
                pass

    class PresetBrowser(CardDialog):
        """A searchable view of the built-in FM presets (#278): name, frequency and band on comfortable rows,
        filtered as you type. The narrow combo stays the quick route; a pick here runs the same tuning path."""

        def __init__(self, panel, rows):
            super().__init__(panel, "Presets")
            self.rows, self.done_with = rows, False
            box = self.card_layout
            card = self.card
            self.search = QLineEdit(card)
            self.search.setPlaceholderText("Search presets")
            self.search.setStyleSheet(PIXEL_16)
            self.search.textChanged.connect(self.fill)
            box.addWidget(self.search)
            self.list = QListWidget(card)
            self.list.setStyleSheet(ROW_SHEET)
            self.list.setMinimumSize(340, 360)
            self.list.itemClicked.connect(self.chosen)
            self.list.itemActivated.connect(self.chosen)        # Enter
            box.addWidget(self.list)
            close = QPushButton("Close", card)
            close.setAutoDefault(False)                         # or Enter in the list would press it as well
            close.setStyleSheet(PIXEL_16)
            close.clicked.connect(self.reject)
            box.addWidget(close)
            self.fill()
            self.finish()

        def fill(self, *_):
            self.list.clear()
            for row in filter_preset_rows(self.rows, self.search.text()):
                item = QListWidgetItem(preset_row_label(row))
                item.setData(Qt.ItemDataRole.UserRole, row["index"])
                self.list.addItem(item)

        def chosen(self, item):
            idx = item.data(Qt.ItemDataRole.UserRole)
            if idx is not None and not self.done_with:          # some desktops call a click an activation too
                self.done_with = True
                self.panel.tune_preset(idx)
                self.accept()

    class StationBrowser(CardDialog):
        """Organise the remembered stations (#279): search and a favourites filter, rename, a note, a
        favourite toggle and an undoable removal, with a tap to tune through the usual path. The automatic
        'heard' capture that fills the list belongs to #201; a single Remember current seeds it meanwhile."""

        def __init__(self, panel):
            super().__init__(panel, "Remembered stations")
            self.favourites_only = False
            self.undo = None
            box = self.card_layout
            card = self.card
            self.search = QLineEdit(card)
            self.search.setPlaceholderText("Search stations")
            self.search.setStyleSheet(PIXEL_16)
            self.search.textChanged.connect(self.fill)
            box.addWidget(self.search)
            self.list = QListWidget(card)
            self.list.setStyleSheet(ROW_SHEET)
            self.list.setMinimumSize(360, 340)
            self.list.itemDoubleClicked.connect(lambda _item: self.tune())
            box.addWidget(self.list)
            self.undo_btn = self._row(box, [("Favourite", self.toggle_fav), ("Rename", self.rename),
                                            ("Note", self.note)])
            self._row(box, [("Remove", self.remove), ("Undo", self.undo_remove),
                            ("Remember current", self.remember_current)])
            self.only_btn = QPushButton("Favourites only", card)
            self.only_btn.setCheckable(True)
            self.only_btn.setStyleSheet(PIXEL_16)
            self.only_btn.toggled.connect(self.set_only)
            box.addWidget(self.only_btn)
            self.tune_btn = QPushButton("Tune", card)
            self.tune_btn.setStyleSheet(PIXEL_16)
            self.tune_btn.clicked.connect(self.tune)
            box.addWidget(self.tune_btn)
            close = QPushButton("Close", card)
            close.setStyleSheet(PIXEL_16)
            close.clicked.connect(self.reject)
            box.addWidget(close)
            self.fill()
            self.finish()

        def _row(self, box, buttons):
            line = QHBoxLayout()
            made = {}
            for text, slot in buttons:
                b = QPushButton(text, self.card)
                b.setStyleSheet(PIXEL_16)
                b.clicked.connect(slot)
                line.addWidget(b)
                made[text] = b
            box.addLayout(line)
            return made.get("Undo")

        def selected_id(self):
            item = self.list.currentItem()
            return item.data(Qt.ItemDataRole.UserRole) if item else None

        def fill(self, *_):
            keep = self.selected_id()
            self.list.clear()
            shown = sdr_stations.sort_stations(sdr_stations.filter_stations(
                self.panel.stations, self.search.text(), self.favourites_only))
            for st in shown:
                item = QListWidgetItem(sdr_stations.station_label(st))
                item.setData(Qt.ItemDataRole.UserRole, st["id"])
                if st["note"]:
                    item.setToolTip(st["note"])
                self.list.addItem(item)
                if st["id"] == keep:
                    self.list.setCurrentItem(item)
            if not shown:
                blank = QListWidgetItem("No remembered stations yet." if not self.panel.stations
                                        else "No matches.")
                blank.setFlags(Qt.ItemFlag.NoItemFlags)
                self.list.addItem(blank)
            if self.undo_btn is not None:
                self.undo_btn.setEnabled(self.undo is not None)

        def set_only(self, on):
            self.favourites_only = bool(on)
            self.fill()

        def _change(self, new_list):
            self.panel.stations = new_list
            self.panel.after_station_change()
            self.fill()

        def toggle_fav(self):
            sid = self.selected_id()
            if sid:
                self._change(sdr_stations.toggle_favourite(self.panel.stations, sid))

        def rename(self):
            from PyQt6.QtWidgets import QInputDialog
            sid = self.selected_id()
            if not sid:
                return
            st = sdr_stations.find(self.panel.stations, sid)
            text, ok = QInputDialog.getText(self, "Rename station", "Name:", text=st["name"])
            if ok:
                self._change(sdr_stations.rename(self.panel.stations, sid, text))

        def note(self):
            from PyQt6.QtWidgets import QInputDialog
            sid = self.selected_id()
            if not sid:
                return
            st = sdr_stations.find(self.panel.stations, sid)
            text, ok = QInputDialog.getMultiLineText(self, "Station note", "Note:", st["note"])
            if ok:
                self._change(sdr_stations.set_note(self.panel.stations, sid, text))

        def remove(self):
            sid = self.selected_id()
            if not sid:
                return
            new_list, self.undo = sdr_stations.remove(self.panel.stations, sid)
            self._change(new_list)

        def undo_remove(self):
            if self.undo:
                new_list = sdr_stations.restore(self.panel.stations, self.undo)
                self.undo = None
                self._change(new_list)

        def remember_current(self):
            if self.panel.remember_current():
                self.fill()

        def tune(self):
            sid = self.selected_id()
            if sid:
                self.panel.tune_station(sid)
                self.accept()

    class CaptureList(CardDialog):
        """Scheduled captures (#480): the jobs in time order, Up and Down (or the trackball) to pick, Delete or
        Remove to drop one, and a row to add a capture of the tuned frequency at a set time. Passes are added
        from the Satellites tab; the panel's one second timer does the recording."""

        def __init__(self, panel):
            super().__init__(panel, "Scheduled captures")
            box = self.card_layout
            card = self.card
            self.list = QListWidget(card)
            self.list.setStyleSheet(ROW_SHEET)
            self.list.setMinimumSize(560, 220)
            box.addWidget(self.list)
            self.status = QLabel("", card)
            self.status.setStyleSheet(PIXEL_16 + " color: %s;" % style.TOKENS[theme()]["muted"])
            self.status.setWordWrap(True)
            box.addWidget(self.status)
            add = QHBoxLayout()
            self.kind = QComboBox(card)
            self.kind.addItem("I/Q", "iq")
            self.kind.addItem("Audio", "audio")
            self.kind.addItem("Meteor-M", "meteor")
            self.kind.addItem("Decoder", "decoder")
            self.kind.setAccessibleName("What to record")
            self.start_in = QSpinBox(card)
            self.start_in.setRange(0, 24 * 60)
            self.start_in.setValue(1)
            self.start_in.setPrefix("in ")
            self.start_in.setSuffix(" min")
            self.start_in.setAccessibleName("Start in minutes")
            self.length = QSpinBox(card)
            self.length.setRange(1, 240)
            self.length.setValue(10)
            self.length.setPrefix("for ")
            self.length.setSuffix(" min")
            self.length.setAccessibleName("Length in minutes")
            self.wanted = self.length.value()       # kept while a choice with a shorter limit is passed over
            self.length.valueChanged.connect(lambda value: setattr(self, "wanted", value))
            self.decoder = QComboBox(card)
            for key, name in sorted(decode_capture.NAMES.items(), key=lambda item: item[1].lower()):
                self.decoder.addItem(name, key)
            self.decoder.setAccessibleName("Which decoder")
            self.decoder.setStyleSheet(PIXEL_16)
            box.addWidget(self.decoder)
            add_btn = QPushButton("Add tuned", card)
            add_btn.clicked.connect(self.add_tuned)

            def update_kind():
                kind, key = self.kind.currentData(), self.decoder.currentData()
                weather, decoding = kind == "meteor", kind == "decoder"
                self.decoder.setVisible(decoding)
                wanted = self.wanted
                self.length.setMaximum(30 if weather else decode_capture.limit_seconds(key) // 60 if decoding else 240)
                self.length.setValue(wanted)
                self.wanted = wanted
                add_btn.setText("Add 137.9" if weather else "Add" if decoding else "Add tuned")
                if decoding:
                    where = "%g MHz" % self.decoder_mhz() if decode_capture.tunable(key) else "its own channels"
                    self.status.setText("Uses %s. Needs a free receiver and SDR power on." % where)
                else:
                    self.status.setText("SatDump needs a free receiver and SDR power on." if weather else "")

            self.kind.currentIndexChanged.connect(update_kind)
            self.decoder.currentIndexChanged.connect(update_kind)
            update_kind()
            for w in (self.kind, self.start_in, self.length, add_btn):
                w.setStyleSheet(PIXEL_16)
                add.addWidget(w)
            box.addLayout(add)
            keys = QHBoxLayout()
            remove = QPushButton("Remove", card)
            remove.clicked.connect(self.remove)
            close = QPushButton("Close", card)
            close.clicked.connect(self.reject)
            release = QPushButton("Release idle SDR", card)
            release.clicked.connect(self.release_idle)
            for w in (remove, release, close):
                w.setStyleSheet(PIXEL_16)
                keys.addWidget(w)
            box.addLayout(keys)
            self.fill()
            self.list.setFocus()
            self.finish()

        def fill(self, keep=None):
            keep = keep if keep is not None else self.selected_id()
            self.list.clear()
            jobs = self.panel.schedule.list()
            # The timer may mutate a row while its old description is still on screen.
            self.displayed_jobs = {job.id: copy_job(job) for job in jobs}
            for job in jobs:
                item = QListWidgetItem(capture_schedule.describe(job))
                item.setData(Qt.ItemDataRole.UserRole, job.id)
                item.setToolTip("\n".join(filter(None, (job.note, job.path))))
                self.list.addItem(item)
            if not jobs:
                blank = QListWidgetItem("Nothing scheduled. Add a pass from the Satellites tab, or the tuned "
                                        "frequency below.")
                blank.setFlags(Qt.ItemFlag.NoItemFlags)
                self.list.addItem(blank)
                return
            ids = [j.id for j in jobs]
            self.list.setCurrentRow(ids.index(keep) if keep in ids else 0)

        def selected_id(self):
            item = self.list.currentItem()
            return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

        def remove(self):
            jid = self.selected_id()
            if not jid:
                return
            row = self.list.currentRow()
            job = self.displayed_jobs[jid]
            schedule = self.panel.schedule
            try:
                schedule.reload_if_changed()
                if job.state == "running" and schedule.get(jid) == job:
                    note = "Removed while recording."
                    self.panel.finish_capture(job, note)
                    job = copy_job(job, state="failed", note=note)
                if not schedule.remove(jid, expected=job):
                    self.fill()
                    self.status.setText("Schedule changed. Check the refreshed list before removing a capture.")
                    return
            except OSError as err:
                self.status.setText(f"Could not remove capture: {err}")
                return
            self.status.setText("Removed.")
            self.fill(keep="")
            jobs = self.panel.schedule.list()
            if jobs:
                self.list.setCurrentRow(min(row, len(jobs) - 1))

        def release_idle(self):
            p = self.panel
            e = p.sdr
            held = getattr(win, "res_held", {})
            if (not e or held.get("sdr") != "SDR" or p.bias_busy or p.starting or p.rig_server
                    or e.iq_recorder or e.audio_recorder or e.pending_freq is not None or any(p.tuning_activity())):
                self.status.setText("No idle SDR to release. Listening, recording and other users keep the receiver.")
                return
            held.pop("sdr", None)
            p.deactivate()
            self.status.setText("Receiver released. Keep SDR power on for the capture.")

        def decoder_mhz(self):
            """The tuned frequency while the SDR runs, else the decoder's usual one."""
            e = self.panel.sdr
            return (e.pending_freq or e.freq_mhz) if e else decode_capture.default_mhz(self.decoder.currentData())

        def add_tuned(self):
            e = self.panel.sdr
            weather = self.kind.currentData() == "meteor"
            decoder = self.decoder.currentData() if self.kind.currentData() == "decoder" else ""
            if decoder:
                from ops_agent import cli_decode
                missing = cli_decode.missing_tools(decoder)
                if missing:
                    self.status.setText("%s needs %s. Set it up in Decoders or Settings > Features first." % (
                        self.decoder.currentText(), ", ".join(missing).replace("|", " or ")))
                    return
            elif not weather and e is None:
                self.status.setText("Start the SDR first: the tuned frequency is what gets scheduled.")
                return
            start = time.time() + self.start_in.value() * 60.0
            try:
                freq = 137.9 if weather else self.decoder_mhz() if decoder else e.pending_freq or e.freq_mhz
                job = capture_schedule.make_job(self.kind.currentData(), freq, start,
                                                start + self.length.value() * 60.0, decoder=decoder)
                self.panel.schedule.add(job, time.time())
            except capture_schedule.ScheduleError as err:
                self.status.setText(str(err))
                return
            except OSError as err:
                self.status.setText(f"Could not save the schedule: {err}")
                return
            self.status.setText("Scheduled. Release idle SDR before the pass." if weather else
                                "Scheduled. Release idle SDR before it starts." if decoder else "Scheduled.")
            self.fill(keep=job.id)

        def keyPressEvent(self, ev):
            if ev.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                self.remove()
            else:
                super().keyPressEvent(ev)

    class PlanStrip(QWidget):
        """The band plan under the waterfall (#463): bands and segments for the span on screen. Hover names the
        allocation and its source; a click opens a menu of bands to jump to."""

        KINDS = {"amateur": "good", "broadcast": "trace", "pmr": "warn", "marine": "accent", "airband": "peak",
                 "ism": "warn"}

        def __init__(self, parent, plan):
            super().__init__(parent)
            from . import sdr_extras
            self.extras = sdr_extras
            self.plan = plan
            self.center, self.rate, self.tuned = 98.0, 2.4e6, None
            self.on_jump = self.on_edit = self.on_reload = None
            self.setMouseTracking(True)

        def follow(self, center, rate, tuned):
            if (center, rate, tuned) != (self.center, self.rate, self.tuned):
                self.center, self.rate, self.tuned = center, rate, tuned
                self.update()

        def mhz_at(self, x):
            return self.center + (x / max(1, self.width()) - 0.5) * self.rate / 1e6

        def mouseMoveEvent(self, ev):
            self.setToolTip(self.extras.strip_tooltip(self.plan, self.mhz_at(ev.position().x())))

        def mousePressEvent(self, ev):
            from PyQt6.QtWidgets import QMenu
            from . import bandplan
            menu = QMenu(self)
            for name, centre_hz, _span in bandplan.jump_list(self.plan):
                act = menu.addAction(f"{name}  {centre_hz / 1e6:.3f} MHz")
                act.setData(centre_hz / 1e6)
            menu.addSeparator()
            menu.addAction("Edit band plan…").setData("edit")
            menu.addAction("Reload band plan").setData("reload")
            chosen = menu.exec(ev.globalPosition().toPoint())
            if chosen is None:
                return
            self.choose(chosen.data())

        def choose(self, data):
            """Act on a menu pick: a frequency jumps, 'edit' seeds the user copy, 'reload' rereads it."""
            if data == "edit":
                if self.on_edit:
                    self.on_edit()
            elif data == "reload":
                if self.on_reload:
                    self.on_reload()
            elif data is not None and self.on_jump:
                self.on_jump(data)

        def set_plan(self, plan):
            self.plan = plan
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            w, h = self.width(), self.height()
            col = colours(theme())
            p.fillRect(0, 0, w, h, QColor(col["strip"]))
            text = QColor(col["text"])
            for x0, x1, entry in self.extras.strip_entries(self.plan, self.center, self.rate, w):
                band = entry["level"] == "band"
                colour = QColor(col[self.KINDS.get(entry.get("kind"), "grid")])
                colour.setAlpha(110 if band else 170)
                if band:
                    p.fillRect(x0, 0, x1 - x0, h, colour)
                else:
                    p.fillRect(x0, h // 2, x1 - x0, h - h // 2, colour)
                    p.setPen(QPen(text))
                    p.drawLine(x0, h // 2, x0, h)
                p.setPen(QPen(text))
                if (x1 - x0) > len(entry["name"]) * 6 + 4:
                    rect = QRect(x0 + 2, 0 if band else h // 2, x1 - x0 - 4, h // 2)
                    p.drawText(rect, int(LEFT), entry["name"])
            if self.tuned is not None and self.rate:
                tx = int(((self.tuned - self.center) * 1e6 / self.rate + 0.5) * w)
                p.setPen(QPen(QColor(col["tuned"]), 2))
                p.drawLine(tx, 0, tx, h)
            p.end()

    class AntennaComparison(CardDialog):
        """One baseline pass on A, then exactly the same station centres on B."""

        def __init__(self, panel):
            super().__init__(panel, "Compare antennas")
            self.first = None
            self.measuring = False
            self.path = antenna_ab.data_path()
            self.resize(630, 340)
            self.card_layout.addWidget(QLabel("Antenna A/B  ·  dB above local noise"))
            self.note = QLabel("Fit A and give it a new name. Keep both antennas in the same position. "
                               "Use fixed gain. Listening pauses during measurement.")
            self.note.setWordWrap(True)
            self.card_layout.addWidget(self.note)
            self.name = QLineEdit()
            self.name.setPlaceholderText("Antenna A name")
            self.name.setAccessibleName("Antenna name")
            self.name.setMaxLength(20)
            self.card_layout.addWidget(self.name)
            self.results = QListWidget()
            self.results.setStyleSheet(PIXEL_16)
            self.results.hide()
            self.card_layout.addWidget(self.results)
            row = QHBoxLayout()
            self.measure = QPushButton("Measure A")
            self.measure.clicked.connect(self.begin)
            row.addWidget(self.measure)
            close = QPushButton("Close")
            close.clicked.connect(self.reject)
            row.addWidget(close)
            self.card_layout.addLayout(row)
            self.finished.connect(self.closed)
            self.finish()

        def closed(self, *_):
            if self.measuring:
                self.panel.stop_test()
            self.panel.ab_dialog = None
            self.deleteLater()

        def begin(self):
            panel, name = self.panel, self.name.text().strip()
            e = panel.sdr
            if self.measuring or not e or not self.measure.isVisible():
                return
            if not antenna_ab.valid_name(name):
                self.note.setText("Use 1 to 20 letters, digits, dots, dashes or underscores.")
                return
            if antenna_ab.load_record(self.path, name):
                self.note.setText("That name is already saved. Choose a new one.")
                return
            if e.rf_gain_mode == "auto" or e.effective_rf_gain_db() is None:
                self.note.setText("Close this guide and choose a fixed RF gain before measuring.")
                return
            if getattr(e, "bias_t_enabled", False) or panel.bias_busy:
                self.note.setText("Switch Bias-T off before changing antennas.")
                return
            if panel.rec_iq.isChecked() or panel.rec_audio.isChecked():
                self.note.setText("Stop recording before testing antennas.")
                return
            if e.changing_freq or e.pending_freq is not None:
                self.note.setText("Wait for tuning to finish and try again.")
                return
            if self.first and (self.signature != panel._aid_signature(e) or self.first["modulation"] != e.modulation
                               or self.first["sample_rate"] != e.sample_rate):
                self.note.setText("Settings changed. Restore the original settings or start again.")
                return
            self.signature = panel._aid_signature(e)
            panel.toggle_test()
            test = panel.band_test
            if self.first:
                test.stations = [dict(mhz=row["mhz"], baseline=None, best=None, now=None)
                                 for row in self.first["stations"]]
                test.groups = group_stations(test.stations, test.sample_rate)
                test._start_pass("baseline", time.monotonic())
            self.measuring = True
            self.name.setEnabled(False)
            self.measure.setEnabled(False)
            self.note.setText(test.progress())

        def advance(self, message=None):
            if not self.measuring:
                return
            test = self.panel.band_test
            if test.active and test.state != "running":
                self.note.setText(test.progress())
                return
            self.measuring = False
            self.name.setEnabled(True)
            self.measure.setEnabled(True)
            if not test.active:
                self.note.setText(message or "Test stopped. Check the settings and try again.")
                return
            self.panel.stop_test()
            record = self.panel.last_test
            if not record or len(record["stations"]) < test.MIN_STATIONS:
                self.note.setText("Too few readings. Please try again.")
                return
            try:
                saved = antenna_ab.save_record(self.path, self.name.text().strip(), record, replace=False)
            except (OSError, ValueError) as exc:
                self.note.setText(f"Could not save readings: {exc}")
                return
            if self.first is None:
                self.first = saved
                self.name.clear()
                self.name.setPlaceholderText("Antenna B name")
                self.name.setFocus()
                self.measure.setText("Measure B")
                self.note.setText(f"Saved {saved['name']}. Fit B and give it a name. "
                                  f"I'll repeat the same {len(saved['stations'])} frequencies.")
                return
            result = antenna_ab.compare(self.first, saved)
            self.measure.hide()
            self.name.hide()
            self.results.show()
            self.results.addItem("MHz          A       B       B-A      Floor A   Floor B")
            for (mhz, a, b, delta), (fa, fb) in zip(result["rows"], result["floors"]):
                self.results.addItem(f"{mhz:9.5f}  {a:6.1f}  {b:6.1f}  {delta:+6.1f}    "
                                     f"{antenna_ab._db(fa)}     {antenna_ab._db(fb)}")
            _, summary, warnings = antenna_ab.table_lines(result, test.LIMIT)
            self.note.setText(summary + " " + " ".join(warnings))

    class Panel(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumSize(480, 300)
            self.sdr = None
            self.frames = SpectrumFrames()
            self._frame_label = "WAITING FOR SPECTRUM"
            self._measurement_context = None
            self._noise_rise_db = None
            self.starting = False
            self.pending_ghost_station = None
            self._activation = 0        # bumped on every activate/deactivate: a stale async result is ignored
            self.bias_busy = False
            self.shown = {}
            self.seeker = Seeker()
            self.hunt = HuntSweep()
            self.hunt_dialog = None
            self.hunt_sources = []
            self.hunt_mesh = False
            self.stations = sdr_stations.load()     # remembered stations from manual saves and live Ghost sweeps
            self._preset_menu = [None]              # row index -> action, built by fill_presets
            self.sq_level = SQUELCH_DEFAULT
            self.note_text = ""
            self.note_until = 0.0
            self.signals = Signals()
            self.signals.ready.connect(self.started)
            self.signals.bias.connect(self.bias_done)
            self.timer = QTimer(self)               # the one timer the page had already; nothing faster is added
            self.timer.timeout.connect(self.tick)

            self.view = SpectrumView(self)
            self.view.on_click = self.click_tune
            self.view.on_key_tune = self.key_tune
            self.view.on_named_tune = self.key_named_tune
            self.view.on_recenter = self.recenter_view
            self.view.on_snap = self.snap_toggle
            self.view.on_bw_change = self.apply_bw
            self.view.menu_target_at = self.spectrum_menu_target_at
            self.view.menu_do = self.spectrum_menu_do

            self.entry = Entry(self)
            self.entry.setPlaceholderText(PLACEHOLDER)
            self.entry.setToolTip(ENTRY_TIP)
            # #9e9e9e is the helper grey the app swaps for a darker one on the light theme (style.muted_sheet)
            self.entry.setStyleSheet("min-height: 0px; placeholder-text-color: #9e9e9e;")
            self.entry.returnPressed.connect(self.enter_freq)
            self.entry.fix_hint()
            self.band = self.combo("Band")
            self.cb = self.combo("CB channel")
            self.preset = self.combo("FM station")
            self.upconv = self.combo(None)
            for name, _mhz in UPCONVERTER_PRESETS:
                self.upconv.addItem(name)
            self.upconv.addItem("Custom offset...")
            self.upconv.setToolTip(UPCONVERTER_TIP)
            self.upconv.activated.connect(self.pick_upconverter)
            self.band.activated.connect(self.pick_band)
            self.cb.activated.connect(self.pick_cb)
            self.preset.activated.connect(self.pick_preset)

            self.mode_buttons = {}
            for m in MODES:
                b = self.button(m, lambda _=False, m=m: self.set_mode(m))
                b.setCheckable(True)
                self.mode_buttons[m] = b
            self.step_buttons = []
            for text, direction, kind in STEP_KEYS:
                fn = self.seek if kind == "seek" else self.nudge
                b = self.button(text, lambda _=False, fn=fn, d=direction: fn(d))
                b.setToolTip(SEEK_TIP.format(way="up" if direction > 0 else "down") if kind == "seek"
                             else "Step one channel " + ("up." if direction > 0 else "down."))
                self.step_buttons.append(b)
            self.scan_btn = self.button("SCAN", lambda _=False: self.toggle_scan())
            self.scan_btn.setCheckable(True)
            self.scan_btn.setToolTip(SCAN_TIP)
            self.ant_length_cm = None           # set by typing 'ant 70'; cleared by 'ant off'
            self.ant_meter = AntennaMeter()     # nothing of it is saved; it starts again on a retune or leaving
            self.view.ant_meter = self.ant_meter
            self.peak_hold = PeakHold()         # peak-hold of the signal meter, shown beside it
            self.noise_rise = NoiseRise()       # how much the antenna raises the noise floor (fixed gain)
            self._cb_items = []                 # explicit CB picker rows for the plan currently shown
            self._cb_plan_shown = None
            self.ant_btn = self.button("ANT", lambda _=False: self.toggle_ant())
            # Shrink the key geometry without scaling the 8x16 bitmap strike.
            # Both the keys and the pickers inherit the current theme's font.
            for button in (*self.mode_buttons.values(), *self.step_buttons, self.ant_btn, self.scan_btn):
                button.setProperty("aceCompact", True)
                button.setStyleSheet("min-height: 0px; padding: 0px 3px;")
            self.ant_btn.setCheckable(True)
            self.ant_btn.setToolTip(ANT_TIP + " Right-click for antenna A/B comparison.")
            self.ant_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.ant_btn.customContextMenuRequested.connect(lambda _: self.open_ab())
            self.ab_dialog = None
            self.band_test = BandTest()         # TEST on the strip; saved only by 'test save <name>'
            self.last_test = None               # the last finished run, an antenna_ab record
            self.view.band_test = self.band_test
            self.view.on_aid_tap = self.aid_tap

            self.listen_label = self.label("Listen")
            self.listen = Switch()
            self.listen.setAccessibleName("Listen to the tuned station")
            self.listen.setParent(self)
            self.listen.clicked.connect(self.toggle_listen)
            self.vol_down = self.button("VOL -", lambda _=False: self.volume(-1))
            self.vol_up = self.button("VOL +", lambda _=False: self.volume(1))
            self.vol_value = self.label("-- dB", PIXEL_24, centre=True)
            for wdg in (self.vol_down, self.vol_up, self.vol_value):
                wdg.setToolTip(VOLUME_TIP)

            self.sq_label = self.label("Squelch")
            self.sq_switch = Switch()
            self.sq_switch.setAccessibleName("Enable squelch")
            self.sq_switch.setParent(self)
            self.sq_switch.clicked.connect(self.toggle_squelch)
            self.sq_down = self.button("SQ -", lambda _=False: self.squelch(-1))
            self.sq_up = self.button("SQ +", lambda _=False: self.squelch(1))
            for wdg in (self.sq_label, self.sq_switch, self.sq_down, self.sq_up):
                wdg.setToolTip(SQUELCH_TIP)

            self.gain_btn = self.button("RF Auto", lambda _=False: self.cycle_rf_gain())
            self.gain_btn.setToolTip(RF_GAIN_TIP)

            self.bias_label = self.label("Bias-T")
            self.bias = Switch()
            self.bias.setAccessibleName("Enable Bias-T")
            self.bias.setParent(self)
            self.bias.clicked.connect(self.toggle_bias)
            self.bias.setToolTip(BIAS_TIP)
            self.bias_label.setToolTip(BIAS_TIP)
            self.hint = self.label(BIAS_WARNING, PIXEL_16 + " color: #9e9e9e;")

            # The Retry on the no-radio card: hidden until a start fails, then it tries again.
            self.retry_btn = self.button("RETRY", lambda _=False: self.retry())
            self.retry_btn.hide()
            # Beside it when another program has the dongle: choose who gets it (#549).
            self.owner_btn = self.button("CHOOSE", lambda _=False: sdr_owner.pick(win))
            self.owner_btn.setToolTip("Choose which program gets the dongle")
            self.owner_btn.setAccessibleName("Choose which program gets the dongle")
            self.owner_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.owner_btn.hide()

            # #451 recording, #453 decoder line, #463 band plan strip, #457 rigctl server
            from . import bandplan, sdr_extras
            self.extras = sdr_extras
            self.plan_strip = PlanStrip(self, bandplan.load(bandplan.user_path()))
            self.plan_strip.on_jump = self.jump_to
            self.plan_strip.on_edit = self.edit_band_plan
            self.plan_strip.on_reload = self.reload_band_plan
            self.hunt_btn = self.button("HUNT", lambda _=False: self.open_hunt())
            self.hunt_btn.setToolTip("Scan all supported bands and watch for signals.")
            self.fox_meter = QProgressBar(self.view)
            self.fox_meter.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.fox_meter.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.fox_palette = None
            self.fox_meter.hide()
            self.decode = self.label("", PIXEL_16)
            self.decode_text = ""
            self.decoder_btn = self.button("Decode", self.open_decoder_menu)
            self.decoder_btn.setProperty("aceCompact", True)
            self.decoder_btn.setAccessibleName("Decoders")
            self.decoder_btn.setToolTip("Open a decoder for the tuned signal.")
            self.decoder_suggestion = None
            self.rec_iq = self.button("REC IQ", lambda _=False: self.toggle_record("iq"))
            self.rec_audio = self.button("REC AUD", lambda _=False: self.toggle_record("audio"))
            for b in (self.rec_iq, self.rec_audio):
                b.setCheckable(True)
            self.rec_iq.setToolTip("Record the raw I/Q stream to the recordings folder, about 288 MB per minute "
                                   "at 2.4 MS/s. A retune stops it. Right-click the waterfall to measure FPS.")
            self.rec_audio.setToolTip("Record what you hear as a WAV. Needs Listen on. A retune stops it.")
            self.rig_bridge = None
            self.rig_server = None
            # #480 scheduled captures: the file is shared with the Satellites tab; this timer does the work
            self.schedule = capture_schedule.Schedule()
            self.schedule_woke_sdr = False
            self.capture_runner = capture_schedule.Runner(
                self.schedule, lambda title, body, level: win.notify_user("capture", title, body, level),
                wake=self.wake_for_capture, say=lambda text: self.say(text, 6.0), before_tune=self.stop_hunt,
                wake_s=SCHEDULE_WAKE_S)
            self.sched_timer = QTimer(self)
            self.sched_timer.timeout.connect(self.run_schedule)
            self.sched_timer.start(SCHEDULE_TICK_MS)

            self.view.message = "The SDR starts when this tab is open."
            self.set_enabled(False)

        # ---- small builders
        def button(self, text, slot):
            b = QPushButton(text, self)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            # layout() places every key itself; a sheet minimum (28 px, or 67 px for depth keys) would
            # stretch a key past its row onto the next, so the page's own geometry is the only size
            b.setProperty("aceFixed", True)
            b.setStyleSheet("min-height: 0px;")
            b.clicked.connect(slot)
            return b

        def label(self, text, sheet=PIXEL_16, centre=False):
            lab = QLabel(text, self)
            lab.setStyleSheet(sheet)
            if centre:
                lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            return lab

        def combo(self, first):
            c = TuningPicker(self)
            c.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            c.setView(QListView())                  # a plain list, so the rows below can be made finger sized
            c.setStyleSheet("QComboBox { combobox-popup: 0; min-height: 0px; padding-top: 0px; padding-bottom: 0px; }"
                            "QComboBox QAbstractItemView::item { min-height: 36px; }")
            c.setMaxVisibleItems(8)
            if first:
                c.addItem(first)
            return c

        def changeEvent(self, e):
            super().changeEvent(e)
            if e.type() == QEvent.Type.StyleChange and hasattr(self, "rec_audio"):     # depth controls turned on or off: keys change height
                self.resizeEvent(None)

        def resizeEvent(self, _):
            # the strip keys (HUNT, REC) are as tall as their caption, measured in the font they are drawn in
            lay = layout(self.width(), self.height(), style.DEPTH_CONTROLS,
                         self.hunt_btn.fontMetrics().height() + 6)
            self.view.setGeometry(*lay["view"])
            vx, vy, vw, vh = lay["view"]
            _, (bx, by, bw, bh) = empty_state_layout(vw, vh, retry=True)
            self.retry_btn.setGeometry(vx + bx, vy + by, bw, bh)
            self.owner_btn.setGeometry(vx + bx - bw - 8, vy + by, bw, bh)
            meter_h = min(44, max(1, vh - 10))
            self.fox_meter.setGeometry(10, max(0, vh - meter_h - 10), max(1, vw - 20), meter_h)
            for name in ("entry", "band", "cb", "preset", "upconv", "vol_down", "vol_value", "vol_up",
                         "sq_down", "sq_up", "hint"):
                getattr(self, name).setGeometry(*lay[name])
            self.gain_btn.setGeometry(*lay["gain"])
            for name, rect in (("plan_strip", "plan"), ("hunt_btn", "hunt"), ("decode", "decode"), ("decoder_btn", "decoder"), ("rec_iq", "rec_iq"),
                               ("rec_audio", "rec_audio")):
                getattr(self, name).setGeometry(*lay[rect])
            self.decode.setText(fit(self.decode_text, max(1, self.decode.width() // 8)))
            self.scan_btn.setGeometry(*lay["scan"])
            self.ant_btn.setGeometry(*lay["ant"])
            for buttons, rects in ((self.mode_buttons.values(), lay["modes"]), (self.step_buttons, lay["steps"])):
                for i, (button, rect) in enumerate(zip(buttons, rects)):
                    if style.DEPTH_CONTROLS:
                        button._ace_shoulder = "first" if i == 0 else "last" if i == len(rects) - 1 else "middle"
                    elif hasattr(button, "_ace_shoulder"):
                        del button._ace_shoulder
                    button.setGeometry(*rect)
            for key, lab, switch in (("listen", self.listen_label, self.listen),
                                     ("squelch", self.sq_label, self.sq_switch),
                                     ("bias", self.bias_label, self.bias)):
                lab.setGeometry(*lay[key]["label"])
                lab.setText(caption(CAPTIONS[key], lay[key]["label"][2]))
                switch.move(lay[key]["switch"][0], lay[key]["switch"][1])
            self.hint.setText(fit(BIAS_WARNING, max(1, lay["hint"][2] // 8)))

        # ---- lifecycle
        def controls(self):
            return (self.entry, self.band, self.cb, self.preset, self.upconv, self.scan_btn, self.ant_btn, self.listen,
                    self.vol_down, self.vol_up, self.sq_switch, self.sq_down, self.sq_up, self.gain_btn, self.bias,
                    self.rec_iq, self.rec_audio, self.hunt_btn, *self.mode_buttons.values(), *self.step_buttons)

        def show_switch(self, switch, on):
            """Move a switch to the real state, but only when it is not there already: moving it restarts its
            little animation, and doing that five times a second would repaint for nothing."""
            on = bool(on)
            if self.shown.get(switch) != on or switch.isChecked() != on:
                self.shown[switch] = on
                switch.show_state(on)

        def set_enabled(self, on):
            for w in self.controls():
                w.setEnabled(on)

        def edit_band_plan(self):
            from . import bandplan
            bandplan.edit_dialog(self, self.plan_strip.set_plan)

        def reload_band_plan(self):
            """Keep the last working strip if the file cannot be read."""
            from . import bandplan
            try:
                plan = bandplan.parse_edit(bandplan.user_path().read_text(encoding="utf-8"))
            except (OSError, ValueError, RecursionError, RuntimeError) as exc:
                self.say(f"Band plan unchanged: {exc}", 8.0)
                return None
            self.plan_strip.set_plan(plan)
            self.say(f"Band plan reloaded: {len(plan['bands'])} bands.")
            return plan

        def say(self, text, seconds=5.0):
            """A passing message on the line under the frequency."""
            self.note_text = text or ""
            self.note_until = time.monotonic() + seconds
            self.view.status = self.note_text
            self.view.invalidate_readouts()

        def retry(self):
            """The Retry on the no-radio card: try the start again."""
            self.retry_btn.hide()
            self.owner_btn.hide()
            self.activate()

        def powered(self):
            """Whether the chosen receiver has power: the SDR rail for the on-board one, USB for any other."""
            from ops_agent import dongles
            return dongles.rails_for_radio((getattr(win, "snap", None) or {}).get("rails")).get("SDR") == "on"

        def change_receiver(self, key):
            """Move to another receiver. The old one is given back first, with its antenna power off."""
            from ops_agent import dongles
            if self.starting or self.bias_busy:
                return False
            running = self.sdr is not None or self.retry_btn.isVisible()
            if self.sdr is not None:
                self.halt()
                self.deactivate()
            dongles.save_choice(key)
            if running and self.isVisible():
                self.activate()
            return True

        def activate(self):
            if self.capture_runner.meteor:
                self.view.message = "Scheduled capture in progress. Retry after it finishes."
                self.retry_btn.show()
                self.view.update()
                return
            if self.sdr or self.starting or self.bias_busy:
                return
            self.starting = True
            self._activation += 1
            token = self._activation
            self.retry_btn.hide()
            self.owner_btn.hide()
            self.view.message = STARTING
            self.view.update()

            def work():
                try:
                    # The engine resolves NumPy here even if another panel imported
                    # its helpers first. A missing dependency follows the GUI error path.
                    from ops_agent.sdr import SDR
                    from .decoders_panel import wait_let_go
                    wait_let_go(getattr(win.pages.get("Decoders"), "cards", ()))    # leaving that tab stops it
                    engine = SDR()
                except Exception as e:      # missing numpy, no tools, anything else
                    engine = e
                self.signals.ready.emit((token, engine))

            threading.Thread(target=work, daemon=True).start()

        def started(self, payload):
            token, engine = payload
            if token != self._activation:
                # a deactivate (or a newer activate) happened while this one was starting: do not revive the
                # panel, and give back the dongle if the engine did come up before we were cancelled.
                if not isinstance(engine, Exception) and getattr(engine, "active", False):
                    close_engine(engine)
                return
            self.starting = False
            ghost_station, self.pending_ghost_station = self.pending_ghost_station, None
            if win.current_name() != "SDR" or not self.powered():
                ghost_station = None
            if isinstance(engine, Exception):
                self.show_no_radio(f"SDR engine unavailable: {engine}")
                return
            if not engine.active:
                self.show_no_radio(engine.status_reason or NO_DONGLE)
                return
            self.sdr = engine
            win.sdr = engine            # the one shared receiver, for the Radio tab (radio_tuner reads win.sdr)
            self.frames = SpectrumFrames()
            self._frame_label = "WAITING FOR SPECTRUM"
            self._measurement_context = None
            self._noise_rise_db = None
            self.view.message = ""
            self.retry_btn.hide()
            self.owner_btn.hide()
            self.fill_bands(engine)
            self.sync_upconverter(engine)
            self.fill_cb(engine)
            self.fill_presets()
            start = engine.startup_frequency()
            engine.apply_startup_profile(start)
            engine.start_scan(start, bandwidth=engine.if_bw_khz / 1000.0, recenter=True)
            engine.finish_startup_tune()
            engine.prime_spectrum()
            self.set_enabled(True)
            self.apply_settings()
            self.refresh_labels()
            self.timer.start(TICK_MS)
            if ghost_station is not None:
                self.tune_ghost_fm(ghost_station)

        def show_no_radio(self, reason):
            """The persistent empty-state card: the reported reason, the next step, and a Retry. Shown when a
            start finds no dongle, a rail that is off, missing tools, or a failed engine dependency."""
            self.fox_meter.hide()
            self.view.message = no_radio_message(reason)
            self.view.update()
            self.retry_btn.show()
            self.retry_btn.raise_()
            self.owner_btn.setVisible(sdr_owner.is_busy(reason))
            self.owner_btn.raise_()

        def deactivate(self):
            """Give the dongle back. Safe to call at any time."""
            if getattr(win, "_closing", False):
                self.sched_timer.stop()
                try:
                    self.capture_runner.stop_meteor("App closed during the capture.")
                except OSError:
                    pass
            self.timer.stop()
            self.view.fps.cancel()
            self.view.fps.baseline = None
            self.schedule_woke_sdr = False
            self.pending_ghost_station = None
            self._activation += 1               # cancel any start still in flight: its result will be ignored
            self.starting = False               # so a later activate is not blocked by the cancelled start
            self.retry_btn.hide()
            self.owner_btn.hide()
            engine, self.sdr = self.sdr, None
            win.sdr = None              # the shared receiver is being given back: the Radio tab sees it gone
            self.stop_rigctl()
            if engine:
                try:
                    engine.stop_recordings()
                except Exception:
                    pass
            for b in (self.rec_iq, self.rec_audio):
                b.setChecked(False)
            self.decode_text = ""
            self.fox_meter.hide()
            self.decode.setText("")
            self.update_decoder_suggestion(None)
            self.seeker.stop()
            self.stop_hunt(restore=False)
            if self.ab_dialog:
                self.ab_dialog.reject()
            self.band_test.stop()               # the engine is being given back: nothing to restore
            self.note_text = ""
            self.ant_meter.freq = None
            self.ant_meter.reset()
            self.set_enabled(False)
            for switch in (self.listen, self.sq_switch, self.bias):
                self.show_switch(switch, False)
            self.scan_btn.setChecked(False)
            self.scan_btn.setText("SCAN")
            self._preset_menu = [None]
            for combo, first in ((self.band, "Band"), (self.cb, "CB channel"), (self.preset, "FM station")):
                combo.clear()
                combo.addItem(first)
            self.view.scan = None
            self.view.status = ""
            self.view.message = "The SDR starts when this tab is open."
            self.view.clear()
            # While a Bias-T change is still running in its thread the engine is not ours to close: bias_done
            # closes it when the change has finished.
            if engine and not self.bias_busy:
                close_engine(engine)

        # ---- running
        def tick(self):
            e = self.sdr
            if not e:
                return
            if getattr(self, "rig_bridge", None) is not None:
                self.serve_rig(e)
            e.apply_pending_tune()
            if getattr(self.view, "fps", None) and self.view.fps.running:
                self.measure_fps()
            read_spectrum_input(e, self.frames, time.monotonic)
            now = time.monotonic()
            # A slow GUI tick can skip straight from an old frame to a new one.
            # Retire the old peak and antenna statistics even across that gap.
            expired = not self._frame_label and bool(self.frames.label(now))
            delivered = self.frames.accept(e.panadapter_fd, e.spectrum)
            label = self.frames.label(now)
            fresh = delivered and not label
            if expired or (label and not self._frame_label):
                self._measurement_context = None
            if self.band_test.active and (self._aid_signature(e) != self.test_signature
                                          or self.band_test.modulation != e.modulation
                                          or self.band_test.sample_rate != e.sample_rate):
                self.stop_test()
                self.last_test = None
                self.say("Settings changed. Restart the antenna test.", 6.0)
            message = run_seek(self.seeker, e, now, fresh) or run_band_test(self.band_test, e, now, fresh)
            if getattr(self, "ab_dialog", None) is not None:
                self.ab_dialog.advance(message)
            if message:
                self.say(message, 6.0)
            notice = e.take_drop_notice() if hasattr(e, "take_drop_notice") else None
            if notice:                          # the receiver or the sound came back by itself: say so once
                self.say(notice, 8.0)
            if self.band_test.ended:            # it stopped by itself (too few stations, radio silent)
                finish_band_test(self.band_test, e)
            if self.note_text and now >= self.note_until:
                self.note_text = ""
                e.dirty = True
            if self.seeker.active:          # keep the scan strip's hold countdown ticking down live
                e.dirty = True
            if self.hunt.active:
                message = run_band_test(self.hunt, e, now, fresh=fresh)
                if self.hunt.ended:
                    self.stop_hunt()
                    if message:
                        self.say(message, 6.0)
                else:
                    self.refresh_hunt()
            self.sync_measurement_context(e)
            if fresh:
                self.view.push(e, self.frames.last_frame_at)
                self.refresh_measurements(e, self.frames.last_frame_at)
            if e.dirty or fresh or label != self._frame_label:
                e.dirty = False
                self._frame_label = label
                self.refresh_labels()
            if hasattr(e, "recording_stopped") and hasattr(self, "refresh_extras"):
                self.refresh_extras(e, fresh)

        def sync_measurement_context(self, e):
            context = (self.frames.capture, e.freq_mhz, e.modulation, self._aid_signature(e))
            if context != self._measurement_context:
                self._measurement_context = context
                self.view.snr = self.view.snr_peak = None
                self._noise_rise_db = None
                self.noise_rise.reset(self._aid_signature(e))
                self.peak_hold.reset()
                if getattr(e, "foxhunt", None) is not None:
                    e.foxhunt.reset()
                self.ant_meter.reset()

        def refresh_measurements(self, e, captured_at):
            """Sample-derived statistics advance only with accepted new input, never a control repaint."""
            self.view.snr = signal_db(e.spectrum, getattr(e, "spectrum_center_mhz", None), e.sample_rate,
                                      e.freq_mhz, e.if_bw_khz)
            floor = noise_floor(smooth_db(e.spectrum))
            self._noise_rise_db = self.noise_rise.push(self._aid_signature(e), floor, e.rf_gain_mode != "auto")
            self.feed_aid(e, captured_at, fresh=True)

        def refresh_labels(self):
            e = self.sdr
            if not e:
                return
            self.update_decoder_suggestion(decoder_for_frequency(e.freq_mhz, e.modulation))
            chart_geometry = self.view.overlay_geometry()
            problem = (e.last_error if e.link_state != "ok" and e.last_error else None) or e.audio_error
            self.view.freq_text, self.view.requested = freq_readout(e.freq_mhz, e.pending_freq)
            # the always-on band summary: the active profile, its limits and the CB channel where there is
            # one, shown whether or not it was picked from the list (see #275)
            profile = e.active_band_profile()
            self.view.named_keys = bool(named_tuning_choices(e))
            raster = self.active_raster()
            self.view.snap_hz = raster[1] if raster else None   # the grid the SNAP note shows (#241)
            lo = profile["range_low_mhz"] if profile else None
            in_band = bool(profile) and lo <= e.freq_mhz <= profile["range_high_mhz"]
            channel = e.current_channel(profile) if in_band else None
            summary = band_summary(profile, e.freq_mhz, channel, in_band)
            step_hz = int(round(e.fine_tune_step_mhz() * 1e6))
            self.band.setToolTip(band_detail(profile, step_hz, channel))
            if self.note_text:
                self.view.status = f"{summary} | {self.note_text}" if not problem else self.note_text
            else:
                self.view.status = status_line(
                    e.modulation, e.if_bw_khz, listening=bool(e.audio_enabled), squelch_level=e.squelch_level,
                    squelch_open=bool(e.squelch_open), bias_on=bool(e.bias_t_enabled),
                    upconverter_mhz=e.upconverter_mhz, seeking=self.seeker.describe(), problem=problem,
                    band=summary)
            satellite = getattr(win, "pages", {}).get("Satellites")
            if satellite is not None and not problem:
                label = satellite.monitor_label()
                if label:
                    self.view.status = label + " | " + self.view.status
            if self._frame_label:
                self.view.status = self._frame_label + " | " + self.view.status
            self.view.sync_controls(e)
            self.sync_measurement_context(e)
            if active_cb_plan_name(e) != self._cb_plan_shown:
                self.fill_cb(e)
            self.feed_aid(e, time.monotonic(), fresh=False)
            rise = self._noise_rise_db
            if rise is not None and rise >= 1.0 and self.view.ant_on:
                self.view.status += f"  ·  antenna raises floor by {rise:.0f} dB"
            self.view.scan = scan_strip_from(self.seeker, e.freq_mhz, time.monotonic())
            if self.view.ant_on or self.view.fixed_time or chart_geometry != self.view.overlay_geometry():
                self.view.update()
            else:
                self.view.invalidate_readouts()
            for m, b in self.mode_buttons.items():
                b.setChecked(m == e.modulation)
            scanning = self.seeker.active and self.seeker.scanning
            self.scan_btn.setChecked(scanning)
            self.scan_btn.setText(scan_button_label(scanning))
            self.show_switch(self.listen, e.audio_enabled)
            on, self.sq_level = squelch_from_engine(e.squelch_level, self.sq_level)
            self.show_switch(self.sq_switch, on)
            self.vol_value.setText(f"{e.audio_gain} dB")
            self.gain_btn.setText(rf_gain_label(e.rf_gain_mode, e.rf_gain_db))
            self.show_switch(self.bias, e.bias_t_enabled)

        def feed_aid(self, e, now, fresh=False):
            """Give the antenna aid the reading just measured. While a tune is still on its way the reading is
            of the old frequency, so it waits."""
            self.view.ant_on = self.ant_btn.isChecked()
            self.view.ant_length_cm = self.ant_length_cm
            if self.band_test.active:           # the test hops round the band: the aid stays on the home frequency
                self.view.ant_mhz = self.band_test.home_mhz
                return
            self.view.ant_mhz = aid_frequency(e)
            sig = self._aid_signature(e)
            if self.ant_meter.follow(self.view.ant_mhz, e.if_bw_khz, sig):
                self.peak_hold.reset()
            if fresh and e.pending_freq is None and not e.changing_freq:
                self.peak_hold.push(now, self.view.snr)       # peak-hold tracks the meter whenever it is valid
                if self.view.ant_on:
                    self.ant_meter.push(now, self.view.snr)
            self.view.snr_peak = self.peak_hold.value()

        # ---- actions
        def toggle_ant(self):
            """The ANT key: show or hide the antenna aid. Receive only; it only reads the spectrum."""
            on = self.ant_btn.isChecked()
            self.ant_meter.reset()
            if not on:
                self.stop_test()
            self.view.ant_on = on
            if on:
                self.say("Antenna aid on. Lengths are calculated; the meter is measured signal over noise.", 5.0)
            if self.sdr:
                self.sdr.dirty = True
            self.view.update()

        def aid_tap(self, what):
            """A tap on the aid's strip: the TEST tab starts or stops the band test, zone A takes a new start
            reading while it runs. Anywhere else on the strip is just taken, so it does not tune."""
            if what == "test":
                self.toggle_test()
            elif what == "reset" and self.band_test.new_baseline(time.monotonic()):
                self.say("New start reading for the band test.", 3.0)

        def toggle_test(self):
            e = self.sdr
            if not e:
                return
            if self.band_test.active:
                self.stop_test()
                self.say("Band test stopped.", 3.0)
                return
            self.halt()
            self.view.ab_result = self.last_test = None
            self.test_signature = self._aid_signature(e)
            start_band_test(self.band_test, e, time.monotonic())
            self.say("Band test: finding steady stations. Slide the antenna once it has its start reading.", 6.0)
            self.view.update()

        def stop_test(self):
            """End the band test and put the frequency, mode and listening back."""
            if self.band_test.active or self.band_test.ended:
                self.keep_test_snapshot()
                if self.sdr:
                    finish_band_test(self.band_test, self.sdr)
                else:
                    self.band_test.stop()
            self.view.update()

        def keep_test_snapshot(self):
            """Remember the band test's stations as it finishes, for 'test save <name>' (#488)."""
            if self.band_test.active:
                self.last_test = None
            if (self.band_test.state == "running" and self.sdr
                    and self._aid_signature(self.sdr) == self.test_signature):
                snap = antenna_ab.snapshot(self.band_test, self._aid_signature(self.sdr))
                if snap:
                    self.last_test = snap

        def open_ab(self):
            if self.sdr and self.ab_dialog is None:
                if self.band_test.active or self.seeker.active or self.hunt.active:
                    self.say("Stop the current scan or test first.")
                    return
                self.ab_dialog = AntennaComparison(self)
                self.ab_dialog.open()

        def do_test_command(self, command):
            """'test ...' typed on the strip: start/stop, save the last run under an antenna name, list the saved
            ones, or put a side-by-side comparison of two in zone B."""
            kind, arg = command
            path = antenna_ab.data_path()
            if kind == "ab":
                self.open_ab()
            elif kind == "toggle":
                self.toggle_test()
            elif kind == "save":
                self.keep_test_snapshot()               # a running test can be saved as it stands
                if not self.last_test:
                    self.say("Run the band test first (TEST), then: test save <name>", 6.0)
                    return
                try:
                    antenna_ab.save_record(path, arg, self.last_test)
                except (OSError, ValueError) as exc:
                    self.say(f"Could not save: {exc}", 6.0)
                    return
                self.say(f"Saved {len(self.last_test['stations'])} stations as '{arg}'.", 5.0)
            elif kind == "list":
                names = antenna_ab.list_names(path)
                self.say("Saved: " + ", ".join(f"{n} ({c})" for n, _s, c in names) if names
                         else "No antennas saved yet: run TEST, then test save <name>", 8.0)
            elif kind == "cmp":
                a, b = (antenna_ab.load_record(path, n) for n in arg)
                missing = [n for n, r in zip(arg, (a, b)) if r is None]
                if missing:
                    self.say(f"Not saved: {', '.join(missing)}. Type test list to see the names.", 6.0)
                    return
                self.stop_test()
                if not self.ant_btn.isChecked():        # the table lives on the aid's strip: show it
                    self.ant_btn.setChecked(True)
                    self.toggle_ant()
                self.view.ab_result = antenna_ab.compare(a, b)
                warn = self.view.ab_result["warnings"]
                self.say(warn[0] if warn else f"{arg[1]} against {arg[0]}. Type test off to close.", 8.0)
            elif kind == "off":
                self.view.ab_result = None
            else:
                self.say(TEST_CMD_HELP, 6.0)
            self.view.update()

        def halt(self):
            """Any tuning by hand ends a seek, a scan or the band test (which first puts the radio back, so the
            hand tuning that follows wins)."""
            self.seeker.stop()
            self.stop_test()
            self.stop_hunt()

        def open_hunt(self):
            if not self.sdr or self.hunt.active:
                return
            self.halt()
            if not self.hunt.begin_hunt(self.sdr, time.monotonic()):
                self.say("No supported bands to sweep.")
                return
            dialog = QDialog(self)
            self.hunt_dialog = dialog
            dialog.setWindowTitle("Scan all / Hunt")
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            dialog.resize(540, 400)
            box = QVBoxLayout(dialog)
            self.hunt_status = QLabel()
            self.hunt_counts = QLabel()
            box.addWidget(self.hunt_status)
            box.addWidget(self.hunt_counts)
            row = QHBoxLayout()
            watch = QCheckBox("Threshold watch")
            threshold = QSpinBox()
            from . import data
            threshold.setRange(int(SIGNAL_DB), 80)
            threshold.setValue(self.extras.hunt_threshold(getattr(win, "settings", {}).get("sdr_hunt_threshold")))
            threshold.setSuffix(" dB above noise")
            row.addWidget(watch)
            row.addWidget(threshold)
            box.addLayout(row)
            self.hunt_alert = QLabel()
            self.hunt_alert.setWordWrap(True)
            self.hunt_alert.hide()
            box.addWidget(self.hunt_alert)

            def update_watch():
                self.hunt.watch(threshold.value() if watch.isChecked() else None)
                self.hunt_alert.hide()

            def save_threshold(value):
                win.settings["sdr_hunt_threshold"] = value
                data.save_settings(dict(data.load_settings(), sdr_hunt_threshold=value))
                update_watch()

            watch.toggled.connect(update_watch)
            threshold.valueChanged.connect(save_threshold)
            self.hunt_list = QListWidget()
            self.hunt_list.itemClicked.connect(self.listen_hunt)
            box.addWidget(QLabel("Press a hit to listen"))
            box.addWidget(self.hunt_list)
            stop = QPushButton("Stop sweep")
            stop.clicked.connect(dialog.reject)
            box.addWidget(stop)
            dialog.finished.connect(self.stop_hunt)
            self.hunt_rows = []
            self.hunt_count_at = 0
            self.hunt_btn.setEnabled(False)
            self.start_hunt_sources()
            if self.hunt_dialog is dialog:
                self.refresh_hunt()
                dialog.show()

        def start_hunt_sources(self):
            """Use the same scan and mesh owners as their respective pages."""
            survey = getattr(getattr(win, "wifi_panel", None), "survey", None)
            bt = getattr(win, "pages", {}).get("Bluetooth")
            for page in (survey, bt):
                if not self.hunt.active:
                    return
                if page is not None and not (getattr(page, "feed", None) or getattr(page, "waiting", False)):
                    page.start()
                    if getattr(page, "feed", None):
                        if self.hunt.active:
                            self.hunt_sources.append((page, page.feed))
                        else:
                            page.stop()
            hub = getattr(win, "mesh_hub", None)
            if hub is not None and self.hunt.active:
                self.hunt_mesh = True
                hub.acquire("hunt", lambda result: None)

        def refresh_hunt(self):
            from . import radio_snapshot
            if not self.hunt_dialog or not self.hunt.active:
                return
            self.hunt_status.setText(self.hunt.progress())
            now = time.monotonic()
            if now >= self.hunt_count_at:
                snapshot = radio_snapshot.capture(win, include=("wifi", "bt", "mesh"))
                counts = self.extras.hunt_counts(snapshot)
                engine = getattr(getattr(win, "mesh_hub", None), "engine", None)
                mesh_name = "MeshCore" if getattr(engine, "mesh", None) == "meshcore" else "Meshtastic"
                labels = ("Wi-Fi", "Bluetooth", mesh_name)
                self.hunt_counts.setText("   ".join(f"{name}: {n if n is not None else 'idle'}"
                                                    for name, n in zip(labels, counts)))
                self.hunt_count_at = now + 1
            rows = self.hunt.results()
            if rows != self.hunt_rows:
                self.hunt_rows = rows
                self.hunt_list.clear()
                for hit in rows:
                    item = QListWidgetItem(f"{hit['band']}  {hit['mhz']:.5f} MHz  +{hit['db']:.1f} dB")
                    item.setData(Qt.ItemDataRole.UserRole, hit)
                    self.hunt_list.addItem(item)
            tokens = style.TOKENS[theme()]
            self.hunt_status.setStyleSheet(f"color: {tokens['accent']};")
            self.hunt_alert.setStyleSheet(f"color: {tokens['toast_warn']};")
            for hit in self.hunt.alerts:
                words = f"{hit['band']}: {hit['mhz']:.5f} MHz, +{hit['db']:.1f} dB"
                self.hunt_alert.setText(f"Threshold reached: {words}")
                self.hunt_alert.show()
                win.notify_user("watch", "SDR threshold reached", words, "warn")
            self.hunt.alerts.clear()

        def stop_hunt(self, _result=None, restore=True):
            if self.hunt.active or self.hunt.ended:
                if restore and self.sdr:
                    finish_band_test(self.hunt, self.sdr)
                else:
                    self.hunt.stop()
            dialog, self.hunt_dialog = self.hunt_dialog, None
            sources, self.hunt_sources = self.hunt_sources, []
            for page, feed in sources:
                if getattr(page, "feed", None) is feed:
                    page.stop()
            if self.hunt_mesh:
                self.hunt_mesh = False
                win.mesh_hub.release("hunt")
            if dialog is not None:
                dialog.close()
                dialog.deleteLater()
                self.hunt_btn.setEnabled(bool(self.sdr))

        def listen_hunt(self, item):
            hit = item.data(Qt.ItemDataRole.UserRole)
            if self.sdr and hit:
                self.stop_hunt(restore=False)
                self.sdr.band_profile_name = hit["band"]
                self.sdr.set_modulation(hit["mode"], if_bw_khz=hit["if_bw_khz"])
                self.sdr.request_tune(hit["mhz"], recenter=True)
                if not self.sdr.audio_enabled:
                    self.sdr.start_audio(hit["mhz"])

        def click_tune(self, mhz):
            if self.sdr:
                self.halt()
                self.sdr.request_tune(mhz, recenter=False)

        def spectrum_menu_target_at(self, pos):
            """The right-click menu for the spectrum: tune here (receive only, as a left click does) and copy
            that frequency. No menu when there is no radio, the surface has no width, or the click lands on the
            antenna-aid strip (which has its own taps)."""
            v = self.view
            w = v.width()
            if self.sdr is None or not w:
                return None
            x, y = pos.x(), pos.y()
            if v.ant_on and aid_hit(antenna_strip_layout(w, v.height()), x, y):
                return None
            self._menu_mhz = x_to_mhz(x / w, v.center, v.sample_rate)
            return ("sdr_spectrum", {"fps": "Cancel FPS measurement" if v.fps.running else
                                      "Measure waterfall FPS (30 s)", "report": bool(v.fps.report)})

        def measure_fps(self, start=False):
            view, e = self.view, self.sdr
            if not e:
                return
            meter = view.fps
            if start and meter.running:
                self.say(meter.cancel())
                return
            if not view.isVisible() or e.audio_recorder is not None:
                meter.cancel()
                self.say("Keep the SDR visible and audio recording off to compare I/Q.")
                return
            settings = (e.sample_rate, view.width(), view.height(), e.audio_enabled,
                        e.freq_mhz, e.modulation, self._aid_signature(e), view.fixed_time)
            action = meter.begin if start else meter.poll
            note = action(time.monotonic(), view._frame, e.panadapter_fd, settings, e.iq_recorder)
            if note:
                self.say(note, waterfall_fps.SECONDS if meter.running else 10.0)

        def show_fps(self):
            from PyQt6.QtWidgets import QScrollArea

            dialog = QDialog(self)
            dialog.setWindowTitle("Waterfall FPS")
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            box = QVBoxLayout(dialog)
            report = self.view.fps.report
            label = QLabel(report)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            scroll = QScrollArea()
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(label)
            box.addWidget(scroll, 1)
            copy = QPushButton("Copy report")
            copy.clicked.connect(lambda: win.copy_text(report, "FPS report copied."))
            box.addWidget(copy)
            close = QPushButton("Close")
            close.clicked.connect(dialog.close)
            box.addWidget(close)
            # Measure wrapped text with the active font. On short screens only the report scrolls.
            dialog.ensurePolished()
            available = self.screen().availableGeometry().size().boundedTo(self.window().size())
            width = min(available.width(), max(480, label.fontMetrics().averageCharWidth() * 65))
            margins = box.contentsMargins()
            text_height = label.heightForWidth(max(1, width - margins.left() - margins.right()))
            controls = copy.sizeHint().height() + close.sizeHint().height() + 2 * box.spacing()
            height = text_height + margins.top() + margins.bottom() + controls
            dialog.resize(width, min(height, available.height() - 40))
            dialog.show()

        def spectrum_menu_do(self, item_id):
            mhz = getattr(self, "_menu_mhz", None)
            if mhz is None:
                return
            if item_id == "fps":
                self.measure_fps(start=True)
            elif item_id == "fps_report":
                self.show_fps()
            elif item_id == "tune":
                self.click_tune(mhz)
            elif item_id == "copy_freq":
                win.copy_text(format_freq(mhz), "Frequency copied.")
            elif item_id == "calibrate":
                self.do_ppm(("cal", None))      # #461: one-shot ppm calibration on the strongest carrier

        def enter_freq(self):
            if not self.sdr:
                return
            text = self.entry.text().strip()
            ppm_cmd = parse_ppm_command(text)
            if ppm_cmd:
                self.do_ppm(ppm_cmd)
                self.entry.clear()
                return
            test_cmd = parse_test_command(text)
            if test_cmd:
                self.do_test_command(test_cmd)
                self.entry.clear()
                return
            command = parse_antenna_command(text)
            if command:
                kind, cm = command
                if kind == "set":
                    self.ant_length_cm = cm
                    self.say(f"Antenna {cm:g} cm: quarter wave marks on the spectrum are calculated.", 6.0)
                elif kind == "off":
                    self.ant_length_cm = None
                    self.say("Antenna length cleared.", 3.0)
                else:
                    self.say(f"Type the antenna length in cm, {ANT_MIN_CM:g} to {ANT_MAX_CM:g}: ant 70", 5.0)
                self.view.ant_length_cm = self.ant_length_cm
                self.entry.clear()
                self.view.update()
                return
            if text:
                self.halt()
                tuned = self.sdr.tune_to_frequency(text)
                if tuned:
                    # requested, not confirmed: the readout flags it until the tune lands
                    self.say(f"Requested {tuned:.5f} MHz")
                    self.entry.clear()
                else:
                    # keep the rejected text and select it so a typo can be fixed, not retyped
                    self.say(reject_freq_message(text, self.sdr.tune_limits()), 8.0)
                    self.entry.selectAll()
                    self.entry.setFocus()

        def do_ppm(self, command):
            """Handle a typed ppm / cal command. Manual set, show the current value, or run a one-shot
            calibration on the strongest carrier near the tuned frequency (tune to a strong FM station in
            bypass first). Calibration re-measures afterwards and reports the residual."""
            e = self.sdr
            if not e:
                return
            kind, value = command
            if kind == "bad":
                self.say("Type a whole-number ppm, e.g. ppm 12, ppm -8, or cal.", 5.0)
                return
            if kind == "show":
                self.say(f"Oscillator correction is {e.freq_correction_ppm:+d} ppm. "
                         f"Set with 'ppm 12', calibrate with 'cal'.", 6.0)
                return
            if kind == "set":
                e.set_ppm(value)
                self.say(f"Oscillator correction set to {e.freq_correction_ppm:+d} ppm.", 5.0)
                e.dirty = True
                return
            # kind == "cal"
            self.halt()
            result = e.calibrate_ppm()
            if result is None:
                self.say("No strong steady carrier to calibrate on. Tune to a strong FM station first.", 6.0)
                return
            old, new, offset_hz, _snr = result
            self.say(f"Calibrated: {old:+d} -> {new:+d} ppm (carrier was {offset_hz / 1e3:+.1f} kHz off). "
                     f"Run 'cal' again to confirm the offset shrank.", 8.0)
            e.dirty = True

        def apply_bw(self, khz):
            """A dragged passband edge: push the new IF bandwidth to the engine, where it drives the
            readout, the signal meter, seek and scan, and (for FM/NFM) the demod audio filter."""
            e = self.sdr
            if e:
                e.set_if_bw_khz(clamp_bw(e.modulation, khz))
                e.dirty = True

        def set_mode(self, mode):
            e = self.sdr
            if e:
                self.stop_hunt()
                e.band_profile_name = None
                had = mode in getattr(e, "mode_bw_khz", {})
                e.set_modulation(mode)
                # this mode's remembered width, else its default; clamped to the mode's current limits
                khz = e.if_bw_khz if had else bw_default(mode)
                e.set_if_bw_khz(clamp_bw(mode, khz))
                e.dirty = True

        def nudge(self, direction):
            e = self.sdr
            if e:
                self.halt()
                now = e.pending_freq if e.pending_freq is not None else e.freq_mhz
                e.request_tune(now + direction * e.fine_tune_step_mhz(), recenter=True)

        def key_named_tune(self, direction):
            engine = self.sdr
            if not engine:
                return False
            frequency = engine.pending_freq if engine.pending_freq is not None else engine.freq_mhz
            choice = next_named_tuning(named_tuning_choices(engine), frequency, direction)
            if choice is None:
                return False
            name, mhz, target = choice
            if isinstance(target, tuple):
                self.halt()
                engine.tune_cb_plan(*target)
            else:
                self.tune_preset(target)
            self.say(name if fm_stations.is_frequency_label(name, mhz) else f"{name} · {mhz:g} MHz")
            return True

        def key_tune(self, direction, coarse, finer=False):
            """An arrow key on the focused chart steps the tuned frequency. Left/Right are the fine step
            (the same as the < > keys), Up/Down the coarse step, Shift+Left/Right the finer SSB/CW step
            (#242). With grid snap on and a band that has a raster, the fine step snaps to the channel grid
            (#241). Clamped to the tuner range; at the edge it says so rather than moving. Only calls
            request_tune, so the audio path is untouched."""
            e = self.sdr
            if not e:
                return
            self.halt()
            now = e.pending_freq if e.pending_freq is not None else e.freq_mhz
            grid = self.active_raster() if self.view.snap else None
            new = stepped_freq_mhz(now, e.modulation, direction, e.tune_limits(),
                                   coarse=coarse, finer=finer, grid=grid)
            if abs(new - now) < 1e-9:
                self.say("Band limit.", 2.0)
                return
            e.request_tune(new, recenter=True)

        def active_raster(self):
            """The `(origin_hz, raster_hz)` grid for the band in use, or None where it has no raster. Reads
            the engine's own channel plan so a channelised band snaps to its real channels."""
            e = self.sdr
            if not e:
                return None
            profile = e.active_band_profile()
            channels = e.channel_plan(profile) if profile else None
            return raster_grid(profile, e.modulation, channels)

        def snap_toggle(self, on):
            """G on the focused chart turns grid snap on or off. Says whether this band actually has a grid
            so the round-number jumps are never a surprise (#241)."""
            if not on:
                self.say("Grid snap off.", 2.0)
            elif self.active_raster():
                self.say(f"Grid snap on: {format_step(self.active_raster()[1])}.", 2.0)
            else:
                self.say("Grid snap on (no grid on this band).", 2.0)
            self.refresh_labels()

        def recenter_view(self):
            """Home key: slide the spectrum window back over the tuned frequency, without retuning."""
            e = self.sdr
            if e:
                self.stop_hunt()
                now = e.pending_freq if e.pending_freq is not None else e.freq_mhz
                e.request_tune(now, recenter=True)

        def seek(self, direction):
            e = self.sdr
            if e:
                self.stop_test()
                self.stop_hunt()
                start_seek(self.seeker, e, direction, time.monotonic())
                self.say(f"Seeking {'up' if direction > 0 else 'down'}... (any tuning stops it)", 3.0)
                e.dirty = True

        def toggle_scan(self):
            e = self.sdr
            if not e:
                return
            if self.seeker.active and self.seeker.scanning:
                self.halt()
                self.say("Scan stopped.", 3.0)
            else:
                self.stop_test()
                self.stop_hunt()
                start_seek(self.seeker, e, self.seeker.direction, time.monotonic(), scanning=True)
                self.say(f"Scanning {'up' if self.seeker.direction > 0 else 'down'}: press SCAN again to stop.", 3.0)
            e.dirty = True

        def toggle_listen(self):
            e = self.sdr
            if not e:
                return
            self.stop_hunt()
            if e.audio_enabled:
                e.stop_audio()
            else:
                e.start_audio()
            e.dirty = True

        def volume(self, direction):
            e = self.sdr
            if e:
                e.audio_gain = volume_step(e.audio_gain, direction)
                e.dirty = True

        def toggle_squelch(self):
            e = self.sdr
            if e:
                set_squelch(e, e.squelch_level <= 0, self.sq_level)

        def squelch(self, direction):
            e = self.sdr
            if e:
                self.sq_level = squelch_step(self.sq_level, direction)
                self.say(f"Squelch {self.sq_level}", 2.0)
                if e.squelch_level > 0:             # the level only reaches the radio while the switch is on
                    set_squelch(e, True, self.sq_level)

        def cycle_rf_gain(self):
            """Step the tuner's RF gain mode Auto -> Manual -> Weak. Manual holds the current
            dB; Weak uses the maximum for weak-signal work."""
            e = self.sdr
            if not e:
                return
            self.stop_hunt()
            mode = rf_gain_cycle(e.rf_gain_mode)
            e.set_rf_gain_mode(mode)
            self.gain_btn.setText(rf_gain_label(e.rf_gain_mode, e.rf_gain_db))
            if mode == "manual":
                self.say(f"RF gain Manual: {e.rf_gain_db:g} dB. Tap again for Weak (max).", 5.0)
            elif mode == "weak":
                self.say("RF gain Weak: maximum tuner gain for faint signals.", 5.0)
            else:
                self.say("RF gain Auto: the dongle sets its own gain.", 5.0)
            e.dirty = True

        def toggle_bias(self):
            """Only ever from a press of the switch. The dongle tool can take a few seconds and pauses the
            spectrum, so it runs in a thread with the page's timer and controls held until it answers."""
            e = self.sdr
            if not e or self.bias_busy:
                return
            wanted = not e.bias_t_enabled
            self.show_switch(self.bias, e.bias_t_enabled)     # the switch shows the real state, not the wish
            self.halt()
            self.bias_busy = True
            self.timer.stop()
            self.set_enabled(False)
            self.say(f"Switching Bias-T {'on' if wanted else 'off'}...", 30.0)

            def work():
                try:
                    ok = bool(e.set_bias_t(wanted))
                except Exception as exc:
                    e.last_bias_t_error = str(exc)
                    ok = False
                self.signals.bias.emit((e, wanted, ok))

            threading.Thread(target=work, daemon=True).start()

        def bias_done(self, result):
            engine, wanted, ok = result
            self.bias_busy = False
            if self.sdr is not engine:              # the tab was left meanwhile: finish giving the dongle back
                close_engine(engine)
                if self.isVisible():
                    self.activate()
                return
            self.set_enabled(True)
            self.say(bias_result_text(wanted, ok, engine.last_bias_t_error), 8.0)
            self.refresh_labels()
            self.timer.start(TICK_MS)

        def pick_band(self, i):
            if self.sdr and i > 0:
                self.halt()
                profile = self.sdr.band_profiles()[i - 1]
                self.sdr.apply_band_profile(profile)   # this already tunes to the band's remembered frequency
                self.band.setCurrentIndex(0)

        def fill_bands(self, engine):
            self.band.clear()
            self.band.addItem("Band")
            for entry in engine.band_profiles():
                self.band.addItem(entry["name"])

        def fill_cb(self, engine):
            """(Re)build the CB picker with explicit labels for the plan in use, so 'UK19 - 27.781250 - FM'
            and 'CEPT19 - 27.185000 - FM' can never be confused. Rebuilt only when the plan changes."""
            plan = active_cb_plan_name(engine)
            self._cb_items = cb_plan_items(engine, plan)
            self._cb_plan_shown = plan
            self.cb.blockSignals(True)
            self.cb.clear()
            self.cb.addItem("CB channel")
            for label, _plan, _n, _freq in self._cb_items:
                self.cb.addItem(label)
            self.cb.setCurrentIndex(0)
            self.cb.blockSignals(False)

        def _aid_signature(self, e):
            """The capture settings that make absolute levels comparable: a change in any of them resets the
            antenna meter, the peak-hold and the noise-rise reference."""
            gain = e.effective_rf_gain_db()
            return (round(float(e.if_bw_khz), 3), e.rf_gain_mode,
                    None if gain is None else round(float(gain), 3),
                    int(getattr(e, "freq_correction_ppm", 0)),
                    round(float(e.upconverter_mhz), 6))

        def sync_upconverter(self, engine):
            """Show the engine's offset in the combo without triggering a change."""
            from ops_agent import dongles
            known = [m for _n, m in UPCONVERTER_PRESETS]
            idx = known.index(engine.upconverter_mhz) if engine.upconverter_mhz in known else len(known)
            key = getattr(engine, "receiver_key", None)
            if idx == 1 and dongles.profiles().get(key or dongles.ONBOARD, {}).get("bias_ok"):
                idx = NANO
            self.upconv.blockSignals(True)
            while self.upconv.count() > len(known) + 1:
                self.upconv.removeItem(self.upconv.count() - 1)
            # the receivers are in this menu too, once there is more than one to choose from
            here = [(k, name) for k, name, there in dongles.known() if there]
            self.receiver_rows = here if len(here) > 1 else []
            for k, name in self.receiver_rows:
                self.upconv.addItem(("In use: " if k == key else "Use ") + name)
            self.upconv.setCurrentIndex(idx)
            self.upconv.blockSignals(False)

        def pick_upconverter(self, i):
            e = self.sdr
            if not e:
                return
            row = i - len(UPCONVERTER_PRESETS) - 1
            if 0 <= row < len(getattr(self, "receiver_rows", ())):
                key, name = self.receiver_rows[row]
                if key != getattr(e, "receiver_key", None) and self.change_receiver(key):
                    self.say(f"Changing to {name}.", 8.0)
                else:
                    self.sync_upconverter(e)
                return
            if i < len(UPCONVERTER_PRESETS):
                mhz = UPCONVERTER_PRESETS[i][1]
            else:
                from PyQt6.QtWidgets import QInputDialog
                mhz, ok = QInputDialog.getDouble(self, "Upconverter offset", "Offset in MHz (0 for none):",
                                                 e.upconverter_mhz or 125.0, 0.0, 1000.0, 3)
                if not ok:
                    self.sync_upconverter(e)
                    return
            self.halt()
            # A custom offset may be a converter that is fed this way, so only the USB powered Ham It Up is refused.
            if e.set_upconverter(mhz, bias_ok=i >= NANO) if i >= NANO else e.set_upconverter(mhz):
                self.fill_bands(e)
                self.say(upconverter_text(mhz, usb_powered=i == 1), 8.0)
            self.sync_upconverter(e)

        def pick_cb(self, i):
            if self.sdr and 0 < i <= len(self._cb_items):
                self.halt()
                _label, plan, number, _freq = self._cb_items[i - 1]
                self.sdr.tune_cb_plan(plan, number)
                self.cb.setCurrentIndex(0)

        def fill_presets(self):
            """Rebuild the FM station combo: a Search entry that opens the preset browser (#278), the built-in
            presets, then the remembered stations beside them (#201/#279) and a Manage entry. A parallel action
            list maps each row back to what picking it does, so the index juggling stays in one place."""
            e = self.sdr
            if not e:
                return
            self.preset.blockSignals(True)
            self.preset.clear()
            self.preset.addItem("FM station")
            menu = [None]
            self.preset.addItem("Search presets...")
            menu.append(("search", None))
            for name, mhz in e.FM_PRESETS:
                self.preset.addItem(fm_preset_text(name, mhz))
                menu.append(("fm", (name, mhz)))
            for st in sdr_stations.sort_stations(self.stations):
                self.preset.addItem(sdr_stations.station_label(st))
                menu.append(("station", st["id"]))
            self.preset.addItem("Manage stations...")
            menu.append(("manage", None))
            self.preset.addItem(builtin_set_text(fm_stations.builtin_enabled()))
            menu.append(("builtin", None))
            self._preset_menu = menu
            self.preset.setCurrentIndex(0)
            self.preset.blockSignals(False)

        def pick_preset(self, i):
            if not self.sdr or i <= 0 or i >= len(self._preset_menu):
                return
            self.preset.setCurrentIndex(0)
            kind, ref = self._preset_menu[i]
            if kind == "search":
                self.open_preset_browser()
            elif kind == "manage":
                self.open_station_browser()
            elif kind == "preset":
                self.tune_preset(ref)
            elif kind == "fm":
                self.tune_fm(*ref)
            elif kind == "builtin":
                self.toggle_builtin_set()
            elif kind == "station":
                self.tune_station(ref)

        def tune_preset(self, index):
            """Tune an FM preset by its place in the engine's list (WFM, recentre)."""
            presets = self.sdr.FM_PRESETS if self.sdr else []
            if 0 <= index < len(presets):
                self.tune_fm(*presets[index])

        def tune_fm(self, _label, mhz):
            """Tune an FM broadcast frequency. The station name is set only when it is a true one: saved
            by the user, or from the built-in set the user turned on (#524). RDS fills it in otherwise."""
            if self.sdr:
                self.halt()
                self.sdr.set_modulation("WFM")
                self.sdr.band_profile_name = "FM BC"
                self.sdr.preset_name = self.sdr.fm_station_name(mhz)
                self.sdr.request_tune(mhz, recenter=True)

        def toggle_builtin_set(self):
            """Turn the optional built-in station set on or off (saved with the preferences)."""
            on = not fm_stations.builtin_enabled()
            if not fm_stations.set_builtin_enabled(on):
                self.say("Could not save the setting.")
                return
            if self.sdr and hasattr(self.sdr, "forget_fm_names"):
                self.sdr.forget_fm_names()
            self.fill_presets()
            self.say(("Showing " if on else "Hiding ") + fm_stations.BUILTIN_SET["label"])

        def receive_metrics(self):
            return receive_metrics(self.sdr, self.frames, time.monotonic())

        def tuning_activity(self):
            """Read-only state used to ask before interrupting an existing SDR activity."""
            engine = self.sdr
            return (self.seeker.active or self.hunt.active, self.band_test.active,
                    bool(engine and getattr(engine, "seek_active", False)),
                    bool(engine and getattr(engine, "audio_enabled", False)))

        def tune_ghost_fm(self, mhz):
            if self.bias_busy:
                return False
            engine = self.sdr
            if not engine:
                if self.starting:
                    self.pending_ghost_station = mhz
                    return True
                return False
            self.halt()
            if getattr(engine, "seek_active", False):
                engine.stop_seek()
            engine.set_modulation("WFM")
            engine.band_profile_name = "FM BC"
            engine.preset_name = None
            engine.request_tune(mhz, recenter=True)
            self.say(f"Ghost station · {mhz:.1f} MHz · WFM")
            return True

        def tune_station(self, sid):
            """Tune a remembered station: its mode where that is a mode we have, then its frequency."""
            e = self.sdr
            st = sdr_stations.find(self.stations, sid)
            if not e or not st:
                return
            self.halt()
            if st["modulation"] in MODES:
                e.set_modulation(st["modulation"])
            e.request_tune(st["mhz"], recenter=True)

        def remember_current(self):
            """Seed the store from where the radio is now. This is the manual counterpart to the live Ghost sweep. Returns True when a station was stored."""
            e = self.sdr
            if not e:
                return False
            mhz = e.pending_freq if e.pending_freq is not None else e.freq_mhz
            if mhz is None:
                return False
            band = band_for_freq(mhz, e.band_profiles())
            self.stations, entry = sdr_stations.remember(self.stations, mhz, modulation=e.modulation, band=band)
            self.after_station_change()
            self.say(f"Remembered {entry['mhz']:.4f} MHz.", 3.0)
            return True

        def remember_ghost_stations(self, detections):
            """Commit a batch before showing the updated list or acknowledging it to Ghost."""
            updated = sdr_stations.remember_sweep(self.stations, detections)
            if not sdr_stations.save(updated):
                return False
            self.stations = updated
            if self.sdr:
                self.fill_presets()
            return True

        def after_station_change(self):
            """Persist the remembered stations and put the fresh list back in the combo."""
            sdr_stations.save(self.stations)
            self.fill_presets()

        def open_preset_browser(self):
            if self.sdr:
                PresetBrowser(self, preset_rows(self.sdr.FM_PRESETS, self.sdr.band_profiles())).exec()

        def open_station_browser(self):
            StationBrowser(self).exec()

        # ---- recording, decoders, band plan and rigctl (thin: the logic is in sdr_extras and ops_agent)
        def toggle_record(self, kind):
            e = self.sdr
            button = self.rec_iq if kind == "iq" else self.rec_audio
            if not e:
                button.setChecked(False)
                return
            self.stop_hunt()
            running = (e.iq_recorder if kind == "iq" else e.audio_recorder) is not None
            try:
                if running:
                    path = e.stop_iq_recording() if kind == "iq" else e.stop_audio_recording()
                    if path:
                        self.say(f"Saved {os.path.basename(path)}. It is in the Media tab.", 6.0)
                elif kind == "audio" and not e.audio_enabled:
                    self.say("Turn Listen on to record audio.", 5.0)
                else:
                    path = e.start_iq_recording() if kind == "iq" else e.start_audio_recording()
                    if path:
                        self.say(f"Recording to {os.path.basename(path)}", 4.0)
            except OSError as err:
                self.say(f"Could not record: {err}", 8.0)
            self.sync_record_buttons(e)

        def sync_record_buttons(self, e):
            for kind, b, rec in (("iq", self.rec_iq, e.iq_recorder), ("audio", self.rec_audio, e.audio_recorder)):
                b.setChecked(rec is not None)
                b.setText(self.extras.record_button_label(kind, rec is not None))

        # ---- #480 scheduled captures (the bookkeeping is ops_agent.capture_schedule)
        def open_schedule(self):
            CaptureList(self).exec()

        def run_schedule(self):
            try:
                now = time.time()
                held = getattr(win, "res_held", {})
                busy = (held.get("sdr") not in (None, "SDR") or self.bias_busy
                        or any(self.tuning_activity()[:3]))
                self.capture_runner.meteor_ready = (self.powered() and not self.starting and not self.bias_busy
                                                    and not getattr(win, "_closing", False))
                self.capture_runner.block_start = busy
                self.capture_runner.step(self.sdr, now)
                if self.schedule_woke_sdr:
                    if self.isVisible() or busy:
                        self.schedule_woke_sdr = False
                    elif not any(j.live and j.start_ts <= now for j in self.schedule.jobs):
                        if not self.sdr or not (self.sdr.iq_recorder or self.sdr.audio_recorder):
                            held.pop("sdr", None)
                            self.deactivate()
            except OSError as err:
                self.say(f"Schedule not saved: {err}", 6.0)
            if self.sdr is not None:
                self.sync_record_buttons(self.sdr)

        def wake_for_capture(self):
            if (not self.starting and not getattr(win, "_closing", False)
                    and self.powered()):
                win.res_held["sdr"] = "SDR"
                self.schedule_woke_sdr = True
                self.activate()

        def finish_capture(self, job, note=""):
            self.capture_runner.finish(self.sdr, job, note)
            if self.sdr is not None:
                self.sync_record_buttons(self.sdr)

        def update_decoder_suggestion(self, key):
            if key == self.decoder_suggestion:
                return
            self.decoder_suggestion = key
            names = dict(decoder_choices())
            short = {"sensors": "433/868", "adsb": "ADS-B", "epirb": "EPIRB",
                     "morse": "Morse", "navtex": "NAVTEX"}
            self.decoder_btn.setText((short.get(key, key.upper()) + "?") if key else "Decode")
            self.decoder_btn.setToolTip(
                f"Suggested decoder: {names[key]}. Open decoder choices." if key else
                "Open a decoder for the tuned signal.")

        def open_decoder_menu(self, _checked=False):
            menu = QMenu(self.decoder_btn)
            waiting = sum(1 for j in self.schedule.list() if j.live)
            menu.addAction(f"Scheduled captures ({waiting})").setData("schedule")
            menu.addSeparator()
            for key, title in decoder_choices(self.decoder_suggestion):
                verb = "Enable " if key in ("rds", "morse") else "Open "
                action = menu.addAction(("Suggested: " if key == self.decoder_suggestion else "") + verb + title)
                action.setData(key)
                if key in ("rds", "morse"):
                    action.setEnabled(self.sdr is not None and
                                      self.sdr.modulation in (("WFM",) if key == "rds" else ("USB", "LSB", "CW")))
            chosen = menu.exec(self.decoder_btn.mapToGlobal(self.decoder_btn.rect().bottomLeft()))
            if chosen is not None and chosen.data() == "schedule":
                self.open_schedule()
            elif chosen is not None:
                self.choose_decoder(chosen.data())

        def choose_decoder(self, key):
            if key == "rds" and self.sdr and self.sdr.modulation == "WFM":
                win.set_flag("sdr_rds", True)
                self.sdr.rds_enabled = True
            elif key == "morse" and self.sdr and self.sdr.modulation in ("USB", "LSB", "CW"):
                self.sdr.morse_enabled = True
            elif key not in ("rds", "morse"):
                if not open_decoder(win, key):
                    self.say("Decoder tab unavailable.")

        def show_fox_meter(self, active):
            # The antenna aid and help use the same part of the chart.
            self.fox_meter.setVisible(active and not self.view.ant_on and not self.view.show_help
                                      and not self.view.message and self.retry_btn.isHidden())

        def refresh_extras(self, e, fresh):
            stopped, e.recording_stopped = e.recording_stopped, []
            if stopped:
                self.say("The retune ended the recording: " + ", ".join(os.path.basename(p) for p in stopped), 6.0)
            if getattr(e, "recording_error", None):
                self.say(e.recording_error, 10.0)
                e.recording_error = None
            self.sync_record_buttons(e)
            readout = self.extras.record_readout(e.iq_recorder, e.audio_recorder)
            fox = None
            meter = getattr(e, "foxhunt", None)
            self.show_fox_meter(meter is not None)
            if meter is not None:
                from . import position
                col = colours(theme())
                palette = col["base"], col["text"], col["meter_on"]
                if palette != self.fox_palette:
                    base, ink, accent = self.fox_palette = palette
                    fill = fox_meter_fill(base, ink, accent)
                    self.fox_meter.setStyleSheet(
                        f"QProgressBar {{background:{base};color:{ink};selection-color:{ink};"
                        f"font-size:18px;font-weight:bold;border:1px solid {ink};}}"
                        f"QProgressBar::chunk {{background:{fill};}}")
                fix = self.extras.fox_fix(position.current(win))
                waiting = e.pending_freq is not None or e.changing_freq or (not fresh and self._frame_label)
                if waiting and meter.level is not None:
                    meter.reset()
                fox = meter.feed_snr(self.view.snr if fresh and not waiting else None, fix)
                self.fox_meter.setValue(round(100 * snr_fraction(fox["level_db"])))
                self.fox_meter.setFormat(self.extras.fox_meter_text(fox))
            if fox is not None:
                big, detail = self.extras.fox_lines(fox)
                text = readout or f"FOX {big}, {detail}"
            else:
                vor = e.vor_state() if hasattr(e, "vor_state") else None
                text = readout or self.extras.vor_line(vor) or self.extras.decode_line(
                    e.modulation, e.rds_state(), e.morse_state())
            if text != self.decode_text:
                self.decode_text = text
                self.decode.setText(fit(text, max(1, self.decode.width() // 8)))
                self.decode.setToolTip(text)
            if fresh:
                self.plan_strip.follow(self.view.center, self.view.sample_rate, e.freq_mhz)

        def jump_to(self, mhz):
            if self.sdr:
                self.halt()
                if self.sdr.tune_to_frequency(f"{mhz:.6f}"):
                    self.say(f"Requested {mhz:.4f} MHz")

        def apply_settings(self):
            """Settings changed or the engine started: Decode RDS and the rigctl server."""
            e = self.sdr
            if not e:
                return
            e.rds_enabled = win.flag("sdr_rds") is True
            if not e.rds_enabled:
                e._rds = None
            e.vor_enabled = win.flag("sdr_vor") is True
            if not e.vor_enabled:
                e._vor = None
            if win.flag("sdr_foxhunt") is True:
                if getattr(e, "foxhunt", None) is None:
                    from ops_agent.foxhunt import FoxHunt
                    e.foxhunt = FoxHunt()
            else:
                e.foxhunt = None
            if win.flag("sdr_rigctl") is True:
                self.start_rigctl(self.extras.rigctl_port(win.settings.get("sdr_rigctl_port")))
            else:
                self.stop_rigctl()

        def start_rigctl(self, port):
            from ops_agent import rigctld
            if self.rig_server is not None and self.rig_server.port == port:
                return
            self.stop_rigctl()
            self.rig_bridge = self.extras.RigBridge(MODES)
            self.rig_server = rigctld.RigctlServer(self.rig_bridge, port=port)
            try:
                self.rig_server.start()
                self.say(f"rigctl server on 127.0.0.1:{port}", 4.0)
            except OSError as err:
                self.rig_server = self.rig_bridge = None
                self.say(f"rigctl server could not start on port {port}: {err}", 8.0)

        def stop_rigctl(self):
            server, self.rig_server, self.rig_bridge = self.rig_server, None, None
            if server is not None:
                try:
                    server.stop()
                except Exception:
                    pass

        def serve_rig(self, e):
            """Hand rigctl tunes to the engine here, on the Qt thread, and refresh what the server reads."""
            bridge = self.rig_bridge
            if bridge is None:
                return
            for kind, value in bridge.take():
                if kind == "freq":
                    self.jump_to(value / 1e6)
                elif kind == "mode":
                    self.set_mode(value)
            snr = self.view.snr
            bridge.update(int(round((e.pending_freq or e.freq_mhz) * 1e6)), e.modulation,
                          int(e.if_bw_khz * 1000), {"STRENGTH": int(round(snr)) if snr is not None else None})

    panel = Panel()
    return panel, panel.activate, panel.deactivate



