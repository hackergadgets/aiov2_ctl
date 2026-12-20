# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""SDR Favourites: list groups and range groups, UK default groups, and bookmark import.

Ported from Spectral's rxlib.py (favourites, groups, SDR++ and Gqrx import, change ops) and adapted:
stored under our PREFERENCES_DIR with the durable atomic writer, his US defaults swapped for UK groups,
plus CHIRP CSV import and import of his own favorites.json. Receive only: these are frequencies to listen
to and scan, nothing here keys a transmitter.

Document shape:
  {"v": 1, "seq": 7, "groups": [
     {"id": "fav", "name": "Favourites", "kind": "list", "items": [{"n": "Calling", "f": 145500000, "m": "nfm"}]},
     {"id": "air", "name": "Airband", "kind": "range", "start": 118000000, "stop": 136975000, "step": 25000,
      "m": "am", "names": {"121500000": "Guard"}}]}
"""
import csv
import fcntl
import io
import json
import logging
import os
import re
import stat
import time
from pathlib import Path

from .persistence import atomic_write_bytes, atomic_write_text, ensure_directory
from .preferences import PREFERENCES_DIR

FAVOURITES_PATH = os.path.join(PREFERENCES_DIR, "favourites.json")

# The two older, now-folded-in stores. Kept only so load() can migrate their contents into this one
# store the first time (non-destructively: the files are read, never deleted). Defined here, rather than
# imported from fmradio/sdr_stations, so this module keeps its place at the bottom of the import graph.
FM_FAVOURITES_PATH = os.path.join(PREFERENCES_DIR, "fm_favourites.json")
STATIONS_PATH = os.path.join(PREFERENCES_DIR, "sdr_stations.json")

# A remembered-station item carries its own mode word; map it to our receive modes for display.
STATION_MODES = {'WFM': 'wfm', 'NFM': 'nfm', 'FM': 'nfm', 'AM': 'am', 'USB': 'usb', 'LSB': 'lsb',
                 'CW': 'cw', 'DSB': 'dsb', 'RAW': 'raw'}
CAP_STATIONS = 200

MODES = ('wfm', 'nfm', 'am', 'usb', 'lsb', 'cw', 'dsb', 'raw')
DEF_BW = {'wfm': 200000, 'nfm': 12500, 'am': 8000, 'usb': 2800, 'lsb': 2800, 'cw': 500, 'dsb': 6000, 'raw': 48000}
BW_LIMITS = {'wfm': (50000, 250000), 'nfm': (3000, 40000), 'am': (1000, 20000), 'usb': (500, 4000),
             'lsb': (500, 4000), 'cw': (50, 2000), 'dsb': (1000, 20000), 'raw': (48000, 48000)}
FMIN, FMAX = 100000, 6000000000
MAX_GROUPS, MAX_ITEMS, MAX_RANGE = 60, 600, 4000
NAME_LEN = 40
MAX_IMPORT_BYTES = 2 * 1024 * 1024
SDRPP_MODES = {0: 'nfm', 1: 'wfm', 2: 'am', 3: 'dsb', 4: 'usb', 5: 'cw', 6: 'lsb', 7: 'raw'}
GQRX_MODES = {'narrow fm': 'nfm', 'wfm (mono)': 'wfm', 'wfm (stereo)': 'wfm', 'wfm (oirt)': 'wfm', 'am': 'am',
              'am-sync': 'am', 'lsb': 'lsb', 'usb': 'usb', 'cw-l': 'cw', 'cw-u': 'cw', 'raw i/q': 'raw'}
CHIRP_MODES = {'fm': 'nfm', 'nfm': 'nfm', 'wfm': 'wfm', 'am': 'am', 'nam': 'am', 'usb': 'usb', 'lsb': 'lsb',
               'cw': 'cw', 'dv': 'nfm', 'dmr': 'nfm', 'dn': 'nfm'}


def guess_mode(mhz):
    """The usual mode on a frequency: broadcast AM and FM, airband and CB in AM (UK CB 27/81 is FM)."""
    mhz = float(mhz)
    if 27.60 <= mhz <= 27.99:
        return 'nfm'                       # UK CB 27/81 is FM
    if 0.52 <= mhz <= 1.71 or 118.0 <= mhz < 137.0 or 26.96 <= mhz <= 27.41:
        return 'am'
    if 87.5 <= mhz <= 108.0:
        return 'wfm'
    if mhz < 30.0:
        return 'usb' if mhz >= 10.0 else 'lsb' if 1.8 <= mhz < 10.0 else 'am'
    return 'nfm'


def clean_name(s):
    return re.sub(r'[\x00-\x1f\x7f]', '', str(s or '')).strip()[:NAME_LEN]


def clean_mode(m, default='nfm'):
    m = str(m or '').lower()
    return m if m in MODES else default


def clean_bw(m, bw):
    try:
        bw = int(round(float(bw)))
    except (TypeError, ValueError, OverflowError):
        return None
    lo, hi = BW_LIMITS[m]
    return max(lo, min(hi, bw))


def clean_f(f):
    try:
        f = int(round(float(f)))
    except (TypeError, ValueError, OverflowError):
        return None
    return f if FMIN <= f <= FMAX else None


def item(n, f, m, bw=None):
    """A clean item, or None."""
    f = clean_f(f)
    if f is None:
        return None
    m = clean_mode(m)
    it = {'n': clean_name(n), 'f': f, 'm': m}
    b = clean_bw(m, bw) if bw is not None else None
    if b is not None and b != DEF_BW[m]:
        it['bw'] = b
    return it


def fmt_mhz(f):
    return ('%.6f' % (f / 1e6)).rstrip('0').rstrip('.') + ' MHz'


# ------------------------------------------------------------------------------------------- typed items
# One store now holds three kinds of saved item, so the three old stores need not each have their own:
#   frequency  {'n', 'f' (Hz), 'm', ['bw']}   something to listen to or scan (SDR and Radio)
#   place      {'n', 'lat', 'lon'}            somewhere on the map (GPS and Map)
#   station    a remembered-station row, kept whole in a 'stations' group (the SDR tab's heard list)
# A list group may mix frequencies and places; stations live in their own group kept verbatim.

def _clean_latlon(v, lo, hi):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, 6) if lo <= x <= hi else None


def is_place(it):
    """True when a saved item is a place (it carries a latitude and a longitude)."""
    return isinstance(it, dict) and 'lat' in it and 'lon' in it


def place(n, lat, lon):
    """A clean place item, or None when the coordinates are not usable."""
    lat = _clean_latlon(lat, -90.0, 90.0)
    lon = _clean_latlon(lon, -180.0, 180.0)
    if lat is None or lon is None:
        return None
    return {'n': clean_name(n), 'lat': lat, 'lon': lon}


def clean_list_item(raw, group_mode=None):
    """A clean list-group item, frequency or place, or None. Places are detected by their coordinates."""
    if not isinstance(raw, dict):
        return None
    if is_place(raw):
        return place(raw.get('n'), raw.get('lat'), raw.get('lon'))
    return item(raw.get('n'), raw.get('f'), raw.get('m') or group_mode, raw.get('bw'))


def clean_stations(rows):
    """Keep remembered-station rows whole (the SDR tab owns their field cleaning); only drop non-dicts,
    rows with no usable frequency and duplicate ids, and cap the count. No data in a good row is lost."""
    out, seen = [], set()
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        try:
            mhz = round(float(r['mhz']), 6)
        except (KeyError, TypeError, ValueError):
            continue
        if mhz <= 0:
            continue
        rid = str(r.get('id') or '')
        if rid and rid in seen:
            continue
        if rid:
            seen.add(rid)
        row = dict(r)
        row['mhz'] = mhz
        out.append(row)
        if len(out) >= CAP_STATIONS:
            break
    return out


def station_to_item(s):
    """A remembered station as a frequency item, so the flat Favourites view can list it like any other."""
    f = clean_f(float(s.get('mhz') or 0) * 1e6)
    return {'n': clean_name(s.get('name')), 'f': f or 0,
            'm': STATION_MODES.get(str(s.get('modulation') or '').upper(), 'nfm')}


# ------------------------------------------------------------------------------------------- UK defaults
def _mhz(x):
    return int(round(x * 1e6))


def uk_defaults():
    """UK groups: PMR446, marine VHF, airband, 2 m and 70 cm, CB 27/81. Receive only."""
    pmr = [item('PMR %d' % (i + 1), _mhz(446.00625 + 0.0125 * i), 'nfm', 6250) for i in range(16)]
    marine = []
    for ch, mhz in ((6, 156.300), (8, 156.400), (10, 156.500), (12, 156.600), (13, 156.650), (14, 156.700),
                    (16, 156.800), (67, 156.375), (72, 156.625), (77, 156.875), (80, 157.025)):
        marine.append(item('Ch %d%s' % (ch, ' (distress)' if ch == 16 else ''), _mhz(mhz), 'nfm'))
    marine += [item('AIS 1', _mhz(161.975), 'nfm', 25000), item('AIS 2', _mhz(162.025), 'nfm', 25000)]
    twom = [item('Calling', _mhz(145.500), 'nfm'), item('APRS', _mhz(144.800), 'nfm'),
            item('SSB calling', _mhz(144.300), 'usb'), item('Raynet', _mhz(145.225), 'nfm')]
    seventy = [item('Calling', _mhz(433.500), 'nfm'), item('SSB calling', _mhz(432.200), 'usb')]
    return [
        {'id': 'fav', 'name': 'Favourites', 'kind': 'list', 'items': []},
        {'id': 'pmr446', 'name': 'PMR446', 'kind': 'list', 'm': 'nfm', 'preset': True, 'items': pmr},
        {'id': 'marine', 'name': 'Marine VHF', 'kind': 'list', 'm': 'nfm', 'preset': True, 'items': marine},
        {'id': 'air', 'name': 'Airband', 'kind': 'range', 'start': _mhz(118.0), 'stop': _mhz(136.975),
         'step': 25000, 'm': 'am', 'preset': True, 'names': {str(_mhz(121.5)): 'Guard (emergency)'}},
        {'id': '2m', 'name': '2 m amateur', 'kind': 'list', 'm': 'nfm', 'preset': True, 'items': twom},
        {'id': '70cm', 'name': '70 cm amateur', 'kind': 'list', 'm': 'nfm', 'preset': True, 'items': seventy},
        {'id': 'cb2781', 'name': 'CB 27/81', 'kind': 'range', 'start': _mhz(27.60125), 'stop': _mhz(27.99125),
         'step': 10000, 'm': 'nfm', 'preset': True, 'names': {str(_mhz(27.60125)): 'Ch 1',
                                                               str(_mhz(27.74125)): 'Ch 14 (calling)'}},
    ]


# ------------------------------------------------------------------------------------------- import
def _have(groups):
    have = set()
    for g in groups:
        have.update(x['f'] for x in expand(g) if x.get('f'))
    return have


def _read(path):
    try:
        if os.path.getsize(path) > MAX_IMPORT_BYTES:
            return None
        with open(path, encoding='utf-8', errors='replace') as fh:
            return fh.read()
    except OSError:
        return None


def parse_sdrpp(text, groups=()):
    """SDR++ frequency_manager_config.json text, as groups, skipping lists fully covered already."""
    try:
        j = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(j, dict):
        return []
    have, out = _have(groups), []
    for name, lst in sorted((j.get('lists') or {}).items()):
        its = []
        bms = (lst or {}).get('bookmarks') or {}
        for bn, bm in sorted(bms.items(), key=lambda kv: (kv[1] or {}).get('frequency', 0)):
            bm = bm or {}
            it = item(bn, bm.get('frequency'), SDRPP_MODES.get(bm.get('mode'), 'nfm'), bm.get('bandwidth'))
            if it:
                its.append(it)
        if its and not all(x['f'] in have for x in its):
            out.append({'id': 'sdrpp-%d' % len(out), 'name': clean_name('SDR++: ' + name), 'kind': 'list',
                        'preset': True, 'items': its[:MAX_ITEMS]})
    return out


def parse_gqrx(text, groups=()):
    """Gqrx bookmarks.csv text, one group per tag."""
    have, tags = _have(groups), {}
    for line in str(text or '').splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        parts = [x.strip() for x in line.split(';')]
        if len(parts) < 4:
            continue
        it = item(parts[1], parts[0], GQRX_MODES.get(parts[2].lower(), 'nfm'), parts[3])
        if it:
            tag = (parts[4].split(',')[0].strip() if len(parts) > 4 and parts[4] else '') or 'Untagged'
            tags.setdefault(tag, []).append(it)
    out = []
    for tag, its in sorted(tags.items()):
        if not all(x['f'] in have for x in its):
            out.append({'id': 'gqrx-%d' % len(out), 'name': clean_name('Gqrx: ' + tag), 'kind': 'list',
                        'preset': True, 'items': its[:MAX_ITEMS]})
    return out


def parse_chirp(text, groups=(), name='CHIRP'):
    """A CHIRP CSV export (Location,Name,Frequency,Duplex,Offset,Tone,...,Mode,...) as one list group.

    Only the receive frequency is kept: duplex, offset and tones are transmit settings and are ignored.
    """
    rows = csv.DictReader(io.StringIO(str(text or '').lstrip('﻿')))
    its = []
    for r in rows:
        r = {str(k or '').strip().lower(): (v or '').strip() for k, v in r.items()}
        try:
            mhz = float(r.get('frequency') or '')
        except ValueError:
            continue
        mode = CHIRP_MODES.get(r.get('mode', '').lower()) or guess_mode(mhz)
        bw = 6250 if mode == 'nfm' and r.get('mode', '').lower() == 'nfm' else None
        it = item(r.get('name') or r.get('comment'), mhz * 1e6, mode, bw)
        if it:
            its.append(it)
    have = _have(groups)
    if not its or all(x['f'] in have for x in its):
        return []
    return [{'id': 'chirp', 'name': clean_name(name), 'kind': 'list', 'preset': True, 'items': its[:MAX_ITEMS]}]


def parse_spectral(text):
    """Stephen's own favorites.json (Spectral), cleaned; his 'Favorites' list folds into ours."""
    try:
        doc = json.loads(text)
    except (TypeError, ValueError):
        return []
    out = []
    for g in (doc or {}).get('groups') or [] if isinstance(doc, dict) else []:
        if isinstance(g, dict) and g.get('id') != 'ps':
            g = dict(g, preset=True)
            if g.get('id') == 'fav':
                g['id'], g['name'] = 'spectral-fav', 'Spectral: Favourites'
            out.append(g)
    return out


