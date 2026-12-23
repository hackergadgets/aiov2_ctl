"""Folders an earlier run left in /tmp go at the next start, and moving parts rest behind a guide."""
import os
from types import SimpleNamespace

import pytest

from ops_gui import scratch, statusbar


def test_only_folders_of_programs_that_have_gone_are_removed(tmp_path):
    names = ("ops-flipper-p11-abc", "ace-inputs-p11-a_b", "ops-flipper-p22-abc", "ops-flipper-abc", "someone-p11-abc")
    for name in names:
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.png").write_text("x")
    (tmp_path / "ops-flipper-p11-file").write_text("x")
    keep = tmp_path / "keep"
    keep.mkdir()
    (tmp_path / "ops-flipper-p11-link").symlink_to(keep)
    assert scratch.sweep(tmp_path, alive=lambda pid: pid == 22) == 2
    assert {p.name for p in tmp_path.iterdir()} == set(names[2:]) | {"ops-flipper-p11-file", "ops-flipper-p11-link", "keep"}


def test_this_programs_own_folder_is_kept(tmp_path):
    mine = tmp_path / (scratch.prefix("ops-flipper-") + "abc")
    mine.mkdir()
    assert scratch.running(os.getpid()) and scratch.sweep(tmp_path) == 0 and mine.is_dir()
    assert scratch.sweep(tmp_path / "missing") == 0


def test_the_status_line_holds_still_behind_a_card():
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    win = widgets.QWidget()
    ticker = statusbar.radio_ticker(win)
    ticker.period = 100
    shown = [True]
    win.tour_overlay = SimpleNamespace(isVisible=lambda: shown[0])
    ticker.advance()
    assert ticker.offset == 0
    shown[0] = False
    ticker.advance()
    assert ticker.offset == 2
    win.tour_overlay = None
    ticker.advance()
    assert ticker.offset == 4
    win.deleteLater()
    app.processEvents()


def test_the_edge_lights_rest_behind_a_card(monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import edge_glow
    app = widgets.QApplication.instance() or widgets.QApplication([])
    win = widgets.QWidget()
    win.resize(1280, 720)
    glow = edge_glow.EdgeGlow(win)
    monkeypatch.setattr(glow, "_traffic", lambda name: True)
    win.show()
    app.processEvents()
    try:
        glow._sync_motion()
        assert glow._pulse.isActive()
        win.tour_overlay = object()
        glow._sync_motion()
        assert not glow._pulse.isActive()
        win.tour_overlay = None
        glow._sync_motion()
        assert glow._pulse.isActive()
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()
