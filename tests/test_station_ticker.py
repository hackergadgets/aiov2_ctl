"""The bottom station cell uses held state only, with no device or audio access."""
import pytest

from ops_gui import statusbar, style


def test_owner_hides_duplicate_tuner_even_when_paused_or_stopped():
    state = {"sdr": {"mhz": 98.8}, "decoders": [{"key": "dab", "status": "Working"}]}
    radio = {"playing": True, "station": "Local\nFM", "frequency": 98.8}
    assert statusbar.radio_line(state, radio) == "▶ Local FM  98.80 MHz   ▶ DAB"
    assert "  HOLD" in statusbar.radio_line({"sdr": {"scanning": True, "holding": True}}, radio)
    assert statusbar.radio_line(state, dict(radio, playing=False)) == "▶ DAB"
    assert statusbar.radio_line(state, None) == "▶ DAB   ▶ LISTEN 98.800 MHz"
    assert statusbar.radio_line({}, dict(radio, station="")) == "▶ FM radio  98.80 MHz"


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_bottom_bar_overflow_and_stopping(theme, monkeypatch):
    # Another window on the same worker may have selected a Spectral look.
    monkeypatch.setattr(style, "SPECTRAL", None)
    monkeypatch.setattr(style, "DEPTH_CONTROLS", False)
    monkeypatch.setattr(style, "FONT_OVERRIDE", None)
    monkeypatch.setattr(style, "_MODE", theme)
    monkeypatch.setattr(style, "TOKENS", style.BASE_TOKENS)
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    bar = widgets.QFrame()
    bar.setObjectName("statusbar")
    bar.setStyleSheet(style.stylesheet(theme))
    bar.setFixedSize(640, 24)
    row = widgets.QHBoxLayout(bar)
    row.setContentsMargins(6, 0, 6, 0)
    row.addWidget(widgets.QLabel("Help"), 1)
    ticker = statusbar.radio_ticker(bar)
    row.addWidget(ticker, 1)
    row.addWidget(widgets.QLabel("Board"))
    row.addWidget(widgets.QLabel("CPU"), 3)
    bar.show()
    try:
        app.processEvents()
        assert ticker.isHidden()
        radio = {"playing": True, "station": "<FM> & " + "Long station " * 8, "frequency": 98.8}
        ticker.set_playback(radio)
        app.processEvents()
        assert ticker.isVisible() and ticker.timer.isActive()
        assert bar.width() == 640 and 0 < ticker.width() < 320
        assert ticker.palette().windowText().color().name() == style.TOKENS[theme]["text"]
        assert "&lt;FM&gt;" in ticker.toolTip()
        before = ticker.grab().toImage()
        ticker.advance()
        assert ticker.grab().toImage() != before
        ticker.set_playback(radio)
        assert ticker.offset > 0
        ticker.set_motion(False)
        assert not ticker.timer.isActive()
        ticker.set_motion(True)
        assert ticker.timer.isActive()
        bar.hide()
        assert not ticker.timer.isActive()
        bar.show()
        app.processEvents()
        assert ticker.timer.isActive()
        ticker.set_playback(dict(radio, playing=False, status="Stopped"))
        assert ticker.isHidden() and not ticker.text() and not ticker.timer.isActive()
        ticker.set_playback(None)
        ticker.set_state({"decoders": [{"key": "dab", "status": "Working"}]})
        app.processEvents()
        assert ticker.text() == "▶ DAB" and not ticker.timer.isActive()
        ticker.set_state({})
        assert ticker.isHidden()
    finally:
        bar.close()
