# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""
AIS receive: what ships, aids to navigation, base stations and SAR aircraft broadcast on 161.975 and 162.025 MHz,
read as the NMEA lines (!AIVDM) AIS-catcher writes on its standard output, decoded here and handed to the shared
map layer (maplayer.TrackStore) as "ais:MMSI" records.

The decoder (checksum, multi-part reassembly, 6-bit unarmouring, message types and the encoder used to make
test traffic) comes from Stephen Paul's aislib.py in Spectral. Changes from his version: the assembler prunes
stale parts on a timer and caps how many it holds, dimensions read as None rather than 0 when not given, type 24
part B from an auxiliary craft gives its mothership, type 9 (SAR aircraft) is decoded, and AIS-SART, MOB and
EPIRB senders are flagged as distress beacons. His Ships table and aisd's ships.json loop are replaced by the
TrackStore, which ages out and caps for us.

Receive only: AIS-catcher is started without -X, -N, -S or -u, so it opens no ports and shares nothing. The
decoding is pure and tested without a radio; the runner is optional and needs AIS-catcher installed.
"""
import collections
import os
import shutil
import subprocess
import threading
import time

from . import dongles, maplayer

FREQS_MHZ = (161.975, 162.025)
PART_TIMEOUT_S = 4.0              # a multi-part message whose parts are this far apart is dropped
PRUNE_EVERY_S = 2.0               # the assembler is swept at least this often
MAX_PARTS = 64                    # partial messages held at once; beyond this the oldest go

NAV_STATUS = ['under way (engine)', 'at anchor', 'not under command', 'restricted manoeuvrability',
              'constrained by draught', 'moored', 'aground', 'fishing', 'under way (sailing)', '', '',
              'towing astern', 'pushing ahead', '', 'AIS-SART active', '']
SPECIAL = {30: 'fishing', 31: 'towing', 32: 'towing (large)', 33: 'dredging', 34: 'diving', 35: 'military',
           36: 'sailing', 37: 'pleasure craft', 50: 'pilot', 51: 'search and rescue', 52: 'tug', 53: 'port tender',
           54: 'anti-pollution', 55: 'law enforcement', 58: 'medical', 59: 'noncombatant'}
AID_TYPE = {1: 'reference point', 2: 'RACON', 3: 'fixed structure', 5: 'light', 6: 'light (sectors)',
            9: 'beacon', **{k: 'buoy' for k in range(20, 32)}}


def ship_kind(t):
    """The ship type code's group: (short word for colours and filters, text)."""
    if t is None or t <= 0:
        return 'other', ''
    if t in SPECIAL:
        return ('fishing' if t == 30 else 'pleasure' if t in (36, 37) else 'special'), SPECIAL[t]
    return {2: ('special', 'wing in ground'), 4: ('passenger', 'high-speed craft'), 6: ('passenger', 'passenger'),
            7: ('cargo', 'cargo'), 8: ('tanker', 'tanker'), 9: ('other', 'other type')}.get(t // 10, ('other', ''))


def distress_kind(mmsi):
    """'AIS-SART', 'MOB' or 'EPIRB' for the distress beacon MMSI ranges (970, 972, 974), else None."""
    prefix = str(mmsi)[:3]
    return {'970': 'AIS-SART', '972': 'MOB', '974': 'EPIRB'}.get(prefix)


def nmea_ok(line):
    """The sentence between ! and *, if its checksum is right."""
    line = line.strip()
    if not line or line[0] not in '!$' or '*' not in line:
        return None
    body, _, cs = line[1:].rpartition('*')
    try:
        return body if int(cs[:2], 16) == int(checksum(body), 16) else None
    except ValueError:
        return None


def checksum(body):
    x = 0
    for ch in body:
        x ^= ord(ch)
    return '%02X' % x


def unarmor(payload, fill=0):
    """The 6-bit armoured payload as one big integer and its bit length."""
    v, n = 0, 0
    for ch in payload:
        c = ord(ch) - 48
        if c > 40:
            c -= 8
        if not 0 <= c < 64:
            raise ValueError('bad payload character')
        v = (v << 6) | c
        n += 6
    if fill:
        v >>= fill
        n -= fill
    return v, n


class Bits:
    def __init__(self, v, n):
        self.v, self.n = v, n

    def u(self, start, width):
        if start + width > self.n:
            return None
        return (self.v >> (self.n - start - width)) & ((1 << width) - 1)

    def s(self, start, width):
        x = self.u(start, width)
        if x is None:
            return None
        return x - (1 << width) if x >> (width - 1) else x

    def text(self, start, width):
        out = []
        for k in range(start, min(start + width, self.n - 5), 6):    # a character needs k + 6 <= n
            c = self.u(k, 6)
            out.append(chr(c + 64) if c < 32 else chr(c))
        return ''.join(out).split('@')[0].strip()


def position(b, lon_at, lat_at, lon_w=28, lat_w=27, scale=600000.0):
    lon, lat = b.s(lon_at, lon_w), b.s(lat_at, lat_w)
    if lon is None or lat is None:
        return None, None
    lon, lat = lon / scale, lat / scale
    if not (-180 <= lon <= 180 and -90 <= lat <= 90) or (lon == 0 and lat == 0):
        return None, None                         # 181 / 91: not available
    return round(lat, 6), round(lon, 6)


def dimensions(b, at):
    """(length, beam) in metres from the four to-bow/stern/port/starboard fields, None where not given."""
    bow, stern, port, stbd = b.u(at, 9), b.u(at + 9, 9), b.u(at + 18, 6), b.u(at + 24, 6)
    length = (bow or 0) + (stern or 0)
    beam = (port or 0) + (stbd or 0)
    return (length or None), (beam or None)


def _sog(sp):
    return None if sp is None or sp == 1023 else sp / 10.0


def _cog(cog):
    return None if cog is None or cog >= 3600 else cog / 10.0


def _hdg(hdg):
    return None if hdg is None or hdg >= 360 else hdg


def decode(v, n):
    """One message (payload bits) as a dict: type, mmsi and what that type carries (None where not available)."""
    b = Bits(v, n)
    t, mmsi = b.u(0, 6), b.u(8, 30)
    if t is None or mmsi is None:
        return None
    m = {'type': t, 'mmsi': mmsi}
    if t in (1, 2, 3) and n >= 168:
        lat, lon = position(b, 61, 89)
        rot = b.s(42, 8)
        m.update({'status': b.u(38, 4), 'sog': _sog(b.u(50, 10)), 'lat': lat, 'lon': lon,
                  'cog': _cog(b.u(116, 12)), 'hdg': _hdg(b.u(128, 9)), 'turn': None if rot in (None, -128) else rot})
    elif t == 18 and n >= 168:
        lat, lon = position(b, 57, 85)
        m.update({'sog': _sog(b.u(46, 10)), 'lat': lat, 'lon': lon, 'class_b': True,
                  'cog': _cog(b.u(112, 12)), 'hdg': _hdg(b.u(124, 9))})
    elif t == 19 and n >= 312:
        lat, lon = position(b, 57, 85)
        length, beam = dimensions(b, 271)
        m.update({'sog': _sog(b.u(46, 10)), 'lat': lat, 'lon': lon, 'class_b': True,
                  'cog': _cog(b.u(112, 12)), 'hdg': _hdg(b.u(124, 9)),
                  'name': b.text(143, 120), 'shiptype': b.u(263, 8), 'length': length, 'beam': beam})
    elif t == 9 and n >= 168:
        alt = b.u(38, 12)
        sp = b.u(50, 10)
        lat, lon = position(b, 61, 89)
        m.update({'altitude_m': None if alt is None or alt == 4095 else alt, 'lat': lat, 'lon': lon,
                  'sog': None if sp is None or sp == 1023 else float(sp), 'cog': _cog(b.u(116, 12)),
                  'aircraft': True})
    elif t == 5 and n >= 420:
        length, beam = dimensions(b, 240)
        m.update({'imo': b.u(40, 30) or None, 'callsign': b.text(70, 42), 'name': b.text(112, 120),
                  'shiptype': b.u(232, 8), 'length': length, 'beam': beam,
                  'draught': (b.u(294, 8) or 0) / 10.0 or None, 'dest': b.text(302, 120)})
        mo, d, h, mi = b.u(274, 4), b.u(278, 5), b.u(283, 5), b.u(288, 6)
        if mo and d and h is not None and h < 24 and mi is not None and mi < 60:
            m['eta'] = '%02d-%02d %02d:%02d' % (d, mo, h, mi)       # day-month, the UK way round
    elif t == 24 and n >= 160:
        part = b.u(38, 2)
        if part == 0:
            m.update({'part': 0, 'name': b.text(40, 120)})
        elif part == 1 and n >= 162:
            m.update({'part': 1, 'shiptype': b.u(40, 8), 'callsign': b.text(90, 42)})
            if str(mmsi).startswith('98'):        # auxiliary craft: the mothership's MMSI, not dimensions
                m['mothership'] = b.u(132, 30)
            else:
                m['length'], m['beam'] = dimensions(b, 132)
        m['class_b'] = True
    elif t == 4 and n >= 168:
        lat, lon = position(b, 79, 107)
        m.update({'lat': lat, 'lon': lon, 'base': True})
    elif t == 21 and n >= 272:
        lat, lon = position(b, 164, 192)
        m.update({'aid': b.u(38, 5), 'name': b.text(43, 120), 'lat': lat, 'lon': lon})
        if n >= 272 + 6:
            ext = b.text(272, (n - 272) // 6 * 6)
            if ext:
                m['name'] = (m['name'] + ext).strip()
    elif t == 27 and n >= 96:
        lat, lon = position(b, 44, 62, 18, 17, 600.0)
        sp, cog = b.u(79, 6), b.u(85, 9)
        m.update({'status': b.u(40, 4), 'lat': lat, 'lon': lon, 'sog': None if sp == 63 else float(sp),
                  'cog': None if cog is None or cog >= 511 else float(cog)})
    kind = distress_kind(mmsi)
    if kind:
        m['distress'] = kind
    return m


class Assembler:
    """NMEA lines in, whole messages out (multi-part sentences put back together).

    Partial messages are swept on a timer as well as when a part arrives, and capped at max_parts, so an
    interleaved or damaged stream cannot grow without bound."""

    def __init__(self, timeout_s=PART_TIMEOUT_S, max_parts=MAX_PARTS, clock=time.time):
        self.parts = {}
        self.bad = self.good = 0
        self.timeout_s = timeout_s
        self.max_parts = max_parts
        self.clock = clock

    def prune(self, now=None):
        """Drop partial messages older than the timeout, then the oldest beyond max_parts."""
        now = self.clock() if now is None else now
        for k in [k for k, q in self.parts.items() if now - q['t'] > self.timeout_s]:
            del self.parts[k]
        extra = len(self.parts) - self.max_parts
        if extra > 0:
            for k in sorted(self.parts, key=lambda k: self.parts[k]['t'])[:extra]:
                del self.parts[k]

    def line(self, line, now=None):
        now = self.clock() if now is None else now
        body = nmea_ok(line)
        if body is None:
            if line.strip():
                self.bad += 1
            return None
        f = body.split(',')
        if len(f) < 7 or f[0][2:5] not in ('VDM', 'VDO'):     # VDO: a transponder's own reports
            return None
        try:
            count, num, fill = int(f[1]), int(f[2]), int(f[6] or 0)
        except ValueError:
            self.bad += 1
            return None
        seq, ch, payload = f[3], f[4], f[5]
        if count == 1:
            return self.done(payload, fill, ch)
        if not 1 <= num <= count <= 9:
            self.bad += 1
            return None
        key = (seq, ch)
        p = self.parts.get(key)
        if p is None or now - p['t'] > self.timeout_s or p['n'] != count:
            p = self.parts[key] = {'t': now, 'n': count, 'got': {}}
        p['got'][num] = (payload, fill)
        if all(k in p['got'] for k in range(1, p['n'] + 1)):
            del self.parts[key]
            return self.done(''.join(p['got'][k][0] for k in range(1, p['n'] + 1)), p['got'][p['n']][1], ch)
        self.prune(now)
        return None

    def done(self, payload, fill, ch):
        try:
            v, n = unarmor(payload, fill)
            m = decode(v, n)
        except ValueError:
            self.bad += 1
            return None
        if m is None:
            self.bad += 1
            return None
        self.good += 1
        m['ch'] = ch
        return m


# ------------------------------------------------------------------------------------------ to the map layer
DETAIL_KEYS = ('mmsi', 'type', 'status', 'turn', 'callsign', 'shiptype', 'length', 'beam', 'draught', 'dest',
               'eta', 'imo', 'class_b', 'base', 'aid', 'ch', 'mothership', 'distress', 'aircraft')


def to_track(m):
    """A decoded message as (key, fields, details) for TrackStore.update()."""
    if m.get('base'):
        kind, text = 'base station', 'base station'
    elif m.get('aid') is not None:
        kind, text = 'aid', AID_TYPE.get(m['aid'], 'aid to navigation')
    elif m.get('aircraft'):
        kind, text = 'aircraft', 'SAR aircraft'
    elif m.get('distress'):
        kind, text = 'distress', m['distress']
    else:
        kind = 'vessel'
        text = ship_kind(m.get('shiptype'))[1] if m.get('shiptype') is not None else None
    fields = {'source': 'ais', 'kind': kind, 'label': m.get('name') or None, 'lat': m.get('lat'),
              'lon': m.get('lon'), 'course': m.get('cog'), 'speed_kn': m.get('sog'), 'heading': m.get('hdg'),
              'altitude_m': m.get('altitude_m')}
    details = {k: m.get(k) for k in DETAIL_KEYS}
    if m.get('shiptype') is not None:
        details['group'], details['type_text'] = ship_kind(m['shiptype'])
    if text:
        details['type_text'] = text
    st = m.get('status')
    if st is not None and st < 16 and NAV_STATUS[st]:
        details['status_text'] = NAV_STATUS[st]
    return 'ais:%d' % m['mmsi'], fields, details


class AisFeed:
    """NMEA lines in, TrackStore updates out. Counts messages by type; sweeps the assembler on a timer."""

    def __init__(self, store, clock=time.time, prune_every_s=PRUNE_EVERY_S):
        self.store = store
        self.clock = clock
        self.assembler = Assembler(clock=clock)
        self.prune_every_s = prune_every_s
        self.last_prune = None
        self.messages = 0
        self.types = collections.Counter()
        self.lock = threading.Lock()

    def tick(self, now=None):
        """Call from a GUI timer: sweeps stale parts and ages the store's things out."""
        now = self.clock() if now is None else now
        with self.lock:
            self.assembler.prune(now)
            self.last_prune = now
        return self.store.age_out(now)

    def add_line(self, line, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            m = self.assembler.line(line, now)
            if self.last_prune is None or now - self.last_prune >= self.prune_every_s:
                self.assembler.prune(now)
                self.last_prune = now
            if m is None:
                return None
            self.messages += 1
            self.types[m['type']] += 1
        key, fields, details = to_track(m)
        self.store.update(key, fields, details, now=now)
        return m

    def stats(self):
        with self.lock:
            return {'messages': self.messages, 'bad': self.assembler.bad, 'partial': len(self.assembler.parts),
                    'types': dict(self.types)}


def replay_lines(path, speed=None, sleep=time.sleep):
    """Lines from a recorded NMEA file. A line may start with a time in seconds and a tab (as Spectral's
    traffic.txt does), and lines starting # are skipped; with speed set, the lines are paced to that time divided by speed."""
    t0 = w0 = None
    with open(path, encoding='ascii', errors='replace') as f:
        for raw in f:
            raw = raw.rstrip('\n')
            if raw.startswith('#'):
                continue                  # a comment line, such as the fixture's attribution
            stamp, tab, line = raw.partition('\t')
            if not tab:
                stamp, line = '', raw
            if stamp and speed:
                try:
                    t = float(stamp)
                except ValueError:
                    t = None
                if t is not None:
                    if t0 is None:
                        t0, w0 = t, time.monotonic()
                    wait = w0 + (t - t0) / speed - time.monotonic()
                    if wait > 0:
                        sleep(wait)
            yield line


# ------------------------------------------------------------------------------------------------ the runner
def ais_catcher_command(device=0, ppm=0, gain_db=None):
    """AIS-catcher argv: NMEA on stdout (-o 1), no -X/-N/-S/-u so nothing is shared or served."""
    argv = ['AIS-catcher', '-d:%d' % int(device), '-o', '1']
    if ppm:
        argv += ['-p', str(int(ppm))]
    if gain_db is not None:
        argv += ['-gr', 'TUNER', '%.1f' % float(gain_db)]
    return argv


class SdrRunner:
    """Owns the dongle the way sensors433.Rtl433Runner does: the conflict check and the shared per device lock,
    then a pipeline of one or more programs whose last stdout is read line by line into on_line."""

    program = 'program'
    install_hint = ''

    def __init__(self, on_line, popen=subprocess.Popen, run=subprocess.run):
        self.on_line = on_line
        self.popen = popen
        self.run = run
        self._lifecycle = threading.RLock()
        self.procs = []
        self.lock_fd = None
        self.status = 'Stopped'
        self.error_kind = None
        self._stderr_tail = collections.deque(maxlen=20)

    def running(self):
        return bool(self.procs) and self.procs[-1].poll() is None

    def _conflicts(self):
        from . import sensors433
        try:
            out = self.run(['ps', '-eo', 'comm='], capture_output=True, text=True, timeout=1).stdout
        except Exception:
            return []
        found = sensors433.detect_conflicts(out)
        for name in (out or '').splitlines():       # other SDR decoders too, as Spectral's busy check does
            name = name.strip()
            if name in ('AIS-catcher', 'direwolf', 'rtl_433', 'satdump') and name not in found:
                found.append(name)
        return found

    def _take_lock(self):
        import fcntl
        from . import sensors433
        try:
            fd = os.open(sensors433._lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return False          # cannot open the lock file: refuse rather than assume the dongle is free
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return False          # held by another screen, or the lock call failed: refuse either way
        self.lock_fd = fd
        return True

    @staticmethod
    def _close_lock(fd):
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _drop_lock(self):
        with self._lifecycle:
            fd, self.lock_fd = self.lock_fd, None
        self._close_lock(fd)

    def commands(self):
        raise NotImplementedError

    def listening_text(self):
        return 'Listening'

    def start(self):
        with self._lifecycle:
            return self._start()

    def _start(self):
        if self.running():
            return True, self.status
        conflicts = self._conflicts()
        if conflicts:
            self.status = 'Busy: %s has the dongle' % ', '.join(conflicts[:3])
            return False, self.status
        if not self._take_lock():
            self.status = 'Busy: another screen has the dongle'
            return False, self.status
        stdin = None
        try:
            for argv in self.commands():
                proc = self.popen(dongles.with_device(argv), stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, errors='replace', bufsize=1)
                if stdin is not None:
                    stdin.close()         # the next program owns the pipe now
                stdin = proc.stdout
                self.procs.append(proc)
        except FileNotFoundError:
            self.stop()
            self.status = '%s not found (%s)' % (self.program, self.install_hint)
            return False, self.status
        except OSError as exc:
            self.stop()
            self.status = 'Could not start %s: %s' % (self.program, exc)
            return False, self.status
        self.status = self.listening_text()
        self.error_kind = None
        for proc in self.procs:
            threading.Thread(target=self._read_stderr, args=(proc,), daemon=True).start()
        threading.Thread(target=self._read, args=(self.procs[-1],), daemon=True).start()
        return True, self.status

    def _read(self, proc):
        try:
            for line in proc.stdout:
                self.on_line(line)
        except (OSError, ValueError):
            pass
        code = proc.poll()
        if code is None:
            try:
                code = proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                return
        self._teardown(proc, code)

    def _teardown(self, owner=None, code=None):
        """Claim the pipeline and its descriptor together. A concurrent stop must
        not close the same fd twice or release it while upstream children exit."""
        with self._lifecycle:
            if owner is not None:
                if not self.procs or self.procs[-1] is not owner:
                    return  # a late reader must leave the replacement alone
                if code not in (0, None, -15):
                    from . import sdr
                    kind, message = sdr.classify_rtl_error('\n'.join(self._stderr_tail), sdr.dvb_driver_loaded())
                    self.error_kind = kind
                    self.status = message or '%s exited (code %s)' % (self.program, code)
            procs, self.procs = self.procs, []
            fd, self.lock_fd = self.lock_fd, None
        if procs:
            from . import sdr
            for proc in reversed(procs):
                sdr.terminate_process(proc)
        self._close_lock(fd)

    def _read_stderr(self, proc):
        try:
            for line in proc.stderr:
                self._stderr_tail.append(line.rstrip())
        except (OSError, ValueError, AttributeError):
            pass

    def stop(self):
        with self._lifecycle:
            self._teardown()
            self.status = 'Stopped'


class AisRunner(SdrRunner):
    """Runs AIS-catcher and feeds an AisFeed. start() returns (ok, message)."""

    program = 'AIS-catcher'
    install_hint = 'choose Decoders > AIS > Set up'

    def __init__(self, feed, device=0, **kw):
        super().__init__(feed.add_line, **kw)
        self.device = device

    def commands(self):
        from . import sdr
        mode, db = sdr.load_rf_gain()
        argv = ais_catcher_command(self.device, ppm=sdr.load_ppm(), gain_db=None if mode == 'auto' else db)
        if not shutil.which(self.program):
            from . import ais_setup
            binary = ais_setup.local_binary()
            if not binary:
                raise FileNotFoundError(self.program)
            argv[0] = binary
        return [argv]

    def listening_text(self):
        return 'Listening on 161.975 and 162.025 MHz'


def new_store(**kw):
    """A TrackStore for AIS and APRS to share."""
    return maplayer.TrackStore(**kw)


# ----------------------------------------------------------------- made-up traffic, for the tests (from Spectral)
def armor(bits):
    """A bit string ('0'/'1') as the 6-bit payload and its fill bits."""
    fill = (-len(bits)) % 6
    bits += '0' * fill
    out = []
    for k in range(0, len(bits), 6):
        c = int(bits[k:k + 6], 2)
        out.append(chr(c + 48 if c < 40 else c + 56))
    return ''.join(out), fill


def _u(x, w):
    return format(x & ((1 << w) - 1), '0%db' % w)


def _t(s, w):
    out = ''
    for ch in (s.upper() + '@' * (w // 6))[:w // 6]:
        c = ord(ch)
        c = c - 64 if 64 <= c < 96 else c if 32 <= c < 64 else 32
        out += _u(c, 6)
    return out


def encode(m):
    """A message dict (as decode() gives) as payload bits, for the types the tests make: 1, 4, 5, 18, 21, 24."""
    t, mmsi = m['type'], m['mmsi']
    lat = int(round((91 if m.get('lat') is None else m['lat']) * 600000))
    lon = int(round((181 if m.get('lon') is None else m['lon']) * 600000))
    sog = 1023 if m.get('sog') is None else int(round(m['sog'] * 10))
    cog = 3600 if m.get('cog') is None else int(round(m['cog'] * 10))
    hdg = 511 if m.get('hdg') is None else int(m['hdg'])
    head = _u(t, 6) + _u(0, 2) + _u(mmsi, 30)
    if t in (1, 2, 3):
        b = head + _u(m.get('status', 0), 4) + _u(-128 if m.get('turn') is None else m['turn'], 8) + _u(sog, 10) + '0' + \
            _u(lon, 28) + _u(lat, 27) + _u(cog, 12) + _u(hdg, 9) + _u(30, 6) + '00' + '000' + '0' + _u(0, 19)
    elif t == 18:
        b = head + _u(0, 8) + _u(sog, 10) + '0' + _u(lon, 28) + _u(lat, 27) + _u(cog, 12) + _u(hdg, 9) + _u(30, 6) + \
            _u(0, 2) + '1' + '0' + '1' + '1' + '1' + '0' + '0' + _u(0, 20)
    elif t == 5:
        L, B = m.get('length', 0), m.get('beam', 0)
        eta = m.get('eta_parts', (0, 0, 24, 60))
        b = head + _u(0, 2) + _u(m.get('imo') or 0, 30) + _t(m.get('callsign', ''), 42) + _t(m.get('name', ''), 120) + \
            _u(m.get('shiptype', 0), 8) + _u(L // 2, 9) + _u(L - L // 2, 9) + _u(B // 2, 6) + _u(B - B // 2, 6) + _u(1, 4) + \
            _u(eta[0], 4) + _u(eta[1], 5) + _u(eta[2], 5) + _u(eta[3], 6) + _u(int(round((m.get('draught') or 0) * 10)), 8) + \
            _t(m.get('dest', ''), 120) + '0' + '0'
    elif t == 24:
        if m.get('part', 0) == 0:
            b = head + _u(0, 2) + _t(m.get('name', ''), 120) + _u(0, 8)
        else:
            L, B = m.get('length', 0), m.get('beam', 0)
            b = head + _u(1, 2) + _u(m.get('shiptype', 0), 8) + _t('ABC', 18) + _u(0, 4) + _u(0, 20) + _t(m.get('callsign', ''), 42) + \
                _u(L // 2, 9) + _u(L - L // 2, 9) + _u(B // 2, 6) + _u(B - B // 2, 6) + _u(0, 6)
    elif t == 4:
        b = head + _u(2026, 14) + _u(11, 4) + _u(17, 5) + _u(10, 5) + _u(0, 6) + _u(0, 6) + '1' + _u(lon, 28) + _u(lat, 27) + \
            _u(7, 4) + _u(0, 10) + '0' + _u(0, 19)
    elif t == 21:
        b = head + _u(m.get('aid', 20), 5) + _t(m.get('name', ''), 120) + '1' + _u(lon, 28) + _u(lat, 27) + _u(0, 9) + \
            _u(0, 9) + _u(0, 6) + _u(0, 6) + _u(7, 4) + _u(60, 6) + '0' + _u(0, 8) + '0' + '0' + '0' + '0'
    else:
        raise ValueError('type %d is not made here' % t)
    return b


def sentences(m, ch='A', seq=0):
    """A message as !AIVDM lines (two for a type 5)."""
    payload, fill = armor(encode(m))
    chunks = [payload[k:k + 60] for k in range(0, len(payload), 60)] or ['']
    out = []
    for k, c in enumerate(chunks, 1):
        body = 'AIVDM,%d,%d,%s,%s,%s,%d' % (len(chunks), k, (str(seq % 10) if len(chunks) > 1 else ''), ch, c,
                                            fill if k == len(chunks) else 0)
        out.append('!%s*%s' % (body, checksum(body)))
    return out