def detect_and_parse(path, groups=()):
    """Import a bookmark file by its shape. Returns new groups (cleaned), or []."""
    text = _read(path)
    if text is None:
        return []
    low = os.path.basename(path).lower()
    s = text.lstrip('﻿').lstrip()
    if s.startswith('{'):
        try:
            j = json.loads(s)
        except ValueError:
            return []
        found = parse_sdrpp(s, groups) if isinstance(j, dict) and 'lists' in j else parse_spectral(s)
    elif low.endswith('.csv') and s.lower().startswith('location,'):
        found = parse_chirp(s, groups, name='CHIRP: ' + os.path.splitext(os.path.basename(path))[0])
    else:
        found = parse_gqrx(s, groups)
    ids = {g['id'] for g in groups}
    return [x for x in (clean_group(g, ids) for g in found) if x]


def import_installed(groups, home=None):
    """SDR++ and Gqrx bookmarks found in the user's config, if any."""
    home = home or os.path.expanduser('~')
    out = []
    for p in (os.path.join(home, '.config', 'sdrpp', 'frequency_manager_config.json'),
              os.path.join(home, '.config', 'gqrx', 'bookmarks.csv')):
        if os.path.isfile(p):
            out += detect_and_parse(p, list(groups) + out)
    return out


# ------------------------------------------------------------------------------------------- the document
def clean_group(g, ids=None):
    if not isinstance(g, dict):
        return None
    ids = ids if ids is not None else set()
    gid = re.sub(r'[^a-z0-9_-]', '', str(g.get('id') or '').lower())[:24] or 'g'
    while gid in ids:
        gid += 'x'
    kind = g.get('kind')
    out = {'id': gid, 'name': clean_name(g.get('name')) or 'Group',
           'kind': kind if kind in ('range', 'stations') else 'list'}
    if out['kind'] == 'stations':
        out['stations'] = clean_stations(g.get('stations'))
        ids.add(gid)
        return out
    if g.get('m'):
        out['m'] = clean_mode(g['m'])
    if g.get('preset'):
        out['preset'] = True
    if g.get('sql') is not None:
        try:
            out['sql'] = max(0.0, min(40.0, float(g['sql'])))
        except (TypeError, ValueError):
            pass
    if out['kind'] == 'range':
        a, b, st = clean_f(g.get('start')), clean_f(g.get('stop')), g.get('step')
        try:
            st = int(st)
        except (TypeError, ValueError):
            st = 0
        if a is None or b is None or st < 1 or b < a or (b - a) // st + 1 > MAX_RANGE:
            return None
        out.update(start=a, stop=b, step=st, m=clean_mode(g.get('m')))
        out['names'] = {str(k): clean_name(v) for k, v in (g.get('names') or {}).items()
                        if clean_f(k) and clean_name(v)}
    else:
        out['items'] = [x for x in (clean_list_item(i, g.get('m'))
                                    for i in (g.get('items') or []) if isinstance(i, dict)) if x][:MAX_ITEMS]
    ids.add(gid)
    return out


