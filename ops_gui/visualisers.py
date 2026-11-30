"""
The music visualisers: a small set of lively pixel visuals the player can switch between while audio plays.

Each visualiser is a tiny self-contained renderer with a key and a label, held in a registry so the picker can
list and cycle them, and so more can be added later without touching the player. A renderer is handed a QPainter,
the size, and a Frame (the current audio read: a smoothed spectrum, peak caps, a waveform, an energy and beat
estimate, a running phase and the theme colours). It draws and nothing more.

The analysis maths and the registry and picker helpers are pure Python, with no Qt and no numpy at import time, so
this module imports and its helpers run on the test machines (and a plain device) where neither is present. numpy
is only ever used when media.py hands it in for the spectrum; the beat and energy estimate here is plain Python so
it works the same with or without it. The renderers themselves draw with Qt, so they are only reached from the
widget inside build(); the classes they live on carry no Qt at import.

Everything here follows DESIGN.md: no gradients, no antialiasing and no runtime effects. Glow is a dimmer, wider
shape drawn behind a bright one; colour cycling blends the theme colours by hand. It is kept cheap on purpose:
persistent state (stars, the spectrum buffers) is reused frame to frame rather than rebuilt, so the hot path does
little work and never stutters the music on the Pi.
"""
import math

# The visualiser the player starts on before anyone has picked one: the nicer moving spectrum.
DEFAULT = "bars"

# The "no visualiser" choice: just a clean panel (the album art sits beside it either way).
NONE_KEY = "none"
NONE_LABEL = "None"


# ---- the pure analysis maths (no Qt, no numpy) -------------------------------------------------------------------

