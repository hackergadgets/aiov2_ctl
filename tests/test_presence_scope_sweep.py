"""Issue 508: the presence scope's bands, colour-blind safe method colours, the wedge-only sweep repaint and the
rule that a mark is never labelled with a person."""
import math
import os

import pytest

from ops_gui import presence_scope as ps


def test_band_of_boundaries():
    assert ps.band_of(0) == "near"
    assert ps.band_of(0.5) == "near"
    assert ps.band_of(3) == "near"
    assert ps.band_of(3.01) == "mid"
    assert ps.band_of(10) == "mid"
    assert ps.band_of(10.01) == "far"
    assert ps.band_of(500) == "far"
    for bad in (None, "x", float("nan")):
        assert ps.band_of(bad) == "far"


def test_band_radii_cover_dial():
    rings = ps.band_radii(200.0)
    assert [r[0] for r in rings] == ["near", "mid", "far"]
    assert rings[0][1] == 0.0 and rings[-1][2] == 200.0
    for (_, _, outer), (_, inner, _) in zip(rings, rings[1:]):
        assert outer == inner
    assert rings[0][2] == pytest.approx(ps.radius(3) * 200.0)
    assert rings[1][2] == pytest.approx(ps.radius(10) * 200.0)


def test_method_colours_distinct_and_okabe_ito():
    assert set(ps.METHOD_COLOURS) == {"wifi", "ble", "other"}
    cols = list(ps.METHOD_COLOURS.values())
    assert len(set(cols)) == len(cols)
    assert set(cols) <= set(ps.OKABE_ITO)
    assert ps.method_colour("wifi") == "#0072B2"
    assert ps.method_colour("wifi-dev") == "#0072B2"
    assert ps.method_colour("ble") == "#E69F00"
    assert ps.method_colour("csi") == ps.method_colour("unknown") == "#009E73"


def test_sweep_angle_turns_and_wraps():
    assert ps.sweep_angle(0) == 0.0
    assert ps.sweep_angle(1000) == pytest.approx(2.7)
    assert 0 <= ps.sweep_angle(10_000_000) < ps.TAU
    assert ps.sweep_angle(-5) == 0.0


def _wedge_points(a, R, cx, cy):
    for i in range(25):
        b = a - ps.SWEEP_WEDGE * i / 24
        yield cx + math.cos(b) * R, cy + math.sin(b) * R
    yield cx, cy


def test_sweep_wedge_rect_contains_current_and_previous_wedge():
    R, cx, cy = 200.0, 300.0, 220.0
    step = ps.sweep_phase_step()
    assert 0 < step < 1
    for n in range(0, 80):
        phase = (n * step) % 1.0
        x, y, w, h = ps.sweep_wedge_rect(phase, R, cx, cy)
        for a in (phase * ps.TAU, (phase - step) * ps.TAU):
            for px, py in _wedge_points(a, R, cx, cy):
                assert x <= px <= x + w and y <= py <= y + h
        # smaller than the widget the dial sits in: the point of the sweep item is a partial repaint
        assert w * h < (2 * R + 40) * (2 * R + 40) * 0.75


def test_sweep_alpha_spike_then_fade():
    assert ps.sweep_alpha(0) == pytest.approx(0.62)
    assert ps.sweep_alpha(1) == pytest.approx(0.0)
    vals = [ps.sweep_alpha(u / 20) for u in range(21)]
    assert all(a >= b for a, b in zip(vals, vals[1:]))


def test_scope_marks_are_anonymous_and_have_only_relative_bands():
    marks = [ps.scope_mark("Alice", level, "wifi", True) for level in (-50, -65, -85)]
    assert [mark[3] for mark in marks] == ["Wi-Fi near", "Wi-Fi mid", "Wi-Fi far"]
    assert "Alice" not in repr(marks)
    assert all(math.atan2(y, x) == pytest.approx(math.atan2(*marks[0][:2][::-1]))
               for x, y, *_ in marks)
    assert ps.scope_mark("Alice", -52, "ble", False)[3] == "BLE mid"
    for bad in (None, "x", float("nan"), 0, 1, -200):
        assert ps.scope_mark("Alice", bad, "wifi", True) is None


