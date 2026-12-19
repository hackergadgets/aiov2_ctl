"""Tests for ops_gui.sat_doppler (Doppler following during a pass) and its wiring in the Satellites tab."""
import pytest

from ops_agent import satlib, satpass
from ops_gui import sat_doppler

ISS1 = "1 25544U 98067A   24001.50000000  .00016717  00000-0  30000-3 0  9990"
ISS2 = "2 25544  51.6400 200.0000 0005000  90.0000 270.0000 15.50000000400000"
LAT, LON = 53.38, -1.47
F0 = 145800000


def _fix(line):
    return line[:68] + str(satlib.tle_checksum(line))


@pytest.fixture(scope="module")
def iss_pass():
    sat = satpass.Satellite("ISS", _fix(ISS1), _fix(ISS2), use_package=False)
    ps = satpass.passes(sat, LAT, LON, start=sat.epoch, hours=24, min_el=0)
    return sat, max(ps, key=lambda q: q["max_el"])


def test_offset_words_and_clamp():
    assert sat_doppler.offset_words(0) == "no offset"
    assert sat_doppler.offset_words(1500) == "+1.5 kHz"
    assert sat_doppler.offset_words(-500) == "-0.5 kHz"
    assert sat_doppler.clamp_offset(1e9) == sat_doppler.OFFSET_LIMIT_HZ


def test_follow_tracks_shift_across_the_pass(iss_pass):
    sat, p = iss_pass
    f = sat_doppler.DopplerFollow(sat, F0, LAT, LON, aos=p["aos"], los=p["los"])
    first = f.step(p["aos"] + 30)
    assert first is not None and 1000 < first - F0 < 4000
    assert f.step(p["aos"] + 31) is None             # under RETUNE_HZ in a second: left alone
    late = f.step(p["los"] - 30)
    assert late is not None and -4000 < late - F0 < -1000
    assert f.step(p["los"] + 1) is None and f.finished(p["los"] + 1)
    assert "Following ISS on 145.79" in f.words("ISS")


def test_follow_waits_on_aos_frequency_before_the_pass(iss_pass):
    sat, p = iss_pass
    f = sat_doppler.DopplerFollow(sat, F0, LAT, LON, aos=p["aos"], los=p["los"])
    early, _, _ = f.target_hz(p["aos"] - 600)
    at_aos, _, _ = f.target_hz(p["aos"])
    assert early == at_aos


def test_manual_offset_is_added(iss_pass):
    sat, p = iss_pass
    f = sat_doppler.DopplerFollow(sat, F0, LAT, LON, aos=p["aos"], los=p["los"])
    base = f.step(p["tca"])
    assert f.nudge(2) == 1000.0
    f.tuned_hz = None
    assert abs(f.step(p["tca"]) - base - 1000.0) < 1e-3
    f.reset_offset()
    assert f.offset_hz == 0.0


def test_panel_follows_and_offsets_offscreen(iss_pass, monkeypatch, tmp_path):
    QtWidgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    from ops_gui import files_panel, satpass_panel
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    sat, p = iss_pass
    monkeypatch.setattr(files_panel, "store_roots",
                        lambda roots=None: {"satpass": (str(tmp_path / "none"), "sat", False)})
    monkeypatch.setattr(satpass_panel.satpass.TleCache, "refresh", lambda self, timeout=20: None)
    clock = {"t": p["aos"] + 30}
    monkeypatch.setattr(satpass_panel.time, "time", lambda: clock["t"])

    class Gps:
        def current_fix(self):
            return {"lat": LAT, "lon": LON, "alt": 0.0}

    class Sdr:
        active = True

        def __init__(self):
            self.calls = []

        def request_tune(self, mhz, recenter=True):
            self.calls.append((mhz, recenter))

    class Win:
        theme = "dark"
        gps = Gps()
        sdr = Sdr()

    widget, on, off = satpass_panel.build_panel(Win())
    widget._passes = [p]
    widget._sat_by_norad = {25544: sat}
    widget._last_compute = clock["t"]
    widget._compute_key = (round(LAT, 2), round(LON, 2), int(clock["t"] // 86400))
    widget._refresh_passes()
    widget.list.setCurrentRow(0)
    widget._tune()
    mhz, recenter = Win.sdr.calls[-1]
    assert recenter is True and 1000 < mhz * 1e6 - F0 < 4000
    assert widget.stop_b.isEnabled()
    before = len(Win.sdr.calls)
    widget.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_BracketRight, Qt.KeyboardModifier.NoModifier))
    assert len(Win.sdr.calls) == before + 1
    assert abs((Win.sdr.calls[-1][0] - mhz) * 1e6 - 500) < 50
    assert Win.sdr.calls[-1][1] is False
    assert "+0.5 kHz" in widget.status.text()
    clock["t"] = p["los"] - 30
    widget._follow_tick(clock["t"])
    assert Win.sdr.calls[-1][0] * 1e6 - F0 < -500
    clock["t"] = p["los"] + 5
    widget._follow_tick(clock["t"])
    assert "stopped following" in widget.status.text()
    assert not widget.stop_b.isEnabled()
    off()
    app.processEvents()
