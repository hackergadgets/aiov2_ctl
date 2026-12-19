# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# SPDX-License-Identifier: MIT
"""police: the Police screen's receiver - P25 trunked systems and one DMR channel near the kit.

Ported from Spectral's share/radio_hub.py (the PsNear, P25 and Dv classes around its police section). It
reads the nearby-site list from psdb.Near (GPS plus the FCC public licence database), works out the kit's
own position, measures which of a site's frequencies are on the air, and shapes the tune request that puts
OP25 on a site's control channels or parks it on one DMR channel. The call tracker reads OP25's own web
interface once a second and keeps a short list of calls and a clear-or-encrypted tally per talkgroup.

RECEIVE ONLY. There is no transmit path in this module, so it does not route through txguard: nothing here
can key a radio. OP25 and rtl_power only listen. The operator is responsible for lawful use: in some places
monitoring these systems is restricted, and this kit is a listener, not a scanner sold for interception.

The one safety gate carried over from Spectral UNCHANGED, and it must stay this way:

  * Encrypted calls are SKIPPED and LABELLED, never decoded. On P25 the control channel grants a voice
    call and names its talkgroup; when OP25 reports the grant as encrypted, the call is tallied under
    'enc' and its audio is not played. A call that was counted as clear and only a moment later proves
    encrypted (the flag can arrive just after the grant) is moved from clear to enc, so a clear count is
    never inflated by an encrypted call. On DMR the gate inside OP25 (ops_agent/dmrgate.py, built
    alongside this) decides per timeslot whether a burst is clear, encrypted or non-standard; this module
    only reads that verdict, and an 'encrypted' slot is shown and skipped. Nothing here attempts to break,
    key or recover any cipher, and no radio unit IDs are ever kept.

The colour-code / privacy classifier lives in ops_agent/dmrgate.py and is imported defensively: when it is
absent the Dv reader falls back to the gate's own state field, so the Police screen still works and the
tests run without it.

House style: the parsing and shaping are pure (position(), P25Calls.ingest(), Dv.read(), the OP25 and
rtl_power argv builders), split from the IO (urllib to OP25, subprocess to rtl_power), so the whole module
is tested with fabricated messages and a fixture gate file, no dongle and no network.
"""
import json
import os
import subprocess
import threading
import time
import urllib.request

from ops_agent import psdb

# the colour-code / privacy classifier, built in parallel; optional at import so the screen and tests work without it
try:
    from ops_agent import dmrgate as _dmrgate
except ImportError:                                  # pragma: no cover - exercised by its absence
    _dmrgate = None

MAX_CALLS = 40
MAX_GROUPS = 60                                      # talkgroups kept in the clear-or-encrypted tally
ON_AIR_DB = 8.0                                      # a frequency this far over its noise floor counts as on the air

LASTFIX = os.path.expanduser('~/.local/state/ops-agent/police-last-fix.json')   # the GPS's last fix (0.01 deg), kit only

ENCRYPTED_NOTE = ('Encrypted calls are skipped and labelled, never decoded. This kit cannot break, key or '
                  'recover any cipher, and keeps no radio unit IDs. The operator is responsible for lawful use.')
NXDN_NOTE = 'NXDN channels are listed so the screen is honest about what is on the air here; this kit has no NXDN decoder.'


# ---------------------------------------------------------------------------
# position: the kit's own fix, with a short-lived last-fix fallback  (pure + a tiny save)
# ---------------------------------------------------------------------------

def position(gps, last, now=None):
    """Resolve a position from a GPS dict and a stored last fix.

    gps: {'mode': 2|3, 'lat': .., 'lon': ..} or None. last: (lat, lon, t) or None.
    Returns (lat, lon, src, age_seconds) where src is 'gps' or 'last', or None when there is no fix at all.
    """
    now = time.time() if now is None else now
    if gps and (gps.get('mode') or 0) >= 2 and gps.get('lat') is not None and gps.get('lon') is not None:
        return gps['lat'], gps['lon'], 'gps', 0.0
    if last:
        return last[0], last[1], 'last', now - last[2]
    return None


