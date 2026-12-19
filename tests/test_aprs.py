"""APRS receive: region frequencies, command lines, Direwolf CSV rows into the TrackStore, ageing."""
import os

from ops_agent import aprs, maplayer

HEADER = ('chan,utime,isotime,source,heard,level,error,dti,name,symbol,latitude,longitude,speed,course,altitude,'
          'frequency,offset,tone,system,status,telemetry,comment')


def test_region_frequencies():
    assert aprs.frequency_mhz() == 144.800
    assert aprs.frequency_mhz(1) == 144.800 and aprs.frequency_mhz(2) == 144.390
    assert aprs.frequency_mhz(1, 'gb') == 144.800
    assert aprs.frequency_mhz(3, 'NZ') == 144.575 and aprs.frequency_mhz(3, 'AU') == 145.175


def test_commands_are_argv_and_receive_only(tmp_path):
    assert aprs.rtl_fm_command(144.8) == ['rtl_fm', '-d', '0', '-f', '144800000', '-M', 'fm', '-s', '24000', '-']
    conf = aprs.write_config(str(tmp_path / 'dw.conf'))
    text = open(conf).read()
    for line in ('AGWPORT 0', 'KISSPORT 0', 'MYCALL NOCALL', 'ADEVICE stdin null'):
        assert line in text
    assert 'PTT' not in text.replace('no PTT', '') and 'IGSERVER' not in text
    argv = aprs.direwolf_command(conf, str(tmp_path))
    assert argv[0] == 'direwolf' and argv[-1] == '-' and '-l' in argv


def lines(*rows):
    return [HEADER] + list(rows)


def test_rows_into_store_and_age_out(tmp_path):
    clock = [100.0]
    store = maplayer.TrackStore(clock=lambda: clock[0])
    log = aprs.AprsLog(store, str(tmp_path), clock=lambda: clock[0])
    n = log.add_rows(lines(
        '0,1,t,M0ABC-9,M0ABC-9,50(10/5),,!,,/>,53.38,-1.47,12.0,90,120,,,,,,,on the move',
        '0,1,t,G4XYZ,G4XYZ,40,,;,HAMFEST,/E,53.40,-1.50,,,,,,,,,,rally today',
        '0,1,t,NOPOS,NOPOS,40,,>,,,,,,,,,,,,status only,,'))
    assert n == 3 and log.packets == 3
    recs = {r['key']: r for r in store.records()}
    car = recs['aprs:M0ABC-9']
    assert car['source'] == 'aprs' and car['kind'] == 'station' and car['speed_kn'] == 12.0
    assert car['altitude_m'] == 120.0 and car['symbol'] == '/>' and car['comment'] == 'on the move'
    assert recs['aprs:HAMFEST']['kind'] == 'object' and recs['aprs:HAMFEST']['details']['source'] == 'G4XYZ'
    assert 'aprs:NOPOS' not in recs and len(store.records(with_unplaced=True)) == 3
    clock[0] += maplayer.AGE_OUT_S + 1
    assert set(store.age_out()) == {'aprs:M0ABC-9', 'aprs:HAMFEST', 'aprs:NOPOS'}


def test_poll_follows_log_file(tmp_path):
    store = maplayer.TrackStore(clock=lambda: 0.0)
    log = aprs.AprsLog(store, str(tmp_path), clock=lambda: 0.0)
    path = tmp_path / '2026-12-18.log'
    path.write_text(HEADER + '\n0,1,t,M0ABC,M0ABC,5,,!,,/-,53.0,-1.0,,,,,,,,,,\n0,1,t,PART')
    assert log.poll(now=0.0) == 1
    with open(path, 'a') as f:
        f.write('IAL,PARTIAL,5,,!,,/-,52.0,-1.0,,,,,,,,,,\n')
    assert log.poll(now=0.0) == 1
    assert {r['key'] for r in store.records()} == {'aprs:M0ABC', 'aprs:PARTIAL'}


def test_historical_packets_keep_their_time(tmp_path):
    # Restarting the listener re-reads an existing daily log. Old packets must carry their logged
    # "utime", not the current time, so they age out instead of appearing freshly received.
    now = 1_000_000.0
    store = maplayer.TrackStore(clock=lambda: now)
    log = aprs.AprsLog(store, str(tmp_path), clock=lambda: now)
    old = now - maplayer.AGE_OUT_S - 100          # logged well before the restart
    added = log.add_rows(lines(
        '0,%d,t,M0OLD,M0OLD,5,,!,,/-,53.0,-1.0,,,,,,,,,,' % int(old)), now=now)
    assert added == 1
    rec = {r['key']: r for r in store.records()}['aprs:M0OLD']
    assert rec['last_seen'] == old                # the packet's own time, not now
    assert store.age_out(now) == ['aprs:M0OLD']   # so it is forgotten, not shown as current


def test_runner_pipes_without_shell(monkeypatch, tmp_path):
    from ops_agent import sdr, sensors433
    monkeypatch.setattr(sdr, 'load_rf_gain', lambda: ('auto', None))
    monkeypatch.setattr(sdr, 'load_ppm', lambda: 0)
    monkeypatch.setattr(sensors433, '_lock_path', lambda: str(tmp_path / 'lock'))
    calls = []

    class P:
        def __init__(self, argv, **kw):
            calls.append((argv, kw))
            self.stdout = FakeOut(['[0.4] M0ABC>APRS,WIDE1-1:!5323.00N/00128.00W>hello\n', 'other\n'])
            self.stderr = iter(())
            self.stdin = None

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    class Free:
        stdout = ''
    r = aprs.AprsRunner(str(tmp_path), popen=P, run=lambda *a, **k: Free())
    ok, msg = r.start()
    assert ok and '144.800 MHz' in msg
    assert calls[0][0][0] == 'rtl_fm' and calls[1][0][0] == 'direwolf'
    assert calls[1][1]['stdin'] is not None and 'shell' not in calls[1][1]
    assert os.path.isdir(r.log_dir)
    import time
    for _ in range(50):
        if r.raw:
            break
        time.sleep(0.01)
    assert list(r.raw) == ['M0ABC>APRS,WIDE1-1:!5323.00N/00128.00W>hello']
    r.procs = []
    r._drop_lock()


class FakeOut(list):
    def close(self):
        pass