def clamp01(value):
    """A float pinned to 0..1, with anything unreadable read as 0.0."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if v < 0.0:
        return 0.0
    if v > 1.0:
        return 1.0
    return v


def rms_energy(samples):
    """The loudness of a block of mono samples (-1..1) as a single value in 0..1: the root mean square, which
    tracks how much is going on far better than any one sample. Empty or silent input reads as 0.0. Pure Python so
    it needs no numpy; the block is already short (decimated to about 1024 samples upstream)."""
    if samples is None:
        return 0.0
    total = 0.0
    count = 0
    for s in samples:
        try:
            v = float(s)
        except (TypeError, ValueError):
            continue
        total += v * v
        count += 1
    if count == 0:
        return 0.0
    return clamp01(math.sqrt(total / count))


class BeatTracker:
    """A small, honest beat estimate from the running energy. It keeps a slow average of recent energy and flags a
    beat when the moment jumps well above it, the way a simple onset detector does. push() returns a strength in
    0..1 (0 when there is no beat), so a renderer can flash or surge by however much it rose. Deterministic, so it
    is tested. A short refractory stops one loud passage reading as a run of beats."""

    def __init__(self, sensitivity=1.4, decay=0.92, refractory=3):
        self.sensitivity = float(sensitivity)
        self.decay = float(decay)
        self.refractory = int(refractory)
        self.average = 0.0
        self._cool = 0

    def push(self, energy):
        """Feed one frame's energy (0..1); get back this frame's beat strength (0..1)."""
        energy = clamp01(energy)
        avg = self.average
        # Ease the average towards the new energy, slowly, so it is the backdrop the moment is judged against.
        self.average = avg * self.decay + energy * (1.0 - self.decay)
        if self._cool > 0:
            self._cool -= 1
            return 0.0
        if energy > 0.04 and energy > avg * self.sensitivity:
            self._cool = self.refractory
            # How hard it hit, relative to the backdrop, kept in 0..1.
            return clamp01((energy - avg) / (avg + 0.05))
        return 0.0


def ease(current, target, rate):
    """One value eased towards another by `rate` (0..1). Used to settle the energy and beat flash smoothly."""
    return current + (clamp01(target) - current) * clamp01(rate)


def peak_falloff(peaks, values, fall=0.025):
    """Peak caps that hold the highest a bar has reached, then sink slowly, like a real analyser's floating marks.
    `peaks` is the list so far (grown or trimmed to match `values`), `values` the latest bar heights in 0..1.
    Returns the new peaks list. Pure and deterministic."""
    out = []
    for i, value in enumerate(values):
        value = clamp01(value)
        prev = peaks[i] if i < len(peaks) else 0.0
        out.append(value if value >= prev else max(value, prev - fall))
    return out


def synth_wave(level, phase, n):
    """An honest stand in waveform for when the real samples cannot be read (no numpy, or a Qt build with no audio
    buffer): `n` samples in -1..1 shaped from the playback level and a moving phase, so the scope still breathes
    rather than sitting dead flat. Deterministic, so it is tested. Silence gives a flat line."""
    n = int(n)
    if n <= 0:
        return []
    level = clamp01(level)
    out = []
    for i in range(n):
        frac = i / max(1, n - 1)
        wave = math.sin(frac * math.tau * 2.0 + phase) * 0.6 + math.sin(frac * math.tau * 5.0 + phase * 1.7) * 0.4
        out.append(max(-1.0, min(1.0, wave * level)))
    return out


def scope_curve(wave, width, height):
    """An oscilloscope polyline: (x, y) points across `width` with y in 0..height, from a waveform in -1..1. With
    no wave it draws a flat line down the middle, honestly showing silence. Pure, so it is tested; the widget
    turns the points into a QPolygon."""
    if width <= 1 or height <= 1:
        return []
    mid = height // 2
    n = 0 if wave is None else len(wave)         # len, not truthiness: wave may be a numpy array
    if n == 0:
        return [(x, mid) for x in range(width)]
    out = []
    for x in range(width):
        idx = int(x * (n - 1) / (width - 1)) if width > 1 else 0
        s = max(-1.0, min(1.0, float(wave[idx])))
        out.append((x, int(mid - s * (mid - 1))))
    return out


def mix(a, b, t):
    """Blend two (r, g, b) colours by `t` in 0..1 and return a new (r, g, b) of ints. Used to cycle colour by hand
    since DESIGN.md allows no runtime gradients. Pure, so it is tested."""
    t = clamp01(t)
    return (int(a[0] + (b[0] - a[0]) * t),
            int(a[1] + (b[1] - a[1]) * t),
            int(a[2] + (b[2] - a[2]) * t))


# ---- the frame handed to a renderer ------------------------------------------------------------------------------

class Frame:
    """What a renderer is given each paint: the current audio read and the drawing kit. The widget fills this in
    and reuses the same object frame to frame, so there is no per frame allocation here. `cols` is a dict of
    QColor from the theme; `qt` carries the few Qt classes a renderer needs, so this module imports no Qt itself."""

    __slots__ = ("spectrum", "peaks", "wave", "energy", "beat", "phase", "t", "cols", "qt")

    def __init__(self):
        self.spectrum = []          # smoothed spectrum, each 0..1
        self.peaks = []             # the floating peak caps, each 0..1
        self.wave = []              # the latest waveform, -1..1
        self.energy = 0.0           # overall loudness, 0..1
        self.beat = 0.0             # beat flash, 0..1, decaying
        self.phase = 0.0            # a radians value the timer advances, for motion
        self.t = 0                  # frame counter
        self.cols = {}              # theme colours as QColor
        self.qt = None              # a namespace of Qt classes (QColor, QPoint, QPolygon, QPen)


def _rgb(colour):
    """A QColor as an (r, g, b) tuple, so a renderer can blend it."""
    return (colour.red(), colour.green(), colour.blue())


# ---- the renderers -----------------------------------------------------------------------------------------------
#
# Each renderer is a class with a key, a label and a draw(p, w, h, f) that paints one frame. The widget caches one
# instance per key, so any state a renderer keeps (stars, say) persists and is reused, never rebuilt per frame.

class Scope:
    """An oscilloscope: the waveform drawn as a bright trace with a dim wider trace behind it for glow, over a calm
    baseline. The trace brightens and leans from cyan towards pink as the music gets louder, so a quiet passage is
    cool and a loud one is hot. Cheap: two polylines."""

    key = "scope"
    label = "Scope"

    def draw(self, p, w, h, f):
        qt = f.qt
        cols = f.cols
        p.fillRect(0, 0, w, h, cols["field"])
        p.fillRect(0, h // 2, w, 1, cols["muted"])
        pts = scope_curve(f.wave, w, h)
        if len(pts) < 2:
            return
        poly = qt.QPolygon([qt.QPoint(x, y) for x, y in pts])
        hot = mix(_rgb(cols["value"]), _rgb(cols["accent"]), clamp01(f.energy * 1.4))
        glow = qt.QColor(hot[0] // 2, hot[1] // 2, hot[2] // 2)
        p.setPen(qt.QPen(glow, 3))
        p.drawPolyline(poly)
        p.setPen(qt.QPen(qt.QColor(*hot), 1))
        p.drawPolyline(poly)


class Bars:
    """A proper moving spectrum: smoothed columns in the label orange, a hotter pink cap, a floating cyan peak mark
    that sinks slowly, and a dim backing column behind each for glow. Far nicer than the old flat bars, and it
    swells a little on the beat. The spectrum and the peaks are reused buffers, so this does no allocation."""

    key = "bars"
    label = "Bars"

    def draw(self, p, w, h, f):
        qt = f.qt
        cols = f.cols
        p.fillRect(0, 0, w, h, cols["field"])
        p.fillRect(0, h - 1, w, 1, cols["muted"])
        bars = f.spectrum
        n = len(bars)
        if n == 0:
            return
        peaks = f.peaks
        gap = 2
        bw = max(2, (w - gap * (n + 1)) // n)
        swell = 1.0 + 0.15 * f.beat
        body = cols["accent2"]
        glow = qt.QColor(body.red() // 3, body.green() // 3, body.blue() // 3)
        cap = cols["accent"]
        mark = cols["value"]
        x = gap
        for i in range(n):
            tall = int(clamp01(bars[i] * swell) * (h - 3))
            if tall > 0:
                p.fillRect(x - 1, h - 1 - tall, bw + 2, tall, glow)     # the wider dim backing: a cheap glow
                p.fillRect(x, h - 1 - tall, bw, tall, body)
                p.fillRect(x, h - 1 - tall, bw, min(3, tall), cap)
            if i < len(peaks):
                py = h - 1 - int(clamp01(peaks[i]) * (h - 3))
                p.fillRect(x, max(0, py - 1), bw, 2, mark)
            x += bw + gap


class Plasma:
    """A plasma field: a coarse grid of cells, each a blend of the theme colours driven by overlapping sine waves
    and the running phase, so the whole panel rolls and shifts like classic Milkdrop plasma. It brightens with the
    energy and jolts on the beat. Kept cheap by drawing a modest grid of flat rects (never per pixel) and by
    picking each cell's colour from a small lookup built once per frame, so the inner loop allocates nothing. The
    blocky grid suits the pixel look rather than fighting it."""

    key = "plasma"
    label = "Plasma"

    LUT = 24                        # how many pre blended colours the cells pick from

    def draw(self, p, w, h, f):
        qt = f.qt
        cols = f.cols
        if w <= 0 or h <= 0:
            return
        ncols = min(64, max(8, w // 8))
        nrows = min(40, max(6, h // 8))
        step_x = w / ncols
        step_y = h / nrows
        phase = f.phase
        bright = 0.45 + 0.55 * clamp01(f.energy) + 0.25 * f.beat
        # The palette the plasma cycles through: field to orange to pink to cyan and back, blended once per frame.
        c0 = _rgb(cols["field"])
        c1 = _rgb(cols["accent2"])
        c2 = _rgb(cols["accent"])
        c3 = _rgb(cols["value"])
        stops = (c0, c1, c2, c3, c0)
        lut = []
        for k in range(self.LUT):
            u = k / (self.LUT - 1) * (len(stops) - 1)
            lo = int(u)
            hi = min(lo + 1, len(stops) - 1)
            r, g, b = mix(stops[lo], stops[hi], u - lo)
            lut.append(qt.QColor(min(255, int(r * bright)), min(255, int(g * bright)), min(255, int(b * bright))))
        last = self.LUT - 1
        for row in range(nrows):
            cy = row * 0.45
            sy = math.sin(cy + phase * 1.3)
            for coln in range(ncols):
                cx = coln * 0.45
                v = (math.sin(cx + phase) + sy + math.sin((cx + cy) * 0.5 + phase * 0.7)
                     + math.sin(math.hypot(cx - ncols * 0.22, cy - nrows * 0.22) - phase * 1.1))
                idx = int((v + 4.0) / 8.0 * last)
                if idx < 0:
                    idx = 0
                elif idx > last:
                    idx = last
                p.fillRect(int(coln * step_x), int(row * step_y),
                           int(step_x) + 1, int(step_y) + 1, lut[idx])


class Starfield:
    """A starfield that flies out of the centre and pulses on the beat: a fixed pool of stars drifts outward, each
    quickening with the energy and lurching on a beat, and the core flares when a beat lands. The pool is made once
    and the stars are respawned in place as they leave the edge, so nothing is allocated per frame. Stars are drawn
    as small pixel squares that grow and brighten as they near the edge, cyan through pink by their lane."""

    key = "starfield"
    label = "Starfield"

    N = 72

    def __init__(self):
        self._stars = None          # [angle, dist(0..1), speed, lane(0..1)]
        self._seed = 1

    def _rand(self):
        # A tiny deterministic generator, so the field needs no numpy and starts the same each run.
        self._seed = (self._seed * 1103515245 + 12345) & 0x7fffffff
        return self._seed / 0x7fffffff

    def _spawn(self, star):
        star[0] = self._rand() * math.tau
        star[1] = self._rand() * 0.15
        star[2] = 0.004 + self._rand() * 0.012
        star[3] = self._rand()

    def draw(self, p, w, h, f):
        qt = f.qt
        cols = f.cols
        p.fillRect(0, 0, w, h, cols["field"])
        if self._stars is None:
            self._stars = []
            for _ in range(self.N):
                star = [0.0, 0.0, 0.0, 0.0]
                self._spawn(star)
                star[1] = self._rand()          # scatter the first frame across the field
                self._stars.append(star)
        cx, cy = w // 2, h // 2
        reach = math.hypot(cx, cy)
        push = 0.012 + 0.03 * clamp01(f.energy) + 0.06 * f.beat
        cool = _rgb(cols["value"])
        warm = _rgb(cols["accent"])
        for star in self._stars:
            star[1] += star[2] + push
            if star[1] >= 1.0:
                self._spawn(star)
                continue
            dist = star[1]
            r = dist * reach
            x = int(cx + math.cos(star[0]) * r)
            y = int(cy + math.sin(star[0]) * r)
            if x < 0 or x >= w or y < 0 or y >= h:
                continue
            size = 1 + int(dist * 3)
            shade = 0.3 + 0.7 * dist
            rr, gg, bb = mix(cool, warm, star[3])
            p.fillRect(x, y, size, size, qt.QColor(int(rr * shade), int(gg * shade), int(bb * shade)))
        # The core, flaring on the beat so the whole field feels the music.
        core = 2 + int(6 * f.beat)
        p.fillRect(cx - core, cy - core, core * 2, core * 2, cols["accent"])


class Tunnel:
    """A tunnel of rings rushing out of the centre, spinning and blooming on the music. Each chamfered ring emerges
    small and grows to the edge, wrapping round, so the panel reads as depth rushing towards you; the rings spin
    with the phase, widen on the beat and cycle colour by their depth. Cheap: a handful of eight sided outlines, no
    fill. The cut corners keep it in the pixel look."""

    key = "tunnel"
    label = "Tunnel"

    RINGS = 9

    def draw(self, p, w, h, f):
        qt = f.qt
        cols = f.cols
        p.fillRect(0, 0, w, h, cols["field"])
        cx, cy = w // 2, h // 2
        reach = min(cx, cy) * 1.4
        if reach <= 2:
            return
        bloom = 1.0 + 0.3 * clamp01(f.energy) + 0.4 * f.beat
        spin = f.phase * 0.4
        warm = _rgb(cols["accent"])
        cool = _rgb(cols["value"])
        edge = _rgb(cols["accent2"])
        flow = (f.phase * 0.08) % 1.0
        for i in range(self.RINGS):
            depth = ((i / self.RINGS) + flow) % 1.0
            radius = depth * reach * bloom
            if radius < 2:
                continue
            ang = spin + depth * math.tau
            # Colour runs cyan in the distance to orange then pink at the mouth, by depth.
            if depth < 0.5:
                r, g, b = mix(cool, edge, depth * 2.0)
            else:
                r, g, b = mix(edge, warm, (depth - 0.5) * 2.0)
            shade = 0.35 + 0.65 * depth
            p.setPen(qt.QPen(qt.QColor(int(r * shade), int(g * shade), int(b * shade)), 1 + int(depth * 2)))
            cut = max(2, int(radius * 0.3))
            pts = []
            for k in range(8):
                a = ang + k * math.tau / 8.0
                rad = radius - (cut if k % 2 else 0)
                pts.append(qt.QPoint(int(cx + math.cos(a) * rad), int(cy + math.sin(a) * rad)))
            p.drawPolygon(qt.QPolygon(pts))


# ---- the registry and picker helpers (pure) ----------------------------------------------------------------------

# The lively visualisers, in the order the picker cycles them. "None" is added in front by keys(): a clean panel.
RENDERERS = (Scope, Bars, Plasma, Starfield, Tunnel)

_BY_KEY = {cls.key: cls for cls in RENDERERS}


def keys():
    """Every visualiser key in cycle order, "none" first so the off choice is one step from the start."""
    return (NONE_KEY,) + tuple(cls.key for cls in RENDERERS)


def labels():
    """key -> the short name the picker button shows."""
    out = {NONE_KEY: NONE_LABEL}
    for cls in RENDERERS:
        out[cls.key] = cls.label
    return out


def label_for(key):
    """The label for a key, falling back to the default's label for anything unknown."""
    return labels().get(normalise(key), labels()[DEFAULT])