def load_last_fix(path=LASTFIX):
    try:
        j = json.load(open(path))
        return float(j['lat']), float(j['lon']), float(j['t'])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_last_fix(lat, lon, path=LASTFIX, now=None):
    """Write the last fix atomically (0.01 deg, about 1 km: enough for the lists). Kit only, never leaves it."""
    now = time.time() if now is None else now
    lat, lon = round(lat, 2), round(lon, 2)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + '.tmp', 'w') as f:
            json.dump({'lat': lat, 'lon': lon, 't': round(now)}, f)
        os.replace(path + '.tmp', path)
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# rtl_power on-air check and OP25 tune requests  (argv builders are pure; running them is IO)
# ---------------------------------------------------------------------------

def power_spans(freqs, group_mhz=10.0, step_mhz=2.0):
    """Group frequencies into spans narrow enough for one rtl_power sweep each."""
    fs = sorted({round(float(f), 5) for f in freqs})
    if not fs:
        return []
    spans, cur = [], [fs[0]]
    for f in fs[1:]:
        if f - cur[0] > group_mhz or f - cur[-1] > step_mhz:
            spans.append(cur)
            cur = [f]
        else:
            cur.append(f)
    spans.append(cur)
    return spans


def rtl_power_argv(span, out_csv, gain='49.6'):
    """argv for one rtl_power sweep over a span's frequencies (edges padded, a minimum width enforced)."""
    lo, hi = span[0] - 0.15, span[-1] + 0.15
    if hi - lo < 1.2:
        c = (lo + hi) / 2
        lo, hi = c - 0.6, c + 0.6
    return ['rtl_power', '-f', '%.4fM:%.4fM:6.25k' % (lo, hi), '-g', gain, '-i', '1', '-1', '-c', '0.25', out_csv]


def parse_power_csv(text, freqs):
    """Read an rtl_power CSV and return {MHz: dB over the sweep's median} for each wanted frequency found."""
    import statistics
    rows = []
    for line in text.splitlines():
        p = [x.strip() for x in line.split(',')]
        try:
            rows.append((float(p[2]), float(p[3]), float(p[4]), [float(v) for v in p[6:] if v not in ('', 'nan')]))
        except (ValueError, IndexError):
            continue
    levels = {}
    for f in sorted({round(float(x), 5) for x in freqs}):
        hz = f * 1e6
        for h_lo, h_hi, step, vals in rows:
            if h_lo <= hz < h_hi and vals:
                i = int((hz - h_lo) / step)
                lvl = max(vals[max(0, i - 1):i + 2] or [min(vals)])
                levels[f] = round(lvl - statistics.median(vals), 1)
                break
    return levels


def op25_cc_args(freqs, modulation='cqpsk', max_cc=16):
    """The control-channel list to hand OP25 for a P25 site: the strongest first when ordered, capped.

    Returns (comma-separated MHz string, modulation). OP25 follows the trunking control channel and the
    voice grants it carries; it never transmits.
    """
    fs = [round(float(f), 5) for f in freqs][:max_cc]
    return ','.join('%.5f' % f for f in fs), modulation


def run_check(freqs, run=subprocess.run, scratch='/tmp', gain='49.6'):
    """Measure which of these frequencies are on the air. Pure shaping; `run` is injected so tests mock it.

    Returns {MHz: dB over noise floor}. Raises RuntimeError if the SDR does not answer.
    """
    levels = {}
    for n, span in enumerate(power_spans(freqs)):
        out = os.path.join(scratch, 'ps-check-%d.csv' % n)
        try:
            os.unlink(out)
        except OSError:
            pass
        r = run(rtl_power_argv(span, out), timeout=45)
        if r is None or getattr(r, 'returncode', 1) != 0 or not os.path.exists(out):
            msg = ((getattr(r, 'stderr', '') if r else '') or 'timed out').strip()[-80:]
            raise RuntimeError('the SDR did not answer (rtl_power): %s' % msg)
        with open(out, errors='replace') as f:
            levels.update(parse_power_csv(f.read(), span))
    return levels


