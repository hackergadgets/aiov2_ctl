"""Regressions for #489 review: mounting, position tagging, the stop race, nan and bucket maths."""
import io
import os
import threading
import time
import types

import pytest

from ops_agent import occupancy as occ

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_nan_bins_do_not_shift_the_frequencies_after_them():
    vals = ['nan', 'nan'] + ['-50'] * 30
    vals[20] = '-28'                                 # the carrier sits at bin 20
    line = '2026-11-17, 04:40:00, 100000000, 100320000, 10000.00, 100, ' + ', '.join(vals)
    best = max(occ.parse_sweep(line + '\n'), key=lambda p: p[1])
    assert best[0] == pytest.approx(100.2e6)


def test_heatmap_keeps_the_last_pass_whatever_the_bucket_count():
    s = occ.Session(100, 101, 250, started=0)
    for i in range(15):
        s.add(float(i), None, bytes([i, i, i, i]))
    _, times = occ.heatmap(s, 11)
    assert times[-1][1] == 14.0
    covered = sum(1 for t, _, _ in s.rows if any(a <= t <= b for a, b in times))
    assert covered == 15


def test_missing_rtl_power_is_a_runtime_error_not_a_crash():
    s = occ.Session(100, 101, 250, started=1)

    def run(argv, timeout):
        raise FileNotFoundError(2, 'No such file', 'rtl_power')

    rec = occ.Recorder(s, run=run, clock=lambda: 0, sleep=lambda x: None)
    with pytest.raises(RuntimeError, match='rtl_power'):
        rec.record(passes=1)


class FakeGPS:
    def __init__(self, live):
        self.live = live
        self.last_valid_tpv = {'mode': 3, 'lat': 10.0, 'lon': 20.0}    # kept after the fix is lost
        self.reads = 0

    def read(self):
        self.reads += 1
        return None

    def current_fix(self):
        return {'mode': 3, 'lat': 53.38, 'lon': -1.47} if self.live else None


def test_position_uses_only_a_live_fix():
    assert occ.gps_position(FakeGPS(True)) == (53.38, -1.47)
    assert occ.gps_position(FakeGPS(False)) is None
    assert occ.gps_position(None) is None


def test_cli_record_tags_passes_with_the_gps_position(tmp_path, monkeypatch):
    monkeypatch.setattr(occ, 'OCC_DIR', str(tmp_path))
    seen = {}

    class Rec:
        def __init__(self, session, interval=10.0, position=None, **kw):
            seen['position'] = position
            self.session = session

        def record(self, seconds=None):
            return 0

    monkeypatch.setattr(occ, 'Recorder', Rec)
    gps = FakeGPS(True)
    assert occ.main(['record', '--band', 'pmr446'], which=lambda n: '/usr/bin/rtl_power', out=io.StringIO(),
                    gps_factory=lambda: gps) == 0
    assert seen['position']() == (53.38, -1.47)
    assert gps.reads >= 1


def _app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_panel_position_ignores_a_stale_last_valid_tpv(tmp_path):
    _app()
    from ops_gui.occupancy_view import OccupancyPanel
    assert OccupancyPanel(gps=FakeGPS(False), folder=str(tmp_path))._position() is None
    holder = {'gps': None}
    panel = OccupancyPanel(gps=lambda: holder['gps'], folder=str(tmp_path))
    assert panel._position() is None
    holder['gps'] = FakeGPS(True)
    assert panel._position() == (53.38, -1.47)


def test_stop_waits_for_the_worker_before_start_is_offered_again(tmp_path):
    _app()
    from ops_gui.occupancy_view import OccupancyPanel
    gate, entered = threading.Event(), threading.Event()

    def run(argv, timeout):
        entered.set()
        gate.wait(5)
        return types.SimpleNamespace(stdout='', stderr='no data')

    panel = OccupancyPanel(folder=str(tmp_path))
    panel.start(run=run)
    assert entered.wait(5)
    worker = panel.thread
    panel.stop()
    assert not panel.start_btn.isEnabled()           # the old pass is still running
    panel.start(run=run)
    assert panel.thread is worker                    # no second recording overlapping the first
    gate.set()
    worker.join(5)
    assert not worker.is_alive()
    panel.refresh()
    assert panel.start_btn.isEnabled() and panel.recorder is None