def is_known(key):
    """True when `key` names a real visualiser (or the off choice)."""
    return key == NONE_KEY or key in _BY_KEY


def normalise(key, default=DEFAULT):
    """A key read back from anywhere, kept to a real one. Anything unknown falls back to `default`."""
    if key == NONE_KEY or key in _BY_KEY:
        return key
    return default if (default == NONE_KEY or default in _BY_KEY) else DEFAULT


def next_key(key):
    """The key one step on in the cycle, wrapping round; an unknown key starts at the default."""
    order = keys()
    try:
        i = order.index(normalise(key))
    except ValueError:
        i = order.index(DEFAULT)
    return order[(i + 1) % len(order)]


def prev_key(key):
    """The key one step back in the cycle, wrapping round."""
    order = keys()
    try:
        i = order.index(normalise(key))
    except ValueError:
        i = order.index(DEFAULT)
    return order[(i - 1) % len(order)]


def renderer_for(key):
    """A fresh renderer instance for a key, or None for the off choice or anything unknown. The widget caches these
    so state persists; this only ever makes one per key."""
    cls = _BY_KEY.get(normalise(key)) if key != NONE_KEY else None
    return cls() if cls is not None else None


# ---- remembering the choice (pure) -------------------------------------------------------------------------------

def visualiser_file(folder):
    """Where the chosen visualiser is kept: a small file in the user's Media folder, beside the saved volume."""
    import os
    return os.path.join(folder, "visualiser")


def load_visualiser(folder, default=DEFAULT, opener=open):
    """The visualiser saved last time, normalised to a real key, or `default` when there is nothing readable."""
    try:
        with opener(visualiser_file(folder)) as fh:
            return normalise(fh.read().strip(), default)
    except OSError:
        return normalise("", default)


def save_visualiser(key, folder, opener=open):
    """Remember the chosen visualiser for next launch. A folder that is not there, or any write trouble, is left
    alone, exactly like the saved volume."""
    try:
        with opener(visualiser_file(folder), "w") as fh:
            fh.write(normalise(key))
    except OSError:
        pass