# ---------------------------------------------------------------------------
# the Police screen's lists and tune helpers
# ---------------------------------------------------------------------------

class Police:
    """Nearby P25 sites, analog channels and DMR/NXDN channels from the kit's position, and the on-air check."""

    def __init__(self, near=None, scratch='/tmp', run=subprocess.run, lastfix=LASTFIX):
        self.near = near
        if self.near is None:
            n = psdb.Near()
            self.near = n if n.available() else None
        self.scratch, self.run, self.lastfix = scratch, run, lastfix
        self.lock = threading.Lock()
        self.opts = {'analog_mi': 25.0, 'p25_mi': 50.0, 'scope': 'core'}
        self.cache, self.index, self.chans, self.digital = None, {}, [], []
        self.levels = {}
        self.last = load_last_fix(lastfix)

    def position(self, gps, now=None):
        pos = position(gps, self.last, now)
        if pos and pos[2] == 'gps':
            lat, lon = round(pos[0], 2), round(pos[1], 2)
            if not (self.last and (lat, lon) == self.last[:2] and (now or time.time()) - self.last[2] < 3600):
                self.last = (lat, lon, now or time.time())
                save_last_fix(lat, lon, self.lastfix, now)
        return pos

    def snapshot(self, kit=None, now=None):
        if self.near is None:
            return {'installed': False}
        kit = kit or {}
        gps, rails = kit.get('gps'), kit.get('rails') or {}
        pos = self.position(gps, now)
        base = {'installed': True, 'opts': dict(self.opts), 'gps_on': bool(rails.get('GPS')),
                'fix': (gps or {}).get('mode') or 0, 'sats': (gps or {}).get('sats'),
                'p25': [], 'analog': [], 'digital': [], 'hidden': 0, 'hidden_digital': 0, 'source': '', 'place': ''}
        if pos is None:
            base.update(nopos=True, src='none', age=0)
            return base
        lat, lon, src, age = pos
        key = (round(lat, 2), round(lon, 2), self.opts['analog_mi'], self.opts['p25_mi'], self.opts['scope'])
        with self.lock:
            if not self.cache or self.cache[0] != key:
                r = self.near.query(lat, lon, **self.opts)
                r['place'] = self.near.place(lat, lon)
                self.cache = (key, r)
                self.index = {c['key']: c for c in r['p25']}
                self.chans = r['analog']
                self.digital = r.get('digital') or []
            r, lv = self.cache[1], dict(self.levels)
        p25 = [{'key': c['key'], 'mi': c['mi'], 'name': c['name'], 'city': c['city'], 'towers': c['towers'],
                'n': len(c['freqs']), 'kind': c['kind'],
                'heard': max((lv.get(f, -99.0) for f in c['freqs']), default=None) if any(f in lv for f in c['freqs']) else None}
               for c in r['p25']]
        analog = [{k: c[k] for k in ('mhz', 'mi', 'name', 'city', 'cat', 'nat', 'others')} for c in r['analog']]
        digital = [{k: c[k] for k in ('mhz', 'mi', 'name', 'city', 'cat', 'modes', 'analog', 'trunked', 'others')}
                   for c in r.get('digital') or []]
        base.update(src=src, age=round(age), place=r.get('place') or '', p25=p25, analog=analog, digital=digital,
                    hidden=r.get('hidden', 0), hidden_digital=r.get('hidden_digital', 0), source=r.get('source', ''))
        return base

    def site(self, key):
        """A P25 row's frequencies (the strongest first when measured) and its name."""
        with self.lock:
            c = self.index.get(key)
            if not c:
                return None, None
            lv = self.levels
            fs = sorted(c['freqs'], key=lambda f: -lv.get(f, -99.0)) if any(f in lv for f in c['freqs']) else list(c['freqs'])
            return fs, c['name']

    def dv_row(self, i):
        """Row i of the digital list, if this kit can listen to it: (MHz, name), or (None, why not)."""
        with self.lock:
            rows = list(self.digital)
        if not 0 <= i < len(rows):
            return None, 'that channel is no longer in the list'
        c = rows[i]
        if 'dmr' not in c['modes']:
            return None, 'that licence says NXDN, which this kit has no decoder for'
        return c['mhz'], c['name']

    def check(self, freqs):
        """Measure which of these frequencies are on the air and fold the result into the stored levels."""
        levels = run_check(freqs, run=self.run, scratch=self.scratch)
        with self.lock:
            self.levels.update(levels)
        on = sum(1 for v in levels.values() if v >= ON_AIR_DB)
        return {'on': on, 'of': len(levels), 'levels': levels}