def valid(doc):
    groups, ids = [], set()
    for g in (doc or {}).get('groups') or [] if isinstance(doc, dict) else []:
        out = clean_group(g, ids)
        if out is not None:
            groups.append(out)
    return _document(doc, groups)


def _document(doc, groups):
    if not any(g['id'] == 'fav' for g in groups):
        groups.insert(0, {'id': 'fav', 'name': 'Favourites', 'kind': 'list', 'items': []})
    try:
        seq = int((doc or {}).get('seq') or 1)
    except (TypeError, ValueError, AttributeError):
        seq = 1
    out = {'v': 1, 'seq': seq, 'groups': groups[:MAX_GROUPS]}
    mig = (doc or {}).get('migrated') if isinstance(doc, dict) else None
    if isinstance(mig, list):
        out['migrated'] = sorted({str(x) for x in mig})
    return out


def defaults(home=None):
    groups = uk_defaults()
    groups += import_installed(groups, home)
    return {'v': 1, 'seq': 1, 'made': time.strftime('%Y-%m-%d %H:%M:%S'), 'groups': groups[:MAX_GROUPS]}


_log = logging.getLogger(__name__)


def _read_store(raw):
    """Return a usable document and whether any groups or entries were lost."""
    try:
        data = json.loads(raw.decode('utf-8'))
        if not isinstance(data, dict) or not isinstance(data.get('groups'), list) or not data['groups']:
            return None, True
        groups = []
        damaged = False
        ids = set()
        for row in data['groups']:
            try:
                group = clean_group(row, ids)
            except (AttributeError, ValueError, TypeError, OverflowError):
                group = None
            if group is None:
                damaged = True
                continue
            for key in ('items', 'stations', 'names'):
                if key in group and key in row and (
                        not isinstance(row[key], type(group[key])) or len(row[key]) != len(group[key])):
                    damaged = True
            groups.append(group)
        if groups:
            return _document(data, groups), damaged or len(groups) > MAX_GROUPS
    except (ValueError, RecursionError, OverflowError, TypeError):
        pass
    return None, True


