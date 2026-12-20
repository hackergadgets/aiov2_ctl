"""
Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.

The VOR decoder against audio built for a known radial (converted from Spectral's test_vorrx), and the fox hunt.
"""
import numpy as np
import pytest

from ops_agent import vor
from ops_agent.foxhunt import FoxHunt


def err(got, want):
    return abs((got - want + 180) % 360 - 180)


def pcm(a):
    return (a * 32000).astype("<i2").tobytes()


@pytest.mark.parametrize("want", [0, 45, 90, 137, 180, 270, 359])
def test_known_radial(want):
    r = vor.bearing_from_audio(vor.synth(want, secs=1.0))
    assert err(r["radial"], want) < 1.0


def test_reciprocal():
    assert err(vor.bearing_from_audio(vor.synth(90, secs=1.0))["to"], 270) < 1.0


@pytest.mark.parametrize("noise,lim", [(0.01, 2.0), (0.05, 5.0), (0.15, 15.0)])
def test_noise(noise, lim):
    assert err(vor.bearing_from_audio(vor.synth(212, secs=1.0, noise=noise))["radial"], 212) < lim


def test_refusals():
    with pytest.raises(vor.Refused, match="widen"):
        vor.bearing_from_audio(vor.synth(45, secs=1.0, sub_depth=0.0))
    with pytest.raises(vor.Refused):
        vor.bearing_from_audio(vor.synth(45, secs=1.0, var_depth=0.0))
    with pytest.raises(vor.Refused):
        vor.bearing_from_audio(np.zeros(2400))
    with pytest.raises(vor.Refused):
        vor.bearing_from_audio(np.random.default_rng(1).normal(0, 0.2, 48000))


def test_streaming_overlapping():
    d = vor.Decoder(ident=False)
    a = pcm(vor.synth(123, secs=4.0))
    for i in range(0, len(a), 1473):          # odd sized packets, including a split sample
        d.feed(a[i:i + 1473])
    s = d.state()
    assert err(s["radial"], 123) < 1.0
    assert s["readings"] == 13                # first at 1 s, then every 0.25 s up to 4 s
    assert err(s["mean"], 123) < 1.0 and s["spread"] < 2.0
    assert s["err"] is None and s["block_secs"] == 1.0 and s["hop_secs"] == 0.25
    d.feed(pcm(vor.synth(123, secs=2.0, sub_depth=0.0)))
    s2 = d.state()
    assert "widen" in s2["err"] and err(s2["radial"], 123) < 1.0


def test_moving_radial():
    d = vor.Decoder(ident=False, hop_secs=1.0)
    for deg in (10, 20, 30, 40):
        d.feed(vor.synth(deg, secs=1.0))
    s = d.state()
    assert err(s["radial"], 40) < 1.5 and s["spread"] > 5


def test_ident_through_our_morse():
    a = vor.synth(90, secs=6.0, ident="DAL", wpm=12)
    d = vor.Decoder()
    for i in range(0, len(a), 4800):
        d.feed(a[i:i + 4800])
    d.ident.flush()
    assert "DAL" in d.state()["ident"]
    assert err(vor.bearing_from_audio(a[:48000])["radial"], 90) < 1.5


def test_bad_ident_is_not_swallowed():
    with pytest.raises(ValueError):
        vor.synth(0, secs=1.0, ident="D~L")


def test_true_bearing_and_radial_point():
    d = vor.Decoder(ident=False, variation_east=-1.0)
    d.feed(vor.synth(100, secs=1.0))
    assert err(d.state()["true"], 99) < 1.0
    lat, lon = vor.radial_point(53.0, -1.0, 90.0, 10.0)
    assert abs(lat - 53.0) < 0.01 and lon > -1.0
    assert vor.true_bearing(None, 1.0) is None


def test_module_says_receive_only():
    assert "nothing here transmits" in vor.__doc__ and "magnetic" in vor.__doc__
    assert (vor.SUBCARRIER, vor.DEVIATION, vor.TONE) == (9960.0, 480.0, 30.0)


def test_fox_trend_peak_heading():
    f = FoxHunt(smooth=1.0, clock=lambda: 0.0)
    for i in range(12):
        f.feed(-80 + i * 2, lat=53.0 + i * 0.0001, lon=-1.5)
    s = f.state()
    assert s["trend"] == "warmer" and s["peak_db"] == -58.0
    assert s["heading"] == 0.0 and s["trail_points"] == 12
    for i in range(12):
        f.feed(-60 - i * 2)
    assert f.state()["trend"] == "colder" and f.state()["below_peak_db"] == 24.0
    f.reset()
    assert f.state()["peak_db"] is None and f.state()["trail_points"] == 12