# ---------------------------------------------------------------------------
# P25 calls from OP25's own web interface  (ingest is pure; ask/poll are IO)
# ---------------------------------------------------------------------------

class P25Calls:
    """Reads OP25 once a second while it runs and keeps a short list of calls. Never keeps radio unit IDs.

    Encrypted calls are counted under 'enc' and never played. A call first seen as clear and then reported
    encrypted is moved from the clear tally to the enc tally, so an encrypted call never counts as clear.
    """

    def __init__(self, port=8080):
        self.url = 'http://127.0.0.1:%d/' % int(port)
        self.cur, self.calls, self.err, self.last, self.chan = None, [], None, 0.0, None
        self.groups = {}
        self.heard = 0.0
        self.lock = threading.Lock()

    def ask(self, cmds):
        req = urllib.request.Request(self.url, data=json.dumps(cmds).encode(), method='POST',
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=2) as r:
            return json.loads(r.read().decode('utf-8', 'replace') or '[]')

    def poll(self, now=None):
        now = time.time() if now is None else now
        if now - self.last < 0.9:
            return
        self.last = now
        try:
            msgs = self.ask([{'command': 'update', 'arg1': 0, 'arg2': int(self.chan or 0)}])
            self.err, self.heard = None, now
        except Exception as exc:
            self.err = 'OP25 does not answer (%s)' % str(exc)[:80]
            return
        self.ingest(msgs, now)

    def ingest(self, msgs, now):
        """Fold OP25 channel_update messages into the call list and the clear/encrypted tally. Pure."""
        for m in msgs if isinstance(msgs, list) else []:
            if not isinstance(m, dict) or m.get('json_type') != 'channel_update':
                continue
            chans = m.get('channels') or []
            if not chans:
                continue
            c = m.get(str(chans[0])) or {}
            self.chan = c.get('msgqid', chans[0])         # OP25 wants the channel's message queue id back
            tgid = c.get('tgid')
            with self.lock:
                last = self.calls[-1] if self.calls else None
                if tgid:
                    cur = {'tgid': tgid, 'tag': c.get('tag') or '', 'enc': bool(c.get('encrypted')),
                           'emergency': bool(c.get('emergency')), 'hold': c.get('hold_tgid') or 0,
                           'freq': c.get('freq'), 'system': c.get('system') or ''}
                    if not last or last['tgid'] != tgid or last.get('end'):
                        if last and not last.get('end'):
                            last['end'] = now
                        self.calls.append({'t0': now, 'tgid': tgid, 'tag': cur['tag'], 'enc': cur['enc']})
                        del self.calls[:-MAX_CALLS]
                        g = self.groups.setdefault(tgid, {'tgid': tgid, 'tag': '', 'clear': 0, 'enc': 0, 'last': now})
                        g['enc' if cur['enc'] else 'clear'] += 1
                        g['tag'], g['last'] = cur['tag'] or g['tag'], now
                        if len(self.groups) > MAX_GROUPS:         # the ones not heard for longest go first
                            for k in sorted(self.groups, key=lambda k: self.groups[k]['last'])[:len(self.groups) - MAX_GROUPS]:
                                del self.groups[k]
                    elif cur['enc'] and not last.get('enc'):
                        # the same call, now known encrypted (the flag can arrive a moment after the grant):
                        # it was never a clear call, so it is not counted as one
                        last['enc'] = True
                        g = self.groups.get(tgid)
                        if g and g['clear'] > 0:
                            g['clear'] -= 1
                            g['enc'] += 1
                    self.cur = cur
                else:
                    if last and not last.get('end'):
                        last['end'] = now
                    self.cur = {'tgid': None, 'hold': c.get('hold_tgid') or 0, 'system': c.get('system') or '', 'freq': c.get('freq')}

    def command(self, what):
        if self.chan is None:
            return 'OP25 is not following a system yet'
        cur = self.cur or {}
        if what == 'hold':
            arg = cur.get('tgid') or 0
            if not arg:
                return 'nothing to hold: no call right now'
        elif what in ('release', 'skip'):
            arg = 0
        else:
            return 'unknown'
        try:
            self.ask([{'command': 'hold' if what in ('hold', 'release') else 'skip', 'arg1': int(arg), 'arg2': int(self.chan)}])
        except Exception as exc:
            return 'OP25 did not take it (%s)' % str(exc)[:60]
        return {'hold': 'holding talkgroup %s' % arg, 'release': 'hold released', 'skip': 'call skipped'}[what]

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            calls = [dict(c, dur=max(0, round((c.get('end') or self.heard or now) - c['t0'])))
                     for c in self.calls[-MAX_CALLS:]][::-1]
            groups = sorted((dict(g, last=round(g['last'])) for g in self.groups.values()), key=lambda g: -g['last'])
            return {'err': self.err, 'cur': self.cur, 'calls': calls, 'groups': groups}

    def reset(self):
        with self.lock:
            self.cur, self.calls, self.err, self.chan, self.groups = None, [], None, None, {}


