# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# Adapted from Spectral by Stephen Paul, MIT.
# SPDX-License-Identifier: MIT
"""
Long-term spectrum occupancy: leave the SDR sweeping a range for hours and see what was busy, and when.

The sweep and its reading are Spectral's general scan (bin/digi-radio survey_sweep): rtl_power makes one pass
over a range, each hop's centre bin is dropped (the receiver's own spike sits there), each hop is measured
against its own lower-quartile floor unless a wide signal fills the hop, and anything SURVEY_OVER dB or more
above the floor counts as a transmission. Every other pass is shifted a little so the dropped hop centres are
covered too, and the RTL's own 28.8 MHz harmonics are marked so they do not show as a busy channel.

What this module adds on top, for the long run:
  * each pass is resampled onto a fixed grid of columns across the range and stored as one byte per column
    (quarter dB over the floor, 255 meaning "no reading"), so an hour of sweeping every ten seconds over 256
    columns is about 120 kB on disk, written as JSON lines (base64 rows) that survive a pulled battery;
  * every pass carries the GPS position at the time (or null), so a drive or a walk can be read back by place;
  * heatmap() folds any number of passes into a time by frequency matrix for the chart, duty() gives each
    column's busy fraction and busiest() the channels that were on the air the most.

Receive only: rtl_power listens and nothing here can transmit. Recordings stay on the kit under
~/Recordings/Occupancy. The runner, clock, sleep and position source are injected so tests mock all of it.
"""
import argparse
import base64
import errno
import json
import math
import threading
import tempfile
import stat
import os
import shutil
import subprocess
import sys
import time

from . import dongles

OCC_DIR = os.environ.get('OPS_OCCUPANCY_DIR') or os.path.join(os.path.expanduser('~'), 'Recordings', 'Occupancy')
INSTALL_HINT = 'apt install rtl-sdr'
SURVEY_OVER = 10.0          # dB over the floor that counts as a transmission (Spectral's SURVEY_OVER)
NO_DATA = 255               # a column this pass did not reach
DB_STEP = 0.25              # one stored unit, in dB
MAX_COLS = 256
MAX_LINE_BYTES = 65536  # A normal 256-bin pass takes less than 1 KiB.
SHIFT_MHZ = 0.4             # every other pass moves down this far, to read the hop centres the last one skipped
RTL_XTAL_HZ = 28.8e6        # the RTL's crystal: its harmonics show as steady carriers

# Ranges worth leaving running in the UK and Europe: name, from MHz, to MHz, bin kHz, gain.
BANDS = {
    'airband': ('Airband', 118.0, 137.0, 25.0, '40'),
    '2m': ('2 m ham', 144.0, 146.0, 12.5, '40'),
    'marine': ('Marine VHF', 156.0, 162.1, 12.5, '40'),
    'pmr446': ('PMR446', 445.9, 446.3, 6.25, '30'),
    '70cm': ('70 cm ham', 430.0, 440.0, 12.5, '30'),
    'ism433': ('433 MHz devices', 433.05, 434.79, 12.5, '30'),
    'ism868': ('868 MHz devices', 863.0, 870.0, 25.0, '30'),
    'fm': ('FM broadcast', 87.5, 108.0, 100.0, '20'),
}


# ---- the sweep (pure)

def sweep_argv(lo_mhz, hi_mhz, bin_khz, gain='40', crop='20%'):
    """argv for one rtl_power pass to stdout, as Spectral runs it: one second, once, a fifth of each hop cropped."""
    return ['rtl_power', '-f', '%dk:%dk:%gk' % (round(lo_mhz * 1000), round(hi_mhz * 1000), bin_khz),
            '-i', '1', '-1', '-g', str(gain), '-c', crop, '-']