def load(path=None, home=None):
    """Seed a new store once. Never replace a damaged store during a read or migration."""
    shared = path is None
    path = Path(path or FAVOURITES_PATH)
    try:
        doc, damaged = _read_store(path.read_bytes())
    except FileNotFoundError:
        doc, damaged = None, False
    except OSError:
        doc, damaged = None, True
    if doc is None:
        try:
            recovered, partial = _read_store(Path(str(path) + '.bak').read_bytes())
        except FileNotFoundError:
            recovered = None
        except OSError:
            recovered, damaged = None, True
        if recovered is not None:
            _log.warning('Using the Favourites recovery copy%s', ' with invalid entries skipped' if partial else '')
            return recovered
        doc = valid(defaults(home))
        if damaged:
            _log.warning('Could not read Favourites. Showing temporary defaults without saving.')
            return doc
        save(doc, path=path, bump=False)
    if damaged:
        _log.warning('Skipped invalid Favourites entries. The original file is unchanged.')
    elif shared and migrate_legacy(doc, home):
        save(doc, path=path)
    return doc


def save(doc, path=None, bump=True):
    """Serialise revision checks and publication across GUI and headless writers."""
    path = Path(path or FAVOURITES_PATH)
    ensure_directory(path.parent)
    # The store inode changes on every rename. Lock its stable parent instead.
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        return _save_locked(doc, path, bump)
    finally:
        os.close(directory)


