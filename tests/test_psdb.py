# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
# SPDX-License-Identifier: MIT
"""psdb: emission classification, naming, and the nearby-site query against a fixture SQLite (no network)."""
import os
import sqlite3

import pytest

from ops_agent import psdb


# ---- pure helpers ----

def test_mode_of_reads_the_designators():
    assert psdb.mode_of(['16K0F3E']) == {'analog'}
    assert psdb.mode_of(['8K10F1E']) == {'p25'}
    assert psdb.mode_of(['8K70D1W']) == {'p25'}       # phase 2 TDMA
    assert psdb.mode_of(['7K60FXE']) == {'dmr'}
    assert psdb.mode_of(['4K00F1E']) == {'nxdn'}
    assert psdb.mode_of(['16K0F9W']) == {'digital'}   # mixed / unknown digital
    assert psdb.mode_of(['16K0F3E', '16K0F9W']) == {'analog', 'digital'}
    assert psdb.mode_of(['', None]) == set()


def test_km_zero_and_order():
    assert psdb.km(40.0, -105.0, 40.0, -105.0) == pytest.approx(0.0, abs=1e-6)
    near = psdb.km(40.0, -105.0, 40.1, -105.0)
    far = psdb.km(40.0, -105.0, 41.0, -105.0)
    assert 0 < near < far


def test_kind_of_first_match_wins():
    assert psdb.kind_of('BOULDER COUNTY SHERIFF') == 'police'
    assert psdb.kind_of('MOUNTAIN VIEW FIRE RESCUE') == 'fire'
    assert psdb.kind_of('ACME AMBULANCE SERVICE') == 'ems'
    assert psdb.kind_of('WIDGETS LLC') == 'other'


def test_short_abbreviates_and_titlecases():
    assert psdb.short('EXAMPLE COUNTY EMERGENCY COMMUNICATIONS DISTRICT') == 'Example County ECD'
    assert psdb.short('SMALLTOWN POLICE DEPARTMENT') == 'Smalltown PD'
    assert len(psdb.short('A' * 80)) <= 40


# ---- a fixture site database ----

def make_db(path):
    db = sqlite3.connect(path)
    db.executescript(psdb.SCHEMA)
    # a nearby P25 trunked site (two towers -> one site), its control channels
    db.execute('INSERT INTO sites (id, call, svc, lic, city, county, state, lat, lon, towers, trunked, kinds) '
               'VALUES (1,"WAA111","YW","EXAMPLE COUNTY SHERIFF","Boulder","Boulder","CO",40.015,-105.27,2,1,"p25")')
    db.executemany('INSERT INTO towers VALUES (?,?,?,?)',
                   [(1, 40.015, -105.27, 'Boulder'), (1, 40.02, -105.28, 'Boulder')])
    db.executemany('INSERT INTO freqs VALUES (?,?,?,?,?,?)',
                   [(1, 851.0125, 'FB8', 100.0, 'p25', '8K10F1E'), (1, 852.2375, 'FB8', 100.0, 'p25', '8K10F1E')])
    # a conventional analog site nearby
    db.execute('INSERT INTO sites (id, call, svc, lic, city, county, state, lat, lon, towers, trunked, kinds) '
               'VALUES (2,"WBB222","PW","BOULDER FIRE DEPARTMENT","Boulder","Boulder","CO",40.01,-105.26,1,0,"analog")')
    db.execute('INSERT INTO towers VALUES (2,40.01,-105.26,"Boulder")')
    db.execute('INSERT INTO freqs VALUES (2,154.2800,"FB",50.0,"analog","16K0F3E")')   # VFIRE21 national
    # a DMR site nearby and an NXDN one
    db.execute('INSERT INTO sites (id, call, svc, lic, city, county, state, lat, lon, towers, trunked, kinds) '
               'VALUES (3,"WCC333","GP","ACME AMBULANCE SERVICE","Boulder","Boulder","CO",40.012,-105.265,1,0,"dmr,nxdn")')
    db.execute('INSERT INTO towers VALUES (3,40.012,-105.265,"Boulder")')
    db.executemany('INSERT INTO freqs VALUES (?,?,?,?,?,?)',
                   [(3, 460.1000, 'FB2', 30.0, 'dmr', '7K60FXE'), (3, 460.2000, 'FB2', 30.0, 'nxdn', '4K00F1E')])
    # a far-away site that must not appear
    db.execute('INSERT INTO sites (id, call, svc, lic, city, county, state, lat, lon, towers, trunked, kinds) '
               'VALUES (4,"WDD444","YW","FARAWAY SHERIFF","Faraway","X","CA",34.0,-118.0,1,1,"p25")')
    db.execute('INSERT INTO towers VALUES (4,34.0,-118.0,"Faraway")')
    db.execute('INSERT INTO freqs VALUES (4,853.0000,"FB8",100.0,"p25","8K10F1E")')
    db.executemany('INSERT INTO meta VALUES (?,?)', {'built': '2026-12-18', 'file_date': 'test fixture'}.items())
    db.commit()
    db.close()