def test_occupancy_tab_is_mounted():
    from ops_gui import data, helpview, resources, settings_sections, tool_index
    assert 'Occupancy' in data.tab_names({}, False, occupancy=True)
    assert 'Occupancy' not in data.tab_names({}, False)
    assert "Occupancy" in resources.CONSUMERS
    assert any(k == 'occupancy_on' for k, _, _ in settings_sections.PLATFORM_TOGGLES)
    assert 'Occupancy' in helpview.TAB_ICONS and 'Occupancy' in data.TAB_ICONS
    with open(os.path.join(ROOT, 'ops_gui', 'app.py'), encoding='utf-8') as f:
        src = f.read()
    assert 'self.pages["Occupancy"] = self.build_occupancy()' in src
    assert 'occupancy=bool(self.flag("occupancy_on"))' in src
    assert 'occupancy_view.OccupancyPanel(' in src


def test_same_second_preserves_both_logs_and_history_can_reopen_peak_position(tmp_path):
    from ops_gui.occupancy_view import OccupancyPanel
    first = occ.new_session('2m', folder=tmp_path, now=100)
    first.add(100, (51, 0), bytes(first.cols))
    first.add(110, (53, -1), bytes([80]) * first.cols)
    second = occ.new_session('2m', folder=tmp_path, now=100)
    assert first.path != second.path
    assert os.stat(first.path).st_mode & 0o077 == 0
    panel = OccupancyPanel(folder=tmp_path)
    panel.history.activated.emit(panel.history.findData(first.path))
    assert len(panel.chart.session.rows) == 2
    panel.chart.set_session(panel.chart.session, buckets=1)
    assert '53.00000, -1.00000' in panel.chart.readout()
    assert '20.0 dB' in panel.chart.readout()


def test_failed_append_does_not_report_a_saved_pass(tmp_path):
    session = occ.new_session('2m', folder=tmp_path)
    session.path = tmp_path
    with pytest.raises(OSError):
        session.add(0, None, bytes(session.cols))
    assert not session.rows


def test_real_start_button_and_cli_share_the_lock(tmp_path, monkeypatch):
    from ops_gui.occupancy_view import OccupancyPanel
    from ops_agent import sensors433
    monkeypatch.setattr(sensors433, '_lock_path', lambda: str(tmp_path / 'lock'))
    monkeypatch.setattr(occ, '_cli_gps', lambda: None)
    entered = threading.Event()
    gate = threading.Event()

    def sweep(recorder, argv, timeout):
        entered.set()
        gate.wait(4)
        return types.SimpleNamespace(stdout='', stderr='no data')

    monkeypatch.setattr(occ.Recorder, '_sweep', sweep)
    panel = OccupancyPanel(folder=tmp_path)
    panel.start_btn.click()
    try:
        assert entered.wait(2)
        assert not panel.history.isEnabled()
        out = io.StringIO()
        assert occ.main(['record', '--band', '2m'], which=lambda name: name, out=out) == 1
        assert 'SDR unavailable' in out.getvalue()
    finally:
        panel.stop()
        gate.set()
        panel.thread.join(4)
        panel.refresh()
    assert panel.history.isEnabled()
    os.close(occ.take_lock())


def test_invalid_range_fails_before_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(occ, 'OCC_DIR', str(tmp_path))
    for args in ([], ['--band', 'fm', '--hours', '0'], ['--lo', 'nan', '--hi', '100']):
        assert occ.main(['record', *args], which=lambda name: name, out=io.StringIO()) != 0
    assert not occ.sessions()