def _save_locked(doc, path, bump):
    snapshot = dict(doc)
    if bump:
        snapshot['seq'] = int(doc.get('seq') or 0) + 1
    text = json.dumps(snapshot, indent=1)
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise OSError('Refusing to replace a non-regular Favourites file')
        previous = path.read_bytes()
    except FileNotFoundError:
        previous = None
    current, damaged = _read_store(previous) if previous is not None else (None, False)
    if current is None:
        # load() falls back to the recovery copy when the primary is lost.
        # Its revision must also survive a stale writer.
        backup = Path(str(path) + '.bak')
        if backup.is_file():
            current, _ = _read_store(backup.read_bytes())
    if current is not None and current['seq'] != doc.get('seq', 1):
        raise OSError('Favourites changed elsewhere. Review the latest entries and try again.')
    if damaged:
        atomic_write_bytes(str(path) + '.corrupt', previous, mode=0o600)
    atomic_write_text(path, text, mode=0o600)
    if bump:
        doc['seq'] = snapshot['seq']
    if not _read_store(text.encode())[1]:
        try:
            atomic_write_text(str(path) + '.bak', text, mode=0o600)
        except OSError:
            _log.warning('Saved Favourites but could not refresh the recovery copy.')
    return doc


def group(doc, gid):
    return next((g for g in doc['groups'] if g['id'] == gid), None)


