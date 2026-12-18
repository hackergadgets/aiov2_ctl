# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# SPDX-License-Identifier: MIT
"""psdb: the public-safety radio site list the Police screen reads, and the tool that builds it.

Two halves, both ported from Spectral and kept receive/decode only:

  * build_db(): turns the FCC's public licence database (ULS weekly full file of private land mobile
    licences, l_LMpriv.zip from data.fcc.gov, unpacked to HD/EN/LO/FR/EM .dat) into a small SQLite file
    of fixed public-safety transmitter sites and the frequencies they are licensed on, each tagged with
    what its emission designators say (analog FM, P25, DMR, NXDN, other digital). Ported from Spectral's
    fcc/build_psdb.py.
  * Near: given the kit's own position (GPS, never a place typed in) it lists the P25 trunked sites, the
    conventional analog channels and the DMR/NXDN voice channels nearby, one row each, with a rough kind
    read from the licensee's name. Ported from Spectral's share/psnear.py.

The licence list does not say which channel is dispatch, which carries encryption, or whether a channel is
used at all; it is a list of what is licensed, not what is on the air. Nothing is sent anywhere and no
position leaves the kit: the position is only compared with the list locally. This is a list, not a
decoder; the decode side (OP25, the DMR gate) lives in police.py, receive only.

House style: the classification and geometry helpers (mode_of, km, kind_of, short) are pure, so the whole
build and the whole query are tested against a fixture SQLite with no network and no dongle. The emission
designator rules and the FCC file layout are read from the ULS record format and Spectral's citations, not
guessed; they are kept as comments.
"""
import collections
import math
import os
import sqlite3
import sys
import time

KM_PER_MI = 1.609344

# the public-safety radio services kept from the ULS database, and which of them are trunked
PS = {'PW', 'YW', 'GP', 'YP', 'GE', 'YE', 'GF', 'YF', 'SG', 'SY', 'SL'}
TRUNKED_SVC = {'YW', 'YP', 'YE', 'YF', 'SY'}

# national interoperability channels (NIFOG): VHF and UHF calling and tactical channels, mutual aid
NATIONAL = {
    151.1375: 'VTAC11 interop', 154.4525: 'VTAC12 interop', 158.7375: 'VTAC13 interop', 159.4725: 'VTAC14 interop',
    155.7525: 'VCALL10 national calling', 154.2800: 'VFIRE21 fire mutual aid', 154.2650: 'VFIRE22 fire mutual aid',
    154.2950: 'VFIRE23 fire mutual aid', 155.4750: 'VLAW31 law enforcement mutual aid', 155.3400: 'VMED28 hospital/EMS',
    453.2125: 'UCALL40 national calling', 453.4625: 'UTAC41 interop', 453.7125: 'UTAC42 interop', 453.8625: 'UTAC43 interop',
}

CATS = [  # (kind, words in the licensee's name), first match wins
    ('police', ('POLICE', 'SHERIFF', 'CONSTABLE', 'MARSHAL', 'PUBLIC SAFETY', 'DEPT OF PUBLIC SAFETY', 'LAW ENFORCEMENT', 'CRIMINAL', 'JAIL', 'CORRECTION')),
    ('fire', ('FIRE', 'EMERGENCY SERVICES DIST', 'E.S.D', ' ESD', 'RESCUE')),
    ('ems', ('EMS', 'AMBULANCE', 'HOSPITAL', 'MEDICAL', 'HEALTH', 'LIFE FLIGHT')),
    ('emergency', ('EMERGENCY MANAGEMENT', 'OFFICE OF EMERGENCY', 'HOMELAND', 'EMERGENCY COMMUNICATION', '911', 'E-911')),
    ('school', ('ISD', 'SCHOOL', 'UNIVERSITY', 'COLLEGE', 'UNIV ', 'ACADEMY')),
    ('city/county', ('CITY OF', ', CITY', 'COUNTY', 'TOWN OF', 'VILLAGE OF', 'STATE OF')),
]
CORE = ('police', 'fire', 'ems', 'emergency', 'city/county', 'national')
KEEP = {'ISD', 'EMS', 'VFD', 'ECD', 'OEM', 'FD', 'PD', 'ESD', 'DPS', 'MUD', 'LLC', 'USA', 'II', 'III'}

SCHEMA = '''
  CREATE TABLE sites (id INTEGER PRIMARY KEY, call TEXT, svc TEXT, lic TEXT, city TEXT, county TEXT, state TEXT,
                      lat REAL, lon REAL, towers INTEGER, trunked INTEGER, kinds TEXT);
  CREATE TABLE towers (site INTEGER, lat REAL, lon REAL, city TEXT);
  CREATE TABLE freqs (site INTEGER, mhz REAL, cls TEXT, erp REAL, kinds TEXT, em TEXT);
  CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);'''


