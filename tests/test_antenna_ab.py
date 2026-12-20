"""Antenna A/B comparison (#488): records, matching, warnings and the typed commands. No radio needed."""
import json
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from ops_gui import antenna_ab as ab  # noqa: E402
from ops_gui import sdr_panel as sp  # noqa: E402

SIG = (200.0, "manual", 29.7, 0, 0.0)


class FakeTest:
    low, high, channel_khz, modulation = 87.5, 108.0, 200, "WFM"

    def __init__(self, stations):
        self.stations = stations


def record(stations, signature=SIG, name=""):
    test = FakeTest([{"mhz": m, "best": b, "now": n, "floor": f} for m, b, n, f in stations])
    return ab.snapshot(test, signature, name=name, saved="2026-12-19 10:00")


def test_snapshot_skips_unread_and_returns_none_when_empty():
    rec = record([(88.1, 20.0, 18.0, -60.0), (90.0, None, None, -61.0)])
    assert [s["mhz"] for s in rec["stations"]] == [88.1]
    assert rec["signature"] == {"if_bw_khz": 200.0, "gain_mode": "manual", "gain_db": 29.7, "ppm": 0,
                                "converter_mhz": 0.0}
    assert rec["floor"] == -60.0
    assert ab.snapshot(FakeTest([]), SIG) is None


def test_save_load_round_trip(tmp_path):
    path = str(tmp_path / "d" / "antenna_ab.json")
    rec = record([(88.1, 20.0, 18.0, -60.0), (96.4, 12.5, 11.0, -59.0)])
    ab.save_record(path, "Whip", rec)
    loaded = ab.load_record(path, "whip")
    assert loaded["name"] == "Whip" and loaded["stations"] == rec["stations"]
    assert ab.list_names(path) == [("Whip", "2026-12-19 10:00", 2)]
    ab.save_record(path, "WHIP", record([(88.1, 1.0, 1.0, None)]))       # same antenna, replaced
    assert len(ab.load_all(path)) == 1
    with open(path) as f:
        assert "antennas" in json.load(f)


def test_bad_name_and_broken_file(tmp_path):
    path = str(tmp_path / "antenna_ab.json")
    try:
        ab.save_record(path, "two words", record([(88.1, 1.0, 1.0, None)]))
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
    with open(path, "w") as f:
        f.write("{not json")
    assert ab.load_all(path) == {} and ab.list_names(path) == []


def test_data_path_respects_xdg():
    assert ab.data_path({"XDG_DATA_HOME": "/x"}, "/h") == os.path.join("/x", "aiov2_ctl", "antenna_ab.json")
    assert ab.data_path({}, "/h") == os.path.join("/h", ".local", "share", "aiov2_ctl", "antenna_ab.json")


def test_compare_matches_within_a_channel():
    a = record([(88.1, 20.0, 18.0, -60.0), (96.4, 10.0, 9.0, -60.0), (101.0, 5.0, 5.0, -60.0)], name="A")
    b = record([(88.15, 23.0, 22.0, -58.0), (96.4, 9.0, 9.0, -58.0), (105.0, 8.0, 8.0, -58.0)], name="B")
    r = ab.compare(a, b)
    assert [(m, d) for m, _x, _y, d in r["rows"]] == [(88.1, 3.0), (96.4, -1.0)]
    assert r["only_a"] == [101.0] and r["only_b"] == [105.0]
    assert r["median"] == 1.0 and r["floor_diff"] == 2.0
    assert r["warnings"] == []


def test_compare_uses_now_when_best_missing_and_median_odd():
    a = record([(1.0, None, 4.0, None), (2.0, 1.0, 1.0, None), (3.0, 1.0, 1.0, None)])
    b = record([(1.0, 6.0, 6.0, None), (2.0, 2.0, 2.0, None), (3.0, 11.0, 11.0, None)])
    r = ab.compare(a, b)
    assert r["median"] == 2.0 and r["floor_diff"] is None


def test_signature_mismatch_and_agc_warn():
    a = record([(88.1, 20.0, 18.0, -60.0)])
    b = record([(88.1, 21.0, 18.0, -50.0)], signature=(200.0, "manual", 40.2, 0, 0.0))
    warn = ab.compare(a, b)["warnings"]
    assert len(warn) == 1 and "gain_db" in warn[0]
    c = record([(88.1, 21.0, 18.0, -50.0)], signature=(200.0, "auto", None, 0, 0.0))
    d = record([(88.1, 21.0, 18.0, -50.0)], signature=(200.0, "auto", None, 0, 0.0))
    assert any("Auto gain" in w for w in ab.compare(c, d)["warnings"])
    e = record([(120.0, 1.0, 1.0, None)])
    assert "No stations in common." in ab.compare(a, e)["warnings"]


def test_table_lines_fit_and_overflow():
    a = record([(88.0 + i, 10.0, 10.0, -60.0) for i in range(6)], name="whip")
    b = record([(88.0 + i, 12.0, 12.0, -61.0) for i in range(6)], name="dipole")
    r = ab.compare(a, b)
    lines, summary, warnings = ab.table_lines(r, rows_fit=2, columns=2)
    assert len(lines) == 3 and lines[0].count("MHz") == 2
    assert len(lines[1].split(" | ")[0]) == sp.AB_CELL_CHARS
    assert "median +2.0 dB" in summary and "floor -1.0 dB" in summary and "2 more" in summary
    assert warnings == []
    lines, summary, _ = ab.table_lines(r, rows_fit=10, columns=1)
    assert len(lines) == 7 and "more" not in summary