def _scope():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from unittest.mock import MagicMock, patch
    from ops_gui import sense
    with patch.object(sense, "read_levels", return_value={}), patch.object(sense, "air_available", return_value=False), \
            patch.object(sense, "csi_blocker", return_value=("Unavailable", "offline")):
        page = sense.build_page(MagicMock(theme="dark", presentation_suspended=False))
    return app, sense, type(page.scope)()


def test_scope_widget_repaints_only_wedge(monkeypatch):
    app, sense, scope = _scope()
    scope.resize(480, 400)
    dirty = []
    orig = scope.update

    def spy(*args):
        dirty.append(args)
        return orig(*args)

    monkeypatch.setattr(scope, "update", spy)
    scope.sweep_step()
    scope.sweep_step()
    assert dirty and all(len(a) == 1 for a in dirty)
    r = dirty[-1][0]
    assert r.width() * r.height() < 480 * 400
    # paints without error with a mark of each method
    scope.set_nodes([{"name": "wifi:aa", "label": "AP", "dbm": -50, "db": 3.0, "sure": True},
                     {"name": sense.sense_extra.BleLinks.PREFIX + "bb", "label": "", "dbm": -80, "db": 0.0,
                      "sure": False, "owner": "Alice"}], "movement")
    scope.grab()
    scope.show()
    assert not scope.sweep_timer.isActive()
    assert "Alice" not in repr(scope.nodes) and "wifi:aa" not in repr(scope.nodes)
    scope.live = True
    scope.sync_sweep()
    assert scope.sweep_timer.isActive()
    scope.hide()
    assert not scope.sweep_timer.isActive()
    app.processEvents()


def test_scope_caches_dial_and_rebuilds_marks_on_nodes():
    app, sense, scope = _scope()
    scope.resize(480, 400)
    scope.grab()
    dial, marks = scope._dial_cache, scope._marks_cache
    assert dial is not None and marks is not None
    scope.sweep_step()
    scope.grab()
    assert scope._dial_cache is dial and scope._marks_cache is marks      # a sweep step only blits
    scope.set_nodes([{"name": "wifi:aa", "label": "AP", "dbm": -50, "db": 3.0, "sure": True}], "calm")
    assert scope._marks_cache is None
    scope.grab()
    assert scope._dial_cache is dial and scope._marks_cache is not None
    scope.resize(500, 400)
    scope.grab()
    assert scope._dial_cache is not dial                                   # resized: the dial is drawn again
    assert "Direction unknown" in sense.SCOPE_CAPTION
    app.processEvents()


def test_unchanged_scope_reuses_layout_and_marks_and_clears_paused_wedge(monkeypatch):
    app, sense, scope = _scope()
    scope.resize(1280, 720)
    readings = [{"name": "wifi:fixture", "dbm": -63, "sure": True}]
    scope.set_nodes(readings, "calm")
    scope.live = True
    scope.show()
    try:
        scope.grab()
        marks, dial = scope._marks_cache, scope.dial()
        dirty = []
        monkeypatch.setattr(scope, "update", lambda *args: dirty.append(args))
        for _ in range(20):
            scope.set_nodes(readings, "calm")
        assert not dirty and scope._marks_cache is marks
        scope.sweep_step()
        assert scope.dial() is dial and len(dirty) == 1
        scope.live = False
        scope.sync_sweep()
        assert not scope.sweep_timer.isActive()
        assert len(dirty) == 2 and dirty[-1] == (scope.wedge_area(),)
        assert dirty[-1][0].width() < scope.width()
        scope.sync_sweep()
        assert len(dirty) == 2
        scope.set_nodes(readings, "movement")
        scope.grab()
        scope.set_nodes(readings, "movement")
        assert scope._marks_cache is None  # movement rings still advance
        scope.grab()
        monkeypatch.setattr(sense.style, "FONT_OVERRIDE", "DejaVu Sans Mono")
        scope.grab()
        assert scope.dial() is not dial
    finally:
        scope.close()
        app.processEvents()


@pytest.mark.parametrize("size", [(300, 300), (1280, 720)])
def test_scope_shows_relearning_when_carried_without_new_readings(size):
    app, sense, scope = _scope()
    scope.resize(*size)
    scope.set_nodes([], "calm")
    normal = scope.grab().toImage()
    scope.set_nodes([], sense.room3d.KIT_MOVING)
    carried = scope.grab().toImage()
    assert normal != carried
    assert not scope.sweep_timer.isActive()
    scope.close()
    app.processEvents()
