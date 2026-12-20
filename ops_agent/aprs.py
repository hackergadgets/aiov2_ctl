# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""
APRS receive: rtl_fm on the region's APRS frequency feeds audio to Direwolf, which decodes the packets and logs
each one as a CSV row. The rows go into the shared map layer (maplayer.TrackStore) as "aprs:CALL" records,
which age out and are capped there, so a station heard once does not stay on the map for ever.

From Stephen Paul's Spectral: the receive-only Direwolf configuration (share/direwolf-rx.conf), the rtl_fm and
Direwolf command lines, following Direwolf's CSV log, and the row handling of his Aprs class. Changes: the
frequency follows the IARU region (144.800 MHz in Region 1, the UK and Europe, rather than his fixed 144.390),
rows go to the TrackStore instead of an unaged dict, the two programs are joined with a pipe in Python rather
than a shell string, and the raw TNC2 lines Direwolf prints are kept for the details pane.

Receive only: no PTT, AGW and KISS ports off, no IGate, MYCALL NOCALL. Direwolf and rtl_fm are run, not
included, and stay under their own licences.
"""
import collections
import csv
import math
import os
import re
import threading
import time

from . import maplayer
from .persistence import atomic_write_text, regular_file_opener
from .ais import SdrRunner

# APRS frequency by IARU region, and the countries that use another one. MHz.
REGION_FREQ_MHZ = {1: 144.800, 2: 144.390, 3: 145.175}
COUNTRY_FREQ_MHZ = {'AU': 145.175, 'NZ': 144.575, 'JP': 144.640, 'CN': 144.640,
                    'BR': 145.570, 'US': 144.390, 'CA': 144.390, 'MX': 144.390}
DEFAULT_REGION = 1

RX_CONFIG = """\
# Direwolf for APRS receive only. Audio comes from rtl_fm on standard input. There is no transmitter (no PTT),
# no network port for other programs (AGW and KISS off) and no IGate. NOCALL: nothing is ever sent.
# Portions copyright (c) 2026 Stephen Paul, from Spectral, used under the MIT licence.
ADEVICE stdin null
ACHANNELS 1
CHANNEL 0
MYCALL NOCALL
MODEM 1200
AGWPORT 0
KISSPORT 0
"""


def frequency_mhz(region=DEFAULT_REGION, country=None):
    """The APRS frequency for a country code (if it has its own) or else for the IARU region."""
    if country and country.upper() in COUNTRY_FREQ_MHZ:
        return COUNTRY_FREQ_MHZ[country.upper()]
    return REGION_FREQ_MHZ.get(region, REGION_FREQ_MHZ[DEFAULT_REGION])


def rtl_fm_command(freq_mhz, device=0, ppm=0, gain_db=None, rate=24000):
    argv = ['rtl_fm', '-d', str(int(device)), '-f', str(int(round(freq_mhz * 1e6))), '-M', 'fm', '-s', str(rate)]
    if ppm:
        argv += ['-p', str(int(ppm))]
    if gain_db is not None:
        argv += ['-g', '%.1f' % float(gain_db)]
    return argv + ['-']


def direwolf_command(config_path, log_dir, rate=24000):
    return ['direwolf', '-c', config_path, '-r', str(rate), '-D', '1', '-t', '0', '-l', log_dir, '-']


def write_config(path):
    atomic_write_text(path, RX_CONFIG, mode=0o600)
    return path


class Follow:
    """Read the new lines of a file that a decoder appends to; start over when the file is new or cut.
    From Spectral's digi-radio."""

    def __init__(self):
        self.path, self.ino, self.pos, self.rest = None, None, 0, b''

    def read(self, path):
        try:
            with open(path, 'rb', opener=regular_file_opener) as f:
                st = os.fstat(f.fileno())
                identity = (st.st_dev, st.st_ino)
                fresh = (path, identity) != (self.path, self.ino) or st.st_size < self.pos
                if fresh:
                    self.path, self.ino, self.pos, self.rest = path, identity, 0, b''
                f.seek(self.pos)
                data = f.read(8 << 20)
        except FileNotFoundError:
            fresh = self.path is not None
            self.path = None
            return fresh, []
        except OSError:
            return False, []
        self.pos += len(data)
        parts = data.split(b'\n')
        if self.rest is None:
            # Discard the rest of an oversized record, including across reads.
            if len(parts) == 1:
                return fresh, []
            parts.pop(0)
        else:
            parts[0] = self.rest + parts[0]
        tail = parts.pop()
        self.rest = tail if len(tail) <= 65536 else None
        return fresh, [p.decode('utf-8', 'replace') for p in parts if len(p) <= 65536 and p.strip()]


