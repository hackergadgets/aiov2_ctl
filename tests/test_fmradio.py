"""Pure-logic tests for the retro FM radio (#512): band maths, snap and favourites, no screen or dongle."""
import os

import pytest

from ops_agent import fmradio
from tests._settle import restyle


# ---- band arithmetic -----------------------------------------------------------------------------

def test_clamp_holds_the_band():
    assert fmradio.clamp(80.0) == fmradio.FM_BAND_LOW_MHZ
    assert fmradio.clamp(120.0) == fmradio.FM_BAND_HIGH_MHZ
    assert fmradio.clamp(98.8) == 98.8


def test_snap_step_rounds_to_the_grid():
    assert fmradio.snap_step(98.83) == 98.8
    assert fmradio.snap_step(98.86) == 98.9
    # The grid is measured from the bottom of the band, so odd tenths land cleanly.
    assert fmradio.snap_step(87.54) == 87.5
    assert fmradio.snap_step(107.97) == 108.0


def test_step_up_and_down_one_click():
    assert fmradio.step_freq(98.8, 1) == 98.9
    assert fmradio.step_freq(98.8, -1) == 98.7


def test_step_wraps_round_the_band_ends():
    assert fmradio.step_freq(108.0, 1) == fmradio.FM_BAND_LOW_MHZ
    assert fmradio.step_freq(87.5, -1) == fmradio.FM_BAND_HIGH_MHZ


def test_in_band():
    assert fmradio.in_band(87.5)
    assert fmradio.in_band(108.0)
    assert not fmradio.in_band(87.4)
    assert not fmradio.in_band(108.1)


# ---- snap to strong station ----------------------------------------------------------------------

def _cands(*pairs):
    return [{"freq_mhz": f, "db": db} for f, db in pairs]


def test_next_strong_picks_nearest_ahead():
    cands = _cands((90.0, 20), (98.8, 25), (102.2, 30), (106.0, 4))
    assert fmradio.next_strong(96.0, 1, cands) == 98.8
    assert fmradio.next_strong(100.0, -1, cands) == 98.8


def test_next_strong_ignores_weak_peaks():
    cands = _cands((99.0, 3.0), (103.0, 30.0))
    # 99.0 is below the threshold, so seeking up from 98 skips it.
    assert fmradio.next_strong(98.0, 1, cands, min_db=8.0) == 103.0


def test_next_strong_wraps_when_nothing_ahead():
    cands = _cands((90.0, 20), (92.0, 22))
    # Seeking up from the top finds nothing ahead, so it wraps to the lowest strong station.
    assert fmradio.next_strong(105.0, 1, cands) == 90.0


def test_next_strong_none_when_all_weak():
    assert fmradio.next_strong(98.0, 1, _cands((99.0, 1.0), (101.0, 2.0))) is None


def test_signal_fraction():
    assert fmradio.signal_fraction(None) == 0.0
    assert fmradio.signal_fraction(0.0) == 0.0
    assert fmradio.signal_fraction(40.0, full_db=40.0) == 1.0
    assert fmradio.signal_fraction(80.0, full_db=40.0) == 1.0
    assert fmradio.signal_fraction(20.0, full_db=40.0) == 0.5


# ---- favourites store ----------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    return fmradio.FavouritesStore(path=str(tmp_path / "fm_favourites.json"), defaults=[])


def test_favourites_roundtrip_and_atomic_file(store):
    store.add(98.8, "Radio 1")
    assert os.path.exists(store.path)
    again = fmradio.FavouritesStore(path=store.path, defaults=[])
    assert again.load() == [{"f": 98.8, "n": "Radio 1"}]


def test_favourites_add_dedupes_and_sorts(store):
    store.add(102.2, "Smooth")
    store.add(88.1, "Radio 2")
    store.add(102.2, "Smooth Radio")        # same frequency, new label
    assert store.load() == [{"f": 88.1, "n": "Radio 2"}, {"f": 102.2, "n": "Smooth Radio"}]


def test_favourites_snap_and_band_guard(store):
    store.add(98.83, "off grid")             # snaps to 98.8
    store.add(70.0, "out of band")           # rejected
    assert store.load() == [{"f": 98.8, "n": "off grid"}]


def test_favourites_remove_and_toggle_and_contains(store):
    store.add(98.8, "Radio 1")
    assert store.contains(98.8)
    store.remove(98.8)
    assert not store.contains(98.8)
    store.toggle(100.6, "Classic")
    assert store.contains(100.6)
    store.toggle(100.6)
    assert not store.contains(100.6)