@pytest.fixture
def near(tmp_path):
    p = str(tmp_path / 'ps-us.sqlite')
    make_db(p)
    n = psdb.Near(p)
    yield n
    n.close()


def test_available_and_place(near, tmp_path):
    assert near.available()
    assert psdb.Near(str(tmp_path / 'missing.sqlite')).available() is False
    assert near.place(40.014, -105.27) == 'Boulder'


def test_query_lists_nearby_only(near):
    r = near.query(40.013, -105.27, analog_mi=25.0, p25_mi=50.0)
    assert [c['kind'] for c in r['p25']] == ['P25']
    assert r['p25'][0]['towers'] == 2
    assert r['p25'][0]['freqs'] == [851.0125, 852.2375]
    assert 'Sheriff' in r['p25'][0]['name']
    assert all('Faraway' not in (c.get('name') or '') for c in r['p25'])   # far site excluded
    assert r['source'] == 'test fixture'


def test_query_analog_tags_national(near):
    r = near.query(40.013, -105.27)
    fires = [c for c in r['analog'] if c['mhz'] == 154.28]
    assert fires and fires[0]['nat'].startswith('VFIRE21')
    assert fires[0]['cat'] == 'national'


def test_query_digital_dmr_listed_before_nxdn(near):
    r = near.query(40.013, -105.27)
    modes = [tuple(c['modes']) for c in r['digital']]
    assert ('dmr',) in modes and ('nxdn',) in modes
    # DMR sorts first because the kit can listen to it; NXDN is listed but not decodable
    assert r['digital'][0]['modes'] == ['dmr']


# ---- build_db against a tiny ULS fixture ----

def write_uls(d):
    os.makedirs(d, exist_ok=True)
    def w(name, lines):
        with open(os.path.join(d, name), 'w') as f:
            f.write('\n'.join('|'.join(str(x) for x in row) for row in lines) + '\n')
    # HD: licence usi 100, active 'A', service PW
    w('HD.dat', [['HD', '100', '', '', 'WAA111', 'A', 'PW'] + [''] * 2])
    # EN: licensee name, record type 'L'
    w('EN.dat', [['EN', '100', '', '', '', 'L', '', 'EXAMPLE COUNTY SHERIFF'] + [''] * 2])
    # LO: fixed location 'F', state CO at r[14], lat dms at 19-22, lon dms at 23-26
    lo = ['LO', '100', '', '', '', '', 'F', '', '1'] + [''] * 3
    lo += ['BOULDER', 'BOULDER', 'CO']                      # r[12]=city r[13]=county r[14]=state
    lo += [''] * (19 - len(lo))
    lo += ['40', '0', '54', 'N', '105', '16', '12', 'W']    # r[19..26]
    w('LO.dat', [lo])
    # FR: frequency, class FB at r[8], MHz at r[10], erp at r[16]; loc id at r[6]
    fr = ['FR', '100', '', '', '', '', '1', '', 'FB', '', '154.28'] + [''] * 5 + ['50']
    w('FR.dat', [fr])
    # EM: emission, loc at r[5], MHz at r[7], designator at r[9]
    em = ['EM', '100', '', '', '', '1', '', '154.28', '', '16K0F3E']
    w('EM.dat', [em])


def test_build_db_round_trips(tmp_path):
    src = str(tmp_path / 'uls')
    write_uls(src)
    out = str(tmp_path / 'built.sqlite')
    r = psdb.build_db(src, out, states={'CO'})
    assert r['sites'] == 1 and r['freqs'] == 1
    n = psdb.Near(out)
    try:
        res = n.query(40.015, -105.27)
        assert res['analog'] and res['analog'][0]['mhz'] == 154.28
        assert 'Sheriff' in res['analog'][0]['name']
    finally:
        n.close()


def test_build_db_filters_by_state(tmp_path):
    src = str(tmp_path / 'uls')
    write_uls(src)
    out = str(tmp_path / 'built.sqlite')
    r = psdb.build_db(src, out, states={'TX'})       # our fixture is CO, so nothing is kept
    assert r['sites'] == 0