# ---------------------------------------------------------------------------
# one DMR channel: what the gate inside OP25 says  (read-only, field-by-field)
# ---------------------------------------------------------------------------

class Dv:
    """Reads the small file the DMR gate (ops_agent/dmrgate.py inside OP25) writes, for the screen.

    The gate decides which timeslot may be heard and writes what it knows; this only reads that, and writes
    the one-character file that asks for 'slot 1 only', 'slot 2 only' or either. The file is not trusted
    further than that: every field is checked, and a stale one is said to be stale. An encrypted slot is
    shown and skipped; nothing here decodes it.
    """
    STATES = ('idle', 'clear', 'encrypted', 'not-standard', 'waiting')

    def __init__(self, scratch):
        self.state = os.path.join(scratch, 'dv.json')
        self.wantf = os.path.join(scratch, 'dv.want')

    def want(self, n):
        """Ask for timeslot 1 or 2 only, or either (0). Can narrow what the gate allows, never widen it."""
        if type(n) is not int or n not in (0, 1, 2):
            return False
        try:
            with open(self.wantf + '.tmp', 'w') as f:
                f.write(str(n))
            os.replace(self.wantf + '.tmp', self.wantf)
        except OSError:
            return False
        return True

    @staticmethod
    def _int(v, lo, hi):
        return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None

    @classmethod
    def classify_slot(cls, slot):
        """Clear / encrypted / non-standard verdict for a DMR slot.

        Prefers the colour-code / privacy classifier in ops_agent/dmrgate.py when it is installed; otherwise
        falls back to the gate's own 'state' field. Either way an encrypted slot is only ever labelled, never
        decoded.
        """
        if _dmrgate is not None:
            try:
                v = _dmrgate.classify_slot(slot)
                if v in cls.STATES:
                    return v
            except Exception:                        # pragma: no cover - the classifier is optional
                pass
        st = slot.get('state') if isinstance(slot, dict) else None
        return st if st in cls.STATES else 'waiting'

    def read(self, text, now):
        """Parse the gate file's text into a validated snapshot. Pure, so it is tested with a fixture string."""
        try:
            j = json.loads(text)
            rx = j['rx'][0]
            t = float(j['t'])
        except (ValueError, KeyError, IndexError, TypeError):
            return {'ok': False, 'err': 'the DMR gate has not said anything yet', 'slots': [], 'calls': [], 'groups': []}
        age = now - t
        out = {'ok': age < 4.0 and not j.get('dead'), 'age': round(age, 1), 'sync': rx.get('sync') is True,
               'cc': self._int(rx.get('cc'), 0, 15), 'may': self._int(rx.get('mask'), 0, 3) or 0,
               'voiced': self._int(rx.get('sent'), 0, 2) or 0, 'want': self._int(rx.get('want'), 0, 2) or 0,
               'errors': self._int(j.get('errors'), 0, 10 ** 9) or 0, 'err': str(j.get('error') or '')[:200],
               'p25': j.get('p25') is True, 'slots': [], 'calls': [], 'groups': []}
        if j.get('dead'):
            out['err'] = out['err'] or 'the gate could not set the slot mask, so OP25 was stopped'
        elif age >= 4.0:
            out['err'] = 'the DMR gate stopped answering %d s ago' % round(age)
        for sl in (rx.get('slots') or [])[:2]:
            if not isinstance(sl, dict) or self._int(sl.get('slot'), 1, 2) is None:
                continue
            state = self.classify_slot(sl)
            if state not in self.STATES:
                continue
            out['slots'].append({'slot': self._int(sl.get('slot'), 1, 2), 'state': state,
                                 'tg': None if sl.get('kind') == 'unit' else self._int(sl.get('tg'), 0, 0xFFFFFF),
                                 'kind': 'unit' if sl.get('kind') == 'unit' else 'group' if sl.get('kind') == 'group' else '',
                                 'emergency': sl.get('emergency') is True, 'why': str(sl.get('why') or '')[:200],
                                 'alg': self._int(sl.get('alg'), 0, 255), 'key': self._int(sl.get('key'), 0, 255),
                                 'secs': self._int(sl.get('secs'), 0, 10 ** 7) or 0})
        for c in (rx.get('calls') or [])[:MAX_CALLS]:
            if not isinstance(c, dict) or c.get('what') not in ('clear', 'enc', 'other'):
                continue
            unit = c.get('kind') == 'unit'           # a unit-to-unit call has no address: the gate reads none
            tg = None if unit else self._int(c.get('tg'), 0, 0xFFFFFF)
            if (tg is None and not unit) or not isinstance(c.get('t0'), (int, float)):
                continue
            out['calls'].append({'t0': float(c['t0']), 'slot': self._int(c.get('slot'), 1, 2), 'tg': tg,
                                 'kind': 'unit' if unit else 'group', 'what': c['what'],
                                 'emergency': c.get('emergency') is True, 'live': c.get('live') is True,
                                 'dur': self._int(c.get('dur'), 0, 10 ** 7) or 0})
        for g in (rx.get('groups') or [])[:MAX_GROUPS]:
            if not isinstance(g, dict):
                continue
            tg = self._int(g.get('tg'), 0, 0xFFFFFF)     # no number at all: every unit-to-unit call together
            if tg is None and g.get('tg') is not None:
                continue
            out['groups'].append({'tg': tg, 'clear': self._int(g.get('clear'), 0, 10 ** 6) or 0,
                                  'enc': self._int(g.get('enc'), 0, 10 ** 6) or 0,
                                  'other': self._int(g.get('other'), 0, 10 ** 6) or 0,
                                  'last': self._int(g.get('last'), 0, 10 ** 11) or 0})
        return out

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        try:
            with open(self.state, encoding='utf-8') as f:
                text = f.read()
        except OSError:
            return {'ok': False, 'err': 'the DMR gate has not said anything yet', 'slots': [], 'calls': [], 'groups': []}
        return self.read(text, now)