def expand(g):
    if g is None:
        return []
    if g.get('kind') == 'range':
        names, m = g.get('names') or {}, g.get('m') or 'nfm'
        return [{'n': names.get(str(f), ''), 'f': f, 'm': m}
                for f in range(g['start'], g['stop'] + 1, g['step'])][:MAX_RANGE]
    if g.get('kind') == 'stations':
        return [station_to_item(s) for s in g.get('stations') or []]
    return list(g.get('items') or [])


def scan_plan(g):
    """A group as what the existing Scan needs: (start_hz, stop_hz, step_hz, mode) for a range group,
    or a list of (hz, mode) for a list group."""
    if g is None:
        return None
    if g.get('kind') == 'range':
        return {'kind': 'range', 'start_hz': g['start'], 'stop_hz': g['stop'], 'step_hz': g['step'],
                'mode': g.get('m') or 'nfm'}
    return {'kind': 'list', 'channels': [(x['f'], x['m']) for x in expand(g) if x.get('f')]}


def merge_import(doc, path):
    """Import a file into doc; returns (count of groups added, names)."""
    new = detect_and_parse(path, doc['groups'])
    room = MAX_GROUPS - len(doc['groups'])
    new = new[:max(0, room)]
    doc['groups'] += new
    return len(new), [g['name'] for g in new]


def new_id(doc, name):
    base = re.sub(r'[^a-z0-9]+', '-', clean_name(name).lower()).strip('-')[:16] or 'group'
    ids = {g['id'] for g in doc['groups']}
    gid, k = base, 2
    while gid in ids:
        gid, k = '%s-%d' % (base, k), k + 1
    return gid