def test_parse_test_command():
    p = sp.parse_test_command
    assert p("test") == ("toggle", None)
    assert p("TEST save Whip") == ("save", "Whip")
    assert p("test cmp whip dipole") == ("cmp", ("whip", "dipole"))
    assert p("test compare a b") == ("cmp", ("a", "b"))
    assert p("test list") == ("list", None)
    assert p("test off") == ("off", None)
    for bad in ("test save", "test save a b", "test cmp a", "test save a/b", "test foo"):
        assert p(bad) == ("bad", None), bad
    for other in ("", "88.1", "ant 70", "testing", "ppm 3"):
        assert p(other) is None


def test_band_test_keeps_a_noise_floor():
    """A real BandTest pass records each station's floor beside its signal, for the snapshot."""
    t = sp.BandTest()
    t.state, t.sample_rate, t.channel_khz = "baseline", 2.4e6, 200
    n = 1024
    spectrum = np.full(n, -60.0)
    spectrum[n // 2 + 100: n // 2 + 110] = -20.0
    mhz = 100.0 + 105 * 2.4 / n
    st = {"mhz": mhz, "baseline": None, "now": None, "best": None}
    t.stations = [st]
    t.groups = [[st]]
    t.index, t.pass_started = 0, 0.0
    t.task = {"group": [st], "frames": [(spectrum, 100.0)]}
    t._finish_task(1.0)
    assert st["best"] is not None and st["best"] > 20
    assert abs(st["floor"] + 60.0) < 1.0
    rec = ab.snapshot(t, SIG)
    assert rec["stations"][0]["floor"] == round(st["floor"], 2)


def test_floor_uses_only_paired_channels_and_equal_gain():
    a = record([(88.1, 10, 10, -60), (92.1, 12, 12, -90)])
    b = record([(88.1, 12, 12, -58), (99.9, 20, 20, -45)])
    assert ab.compare(a, b)["floor_diff"] == 2
    b["signature"]["gain_mode"] = "auto"
    assert ab.compare(a, b)["floor_diff"] is None


def test_guided_comparison_repeats_centres_and_restores_audio(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication, QCheckBox
    from types import SimpleNamespace
    from tests.test_sdr_band_test import Air, GlueTests, SPREAD
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    panel, _, _ = sp.build_panel(SimpleNamespace(theme="dark"), QCheckBox)
    panel.resize(1280, 720)
    panel.sched_timer.stop()
    engine = GlueTests.Engine()
    engine.upconverter_mhz = 0.0
    engine.rf_gain_mode = "manual"
    engine.effective_rf_gain_db = lambda: 29.7
    panel.sdr = engine
    panel.entry.setText("test ab")
    panel.enter_freq()
    guide = panel.ab_dialog
    try:
        for name in ("Whip", "Dipole"):
            guide.name.setText(name)
            guide.begin()
            test = panel.band_test
            assert test.active and not engine.audio_enabled
            if name == "Dipole":
                assert test.state == "baseline"
                assert [row["mhz"] for row in test.stations] == centres
            air = Air(engine.freq_mhz, SPREAD)
            air.now = test.deadline - test.STALL
            air.run(test, 90, until=lambda run: run.state == "running")
            assert test.state == "running"
            centres = [row["mhz"] for row in test.stations]
            guide.advance()
            assert not test.active and engine.audio_enabled
            engine.pending_freq = None
            assert ab.load_record(ab.data_path(), name)["name"] == name
        assert guide.results.count() == 1 + len(centres)
        assert "Whip" in guide.note.text() and "Dipole" in guide.note.text()
        app.processEvents()
        assert guide.results.horizontalScrollBar().maximum() == 0
        assert guide.note.heightForWidth(guide.note.width()) <= guide.note.height()
        assert guide.grab().width() <= 1280 and guide.grab().height() <= 480
    finally:
        guide.reject()
        panel.sdr = None
        panel.deleteLater()
        app.processEvents()


def test_edge_match_labels_and_missing_fixed_gain():
    a = record([(88.1, 10, 8, -67.2)], name="Dipole-new")
    b = record([(88.2, 12, 8, -65.2)], name="Dipole-old")
    result = ab.compare(a, b)
    assert result["median"] == 2 and result["floor_diff"] == 2
    lines, summary, _ = ab.table_lines(result, 1)
    assert len(lines[0]) == len(lines[1]) == sp.AB_CELL_CHARS
    assert "A dB" in lines[0] and "B dB" in lines[0]
    assert "A Dipole-new, B Dipole-old" in summary
    a["signature"] = b["signature"] = {}
    result = ab.compare(a, b)
    assert result["floor_diff"] is None and "unknown" in result["warnings"][0]


def test_guided_save_never_replaces_new_or_damaged_results(tmp_path):
    path = tmp_path / "antennas.json"
    first = record([(88.1, 10, 8, -67.2)])
    ab.save_record(path, "Whip", first)
    for raw in (path.read_bytes(), b'{broken', b'[' * 4000 + b']' * 4000):
        path.write_bytes(raw)
        with pytest.raises(ValueError):
            ab.save_record(path, "WHIP", record([(88.1, 12, 8, -65.2)]), replace=False)
        assert path.read_bytes() == raw


def test_save_serialises_the_read_and_replacement(tmp_path, monkeypatch):
    import fcntl
    from ops_agent import persistence

    path = tmp_path / "antenna_ab.json"
    original_read = ab.load_all
    original_write = persistence.atomic_write_text
    observed = []

    def check_locked(stage, function):
        def checked(*args, **kwargs):
            other = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                observed.append(stage)
            finally:
                os.close(other)
            return function(*args, **kwargs)
        return checked

    monkeypatch.setattr(ab, "load_all", check_locked("read", original_read))
    monkeypatch.setattr(persistence, "atomic_write_text", check_locked("write", original_write))
    ab.save_record(path, "Whip", record([(88.1, 12, 8, -65.2)]), replace=False)
    assert observed == ["read", "write"]
    other = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(other)
