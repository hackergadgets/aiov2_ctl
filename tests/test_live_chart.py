"""Synthetic sweeps only. Check each displayed cell against the original passes."""
import random

from ops_agent import occupancy as occ


def test_incremental_chart_peaks_positions_and_duty():
    s = occ.Session(88, 108, 80, cols=12)
    rng = random.Random(489)
    live = occ.LiveChart(s)
    for n in (0, 1, 119, 120, 121, 222, 239, 240, 241, 501, 1001, 8640):
        for i in range(len(s.rows), n):
            row = bytes([occ.NO_DATA, 60, *rng.randbytes(10)])
            s.add(i*10, (51, -1) if i % 3 else None, row)
        (count, matrix, times, fixes), top = live.update()
        assert count == n and len(matrix) <= 120
        assert top == occ.busiest(s, 5)
        assert len(matrix) == len(times) == len(fixes) == (n+live.width-1)//live.width
        for i, cells in enumerate(matrix):
            rows = s.rows[i*live.width:(i+1)*live.width]
            assert times[i] == (rows[0][0], rows[-1][0])
            for c, db in enumerate(cells):
                valid = [r for r in rows if r[2][c] != occ.NO_DATA]
                if not valid:
                    assert db is None and fixes[i][c] is None
                else:
                    t, pos, row = max(valid, key=lambda r: r[2][c])
                    assert db == row[c] * occ.DB_STEP and fixes[i][c] == (t, pos)
        if n:
            assert fixes[0][1] == (0, None)


def test_refresh_only_reads_new_passes_and_preserves_old_snapshot():
    class Rows(list):
        def __getitem__(self, i):
            assert i >= first
            return super().__getitem__(i)

    first = 0
    s = occ.Session(88, 108, 80, cols=1)
    s.rows = Rows()
    live = occ.LiveChart(s)
    for i in range(121):
        s.add(i, None, bytes([20]))
    previous, _ = live.update()
    first = 121
    s.add(121, (51, -1), bytes([80]))
    current, _ = live.update()
    assert previous[3][-1][0] == (120, None)
    assert current[3][-1][0] == (121, (51, -1))


def test_panel_includes_pass_arriving_during_last_refresh(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication
    from ops_gui.occupancy_view import OccupancyPanel

    app = QApplication.instance() or QApplication([])
    panel = OccupancyPanel(folder=str(tmp_path))
    s = occ.Session(88, 108, 80, cols=1)
    s.add(1, None, bytes([8]))
    panel.recorder = SimpleNamespace(session=s, stopped=True, last_error="")
    panel.live = occ.LiveChart(s)
    panel.chart.set_session(None)
    running = [True]
    monkeypatch.setattr(panel, "running", lambda: running[0])
    original = panel.live.update

    def update():
        snapshot = original()
        if running[0]:
            s.add(2, (51, -1), bytes([100]))
            running[0] = False
        return snapshot

    monkeypatch.setattr(panel.live, "update", update)
    try:
        panel.refresh()
        assert panel.recorder and panel.chart.row_count == 1
        panel.refresh()
        assert panel.recorder is None and panel.chart.row_count == 2
        assert panel.chart.sources[-1][0] == (2, (51, -1))
    finally:
        panel.close()
        app.processEvents()
