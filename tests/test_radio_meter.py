from types import SimpleNamespace

from ops_agent.fmradio import FmRadio, signal_fraction
from ops_gui.radio_tuner import meter_fraction
from ops_gui.sdr_panel import SpectrumFrames, SPECTRUM_STALE_AFTER


def test_live_fm_meter_uses_only_the_current_channel():
    eng = SimpleNamespace(modulation="WFM", pending_freq=None, freq_mhz=98.8, signal_db=None, panadapter_fd=object())
    radio = FmRadio(eng)
    frames = SpectrumFrames()
    panel = SimpleNamespace(sdr=eng, view=SimpleNamespace(snr=16.8), frames=frames)
    assert meter_fraction(panel, eng, radio, 10) == 0
    frames.bind(eng.panadapter_fd, [])
    frames.last_frame_at, frames.current = 10, True
    assert meter_fraction(panel, eng, radio, 10) == signal_fraction(16.8)
    assert meter_fraction(panel, eng, radio, 10 + SPECTRUM_STALE_AFTER + 1) == 0
    eng.pending_freq = 99.1
    assert meter_fraction(panel, eng, radio, 10) == 0
    eng.pending_freq = None
    for invalid in (float("nan"), float("inf"), None):
        panel.view.snr = invalid
        assert meter_fraction(panel, eng, radio, 10) == 0
    panel.view.snr = 25
    panel.sdr = object()
    assert meter_fraction(panel, eng, radio, 10) == 0


def test_meter_retires_previous_capture_before_next_display_tick():
    capture = object()
    eng = SimpleNamespace(modulation="WFM", pending_freq=None, freq_mhz=98.8, panadapter_fd=capture)
    radio = FmRadio(eng)
    frames = SpectrumFrames()
    panel = SimpleNamespace(sdr=eng, view=SimpleNamespace(snr=16.8), frames=frames)
    frames.bind(capture, [])
    frames.received(10)
    assert frames.accept(capture, [1, 2])
    assert meter_fraction(panel, eng, radio, 10) == signal_fraction(16.8)
    eng.panadapter_fd = None
    assert meter_fraction(panel, eng, radio, 10) == 0
    eng.panadapter_fd = object()
    assert meter_fraction(panel, eng, radio, 10) == 0
    frames.bind(eng.panadapter_fd, [])
    assert meter_fraction(panel, eng, radio, 10) == 0
    frames.received(10.1)
    assert frames.accept(eng.panadapter_fd, [3, 4])
    assert meter_fraction(panel, eng, radio, 10.1) == signal_fraction(16.8)
