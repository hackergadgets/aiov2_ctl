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