# ---------------------------------------------------------------------------
# pure helpers (geometry, naming, emission classification)
# ---------------------------------------------------------------------------

def km(lat1, lon1, lat2, lon2):
    """Great-circle distance in kilometres (haversine)."""
    p = math.pi / 180
    a = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, a)))


def kind_of(name):
    """A rough kind for a licensee name: 'police', 'fire', 'ems', ... or 'other'. First match wins."""
    u = ' ' + (name or '').upper() + ' '
    for k, words in CATS:
        if any(w in u for w in words):
            return k
    return 'other'


def short(name):
    """A licensee name made shorter for a list row.

    'EXAMPLE COUNTY EMERGENCY COMMUNICATIONS DISTRICT' -> 'Example County ECD'.
    """
    n = ' ' + (name or '').strip() + ' '
    for a, b in ((', CITY OF', ''), (' CITY OF ', ' '), (', COUNTY OF', ' County'), (' COUNTY OF ', ' '), (' VOLUNTEER FIRE DEPARTMENT', ' VFD'),
                 (' VOLUNTEER FIRE DEPT', ' VFD'), (' FIRE DEPARTMENT', ' FD'), (' POLICE DEPARTMENT', ' PD'), (' POLICE DEPT', ' PD'),
                 (' EMERGENCY COMMUNICATIONS DISTRICT', ' ECD'), (' EMERGENCY COMMUNICATION DISTRICT', ' ECD'),
                 (' EMERGENCY SERVICES DISTRICT', ' ESD'), (' UNIVERSAL SERVICES', ''), (' OFFICE OF EMERGENCY MANAGEMENT', ' OEM'),
                 (' - OFFICE OF EMERGEN', ' OEM'), (' INDEPENDENT SCHOOL DISTRICT', ' ISD'), (' DEPARTMENT OF PUBLIC SAFETY', ' DPS')):
        i = n.upper().find(a)
        if i >= 0:
            n = n[:i] + b + n[i + len(a):]
    words = []
    for w in n.replace(' ,', ',').split():
        bare = w.strip(',.-()')
        if bare.isupper() and bare not in KEEP and len(bare) > 2:
            w = w.replace(bare, bare.capitalize())
        elif bare.lower() in ('of', 'and', 'the') and words:
            w = w.lower()
        words.append(w)
    return ' '.join(words).strip(' ,-')[:40]


def mode_of(ems):
    """What a set of emission designators says: a set drawn from 'analog', 'p25', 'dmr', 'nxdn', 'data', 'digital'.

    P25 phase 1: 8K10F1E/D/W, 8K10F7W; phase 2 (TDMA): 8K70D1W, 8K70D7W, 9K70D1W, 9K80D7W; simulcast LSM: 5K76G1E.
    DMR: 7K60F*. NXDN: 4K00F*, 4K10F*, 8K30F*. Analog FM voice: *F3E. Mixed analog/digital (F9W) and others are
    'digital' (could be P25: some sites are licensed 16K0F3E + 16K0F9W).  (designator rules from Spectral, read
    from the FCC emission format.)
    """
    out = set()
    for e in ems:
        e = (e or '').upper().strip()
        if not e:
            continue
        if e.endswith('F3E') or e.endswith('F3F'):
            out.add('analog')
        elif e.startswith(('8K10F1', '8K10F7', '8K70D', '9K70D', '9K80D7', '5K76G')):
            out.add('p25')
        elif e.startswith('7K60F'):
            out.add('dmr')
        elif e.startswith(('4K00F', '4K10F', '8K30F')):
            out.add('nxdn')
        elif e.endswith(('D', 'B')) and not e.endswith('W'):
            out.add('data')
        else:
            out.add('digital')
    return out


# ---------------------------------------------------------------------------
# the build: FCC ULS -> SQLite  (Spectral fcc/build_psdb.py)
# ---------------------------------------------------------------------------

def _rows(path):
    with open(path, encoding='latin-1', newline='') as f:
        for line in f:
            yield line.rstrip('\r\n').split('|')


def _num(x):
    try:
        return float(x)
    except (ValueError, TypeError):
        return None


def _dms(d, m, s, h):
    d, m, s = _num(d), _num(m), _num(s)
    if d is None:
        return None
    v = d + (m or 0) / 60 + (s or 0) / 3600
    return -v if h in ('S', 'W') else v