def test_fox_attenuator_and_tone():
    f = FoxHunt(smooth=1.0)
    assert f.feed(-1.0)["saturating"]
    f.set_attenuation(20)
    s = f.feed(-21.0)
    assert s["level_db"] == -1.0 and not s["saturating"] and s["trend"] == "steady"
    assert 300 <= s["tone_hz"] <= 1500


def test_fox_fix_from_gpsd_reading():
    from ops_gui import sdr_extras
    assert sdr_extras.fox_fix({"mode": 3, "lat": 53.38, "lon": -1.47}) == (53.38, -1.47)
    assert sdr_extras.fox_fix({"mode": 1, "lat": 53.38, "lon": -1.47}) is None
    assert sdr_extras.fox_fix({"mode": 2, "lat": float("nan"), "lon": 0.0}) is None
    assert sdr_extras.fox_fix({"mode": 2, "lat": 95.0, "lon": 0.0}) is None
    assert sdr_extras.fox_fix(None) is None


def test_fox_spectrum_meter_heading_and_fix_loss():
    from ops_gui import sdr_extras
    f = FoxHunt(smooth=1)
    f.feed_snr(15, (53, -1))
    state = f.feed_snr(12, (53, -0.999))
    assert state["heading"] == 90 and state["peak_db"] == 15
    assert not state["saturating"]
    assert "GPS 090" in sdr_extras.fox_meter_text(state)
    assert f.feed_snr(None, None)["heading"] is None
    assert f.feed_snr(10, (54, -1))["heading"] is None
    assert f.state()["trail_points"] == 3


def test_vor_through_am_channel(monkeypatch):
    from ops_agent import sdr
    from ops_gui import sdr_panel
    monkeypatch.setattr(sdr, "np", np)
    engine = sdr.SDR.__new__(sdr.SDR)
    engine.modulation = "AM"
    engine.audio_rate = 48000
    engine.sample_rate = 240000
    engine.if_bw_khz = sdr_panel.bw_limits("AM")[2]
    engine.audio_offset_hz = 0
    engine._dsp = engine._vor = None
    engine.vor_enabled = True
    engine.morse_enabled = False
    engine._squelch_update = lambda snr: None
    engine._agc = lambda audio: audio
    carrier = (1 + vor.synth(123, secs=2, rate=engine.sample_rate)).astype(np.complex64)
    for block in np.array_split(carrier, 40):
        engine._demod_block(block)
    assert err(engine.vor_state()["radial"], 123) < 2


def test_fox_meter_offscreen_without_listen(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication, QCheckBox
    from ops_gui import position, sdr_panel
    app = QApplication.instance() or QApplication([])
    win = SimpleNamespace(theme="dark")
    panel, _, _ = sdr_panel.build_panel(win, QCheckBox)
    try:
        engine = SimpleNamespace(foxhunt=FoxHunt(), pending_freq=None, changing_freq=False,
                                 recording_stopped=[], iq_recorder=None, audio_recorder=None, freq_mhz=145)
        fix = {"mode": 3, "lat": 53, "lon": -1}
        monkeypatch.setattr(position, "current", lambda win: fix)
        panel._frame_label = ""
        # The idle message owns the chart until the receiver starts.
        assert panel.view.message
        panel.show_fox_meter(True)
        assert panel.fox_meter.isHidden()
        panel.view.message = ""
        panel.view.snr = 20
        panel.refresh_extras(engine, True)
        assert panel.fox_meter.value() == 50
        assert not panel.fox_meter.isHidden()
        dark = panel.fox_meter.styleSheet()
        win.theme = "light"
        fix["lon"] += 0.001
        panel.refresh_extras(engine, False)
        if sdr_panel.colours("dark")["base"] != sdr_panel.colours("light")["base"]:
            assert panel.fox_meter.styleSheet() != dark
        assert sdr_panel.colours("light")["base"] in panel.fox_meter.styleSheet()
        assert engine.foxhunt.state()["trail_points"] == 1
        panel.refresh_extras(engine, True)
        assert "GPS 090" in panel.fox_meter.format()
        panel._frame_label = "STALE: last frame 5s ago"
        panel.refresh_extras(engine, False)
        assert "Waiting" in panel.fox_meter.format() and panel.fox_meter.value() == 0
    finally:
        panel.close()
