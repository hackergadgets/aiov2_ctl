"""Long-term spectrum occupancy (#489): sweep argv, rtl_power parsing, the compact store and the heatmap."""
import os
import subprocess
import types

import pytest

from ops_agent import occupancy as occ


def fake_csv(lo_hz, hi_hz, step, on=(), jitter=0.0):
    """rtl_power output in the shape of Spectral's test stub (test/police/stubs/rtl_power), deterministic."""
    out, h = [], lo_hz
    while h < hi_hz:
        h2 = min(hi_hz, h + 1.6e6)
        vals = []
        for i in range(int((h2 - h) / step)):
            fz = h + i * step
            v = -50 + jitter * ((i % 3) - 1)
            if any(abs(fz - c) < step for c in on):
                v += 22
            vals.append('%.2f' % v)
        out.append('2026-11-17, 04:40:00, %d, %d, %.2f, 100, %s' % (h, h2, step, ', '.join(vals)))
        h = h2
    return '\n'.join(out) + '\n'


def test_sweep_argv_matches_spectral():
    assert occ.sweep_argv(118, 137, 25, '40') == [
        'rtl_power', '-f', '118000k:137000k:25k', '-i', '1', '-1', '-g', '40', '-c', '20%', '-']


def test_parse_finds_carrier_over_floor_and_drops_hop_centre():
    text = fake_csv(446.0e6, 447.6e6, 6250, on=[446.00625e6])
    pts = occ.parse_sweep(text)
    assert pts
    best = max(pts, key=lambda p: p[1])
    assert abs(best[0] - 446.00625e6) < 6250 and best[1] == pytest.approx(22, abs=0.1)
    mid = 446.8e6
    assert all(abs(f - mid) > 2 * 6250 for f, _ in pts)


def test_parse_ignores_junk():
    assert occ.parse_sweep('garbage\n,,,\n') == []
    assert occ.parse_sweep('') == []


def test_row_is_one_byte_per_column_with_no_data_marker():
    row = occ.to_row([(100.5e6, 12.0)], 100.0, 101.0, 4)
    assert len(row) == 4
    assert row[2] == 48 and row[0] == occ.NO_DATA


def test_spur_detection():
    assert occ.is_spur(144.0e6, 12500)          # 5 x 28.8 MHz
    assert not occ.is_spur(145.5e6, 12500)


def test_position_from_tpv():
    assert occ.position_from_tpv({'mode': 3, 'lat': 53.381234567, 'lon': -1.47}) == (53.38123, -1.47)
    assert occ.position_from_tpv({'mode': 1, 'lat': 1, 'lon': 1}) is None
    assert occ.position_from_tpv(None) is None


def test_recorder_round_trip_heatmap_and_busiest(tmp_path):
    s = occ.new_session('pmr446', folder=str(tmp_path), now=1000.0)
    clock = types.SimpleNamespace(t=1000.0)
    n = {'i': 0}

    def run(argv, timeout):
        assert argv[0] == 'rtl_power'
        lo, hi, _ = argv[2].split(':')
        lo, hi = float(lo[:-1]) * 1e3, float(hi[:-1]) * 1e3
        n['i'] += 1
        on = [446.00625e6] + ([446.15625e6] if n['i'] % 2 else [])
        return types.SimpleNamespace(stdout=fake_csv(lo, hi, 6250, on), stderr='', returncode=0)

    def sleep(sec):
        clock.t += sec

    rec = occ.Recorder(s, run=run, clock=lambda: clock.t, sleep=sleep,
                       position=lambda: (53.38, -1.47), interval=10)
    assert rec.record(passes=6) == 6
    back = occ.load(s.path)
    assert len(back.rows) == 6 and back.rows[0][1] == (53.38, -1.47)
    m, times = occ.heatmap(back, 3)
    assert len(m) == 3 and len(m[0]) == back.cols and times[0][0] == 1000.0
    top = occ.busiest(back, 10)
    assert abs(top[0]['mhz'] - 446.006) < 0.01 and top[0]['duty'] == 1.0
    assert any(abs(b['mhz'] - 446.156) < 0.01 and b['duty'] == pytest.approx(0.5) for b in top)
    assert occ.positions(back) == [(53.38, -1.47)]
    assert 'PMR446' in occ.report_text(back)
    assert os.path.getsize(s.path) < 6000


def test_torn_last_line_is_skipped(tmp_path):
    s = occ.Session(100, 101, 250, name='x', started=1)
    s.add(1, None, bytes([0, 1, 2, 3]))
    p = str(tmp_path / 'a.jsonl')
    s.save(p)
    with open(p, 'a') as f:
        f.write('{"t": 2, "d": "AAA')
    assert len(occ.load(p).rows) == 1


def test_recorder_raises_after_three_failures():
    s = occ.Session(100, 101, 250, started=1)
    rec = occ.Recorder(s, run=lambda a, timeout: types.SimpleNamespace(stdout='', stderr='usb_open error -3'),
                       clock=lambda: 0, sleep=lambda x: None)
    with pytest.raises(RuntimeError, match='usb_open'):
        rec.record(passes=5)


def test_recorder_timeout_message():
    s = occ.Session(100, 101, 250, started=1)

    def run(a, timeout):
        raise subprocess.TimeoutExpired(a, timeout)

    rec = occ.Recorder(s, run=run, clock=lambda: 0, sleep=lambda x: None)
    with pytest.raises(RuntimeError, match='hung'):
        rec.record(passes=1)


def test_cli_missing_tool_hint(capsys, tmp_path):
    import io
    out = io.StringIO()
    assert occ.main(['record', '--band', 'airband'], which=lambda n: None, out=out) == 3
    assert 'apt install rtl-sdr' in out.getvalue()


def test_unknown_band():
    with pytest.raises(ValueError):
        occ.new_session('nope')


def test_heatmap_widget_arrow_keys(tmp_path):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ops_gui.occupancy_view import OccupancyHeatmap, OccupancyPanel
    s = occ.Session(100, 101, 250, started=1)
    for i in range(4):
        s.add(1 + i * 10, (53.0, -1.0), bytes([0, 60, occ.NO_DATA, 120]))
    w = OccupancyHeatmap()
    w.resize(200, 100)
    w.set_session(s)
    w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier))
    assert w.cur == [0, 1]
    assert '15.0 dB' in w.readout() and '53.00000' in w.readout()
    w.grab()
    panel = OccupancyPanel(folder=str(tmp_path))
    panel.grab()
    assert panel.band.count() == len(occ.BANDS)