def build_db(src, out, states=None):
    """Build the SQLite site list from an unpacked ULS directory.

    states: a set of two-letter codes to keep, or None for every state. Returns the counts dict written to
    the meta table. Receive/decode only: this reads the public licence file and writes a local list.
    """
    t0 = time.time()
    lic = {}                                          # usi -> [call, service]
    for r in _rows(os.path.join(src, 'HD.dat')):
        if len(r) > 6 and r[0] == 'HD' and r[5] == 'A' and r[6] in PS:
            lic[r[1]] = [r[4], r[6]]
    names = {}
    for r in _rows(os.path.join(src, 'EN.dat')):
        if len(r) > 7 and r[0] == 'EN' and r[5] == 'L' and r[1] in lic:
            names[r[1]] = r[7].strip()
    locs = {}                                         # (usi, loc) -> (lat, lon, city, county, state)
    for r in _rows(os.path.join(src, 'LO.dat')):
        if len(r) > 26 and r[0] == 'LO' and r[1] in lic and r[6] == 'F' and (states is None or r[14] in states):
            lat, lon = _dms(r[19], r[20], r[21], r[22]), _dms(r[23], r[24], r[25], r[26])
            if lat is not None and lon is not None and -90 < lat < 90 and -180 < lon < 180:
                locs[(r[1], r[8])] = (lat, lon, r[12].strip().title(), r[13].strip().title(), r[14])
    freqs = collections.defaultdict(dict)             # (usi, loc) -> {MHz: [classes, erp]}
    for r in _rows(os.path.join(src, 'FR.dat')):
        if len(r) > 16 and r[0] == 'FR' and (r[1], r[6]) in locs:
            cls = r[8].strip().upper()
            mhz = _num(r[10])
            if not mhz or not cls.startswith('FB') or not 25 <= mhz <= 1000:
                continue
            f = freqs[(r[1], r[6])].setdefault(round(mhz, 5), [set(), 0.0])
            f[0].add(cls)
            f[1] = max(f[1], _num(r[16]) or 0.0)
    ems = collections.defaultdict(set)                # (usi, loc, MHz) -> emissions
    for r in _rows(os.path.join(src, 'EM.dat')):
        if len(r) > 9 and r[0] == 'EM' and (r[1], r[5]) in freqs:
            mhz = _num(r[7])
            if mhz:
                ems[(r[1], r[5], round(mhz, 5))].add(r[9])
    # one site per licence and set of frequencies: simulcast towers of a licence carry the same frequencies
    groups = collections.defaultdict(list)
    for (usi, loc), fs in freqs.items():
        groups[(usi, tuple(sorted(fs)))].append(loc)
    if os.path.exists(out):
        os.unlink(out)
    db = sqlite3.connect(out)
    try:
        db.executescript(SCHEMA)
        n_site = n_freq = 0
        for (usi, fset), loclist in sorted(groups.items()):
            call, svc = lic[usi]
            pts = [locs[(usi, l)] for l in loclist]
            lat = sum(p[0] for p in pts) / len(pts)
            lon = sum(p[1] for p in pts) / len(pts)
            fs = freqs[(usi, loclist[0])]
            kinds_all = set()
            trunked = svc in TRUNKED_SVC or any('FB8' in fs[m][0] for m in fs)
            fr = []
            for mhz in fset:
                e = set()
                for l in loclist:
                    e |= ems.get((usi, l, mhz), set())
                k = mode_of(e)
                kinds_all |= k
                fr.append((mhz, ','.join(sorted(fs[mhz][0])), fs[mhz][1], ','.join(sorted(k)), ','.join(sorted(e))[:80]))
            n_site += 1
            cur = db.execute('INSERT INTO sites (call, svc, lic, city, county, state, lat, lon, towers, trunked, kinds) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                             (call, svc, names.get(usi, ''), pts[0][2], pts[0][3], pts[0][4], round(lat, 5), round(lon, 5),
                              len(pts), int(trunked), ','.join(sorted(kinds_all))))
            sid = cur.lastrowid
            db.executemany('INSERT INTO towers VALUES (?,?,?,?)', [(sid, round(p[0], 5), round(p[1], 5), p[2]) for p in pts])
            db.executemany('INSERT INTO freqs VALUES (?,?,?,?,?,?)', [(sid,) + x for x in fr])
            n_freq += len(fr)
        db.execute('CREATE INDEX sites_lat ON sites(lat)')
        db.execute('CREATE INDEX freqs_site ON freqs(site)')
        counts_path = os.path.join(src, 'counts')
        counts = open(counts_path, errors='replace').read().strip().splitlines() if os.path.exists(counts_path) else []
        meta = {'source': 'FCC ULS weekly l_LMpriv.zip (public licence database)', 'built': time.strftime('%Y-%m-%d %H:%M:%S'),
                'states': 'ALL' if states is None else ','.join(sorted(states)), 'sites': str(n_site), 'freqs': str(n_freq),
                'licences': str(len({u for (u, _) in groups})), 'file_date': counts[0][:80] if counts else ''}
        db.executemany('INSERT INTO meta VALUES (?,?)', meta.items())
        db.commit()
        db.execute('VACUUM')
    finally:
        db.close()
    return {'sites': n_site, 'freqs': n_freq, 'secs': round(time.time() - t0, 1)}