def parse_sweep(text):
    """rtl_power CSV to [(Hz, dB over floor)], sorted by frequency.

    Spectral's reading: one row per hop, the hop's centre bins dropped, each hop's floor its lower quartile, and
    a hop whose floor sits more than 6 dB over the median hop floor (a wide signal filling it) measured against
    the median instead.
    """
    hops = []
    for line in (text or '').splitlines():
        row = [x.strip() for x in line.split(',')]
        try:
            low, high, step = float(row[2]), float(row[3]), float(row[4])
            # Keep each reading at its own bin index: dropping a nan must not shift the bins after it.
            vals = [(i, float(v)) for i, v in enumerate(row[6:]) if v and v.lower() != 'nan']
        except (IndexError, ValueError):
            continue
        vals = [(i, v) for i, v in vals if v == v and abs(v) != float('inf')]
        if not (math.isfinite(low) and math.isfinite(high) and math.isfinite(step) and low < high and step > 0) or not vals:
            continue
        mid = (low + high) / 2
        hop = [(low + i * step, v) for i, v in vals if abs(low + i * step - mid) > 2 * step]
        if hop:
            hops.append((sorted(v for _, v in hop)[len(hop) // 4], hop))
    if not hops:
        return []
    floor = sorted(h[0] for h in hops)[len(hops) // 2]
    pts = []
    for hf, hop in hops:
        hf = hf if hf <= floor + 6 else floor
        pts += [(f, v - hf) for f, v in hop]
    pts.sort()
    return pts


def is_spur(hz, step_hz):
    """True on one of the RTL's own 28.8 MHz harmonics (Spectral drops these from the general scan)."""
    return abs(hz - round(hz / RTL_XTAL_HZ) * RTL_XTAL_HZ) <= max(20e3, 2 * step_hz)


def grid_cols(lo_mhz, hi_mhz, bin_khz, max_cols=MAX_COLS):
    """How many columns a range gets: one per bin, capped so a wide range still stores compactly."""
    n = int(round((hi_mhz - lo_mhz) * 1000.0 / bin_khz)) if bin_khz > 0 else 0
    return max(1, min(max_cols, n))


def to_row(points, lo_mhz, hi_mhz, cols):
    """Resample [(Hz, dB over floor)] onto `cols` columns (the strongest in each), one byte per column."""
    row = bytearray([NO_DATA]) * cols
    lo, span = lo_mhz * 1e6, (hi_mhz - lo_mhz) * 1e6
    if span <= 0:
        return bytes(row)
    for hz, db in points:
        if not lo <= hz < hi_mhz * 1e6 or not math.isfinite(db):
            continue
        c = min(cols - 1, math.floor((hz - lo) / span * cols + 1e-9))
        if not 0 <= c < cols:
            continue
        q = int(round(max(0.0, db) / DB_STEP))
        q = min(NO_DATA - 1, q)
        if row[c] == NO_DATA or q > row[c]:
            row[c] = q
    return bytes(row)


def column_mhz(lo_mhz, hi_mhz, cols, c):
    """The centre frequency of column c, in MHz."""
    return lo_mhz + (c + 0.5) * (hi_mhz - lo_mhz) / cols


def position_from_tpv(tpv):
    """A gpsd TPV to (lat, lon) rounded to about a metre, or None without a 2D or 3D fix."""
    if not isinstance(tpv, dict):
        return None
    try:
        if int(tpv.get('mode', 0)) < 2:
            return None
        lat, lon = float(tpv['lat']), float(tpv['lon'])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return (round(lat, 5), round(lon, 5))


# ---- the store

class Session:
    """One occupancy recording: a header (the range and grid) and the passes, each a time, position and row."""

    def __init__(self, lo_mhz, hi_mhz, bin_khz, cols=None, name='', started=None, gain='40'):
        self.lo, self.hi, self.bin_khz = float(lo_mhz), float(hi_mhz), float(bin_khz)
        if not (0 < self.lo < self.hi < 1e6 and 0.001 <= self.bin_khz <= 1e6):
            raise ValueError('give a positive frequency range and bin width')
        self.cols = int(cols if cols is not None else grid_cols(self.lo, self.hi, self.bin_khz))
        if not 1 <= self.cols <= MAX_COLS:
            raise ValueError('invalid occupancy grid size')
        self.name, self.gain = name, str(gain)
        self.started = started if started is not None else time.time()
        self.skipped_rows = 0
        self.rows = []              # [(t, (lat, lon) or None, bytes)]
        self.path = self._identity = self._header_line = None

    def header(self):
        return {'kind': 'occupancy', 'v': 1, 'name': self.name, 'lo': self.lo, 'hi': self.hi,
                'bin_khz': self.bin_khz, 'cols': self.cols, 'gain': self.gain, 'started': self.started}

    def add(self, t, pos, row):
        if len(row) != self.cols:
            raise ValueError('row has %d columns, the session %d' % (len(row), self.cols))
        if self.path:
            import fcntl
            fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'a+b') as f:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or self._identity != (info.st_dev, info.st_ino):
                    raise OSError('Recording file changed. Stop and reopen the session.')
                fcntl.flock(fd, fcntl.LOCK_EX)
                # A removed file's inode can be reused. Check the original header too.
                f.seek(0)
                if f.readline(MAX_LINE_BYTES + 1) != self._header_line:
                    raise OSError('Recording header changed. Stop and reopen the session.')
                f.seek(-1, os.SEEK_END)
                prefix = b'' if f.read(1) == b'\n' else b'\n'
                f.write(prefix + _row_line(t, pos, row).encode('utf-8') + b'\n')
                f.flush()
                os.fsync(fd)
        self.rows.append((t, pos, bytes(row)))

    def save(self, path, exclusive=False):
        """Stream a private sibling file, publishing only after the last pass is synced."""
        from ops_agent.persistence import ensure_directory, sync_directory
        directory = os.path.dirname(path) or '.'
        ensure_directory(directory)
        if not exclusive and os.path.lexists(path) and not stat.S_ISREG(os.lstat(path).st_mode):
            raise OSError('Recording destination must be a regular file.')
        fd, staged = tempfile.mkstemp(dir=directory, prefix='.occupancy-', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                header = json.dumps(self.header()) + '\n'
                if len(header) > MAX_LINE_BYTES:
                    raise ValueError('oversized occupancy header')
                f.write(header)
                for t, pos, row in self.rows:
                    f.write(_row_line(t, pos, row) + '\n')
                f.flush()
                os.fsync(fd)
                info = os.fstat(fd)
            if exclusive:
                try:
                    os.link(staged, path)
                except OSError as exc:
                    # Some removable media have no hard links. Only create a new name,
                    # never copy over a previous recording on those filesystems.
                    if exc.errno not in (errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS):
                        raise
                    new = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                    with os.fdopen(new, "wb") as output:
                        info = os.fstat(new)
                        try:
                            with open(staged, "rb") as source:
                                shutil.copyfileobj(source, output)
                            output.flush()
                            os.fsync(new)
                            if not os.path.samestat(info, os.lstat(path)):
                                raise OSError("Recording destination changed while saving.")
                        except BaseException:
                            # Keep the descriptor open so its inode cannot be reused during cleanup.
                            try:
                                if os.path.samestat(info, os.lstat(path)):
                                    os.unlink(path)
                                    sync_directory(directory)
                            except OSError:
                                pass
                            raise
                os.unlink(staged)
            else:
                os.replace(staged, path)
            staged = None
            sync_directory(directory)
        finally:
            if staged is not None:
                try:
                    os.unlink(staged)
                except FileNotFoundError:
                    pass
        self.path = path
        self._identity = (info.st_dev, info.st_ino)
        self._header_line = header.encode("utf-8")

    def column_mhz(self, c):
        return column_mhz(self.lo, self.hi, self.cols, c)


def _row_line(t, pos, row):
    return json.dumps({'t': round(t, 1), 'pos': list(pos) if pos else None,
                       'd': base64.b64encode(bytes(row)).decode('ascii')})


def load(path):
    """Read a session back. A torn last line (the battery went mid-write) is skipped, not fatal."""
    return _read_session(path, None)[0]


def replay(path, buckets=120):
    """Return metadata and an optional folded chart for the display only."""
    return _read_session(path, max(1, int(buckets)))


def _read_session(path, buckets):
    with open(path, 'rb') as f:
        header = f.readline(MAX_LINE_BYTES + 1)
        if not header:
            raise ValueError('empty occupancy file')
        if len(header) > MAX_LINE_BYTES:
            raise ValueError('oversized occupancy header')
        try:
            h = json.loads(header)
            if not isinstance(h, dict) or h.get('kind') != 'occupancy' or h.get('v') != 1:
                raise ValueError
            if (type(h['cols']) is not int or not isinstance(h.get('name', ''), str)
                    or type(h['started']) not in (int, float) or not 0 <= h['started'] < 253402300800):
                raise ValueError
            s = Session(h['lo'], h['hi'], h['bin_khz'], h['cols'], h.get('name', ''),
                        h['started'], h.get('gain', '40'))
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
            raise ValueError('invalid occupancy header') from exc
        info = os.fstat(f.fileno())
        s._identity = (info.st_dev, info.st_ino)
        s._header_line = header
        if buckets is None:
            s.rows.extend(_passes(f, s))
        else:
            count = 0
            for count, row in enumerate(_passes(f, s), 1):
                if count <= buckets:
                    s.rows.append(row)
            if count > buckets:
                s.rows.clear()
                s.skipped_rows = 0
                f.seek(len(header))
                chart = _fold_replay(f, s, count, buckets)
                after = os.fstat(f.fileno())
                if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError('recording changed during replay')
                return s, chart
    s.path = path
    return s, None


def _passes(f, s):
    while line := f.readline(MAX_LINE_BYTES + 1):
        if len(line) > MAX_LINE_BYTES:
            # Drain the entire damaged pass without treating a suffix as a new pass.
            while line and not line.endswith(b'\n'):
                line = f.readline(MAX_LINE_BYTES + 1)
            s.skipped_rows += 1
            continue
        try:
            r = json.loads(line)
            row = base64.b64decode(r['d'], validate=True)
            if type(r['t']) not in (float, int) or not 0 <= r['t'] < 253402300800:
                raise ValueError
            if len(row) != s.cols:
                raise ValueError
            coords = r.get('pos')
            pos = None
            if (isinstance(coords, list) and len(coords) == 2
                    and all(type(v) in (float, int) for v in coords)):
                pos = position_from_tpv(dict(mode=2, lat=coords[0], lon=coords[1]))
            yield float(r['t']), pos, row
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            s.skipped_rows += 1


def _fold_replay(f, s, count, buckets):
    # Use the same integer bucket boundaries as heatmap. Each column can
    # peak on a different pass, so retain a separate time and fix per cell.
    matrix, times, sources = [], [], []
    rows = _passes(f, s)
    for b in range(buckets):
        peaks = [-1] * s.cols
        fixes = [None] * s.cols
        for i in range((b + 1) * count // buckets - b * count // buckets):
            item = next(rows, None)
            if item is None:
                raise ValueError('recording changed during replay')
            t, pos, row = item
            if not i:
                start = t
            for c, value in enumerate(row):
                if value != NO_DATA and value > peaks[c]:
                    peaks[c] = value
                    fixes[c] = (t, pos)
        times.append((start, t))
        matrix.append([v * DB_STEP if v >= 0 else None for v in peaks])
        sources.append(fixes)
    if next(rows, None) is not None:
        raise ValueError('recording changed during replay')
    return count, matrix, times, sources


def sessions(folder=None):
    """The recordings on the kit, newest first."""
    folder = folder or OCC_DIR
    try:
        names = [n for n in os.listdir(folder) if n.endswith('.jsonl')]
    except OSError:
        return []
    files = []
    for name in names:
        path = os.path.join(folder, name)
        try:
            if os.path.isfile(path) and not os.path.islink(path):
                files.append((os.path.getmtime(path), path))
        except OSError:
            continue
    return [path for _, path in sorted(files, reverse=True)]


# ---- reading it back (pure)

def heatmap(session, buckets=None):
    """Fold the passes into at most `buckets` time rows, oldest first: each cell the strongest dB in that slot.

    Returns (matrix, times): matrix[r][c] is dB over the floor or None where no pass reached; times[r] is
    (start, end) of the row's slot.
    """
    rows = session.rows
    if not rows:
        return [], []
    buckets = len(rows) if not buckets else max(1, min(int(buckets), len(rows)))
    n = len(rows)
    matrix, times = [], []
    for b in range(buckets):
        # Integer edges: every pass lands in exactly one bucket and the last bucket always ends at the last pass.
        chunk = rows[b * n // buckets:(b + 1) * n // buckets]
        cells = []
        for c in range(session.cols):
            vals = [r[2][c] for r in chunk if r[2][c] != NO_DATA]
            cells.append(max(vals) * DB_STEP if vals else None)
        matrix.append(cells)
        times.append((chunk[0][0], chunk[-1][0]))
    return matrix, times


def duty(session, over=SURVEY_OVER):
    """Each column's busy fraction: of the passes that reached it, how many saw it `over` dB above the floor."""
    q = over / DB_STEP
    out = []
    for c in range(session.cols):
        seen = busy = 0
        for _, _, row in session.rows:
            v = row[c]
            if v == NO_DATA:
                continue
            seen += 1
            busy += v >= q
        out.append(busy / float(seen) if seen else 0.0)
    return out


def busiest(session, top=10, over=SURVEY_OVER):
    """The columns on the air the most: [{'mhz', 'duty', 'peak_db', 'spur'}], busiest first, idle ones left out."""
    return _rank(session, duty(session, over), None, top)


def _rank(session, d, peaks, top):
    step_hz = (session.hi - session.lo) * 1e6 / session.cols
    found = []
    for c, frac in enumerate(d):
        if frac <= 0:
            continue
        peak = (peaks[c] if peaks is not None else
                max((r[2][c] for r in session.rows if r[2][c] != NO_DATA), default=0)) * DB_STEP
        mhz = session.column_mhz(c)
        found.append({'mhz': round(mhz, 4), 'duty': round(frac, 3), 'peak_db': round(peak, 1),
                      'spur': is_spur(mhz * 1e6, step_hz)})
    found.sort(key=lambda x: (x['spur'], -x['duty'], -x['peak_db']))
    return found[:top]


class LiveChart:
    """Incremental view of one append-only recording. Full passes stay available for replay."""

    def __init__(self, session):
        self.session = session
        self.count = 0
        self.width = 1
        self.slots = []
        self.seen = [0] * session.cols
        self.busy = [0] * session.cols
        self.peaks = [0] * session.cols

    def _compact(self):
        # Pair adjacent slots. Keep the earliest observation when peaks tie,
        # including a missing fix rather than borrowing a later position.
        merged = []
        for i in range(0, len(self.slots), 2):
            first, last = self.slots[i:i + 2]
            for c, value in enumerate(last[2]):
                if value > first[2][c]:
                    first[2][c] = value
                    first[3][c] = last[3][c]
            first[1] = last[1]
            merged.append(first)
        self.slots = merged
        self.width *= 2

    def update(self):
        s = self.session
        # The worker appends complete immutable rows. Take one count for the
        # entire refresh so a concurrent pass waits until the next update.
        count = len(s.rows)
        threshold = SURVEY_OVER / DB_STEP
        for i in range(self.count, count):
            t, pos, row = s.rows[i]
            if i % self.width == 0:
                if len(self.slots) == 120:
                    self._compact()
                self.slots.append([t, t, [-1] * s.cols, [None] * s.cols])
            slot = self.slots[-1]
            slot[1] = t
            source = (t, pos)
            for c, value in enumerate(row):
                if value == NO_DATA:
                    continue
                self.seen[c] += 1
                self.busy[c] += value >= threshold
                if value > self.peaks[c]:
                    self.peaks[c] = value
                if value > slot[2][c]:
                    slot[2][c] = value
                    slot[3][c] = source
        self.count = count
        matrix = [[v * DB_STEP if v >= 0 else None for v in slot[2]] for slot in self.slots]
        times = [(slot[0], slot[1]) for slot in self.slots]
        sources = [slot[3].copy() for slot in self.slots]
        ratios = [busy / seen if seen else 0.0 for busy, seen in zip(self.busy, self.seen)]
        return (count, matrix, times, sources), _rank(s, ratios, self.peaks, 5)


def positions(session):
    """The distinct positions the passes were taken at, in order, for drawing the route beside the chart."""
    out = []
    for _, pos, _ in session.rows:
        if pos and (not out or out[-1] != pos):
            out.append(pos)
    return out


# ---- the recorder (IO, all injected)

class Recorder:
    """Runs rtl_power passes over a session's range until stopped or the time is up, appending each to disk.

    run(argv, timeout=) is subprocess.run-like; position() returns (lat, lon) or None; stop() is checked between
    passes. A pass that fails three times running raises RuntimeError with rtl_power's last word.
    """

    def __init__(self, session, run=None, clock=time.time, sleep=time.sleep, position=lambda: None,
                 interval=10.0):
        self.session = session
        self.run = run or self._sweep
        self.proc, self.proc_lock = None, threading.RLock()     # stop() may come from a signal in the same thread
        self.clock, self.sleep, self.position = clock, sleep, position
        self.interval = max(1.0, float(interval))
        self.passes = 0
        self.stopped = False
        self.wake = threading.Event()
        self.last_error = ''

    def stop(self):
        self.stopped = True
        self.wake.set()
        with self.proc_lock:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()           # it lets go of the dongle by itself

    def _sweep(self, argv, timeout):
        with self.proc_lock:
            if self.stopped:
                raise OSError('stopped')
            proc = self.proc = subprocess.Popen(dongles.with_device(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                text=True)
        try:
            out, err = proc.communicate(timeout=timeout)
        except BaseException:
            proc.kill()
            proc.communicate()
            raise
        finally:
            self.proc = None
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)

    def one_pass(self):
        s = self.session
        shift = min(SHIFT_MHZ, (s.hi - s.lo) / 2, s.lo / 2) if self.passes % 2 else 0.0
        argv = sweep_argv(s.lo - shift, s.hi, s.bin_khz, s.gain)
        try:
            r = self.run(argv, timeout=60)
        except subprocess.TimeoutExpired:
            raise RuntimeError('rtl_power hung: unplug and replug the SDR')
        except OSError as exc:
            raise RuntimeError('rtl_power could not start (%s): %s' % (INSTALL_HINT, exc))
        pts = parse_sweep(getattr(r, 'stdout', '') or '')
        if getattr(r, 'returncode', 0) or not pts:
            err = (getattr(r, 'stderr', '') or '').strip().splitlines()
            raise RuntimeError((err or ['no data from rtl_power'])[-1][:120])
        s.add(self.clock(), self.position(), to_row(pts, s.lo, s.hi, s.cols))
        self.passes += 1

    def record(self, seconds=None, passes=None):
        end = self.clock() + seconds if seconds else None
        fails = 0
        while not self.stopped:
            if passes is not None and self.passes >= passes:
                break
            if end is not None and self.clock() >= end:
                break
            started = self.clock()
            try:
                self.one_pass()
                fails = 0
                self.last_error = ''
            except RuntimeError as exc:
                fails += 1
                self.last_error = str(exc)
                if fails >= 3:
                    raise
            if passes is not None and self.passes >= passes:
                break
            wait = self.interval - (self.clock() - started)
            if end is not None:
                wait = min(wait, end - self.clock())
            if wait > 0 and not self.stopped:
                (self.wake.wait if self.sleep is time.sleep else self.sleep)(wait)
        return self.passes


def gps_position(gps, pump=False):
    """(lat, lon) from a live fix only, or None. A fix the receiver has lost, or one older than the GPS
    engine's freshness limit, is never used: a recording must not be tagged with where the kit used to be.
    With pump, the GPS socket is read first (the command line has nobody else reading it)."""
    if gps is None:
        return None
    try:
        if pump:
            for _ in range(50):
                if gps.read() is None:
                    break
        current = getattr(gps, 'current_fix', None)
        return position_from_tpv(current() if callable(current) else None)
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def take_lock():
    """Share the decoder's per-dongle lock between the CLI and the app."""
    import fcntl
    from ops_agent import sensors433
    fd = os.open(sensors433._lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise
    return fd


def _cli_gps():
    try:
        from ops_agent.gps import GPS
        return GPS()
    except Exception:
        return None


def new_session(band=None, lo=None, hi=None, bin_khz=None, gain=None, folder=None, now=None):
    """A session for a named band or a custom range, with its file created under the occupancy folder."""
    if band:
        if band not in BANDS:
            raise ValueError('unknown band %r (have: %s)' % (band, ', '.join(sorted(BANDS))))
        name, blo, bhi, bbin, bgain = BANDS[band]
        lo, hi = blo if lo is None else lo, bhi if hi is None else hi
        bin_khz, gain = bin_khz or bbin, gain or bgain
    else:
        name = '%.3f to %.3f MHz' % (lo, hi) if None not in (lo, hi) else ''
    if lo is None or hi is None or hi <= lo:
        raise ValueError('give a band or a range with the top above the bottom')
    s = Session(lo, hi, bin_khz or 12.5, name=name, started=now, gain=gain or '40')
    stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(s.started))
    for index in range(1000):
        suffix = '-%d' % index if index else ''
        try:
            s.save(os.path.join(folder or OCC_DIR, '%s-%s%s.jsonl' % (stamp, band or 'custom', suffix)), exclusive=True)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError('no free recording name')
    return s


def report_text(session, top=10):
    lines = ['%s, %.3f to %.3f MHz, %d passes' % (session.name, session.lo, session.hi, len(session.rows))]
    if session.skipped_rows:
        lines[0] += ', damaged passes skipped: %d' % session.skipped_rows
    if not session.rows:
        return lines[0] + '\n  no usable passes'
    for b in busiest(session, top):
        lines.append('  %10.4f MHz  busy %5.1f%%  peak %4.1f dB%s' % (
            b['mhz'], b['duty'] * 100, b['peak_db'], '  (RTL spur)' if b['spur'] else ''))
    if len(lines) == 1:
        lines.append('  nothing stood %g dB out of the floor' % SURVEY_OVER)
    return '\n'.join(lines)


def main(argv=None, which=shutil.which, out=sys.stdout, gps_factory=_cli_gps):
    p = argparse.ArgumentParser(prog='occupancy', description='Long-term spectrum occupancy (receive only).')
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('record')
    r.add_argument('--band', choices=sorted(BANDS))
    r.add_argument('--lo', type=float)
    r.add_argument('--hi', type=float)
    r.add_argument('--bin', type=float, dest='bin_khz')
    r.add_argument('--gain')
    r.add_argument('--hours', type=float, default=1.0)
    r.add_argument('--interval', type=float, default=10.0)
    sh = sub.add_parser('show')
    sh.add_argument('path')
    sh.add_argument('--json', action='store_true')
    sub.add_parser('list')
    a = p.parse_args(argv)
    if a.cmd == 'list':
        for path in sessions():
            out.write(path + '\n')
        return 0
    if a.cmd == 'show':
        try:
            s = load(a.path)
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
            out.write('Cannot open recording: %s\n' % exc)
            return 1
        if a.json:
            out.write(json.dumps({'header': s.header(), 'passes': len(s.rows), 'busiest': busiest(s),
                                  'skipped_rows': s.skipped_rows, 'positions': positions(s)}) + '\n')
        else:
            out.write(report_text(s) + '\n')
        return 0
    if which('rtl_power') is None:
        out.write('rtl_power not found (%s)\n' % INSTALL_HINT)
        return 3
    if not all(math.isfinite(v) and v > 0 for v in (a.hours * 3600, a.interval)) or a.bin_khz == 0:
        out.write('Use a positive duration, interval and bin width.\n')
        return 2
    try:
        fd = take_lock()
    except OSError as exc:
        out.write('SDR unavailable: %s\n' % exc)
        return 1
    gps = None
    try:
        s = new_session(a.band, a.lo, a.hi, a.bin_khz, a.gain)
        out.write('recording to %s\n' % s.path)
        gps = gps_factory()
        rec = Recorder(s, interval=a.interval, position=lambda: gps_position(gps, pump=True))
        try:
            rec.record(seconds=a.hours * 3600)
        except KeyboardInterrupt:
            pass
    except (OSError, ValueError, RuntimeError) as exc:
        out.write('stopped: %s\n' % exc)
        return 1
    finally:
        os.close(fd)
        if hasattr(gps, 'close'):
            gps.close()
    out.write(report_text(s) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