def test_favourites_seed_defaults_on_first_load(tmp_path):
    seeded = fmradio.FavouritesStore(path=str(tmp_path / "fav.json"),
                                     defaults=[{"f": 99.9, "n": "Seed"}])
    assert seeded.load() == [{"f": 99.9, "n": "Seed"}]


def test_clean_name_trims_and_bounds():
    # Control characters (tab) are dropped, surrounding whitespace trimmed.
    assert fmradio.clean_name("  Radio\t1  ") == "Radio1"
    assert len(fmradio.clean_name("x" * 100)) == fmradio.NAME_LEN


# ---- FmRadio coordination over a fake engine (still no screen or dongle) -------------------------

class FakeSDR:
    """A stand-in for ops_agent.sdr.SDR: records what the radio asks of it, holds no DSP."""
    BAND_PROFILES = [{"name": "FM BC", "modulation": "WFM", "if_bw_khz": 200,
                      "range_low_mhz": 87.5, "range_high_mhz": 108.0}]

    def __init__(self):
        self.active = True
        self.freq_mhz = 98.0
        self.band_profile_name = None
        self.preset_name = "something"
        self.modulation = "AM"
        self.signal_db = 24.0
        self._candidates = []
        self._rds = {"ps": "BBC R1", "stereo": True, "radiotext": "Now playing"}

    def set_modulation(self, mod, if_bw_khz=None):
        self.modulation = mod

    def request_tune(self, mhz, recenter=True):
        self.freq_mhz = mhz

    def station_scan_candidates(self, limit=16, profile=None, remember=False):
        return list(self._candidates)

    def rds_state(self):
        return dict(self._rds)


@pytest.fixture
def radio(tmp_path):
    store = fmradio.FavouritesStore(path=str(tmp_path / "fav.json"), defaults=[])
    return fmradio.FmRadio(FakeSDR(), favourites=store)


def test_radio_tune_sets_wfm_and_fm_band(radio):
    radio.tune(99.834)
    assert radio.mhz == 99.8
    assert radio._sdr.modulation == "WFM"
    assert radio._sdr.band_profile_name == "FM BC"
    assert radio._sdr.preset_name is None


def test_radio_step_buttons(radio):
    radio.tune(98.8)
    assert radio.tune_up() == 98.9
    assert radio.tune_down() == 98.8


def test_radio_seek_uses_engine_candidates(radio):
    radio._sdr._candidates = _cands((98.8, 30.0), (102.2, 28.0))
    radio.tune(96.0)
    assert radio.seek_up() == 98.8
    assert radio.mhz == 98.8


def test_radio_seek_returns_none_when_nothing_strong(radio):
    radio._sdr._candidates = _cands((98.8, 2.0))
    radio.tune(96.0)
    assert radio.seek_up() is None


def test_radio_surfaces_rds_name_and_stereo(radio):
    assert radio.station_name() == "BBC R1"
    assert radio.stereo() is True
    assert radio.radiotext() == "Now playing"


def test_radio_signal_fraction(radio):
    assert radio.signal_fraction(full_db=48.0) == 0.5


def test_radio_toggle_favourite_uses_rds_name(radio):
    radio.tune(98.8)
    radio.toggle_favourite()
    assert radio.is_favourite()
    assert radio.list_favourites() == [{"f": 98.8, "n": "BBC R1"}]