def _int(v, default=1):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def change(doc, op, a):
    """Apply one edit; returns (ok, message, extra). The caller saves when ok."""
    g = group(doc, str(a.get('g') or ''))
    if op == 'add':
        if g is None or g['kind'] != 'list' or g.get('preset'):
            g = group(doc, 'fav')
        it = item(a.get('n'), a.get('f'), a.get('m'), a.get('bw'))
        if it is None:
            return False, 'not a frequency the receiver can tune', None
        if len(g['items']) >= MAX_ITEMS:
            return False, 'that group is full (%d)' % MAX_ITEMS, None
        same = next((i for i, x in enumerate(g['items']) if x.get('f') == it['f'] and x['m'] == it['m']), None)
        if same is not None:
            return False, 'already in %s' % g['name'], {'g': g['id'], 'i': same}
        g['items'].append(it)
        return True, 'added to %s' % g['name'], {'g': g['id'], 'i': len(g['items']) - 1}
    if op in ('group_new', 'range_new') and len(doc['groups']) >= MAX_GROUPS:
        return False, 'too many groups', None
    if op == 'group_new':
        name = clean_name(a.get('n')) or 'New group'
        ng = {'id': new_id(doc, name), 'name': name, 'kind': 'list', 'items': []}
        doc['groups'].append(ng)
        return True, 'group made: %s' % name, {'g': ng['id']}
    if op == 'range_new':
        name = clean_name(a.get('n')) or 'Range'
        a2, b2, s = clean_f(a.get('start')), clean_f(a.get('stop')), _int(a.get('step'), 0)
        if a2 is None or b2 is None or s < 1 or b2 <= a2:
            return False, 'the range needs a start, a higher stop and a step', None
        if (b2 - a2) // s + 1 > MAX_RANGE:
            return False, 'too many steps (at most %d): use a bigger step' % MAX_RANGE, None
        ng = {'id': new_id(doc, name), 'name': name, 'kind': 'range', 'start': a2,
              'stop': b2 - (b2 - a2) % s, 'step': s, 'm': clean_mode(a.get('m')), 'names': {}}
        doc['groups'].append(ng)
        return True, 'range made: %s' % name, {'g': ng['id']}
    if g is None:
        return False, 'that group is gone', None
    if op == 'group_rename':
        name = clean_name(a.get('n'))
        if not name:
            return False, 'a name is needed', None
        g['name'] = name
        return True, 'renamed', None
    if op == 'group_delete':
        if g['id'] == 'fav':
            return False, 'Favourites stays (it can be emptied)', None
        doc['groups'].remove(g)
        return True, 'deleted the group %s' % g['name'], None
    if op == 'group_move':
        i = doc['groups'].index(g)
        j = i + (1 if _int(a.get('d')) > 0 else -1)
        if not 0 <= j < len(doc['groups']):
            return False, '', None
        doc['groups'][i], doc['groups'][j] = doc['groups'][j], doc['groups'][i]
        return True, '', None
    i = _int(a.get('i'), None)
    if i is None:
        return False, 'which one?', None
    if g['kind'] == 'range':
        its = expand(g)
        if not 0 <= i < len(its):
            return False, 'that channel is gone', None
        if op == 'rename':
            n = clean_name(a.get('n'))
            if n:
                g.setdefault('names', {})[str(its[i]['f'])] = n
            else:
                g.get('names', {}).pop(str(its[i]['f']), None)
            return True, 'renamed', None
        return False, "a band's channels can be renamed; to keep one, add it to a list", None
    if not 0 <= i < len(g['items']):
        return False, 'that item is gone', None
    it = g['items'][i]
    if op == 'rename':
        it['n'] = clean_name(a.get('n'))
        return True, 'renamed', None
    if op == 'delete':
        g['items'].pop(i)
        return True, 'removed %s' % (it['n'] or ('place' if is_place(it) else fmt_mhz(it['f']))), None
    if op == 'move':
        j = i + (1 if _int(a.get('d')) > 0 else -1)
        if not 0 <= j < len(g['items']):
            return False, '', None
        g['items'][i], g['items'][j] = g['items'][j], g['items'][i]
        return True, '', {'g': g['id'], 'i': j}
    if op == 'move_to':
        g2 = group(doc, str(a.get('to') or ''))
        if g2 is None or g2['kind'] != 'list' or g2 is g:
            return False, 'pick a list group', None
        if len(g2['items']) >= MAX_ITEMS:
            return False, 'that group is full', None
        g['items'].pop(i)
        g2['items'].append(it)
        return True, 'moved to %s' % g2['name'], {'g': g2['id'], 'i': len(g2['items']) - 1}
    if op == 'set':
        if is_place(it):
            return False, 'a place has no tuning settings', None
        it2 = item(it['n'], it['f'], a.get('m') or it['m'], a.get('bw'))
        if it2 is None:
            return False, 'bad values', None
        g['items'][i] = it2
        return True, 'saved', None
    return False, 'unknown change', None


