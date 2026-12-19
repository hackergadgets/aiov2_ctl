"""A helper can import the engine before the GUI has initialised NumPy."""
import io

import pytest

from ops_agent import bootstrap, sdr
from tests.sdr_helpers import make_sdr


@pytest.fixture
def early_engine(monkeypatch):
    numpy = pytest.importorskip("numpy")
    # The other DSP fixtures inject sdr.np while tests are collected. Reproduce
    # the binding in the already cached module, then start the GUI worker.
    monkeypatch.setattr(sdr, "np", None)
    monkeypatch.setattr(bootstrap, "np", numpy)
    return make_sdr(), numpy


def test_spectrum_after_early_import(early_engine):
    radio, numpy = early_engine
    radio.panadapter_fd = io.BytesIO(bytes([129, 125]) * (radio.fft_size * 2))
    radio.read_panadapter()
    assert radio.initial_fft_done
    assert radio.spectrum and numpy.isfinite(radio.spectrum).all()


def test_fm_audio_after_early_import(early_engine):
    radio, numpy = early_engine
    radio.squelch_level = 0
    radio.squelch_open = True
    radio.set_modulation("WFM", 200)
    radio.audio_offset_hz = 0.0
    radio._reset_audio_dsp()
    t = numpy.arange(120000) / radio.sample_rate
    iq = numpy.exp(25j * numpy.sin(2 * numpy.pi * 1000 * t)).astype(numpy.complex64)
    samples = radio._demod_block(iq)
    assert numpy.isfinite(samples).all()
    assert numpy.max(numpy.abs(samples)) > 0.001