@pytest.mark.parametrize("skin", [None, "orbiter"])
def test_radio_cassette_face_and_native_keys(store, monkeypatch, skin):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtTest import QSignalSpy, QTest
    from PyQt6.QtCore import QPoint, QRect, Qt
    from ops_gui import ace_controls, radio_tuner, style

    app = QApplication.instance()
    old_skin, old_depth, old_theme = style.SPECTRAL, style.DEPTH_CONTROLS, style.theme()
    old_sheet = app.styleSheet()
    store.add(102.2, "Smooth")
    monkeypatch.setattr(fmradio, "FavouritesStore", lambda: store)
    eng = FakeSDR()
    calls = []
    paint = ace_controls.paint_cassette

    def record(painter, rect, items, **kwargs):
        calls.append(items)
        paint(painter, rect, items, **kwargs)

    monkeypatch.setattr(ace_controls, "paint_cassette", record)
    panel = None
    try:
        style.set_spectral(skin)
        style.set_depth_controls(False)
        restyle(app, sheet=style.stylesheet("dark"))
        panel, activate, deactivate = radio_tuner.build_panel(SimpleNamespace(sdr=eng))
        panel.resize(1280, 480)
        panel.show()
        activate()
        for depth in (False, True, False):
            style.set_depth_controls(depth)
            restyle(app, sheet=style.stylesheet("dark"))
            panel.tick()
            app.processEvents()
            calls.clear()
            panel.grab()
            assert bool(calls) == depth
            assert panel.size().width() == 1280 and panel.height() == 480
            assert panel.receiver.height() >= 460
            assert panel.dial.width() > 600
            assert all(speaker.height() > 160 for speaker in panel.speakers)
            assert panel.receiver.geometry().bottom() < panel.height()
            def bounds(widget):
                return QRect(widget.mapTo(panel, QPoint()), widget.size())

            controls = [panel.dial, panel.freq_label, panel.cassette_window, panel.transport,
                        panel.preset_name, panel.remove, panel.presets_scroll, *panel.speakers]
            assert all(panel.rect().contains(bounds(widget)) for widget in controls)
            for i, widget in enumerate(controls):
                assert all(not bounds(widget).intersects(bounds(other)) for other in controls[i + 1:])
            assert bounds(panel.transport).top() > bounds(panel.freq_label).bottom()
            assert bounds(panel.transport).bottom() < bounds(panel.presets_scroll).top()
            panel.resize(1280, 360)  # Leave room for the main window tabs and status bar.
            app.processEvents()
            assert panel.height() == 360
            assert all(panel.rect().contains(bounds(widget)) for widget in controls)
            panel.resize(1280, 480)
            app.processEvents()
            if depth:
                assert panel.transport.height() == 48
                assert len(calls[-1]) == 5
                buttons = panel.transport.keys
                assert all(a.geometry().right() + 1 == b.geometry().left()
                           for a, b in zip(buttons, buttons[1:]))
                QTest.mousePress(buttons[1], Qt.MouseButton.LeftButton)
                panel.grab()
                assert calls[-1][1][1]
                QTest.mouseRelease(buttons[1], Qt.MouseButton.LeftButton)
                assert eng.freq_mhz == 98.1
                QTest.mouseClick(panel.save, Qt.MouseButton.LeftButton)
                assert panel.save.text() == "★ Overwrite"
                assert store.contains(98.1)
                QTest.mouseClick(panel.step, Qt.MouseButton.LeftButton)
                assert panel.step.text() == "Fine · 10 kHz"
                QTest.keyClick(panel, Qt.Key.Key_Right)
                assert eng.freq_mhz == 98.11
                assert panel.freq_label.text() == "98.11"
                panel.preset_name.setText("Fine station")
                QTest.mouseClick(panel.save, Qt.MouseButton.LeftButton)
                assert store.contains(98.11)
                panel.preset_name.setText("Renamed")
                QTest.keyClick(panel.preset_name, Qt.Key.Key_Return)
                assert {"f": 98.11, "n": "Renamed"} in store.load()
                QTest.mouseClick(panel.remove, Qt.MouseButton.LeftButton)
                assert not store.contains(98.11)
                assert store.contains(98.1)
                preset = next(b for f, b in panel._preset_buttons if f == 102.2)
                QTest.mouseClick(preset, Qt.MouseButton.LeftButton)
                assert eng.freq_mhz == 102.2
                assert preset.isChecked()
                eng._candidates = _cands((102.2, 30), (104.5, 28))
                finished = QSignalSpy(panel.dial.motion.finished)
                QTest.keyClick(panel, Qt.Key.Key_Up)
                assert eng.freq_mhz == 104.5
                assert panel.dial.motion.endValue() == 104.5
                # Busy CI workers can deliver the last animation tick late.
                assert len(finished) or finished.wait(2000), "FM dial did not finish within 2 seconds"
                assert panel.dial.mhz == 104.5
        deactivate()
    finally:
        if panel is not None:
            panel.timer.stop()
            panel.close()
        style.set_spectral(old_skin)
        style.set_depth_controls(old_depth)
        style.depth_overlay("", old_theme)
        restyle(app, sheet=old_sheet)


def test_fine_steps_use_pending_tune_and_wrap(radio):
    radio.step_mhz = fmradio.FM_FINE_STEP_MHZ
    radio._sdr.pending_freq = 98.8

    def request(mhz, recenter=True):
        radio._sdr.pending_freq = mhz

    radio._sdr.request_tune = request
    assert radio.tune_up() == 98.81
    assert radio.tune_up() == 98.82
    assert radio.tune_down() == 98.81
    assert radio.station_name() is None  # RDS still describes the previous tuning.
    radio.step_mhz = fmradio.FM_STEP_MHZ
    assert radio.tune_up() == 98.91
    assert fmradio.step_freq(108, 1, fmradio.FM_FINE_STEP_MHZ) == 87.5
    assert fmradio.step_freq(87.5, -1, fmradio.FM_FINE_STEP_MHZ) == 108