# ------------------------------------------------------------------------------------------- filtered views
# The one store answers three questions without three stores: which frequencies, which places, which
# remembered stations. Callers filter here instead of keeping their own copy.

def frequencies(doc):
    """Every saved frequency across all groups (list items, range channels and remembered stations)."""
    out = []
    for g in (doc or {}).get('groups') or []:
        out += [x for x in expand(g) if x.get('f')]
    return out


def places(doc):
    """Every saved place across all groups, for the GPS and Map views."""
    out = []
    for g in (doc or {}).get('groups') or []:
        out += [x for x in expand(g) if is_place(x)]
    return out


# ------------------------------------------------------------------------------------------- stations group
def stations_of(doc):
    """The remembered-station rows kept whole in the 'stations' group (the SDR tab's heard list)."""
    g = group(doc, 'stations')
    return list(g.get('stations') or []) if g else []


def set_stations(doc, rows):
    """Replace the remembered-station rows, making the group if it is not there yet."""
    rows = clean_stations(rows)
    g = group(doc, 'stations')
    if g is None:
        doc['groups'].append({'id': 'stations', 'name': 'Heard stations', 'kind': 'stations',
                              'stations': rows})
    else:
        g['stations'] = rows
    return doc


# ------------------------------------------------------------------------------------------- radio presets
FM_GID = 'fm'


def fm_presets(doc):
    """The retro radio's presets, as frequency items (Hz, WFM)."""
    g = group(doc, FM_GID)
    return [it for it in g.get('items') or [] if not is_place(it)] if g else []


def set_fm_presets(doc, items):
    """Replace the radio presets, making the 'fm' list group if it is not there yet."""
    clean = [x for x in (item(i.get('n'), i.get('f'), i.get('m') or 'wfm', i.get('bw'))
                         for i in items if isinstance(i, dict)) if x][:MAX_ITEMS]
    g = group(doc, FM_GID)
    if g is None:
        doc['groups'].append({'id': FM_GID, 'name': 'Radio presets', 'kind': 'list', 'm': 'wfm',
                              'preset': True, 'items': clean})
    else:
        # Places can be moved into any list, including the FM group.
        saved_places = [it for it in g.get('items') or [] if is_place(it)]
        if len(clean) + len(saved_places) > MAX_ITEMS:
            raise OSError('Not enough room for the presets and saved places in this group.')
        g['items'] = clean + saved_places
    return doc


# ------------------------------------------------------------------------------------------- migration
def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def migrate_legacy(doc, home=None):
    """Fold the older FM-favourites and SDR-stations files into this one store, once.

    Idempotent (a 'migrated' marker records what has been folded in) and non-destructive: the legacy
    files are read, never deleted, and nothing already in the store is duplicated. Returns True when the
    store changed, so the caller saves it."""
    done = set(str(x) for x in (doc.get('migrated') or []) if isinstance(doc.get('migrated'), list))
    changed = False
    if 'fm' not in done:
        legacy = _read_json(FM_FAVOURITES_PATH)
        rows = legacy.get('stations') if isinstance(legacy, dict) else None
        if rows:
            items = list(fm_presets(doc))
            have = {it['f'] for it in items}
            for s in rows:
                try:
                    f = clean_f(round(float(s['f']) * 1e6))
                except (KeyError, TypeError, ValueError):
                    f = None
                if f and f not in have:
                    items.append({'n': clean_name(s.get('n')), 'f': f, 'm': 'wfm'})
                    have.add(f)
            set_fm_presets(doc, items)
        done.add('fm')
        changed = True
    if 'stations' not in done:
        legacy = _read_json(STATIONS_PATH)
        rows = legacy.get('stations') if isinstance(legacy, dict) else (
            legacy if isinstance(legacy, list) else None)
        if rows:
            merged = list(stations_of(doc))
            have = {str(r.get('id')) for r in merged if isinstance(r, dict)}
            for r in rows:
                if isinstance(r, dict) and str(r.get('id')) not in have:
                    merged.append(r)
                    have.add(str(r.get('id')))
            set_stations(doc, merged)
        done.add('stations')
        changed = True
    if changed:
        doc['migrated'] = sorted(done)
    return changed
