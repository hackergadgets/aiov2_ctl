"""Regression tests for the Codex review fixes in the receive-only ops_gui panels.

These cover the behavioural guards (the Radio and Satellite tabs must not re-tune or force a recompute when
they are already open, and the Radio tab must not stop audio it does not own) and the live-colour fixes (the
notification labels repaint with the skin, and the map and GPS paint paths carry no fixed colour). A single
QApplication already exists from tests/conftest.py, so the widgets build without a screen.
"""
import inspect
from types import SimpleNamespace

from ops_gui import favourites_panel, files_panel, gps_panel, mapview, radio_tuner, satpass_panel, style


class FakeSDR:
    """The one shared receiver, mocked: it records tunes and audio start/stop so the lifecycle is checked
    without a dongle. FmRadio drives it through request_tune/set_modulation."""

    def __init__(self):
        self.freq_mhz = 98.0
        self.active = True                      # the dongle is powered while the radio panel is in use
        self.modulation = "WFM"                 # an FM receiver: the now-playing snapshot needs WFM
        self.audio_enabled = False
        self.band_profile_name = None
        self.preset_name = None
        self.tunes = 0
        self.audio_starts = 0
        self.audio_stops = 0

    def set_modulation(self, mode):
        self.modulation = mode

    def request_tune(self, mhz, recenter=False):
        self.tunes += 1
        self.freq_mhz = mhz

    def start_audio(self, mhz):
        self.audio_starts += 1
        self.audio_enabled = True

    def stop_audio(self):
        self.audio_stops += 1
        self.audio_enabled = False


def test_radio_activate_is_idempotent_and_does_not_retune():
    eng = FakeSDR()
    _widget, activate, deactivate = radio_tuner.build_panel(SimpleNamespace(sdr=eng))
    activate()
    assert eng.tunes == 1 and eng.audio_starts == 1
    activate()                                  # already showing: the guard must not re-tune (frozen scale)
    assert eng.tunes == 1 and eng.audio_starts == 1
    deactivate()


def test_radio_deactivate_only_stops_audio_it_owns():
    eng = FakeSDR()
    _widget, activate, deactivate = radio_tuner.build_panel(SimpleNamespace(sdr=eng))
    activate()
    deactivate()                                # we were active, so our audio stops
    assert eng.audio_stops == 1 and eng.audio_enabled is False
    eng.audio_enabled = True                    # another consumer (the SDR tab) now owns the audio
    deactivate()                                # a repeat deactivate must leave that audio running
    assert eng.audio_stops == 1 and eng.audio_enabled is True


def test_satpass_activate_does_not_recompute_when_already_open():
    panel, activate, deactivate = satpass_panel.build_panel(SimpleNamespace())
    calls = []
    panel.tick = lambda: calls.append(1)
    activate()
    assert calls == [1]
    activate()                                  # already open: the guard must not force another recompute
    assert calls == [1]
    deactivate()


def test_favourites_notification_repaints_with_the_skin(monkeypatch):
    win = SimpleNamespace(theme="dark")
    panel, _activate, _deactivate = favourites_panel.build_panel(win)
    panel._doc = {}
    monkeypatch.setattr(favourites_panel, "display_rows", lambda _doc: [{"label": "X", "group": "G"}])
    panel.note.setStyleSheet("color: #123456;")
    win.theme = "light"
    panel.refresh()                             # rows present, so _say is not called: refresh must still repaint
    assert "#123456" not in panel.note.styleSheet()
    assert style.TOKENS["light"]["muted"] in panel.note.styleSheet()


def test_files_notification_repaints_with_the_skin():
    win = SimpleNamespace(theme="dark")
    panel, _activate, _deactivate = files_panel.build_panel(win)
    panel.note.setStyleSheet("color: #123456;")
    win.theme = "light"
    panel._paint()
    assert "#123456" not in panel.note.styleSheet()
    assert style.TOKENS["light"]["muted"] in panel.note.styleSheet()


def test_map_paint_carries_no_fixed_colour():
    src = inspect.getsource(mapview.build)
    assert "#1b1d22" not in src                 # the unloaded-tile fill now reads the skin surface token
    assert "#202020" not in src                 # the attribution text now reads the skin text token
    assert "QColor(255, 255, 255, 200)" not in src
    assert "style.TOKENS" in src


def test_gnss_warning_line_reads_a_live_token():
    src = inspect.getsource(gps_panel.build_panel)
    assert "#ff7043" not in src                 # the jamming/spoofing line now reads the skin alert token
    assert "style.TOKENS" in src and "toast_hot" in src
