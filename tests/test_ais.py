# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""AIS decoding and the map feed. Converted from Spectral's test/ais/test_aislib.py; his pyais cross checks
become round trips through the ported encoder, and his traffic.txt is kept as a replay fixture."""
import os

import pytest

from ops_agent import ais, maplayer

TRAFFIC = os.path.join(os.path.dirname(__file__), 'data', 'ais_traffic.txt')


def mine(lines, asm=None):
    asm = asm or ais.Assembler()
    out = None
    for line in lines:
        m = asm.line(line, now=0.0)
        if m is not None:
            out = m
    return out


CASES = [
    {'type': 1, 'mmsi': 235009802, 'status': 5, 'sog': 0.0, 'lat': 53.38, 'lon': -1.47, 'cog': 359.9, 'hdg': 359},
    {'type': 18, 'mmsi': 235000222, 'sog': 23.4, 'lat': 50.8, 'lon': -1.1, 'cog': 12.0, 'hdg': None},
    {'type': 5, 'mmsi': 235009802, 'callsign': 'MABC1', 'name': 'MADE UP ONE', 'shiptype': 80, 'length': 250,
     'beam': 44, 'draught': 12.5, 'dest': 'IMMINGHAM', 'imo': 9123456, 'eta_parts': (11, 18, 6, 30)},
    {'type': 24, 'mmsi': 235000222, 'part': 0, 'name': 'MADE UP TWO'},
    {'type': 24, 'mmsi': 235000222, 'part': 1, 'shiptype': 36, 'callsign': 'MCD56', 'length': 10, 'beam': 3},
    {'type': 21, 'mmsi': 992351001, 'aid': 20, 'name': 'MADE UP BUOY', 'lat': 50.7, 'lon': -1.2},
    {'type': 4, 'mmsi': 2320001, 'lat': 51.5, 'lon': 0.1},
]


@pytest.mark.parametrize('m', CASES, ids=lambda m: 'type %d' % m['type'])
def test_round_trip(m):
    lines = ais.sentences(m, 'A', 3)
    back = mine(lines)
    assert back is not None and back['type'] == m['type'] and back['mmsi'] == m['mmsi']
    for k in ('lat', 'lon', 'name', 'callsign', 'shiptype', 'dest', 'imo', 'length', 'beam', 'status'):
        if k in m:
            assert back.get(k) == pytest.approx(m[k], abs=1e-4) if isinstance(m[k], float) else back.get(k) == m[k], k
    if m['type'] in (1, 18):
        assert back['sog'] == pytest.approx(m['sog'], abs=0.05)
        assert back['cog'] == pytest.approx(m['cog'], abs=0.05)
        assert back['hdg'] == m['hdg']
    if m['type'] == 5:
        assert len(lines) == 2
        assert back['draught'] == pytest.approx(12.5)
        assert back['eta'] == '18-11 06:30'


def test_bad_checksum_garbage_and_order():
    a = ais.Assembler()
    line = ais.sentences({'type': 1, 'mmsi': 1, 'lat': 1.0, 'lon': 1.0, 'sog': 1.0, 'cog': 1.0, 'hdg': 1}, 'A')[0]
    bad = line[:-2] + ('00' if line[-2:] != '00' else '11')
    assert a.line(bad, now=0) is None and a.bad == 1
    l5 = ais.sentences({'type': 5, 'mmsi': 7, 'name': 'X', 'callsign': 'Y', 'shiptype': 70, 'dest': 'Z'}, 'B', 4)
    assert a.line(l5[1], now=0) is None and a.line(l5[0], now=0) is not None
    assert a.line('garbage') is None and a.line('') is None


def test_unavailable_dimensions_are_none():
    m = mine(ais.sentences({'type': 5, 'mmsi': 9, 'name': 'NOSIZE', 'shiptype': 70}, 'A', 1))
    assert m['length'] is None and m['beam'] is None and m['draught'] is None and 'eta' not in m


def test_text_takes_last_full_character():
    bits = ais._t('ABCDEF', 36)
    v, n = int(bits, 2), len(bits)
    assert ais.Bits(v, n).text(0, 36) == 'ABCDEF'
    assert ais.Bits(v >> 1, n - 1).text(0, 36) == 'ABCDE'


def test_auxiliary_craft_gives_mothership():
    bits = (ais._u(24, 6) + ais._u(0, 2) + ais._u(982350001, 30) + ais._u(1, 2) + ais._u(37, 8) + ais._t('ABC', 18)
            + ais._u(0, 24) + ais._t('TENDER', 42) + ais._u(235009802, 30) + ais._u(0, 6))
    payload, fill = ais.armor(bits)
    m = ais.decode(*ais.unarmor(payload, fill))
    assert m['mothership'] == 235009802 and 'length' not in m


def test_type_9_sar_aircraft():
    bits = (ais._u(9, 6) + ais._u(0, 2) + ais._u(111232511, 30) + ais._u(300, 12) + ais._u(120, 10) + '1'
            + ais._u(int(-3.0 * 600000), 28) + ais._u(int(55.0 * 600000), 27) + ais._u(900, 12) + ais._u(0, 60))
    payload, fill = ais.armor(bits)
    m = ais.decode(*ais.unarmor(payload, fill))
    assert m['aircraft'] and m['altitude_m'] == 300 and m['sog'] == 120.0 and m['cog'] == 90.0
    assert m['lat'] == pytest.approx(55.0) and m['lon'] == pytest.approx(-3.0)
    assert ais.to_track(m)[1]['kind'] == 'aircraft'


def test_distress_beacons_flagged():
    for mmsi, kind in ((970123456, 'AIS-SART'), (972123456, 'MOB'), (974123456, 'EPIRB')):
        m = mine(ais.sentences({'type': 1, 'mmsi': mmsi, 'status': 14, 'lat': 50.0, 'lon': -4.0, 'sog': 0.0,
                                'cog': 0.0, 'hdg': None}, 'A'))
        key, fields, details = ais.to_track(m)
        assert fields['kind'] == 'distress' and details['distress'] == kind
        assert details['status_text'] == 'AIS-SART active'


def test_assembler_prunes_on_timer_and_caps():
    a = ais.Assembler(max_parts=3)
    for seq in range(6):
        line = ais.sentences({'type': 5, 'mmsi': 7 + seq, 'name': 'X'}, 'A', seq)[0]
        a.line(line, now=float(seq) / 10)
    assert len(a.parts) == 3
    a.prune(now=100.0)
    assert a.parts == {}


def test_feed_into_trackstore_and_tick():
    clock = [1000.0]
    store = maplayer.TrackStore(clock=lambda: clock[0])
    feed = ais.AisFeed(store, clock=lambda: clock[0])
    for m in CASES:
        for line in ais.sentences(m, 'A', 1):
            feed.add_line(line)
    recs = {r['key']: r for r in store.records()}
    one = recs['ais:235009802']
    assert one['label'] == 'MADE UP ONE' and one['source'] == 'ais' and one['kind'] == 'vessel'
    assert one['details']['group'] == 'tanker' and one['details']['status_text'] == 'moored'
    assert recs['ais:235000222']['details']['type_text'] == 'sailing'
    assert recs['ais:992351001']['kind'] == 'aid' and recs['ais:2320001']['kind'] == 'base station'
    a = feed.assembler
    a.line(ais.sentences({'type': 5, 'mmsi': 1, 'name': 'X'}, 'B', 2)[0], now=clock[0])
    assert a.parts
    clock[0] += maplayer.AGE_OUT_S + 1
    gone = feed.tick()
    assert a.parts == {} and 'ais:235009802' in gone and not store.records()


def test_replay_fixture():
    store = maplayer.TrackStore(clock=lambda: 0.0)
    feed = ais.AisFeed(store, clock=lambda: 0.0)
    for line in ais.replay_lines(TRAFFIC):
        feed.add_line(line)
    st = feed.stats()
    assert st['messages'] > 100 and st['bad'] == 1          # the fixture carries one garbage line on purpose
    assert len(store.records()) >= 3


def test_replay_paces_with_speed():
    waits = []
    list(ais.replay_lines(TRAFFIC, speed=1000.0, sleep=waits.append))
    assert waits and all(w > 0 for w in waits)


class FakeProc:
    def __init__(self, out=()):
        self.stdout = iter(out)
        self.stderr = iter(())
        self.stdin = None
        self.argv = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0


@pytest.mark.parametrize("source", ["path", "local", "missing"])
def test_runner_argv_and_busy(monkeypatch, tmp_path, source):
    from ops_agent import ais_setup
    local = str(tmp_path / "local build" / "AIS-catcher")

    def lookup():
        assert source != "path"
        return local if source == "local" else None

    monkeypatch.setattr(ais_setup, "local_binary", lookup)
    monkeypatch.setattr(ais.shutil, "which", lambda name: "/system/" + name if source == "path" else None)
    from ops_agent import sdr, sensors433
    monkeypatch.setattr(sdr, 'load_rf_gain', lambda: ('auto', None))
    monkeypatch.setattr(sdr, 'load_ppm', lambda: 0)
    monkeypatch.setattr(sensors433, '_lock_path', lambda: str(tmp_path / 'lock'))
    started = []

    def popen(argv, **kw):
        started.append(argv)
        return FakeProc()

    class R:
        stdout = 'bash\nAIS-catcher\n'
    r = ais.AisRunner(ais.AisFeed(maplayer.TrackStore()), popen=popen, run=lambda *a, **k: R())
    ok, msg = r.start()
    assert not ok and 'AIS-catcher' in msg and not started

    class Free:
        stdout = 'bash\n'
    r = ais.AisRunner(ais.AisFeed(maplayer.TrackStore()), popen=popen, run=lambda *a, **k: Free())
    ok, msg = r.start()
    if source == 'missing':
        assert not ok and 'AIS-catcher not found' in msg and not started
        assert r.lock_fd is None
        return
    program = local if source == 'local' else 'AIS-catcher'
    assert ok and started == [[program, '-d:0', '-o', '1']]
    assert not any(flag in started[0] for flag in ('-X', '-N', '-S', '-u'))
    r.procs = []
    r._drop_lock()


def test_take_lock_fails_closed_on_open_error(monkeypatch, tmp_path):
    from ops_agent import sensors433
    monkeypatch.setattr(sensors433, '_lock_path', lambda: str(tmp_path / 'lock'))
    monkeypatch.setattr(ais.os, 'open', lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
    r = ais.AisRunner(ais.AisFeed(maplayer.TrackStore()))
    assert r._take_lock() is False and r.lock_fd is None