def test_replay_recovers_valid_rows_around_damage_without_inventing_positions(tmp_path):
    import json
    session = occ.Session(100, 101, 25, cols=1)
    path = tmp_path / 'replay.jsonl'
    session.save(path)
    session.add(1, (51, 1), b'\x01')
    with path.open('ab') as f:
        for t, pos in [(2, '53'), (3, [True, 1]), (4, [10 ** 400, 1]), (10 ** 400, None)]:
            f.write(json.dumps(dict(t=t, pos=pos, d='AQ==')).encode() + b'\n')
        f.write(b'\xff\n')
    session.add(5, (52, 2), b'\x02')
    saved = occ.load(path)
    assert [t for t, _, _ in saved.rows] == [1, 2, 3, 4, 5]
    assert occ.positions(saved) == [(51, 1), (52, 2)]


def test_day_of_passes_only_reports_position_for_cells_with_a_reading(tmp_path):
    from ops_gui.occupancy_view import OccupancyPanel
    session = occ.Session(100, 101, 25, cols=2)
    for i in range(24 * 360):
        session.add(i * 10, (51, 1), bytes([occ.NO_DATA, i % 72]))
    path = tmp_path / 'day.jsonl'
    session.save(path)
    panel = OccupancyPanel(folder=tmp_path)
    panel.chart.set_session(occ.load(path))
    assert len(panel.chart.matrix) == 120
    assert panel.chart.times[-1] == (85680, 86390)
    panel.chart.cur = [119, 0]
    assert 'no reading' in panel.chart.readout()
    assert '51.00000' not in panel.chart.readout()
    panel.chart.cur = [119, 1]
    assert '51.00000, 1.00000' in panel.chart.readout()


def test_replay_drains_oversized_line_and_reports_torn_passes(tmp_path):
    import json
    from ops_gui.occupancy_view import OccupancyPanel
    path = tmp_path / 'broken.jsonl'
    session = occ.Session(100, 101, 25, cols=1)
    session.save(path)
    session.add(1, None, b'a')
    with path.open('ab') as f:
        f.write(b' ' * (occ.MAX_LINE_BYTES + 1) * 3 + b'{"t":2,"d":"YQ=="}\n')
    session.add(3, None, b'b')
    with path.open('ab') as f:
        f.write(b'{"t":4')
    saved = occ.load(path)
    assert [t for t, _, _ in saved.rows] == [1, 3]
    assert 'damaged passes skipped: 2' in occ.report_text(saved)
    out = io.StringIO()
    assert occ.main(['show', str(path), '--json'], out=out) == 0
    assert json.loads(out.getvalue())['skipped_rows'] == 2
    panel = OccupancyPanel(folder=tmp_path)
    panel.open_saved(1)
    assert '2 skipped' in panel.busy.text()
    panel.close()


@pytest.mark.parametrize('header', [b'[' * 5000, b'x' * (occ.MAX_LINE_BYTES + 1),
                                    b'{"kind":"occupancy","v":1}'])
def test_unreadable_header_fails_cleanly(tmp_path, header):
    path = tmp_path / 'broken.jsonl'
    path.write_bytes(header)
    with pytest.raises(ValueError, match='occupancy header'):
        occ.load(path)


def test_large_replay_keeps_peak_fixes_and_bounded_rows(tmp_path):
    from ops_gui.occupancy_view import OccupancyPanel
    path = tmp_path / 'long.jsonl'
    s = occ.Session(100, 101, 25, cols=3)
    for i in range(1207):
        s.add(i, (53 if i == 1 else 52, -1), bytes([i % 2, i % 250, occ.NO_DATA]))
    s.save(path)
    with path.open('ab') as f:
        f.write(b'bad pass\n')
    panel = OccupancyPanel(folder=tmp_path)
    panel.open_saved(1)
    chart = panel.chart
    assert chart.row_count == 1207
    assert len(chart.session.rows) <= 120
    assert (chart.matrix, chart.times) == occ.heatmap(s, 120)
    assert '53.00000' in chart.readout()  # first of several equal peaks
    chart.cur = [0, 1]
    assert '52.00000' in chart.readout()
    chart.cur = [119, 2]
    assert 'no reading' in chart.readout()
    assert '1207 passes' in panel.busy.text() and '1 skipped' in panel.busy.text()
    chart.set_session(s)
    chart.cur = [0, 0]
    assert '53.00000' in chart.readout()
    panel.close()