def _num(text):
    try:
        value = float(text)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def row_to_track(r):
    """A Direwolf CSV log row (as a dict by header) as (key, fields, details), or None without a name.
    Direwolf logs speed in knots and altitude in metres. A row with "name" set different from the source is an
    object or item, keyed by its own name."""
    source = (r.get('source') or '').strip()
    name = (r.get('name') or '').strip()
    label = name or source
    if not label:
        return None
    kind = 'station' if not name or name == source else 'object'
    lat, lon = _num(r.get('latitude')), _num(r.get('longitude'))
    course = _num(r.get('course'))
    fields = {'source': 'aprs', 'kind': kind, 'label': label, 'lat': lat, 'lon': lon,
              'course': course, 'speed_kn': _num(r.get('speed')), 'altitude_m': _num(r.get('altitude')),
              'symbol': (r.get('symbol') or '').strip() or None,
              'comment': (r.get('comment') or r.get('status') or '').strip()[:120] or None}
    details = {k: (r.get(k) or '').strip() for k in ('source', 'heard', 'level', 'dti', 'system', 'frequency',
                                                     'tone', 'telemetry', 'status')}
    return 'aprs:' + label.upper(), fields, details


class AprsLog:
    """Follows Direwolf's CSV log directory (it writes one file a day) into a TrackStore."""

    def __init__(self, store, log_dir, clock=time.time):
        self.store, self.log_dir, self.clock = store, log_dir, clock
        self.follow = Follow()
        self.cols = None
        self.packets = 0

    def _latest(self):
        try:
            with os.scandir(self.log_dir) as entries:
                logs = sorted(e.name for e in entries if e.name.endswith('.log') and e.is_file(follow_symlinks=False))
        except OSError:
            return None
        return os.path.join(self.log_dir, logs[-1]) if logs else None

    def add_rows(self, lines, now=None):
        now = self.clock() if now is None else now
        added = 0
        for line in lines:
            # Direwolf emits one packet per line. A bad quote must not swallow the next packet.
            try:
                row = next(csv.reader([line], strict=True))
            except csv.Error:
                continue
            if not row:
                continue
            if 'source' in row and 'latitude' in row:      # Direwolf's header line
                self.cols = row
                continue
            if not self.cols or len(row) < len(self.cols):
                continue
            self.packets += 1
            rowd = dict(zip(self.cols, row))
            got = row_to_track(rowd)
            if got:
                # Keep each packet's own time (Direwolf logs it as "utime") so re-reading an existing
                # daily log on restart does not present old stations as freshly received.
                stamp = _num(rowd.get('utime'))
                if 'utime' in rowd and stamp is None:
                    continue
                self.store.update(*got, now=stamp if stamp is not None else now)
                added += 1
        return added

    def poll(self, now=None):
        """Call from a timer: reads new rows and ages the store. Returns the rows added."""
        path = self._latest()
        if path is None:
            self.store.age_out(now)
            return 0
        fresh, lines = self.follow.read(path)
        if fresh:
            self.cols = None
        added = self.add_rows(lines, now)
        self.store.age_out(now)
        return added


TNC2 = re.compile(r'^\[\d+[^\]]*\]\s*([A-Z0-9-]{1,9}>[^:]+:.*)$')


class AprsRunner(SdrRunner):
    """rtl_fm piped into Direwolf, receive only, logging into work_dir/aprs-log. Use with an AprsLog on a timer.
    The raw TNC2 lines Direwolf prints are kept in .raw (the newest 200)."""

    program = 'direwolf'
    install_hint = 'apt install direwolf rtl-sdr'

    def __init__(self, work_dir, region=DEFAULT_REGION, country=None, device=0, **kw):
        super().__init__(self._line, **kw)
        self.work_dir = work_dir
        self.freq_mhz = frequency_mhz(region, country)
        self.device = device
        self.raw = collections.deque(maxlen=200)
        self.raw_lock = threading.Lock()

    @property
    def log_dir(self):
        return os.path.join(self.work_dir, 'aprs-log')

    def _line(self, line):
        m = TNC2.match(line.strip())
        if m:
            with self.raw_lock:
                self.raw.append(m.group(1))

    def commands(self):
        from . import sdr
        os.makedirs(self.log_dir, mode=0o700, exist_ok=True)
        conf = write_config(os.path.join(self.work_dir, 'direwolf-rx.conf'))
        mode, db = sdr.load_rf_gain()
        return [rtl_fm_command(self.freq_mhz, self.device, sdr.load_ppm(), None if mode == 'auto' else db),
                direwolf_command(conf, self.log_dir)]

    def listening_text(self):
        return 'Listening on %.3f MHz' % self.freq_mhz


def new_store(**kw):
    return maplayer.TrackStore(**kw)