# ---------------------------------------------------------------------------
# the query: nearby sites and channels  (Spectral share/psnear.py)
# ---------------------------------------------------------------------------

def default_db_path(here=None):
    """Where the site file is looked for: beside this module, then /var/lib on the kit."""
    here = here or os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, 'ps-us.sqlite'), os.path.join(here, 'data', 'ps-us.sqlite'),
              os.path.join(here, 'ps-tx.sqlite'), '/var/lib/ops-agent/ps-us.sqlite'):
        if os.path.exists(p):
            return p
    return os.path.join(here, 'ps-us.sqlite')


class Near:
    """Read-only lookup of nearby public-safety sites and channels, from the kit's own position."""

    def __init__(self, path=None):
        self.path = path or default_db_path()
        self._db = None
        self.meta = {}

    def db(self):
        if self._db is None:
            self._db = sqlite3.connect('file:%s?mode=ro' % self.path, uri=True, check_same_thread=False)
            try:
                self.meta = dict(self._db.execute('SELECT k, v FROM meta').fetchall())
            except sqlite3.Error:
                self.meta = {}
        return self._db

    def available(self):
        return os.path.exists(self.path)

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None

    def place(self, lat, lon):
        """The nearest named town in the list (a name for the screen instead of coordinates)."""
        d = 0.25
        best = None
        for t_lat, t_lon, city in self.db().execute(
                'SELECT lat, lon, city FROM towers WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? AND city != ""',
                (lat - d, lat + d, lon - d, lon + d)):
            k = km(lat, lon, t_lat, t_lon)
            if best is None or k < best[0]:
                best = (k, city)
        return best[1] if best else ''

    def query(self, lat, lon, analog_mi=25.0, p25_mi=50.0, scope='core', n_p25=20, n_analog=60, n_digital=40):
        db = self.db()
        reach = max(analog_mi, p25_mi) * KM_PER_MI
        dlat = reach / 111.0
        dlon = dlat / max(0.2, math.cos(lat * math.pi / 180))
        towers = db.execute('''SELECT t.site, t.lat, t.lon, t.city, s.call, s.svc, s.lic, s.trunked, s.kinds, s.towers
                               FROM towers t JOIN sites s ON s.id = t.site
                               WHERE t.lat BETWEEN ? AND ? AND t.lon BETWEEN ? AND ?''',
                            (lat - dlat, lat + dlat, lon - dlon, lon + dlon)).fetchall()
        site_best = {}                                # site -> (km, tower row)
        for row in towers:
            k = km(lat, lon, row[1], row[2])
            if row[0] not in site_best or k < site_best[row[0]][0]:
                site_best[row[0]] = (k, row)
        # P25 trunked: one row per tower (licences sharing it together), a simulcast licence at its nearest tower
        clusters = {}
        for sid, (k, row) in site_best.items():
            _, t_lat, t_lon, city, call, svc, lic, trunked, kinds, ntw = row
            ks = set(kinds.split(','))
            if not trunked or not ks & {'p25', 'digital'} or k > p25_mi * KM_PER_MI:
                continue
            key = 's%d' % sid if ntw > 1 else 't%d_%d' % (round(t_lat / 0.003), round(t_lon / 0.003))
            c = clusters.setdefault(key, {'key': key, 'km': k, 'lics': [], 'calls': [], 'sites': [], 'city': city,
                                          'towers': ntw, 'p25': False})
            c['km'] = min(c['km'], k)
            c['sites'].append(sid)
            if lic not in c['lics']:
                c['lics'].append(lic)
            c['calls'].append(call)
            c['p25'] = c['p25'] or 'p25' in ks
        p25 = sorted(clusters.values(), key=lambda c: c['km'])[:n_p25]
        for c in p25:
            fs = db.execute('SELECT DISTINCT mhz FROM freqs WHERE site IN (%s) ORDER BY mhz' % ','.join('?' * len(c['sites'])),
                            c['sites']).fetchall()
            c['freqs'] = [round(f[0], 5) for f in fs]
            c['name'] = ' + '.join(short(x) for x in c['lics'][:2]) + (' +%d' % (len(c['lics']) - 2) if len(c['lics']) > 2 else '')
            c['mi'] = round(c['km'] / KM_PER_MI, 1)
            c['kind'] = 'P25' if c['p25'] else 'digital (P25?)'
        # analog: conventional licences' analog FM frequencies, one row per frequency
        chans = {}
        near_sites = [sid for sid, (k, row) in site_best.items() if not row[7] and k <= analog_mi * KM_PER_MI]
        if near_sites:
            q = 'SELECT site, mhz, kinds FROM freqs WHERE site IN (%s)' % ','.join('?' * len(near_sites))
            for sid, mhz, kinds in db.execute(q, near_sites):
                if 'analog' not in kinds.split(','):
                    continue
                k, row = site_best[sid]
                mhz = round(mhz, 5)
                nat = NATIONAL.get(round(mhz, 4))
                cat = 'national' if nat else kind_of(row[6])
                ch = chans.get(mhz)
                if ch is None:
                    chans[mhz] = {'mhz': mhz, 'km': k, 'lic': row[6], 'city': row[3], 'cat': cat, 'nat': nat or '', 'others': 0}
                else:
                    ch['others'] += 1
                    if k < ch['km']:
                        ch.update(km=k, lic=row[6], city=row[3], cat=cat if not nat else 'national')
        analog = [c for c in chans.values() if scope == 'all' or c['cat'] in CORE]
        prio = {'national': 0, 'police': 0, 'fire': 0, 'ems': 0, 'emergency': 1, 'city/county': 1}
        analog.sort(key=lambda c: (round(c['km'] / 3), prio.get(c['cat'], 2), c['mhz']))
        analog = analog[:n_analog]
        for c in analog:
            c['mi'] = round(c['km'] / KM_PER_MI, 1)
            c['name'] = short(c['lic'])
        # digital voice: DMR and NXDN frequencies of the licences nearby, one row each
        dchans = {}
        dig_sites = [sid for sid, (k, row) in site_best.items() if k <= analog_mi * KM_PER_MI]
        if dig_sites:
            q = 'SELECT site, mhz, kinds FROM freqs WHERE site IN (%s)' % ','.join('?' * len(dig_sites))
            for sid, mhz, kinds in db.execute(q, dig_sites):
                ks = set(kinds.split(','))
                modes = sorted(ks & {'dmr', 'nxdn'})
                if not modes:
                    continue
                k, row = site_best[sid]
                mhz = round(mhz, 5)
                ch = dchans.get(mhz)
                if ch is None:
                    ch = dchans[mhz] = {'mhz': mhz, 'km': k, 'lic': row[6], 'city': row[3], 'cat': kind_of(row[6]),
                                        'modes': set(), 'analog': False, 'trunked': False, 'others': 0}
                else:
                    ch['others'] += 1
                    if k < ch['km']:
                        ch.update(km=k, lic=row[6], city=row[3], cat=kind_of(row[6]))
                ch['modes'].update(modes)
                ch['analog'] = ch['analog'] or 'analog' in ks
                ch['trunked'] = ch['trunked'] or bool(row[7])
        shown = [c for c in dchans.values() if scope == 'all' or c['cat'] in CORE]
        # DMR first (it can be listened to), then by distance like the analog list
        shown.sort(key=lambda c: (0 if 'dmr' in c['modes'] else 1, round(c['km'] / 3), prio.get(c['cat'], 2), c['mhz']))
        digital = shown[:n_digital]
        for c in digital:
            c['mi'] = round(c['km'] / KM_PER_MI, 1)
            c['name'] = short(c['lic'])
            c['modes'] = sorted(c['modes'])
        return {'p25': p25, 'analog': analog, 'digital': digital, 'hidden_digital': len(dchans) - len(shown),
                'hidden': len(chans) - len([c for c in chans.values() if scope == 'all' or c['cat'] in CORE]),
                'source': self.meta.get('file_date', ''), 'built': self.meta.get('built', '')}


def main(argv=None):
    """CLI: build the site list.  python3 -m ops_agent.psdb ULS_DIR OUT.sqlite [STATES]"""
    argv = list(sys.argv if argv is None else argv)
    if len(argv) < 3:
        print(main.__doc__.strip())
        return 2
    src, out = argv[1], argv[2]
    pick = argv[3].upper() if len(argv) > 3 else 'ALL'
    states = None if pick == 'ALL' else set(pick.split(','))
    r = build_db(src, out, states)
    print('sites %d; frequencies %d; %.1f s' % (r['sites'], r['freqs'], r['secs']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