def test_fine_preset_save_overwrite_remove_and_recall(radio):
    radio.step_mhz = fmradio.FM_FINE_STEP_MHZ
    radio.tune(98.83)
    radio.save_favourite("Fine")
    radio.save_favourite("Renamed")
    radio.favourites.add(98.8, "Coarse")
    again = fmradio.FavouritesStore(path=radio.favourites.path, defaults=[])
    assert again.load() == [{"f": 98.8, "n": "Coarse"}, {"f": 98.83, "n": "Renamed"}]
    radio.step_mhz = fmradio.FM_STEP_MHZ
    assert radio.play_favourite(98.83) == 98.83
    radio.remove_favourite()
    assert again.load() == [{"f": 98.8, "n": "Coarse"}]


def test_shared_empty_presets_stay_empty(monkeypatch, tmp_path):
    from ops_agent import favourites
    monkeypatch.setattr(favourites, "FAVOURITES_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setattr(favourites, "FM_FAVOURITES_PATH", str(tmp_path / "legacy.json"))
    monkeypatch.setattr(favourites, "STATIONS_PATH", str(tmp_path / "stations.json"))
    store = fmradio.FavouritesStore(defaults=[{"f": 98.8, "n": "Seed"}])
    for item in store.load():
        store.remove(item["f"])
    store.add(98.83, "Fine", step=fmradio.FM_FINE_STEP_MHZ)
    assert favourites.fm_presets(favourites.load())[0]["f"] == 98830000
    assert fmradio.FavouritesStore().load() == [{"f": 98.83, "n": "Fine"}]
    store.remove(98.83)
    assert fmradio.FavouritesStore().load() == []


def test_seek_uses_queued_frequency_between_requests(radio):
    radio._sdr._candidates = _cands((98.8, 30), (102.2, 29), (104.5, 28))
    radio._sdr.pending_freq = 98.8

    def request(mhz, recenter=True):
        radio._sdr.pending_freq = mhz

    radio._sdr.request_tune = request
    assert radio.seek_up() == 102.2
    assert radio.seek_up() == 104.5
    assert radio.seek_up() == 98.8


@pytest.mark.parametrize("depth", [False, True], ids=["pixel", "depth"])
def test_preset_name_keeps_arrows_away_from_tuner(store, monkeypatch, depth):
    from types import SimpleNamespace
    from unittest.mock import Mock, call

    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    from ops_gui import radio_tuner, style

    app = QApplication.instance()
    old_depth, old_sheet, old_theme = style.DEPTH_CONTROLS, app.styleSheet(), style.theme()
    monkeypatch.setattr(fmradio, "FavouritesStore", lambda: store)
    panel, _, _ = radio_tuner.build_panel(SimpleNamespace(sdr=None))
    panel._do = Mock()
    clipboard = app.clipboard() if app.platformName() == "offscreen" else None
    previous = clipboard.text() if clipboard is not None else None
    try:
        style.set_depth_controls(depth)
        restyle(app, sheet=style.stylesheet("dark"))
        panel.resize(1280, 480)
        panel.show()
        panel.activateWindow()
        field = panel.preset_name
        field.setFocus()
        app.processEvents()
        assert field.hasFocus()
        QTest.keyClicks(field, "Draft")
        QTest.keyClick(field, Qt.Key.Key_Left)
        assert field.cursorPosition() == 4
        QTest.keyClick(field, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        assert field.selectedText() == "t"
        if clipboard is not None:
            QTest.keyClick(field, Qt.Key.Key_X, Qt.KeyboardModifier.ControlModifier)
            assert field.text() == "Draf"
            QTest.keyClick(field, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        for key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            QTest.keyClick(field, key)
            assert field.text() == "Draft" and field.hasFocus()
        panel._do.assert_not_called()

        panel.setFocus()
        assert panel.hasFocus()
        for key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right):
            QTest.keyClick(panel, key)
        assert panel._do.call_args_list == [call("seek_up"), call("seek_down"), call("tune_down"), call("tune_up")]
    finally:
        if clipboard is not None:
            clipboard.setText(previous)
        panel.close()
        panel.deleteLater()
        style.set_depth_controls(old_depth)
        style.depth_overlay("", old_theme)
        restyle(app, sheet=old_sheet)
