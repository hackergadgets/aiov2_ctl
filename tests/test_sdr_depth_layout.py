"""The SDR page's keys never sit on one another at 1280x480, with the depth controls off and on.

The painted depth keys are taller than the flat ones (ace_controls.depth_metrics) and the sheets give
buttons a minimum height, so a fixed row height let the mode row land on the volume row and the record
keys on the pickers. The window is built on the offscreen platform and the real geometry is checked."""
import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import (QAbstractButton, QAbstractSlider, QAbstractSpinBox, QApplication, QComboBox,
                             QLineEdit, QPushButton, QWidget)

from ops_gui import ace_controls, app, data, sdr_panel as sp, style
from tests.test_text_fit_short_screen import assert_full_depth_label

INTERACTIVE = (QAbstractButton, QLineEdit, QComboBox, QAbstractSlider, QAbstractSpinBox)


def _overlaps(panel):
    ws = [w for w in panel.findChildren(QWidget) if isinstance(w, INTERACTIVE) and w.parentWidget() is panel
          and w.isVisible() and w.width() > 0 and w.height() > 0]
    out = []
    for i, a in enumerate(ws):
        for b in ws[i + 1:]:
            it = a.geometry().intersected(b.geometry())
            if it.width() > 2 and it.height() > 2:
                out.append((a.text() if hasattr(a, "text") else type(a).__name__,
                            b.text() if hasattr(b, "text") else type(b).__name__, it.width() * it.height()))
    return out


@pytest.fixture(scope="module")
def win(offline_layout, tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("sdr-depth")))
        data.save_settings({"theme": "dark", "guided_tour_seen": True})
        qt = QApplication.instance() or QApplication([])
        window = app.build_window()
        try:
            window.resize(1280, 480)
            window.show()
            qt.processEvents()
            allp = list(window.pages)
            monkeypatch.setattr(data, "tab_names", lambda *a, **k: allp)
            window.rebuild_tabs()
            qt.processEvents()
            yield window
        finally:
            offline_layout(window)
            style.set_depth_controls(False)
            style.switch(qt, None, save=False)


@pytest.mark.parametrize("depth", [False, True])
@pytest.mark.parametrize("skin", [None, "orbiter"])
def test_sdr_controls_do_not_overlap_at_1280x480(win, depth, skin):
    qt = QApplication.instance()
    if style.SPECTRAL != skin:
        win.set_spectral_look(skin)
    if style.DEPTH_CONTROLS != depth:
        win.set_depth_controls(depth)
    win.tabs.setCurrentIndex(list(win.names).index("SDR"))
    for _ in range(5):
        qt.processEvents()
    win.resize(1280, 480)
    qt.processEvents()
    panel = win.pages["SDR"]
    assert (win.width(), win.height()) == (1280, 480)
    assert panel.isVisible()
    assert _overlaps(panel) == []
    # Check a live theme switch as well as the standalone panel.
    if not style.FONT_OVERRIDE:
        for key in (*panel.mode_buttons.values(), panel.ant_btn, panel.scan_btn):
            assert key.font().pixelSize() == (14 if skin else 16)
        for picker in (panel.band, panel.cb, panel.preset, panel.upconv):
            assert picker.font().pixelSize() == (15 if skin else 16)
    assert panel.decoder_btn.isVisible()
    assert panel.decoder_btn.geometry().intersected(panel.decode.geometry()).isEmpty()
    panel.update_decoder_suggestion("ais")
    assert panel.decoder_btn.text() == "AIS?"
    assert "AIS ships" in panel.decoder_btn.toolTip()
    panel.update_decoder_suggestion(None)
    assert panel.vol_down.size() == panel.vol_up.size()
    for button in (panel.vol_up, panel.sq_down, panel.sq_up, panel.gain_btn):
        assert button.y() == panel.vol_down.y()
        assert button.height() == panel.vol_down.height()
        assert abs(button.width() - panel.vol_down.width()) <= 1
    if depth:
        keys = panel.mode_buttons["FM"].height()
        u, _r, drop, _t = ace_controls.depth_metrics(keys)
        assert keys - drop - u >= sp.DEPTH_FACE_MIN
        for button in panel.mode_buttons.values():
            assert_full_depth_label(button)
        for button in (panel.vol_down, panel.vol_up):
            assert_full_depth_label(button)
    panel.choose_decoder("ais")
    qt.processEvents()
    decoders = win.pages["Decoders"]
    assert decoders.isVisible()
    assert decoders.horizontalScrollBar().maximum() == 0
    for card in decoders.cards:
        if card.btn:
            assert card.btn.property("aceCompact")
            if card.isVisible():
                assert card.btn.height() <= 40
    assert decoders.focus_decoder("ais")


@pytest.mark.parametrize("depth", [False, True])
def test_volume_keys_have_equal_sizes_across_grid_rounding(depth):
    for width in range(1268, 1281):
        lay = sp.layout(width, 480, depth=depth)
        assert lay["vol_down"][1:] == lay["vol_up"][1:]
        for name in ("sq_down", "sq_up", "gain"):
            assert lay[name][1] == lay["vol_down"][1]
            assert lay[name][3] == lay["vol_down"][3]
            assert abs(lay[name][2] - lay["vol_down"][2]) <= 1


def test_depth_rows_are_taller_and_still_fit():
    for w, h in ((1280, 400), (1280, 480), (800, 600), (480, 300)):
        flat, deep = sp.layout(w, h, extra_h=26), sp.layout(w, h, depth=True, extra_h=26)
        assert deep["key_h"] >= flat["key_h"]
        for lay in (flat, deep):
            rects = sp.all_rects(lay)
            for i, (x, y, rw, rh) in enumerate(rects):
                for (x2, y2, rw2, rh2) in rects[i + 1:]:
                    assert not (x < x2 + rw2 and x2 < x + rw and y < y2 + rh2 and y2 < y + rh), (w, h, lay)


@pytest.mark.parametrize("depth", [False, True])
@pytest.mark.parametrize("size", [(1280, 350), (800, 360)])
@pytest.mark.parametrize("reason", ["No RTL-SDR device or tools", "Busy: another receiver",
                                    "rtl-sdr tools not installed", "SDR engine unavailable: numpy"])
def test_no_radio_card_fits_short_page(win, monkeypatch, tmp_path, depth, size, reason):
    # Build just this page and report a simulated failure, without activating a receiver.
    from types import SimpleNamespace

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(style, "DEPTH_CONTROLS", depth)
    panel, _, _ = sp.build_panel(SimpleNamespace(theme="dark"), type(win.pages["SDR"].listen))
    try:
        panel.resize(*size)
        panel.show()
        panel.show_no_radio(reason)
        QApplication.instance().processEvents()
        view = panel.view.geometry()
        text, retry = sp.empty_state_layout(view.width(), view.height(), retry=True)
        text, retry = QRect(*text), QRect(*retry)
        assert panel.retry_btn.geometry() == retry.translated(view.topLeft())
        assert view.contains(panel.retry_btn.geometry())
        assert not text.intersects(retry)
        assert panel.retry_btn.isVisible()
        assert not panel.fox_meter.isVisible()
        flags = Qt.AlignmentFlag.AlignCenter.value | Qt.TextFlag.TextWordWrap.value
        bounds = QFontMetrics(style.pixel_font(16)).boundingRect(text, flags, panel.view.message)
        assert bounds.height() <= text.height()
        assert panel.view.grab().size() == view.size()
    finally:
        panel.close()


def test_band_plan_settings_and_bad_reload(win, tmp_path, monkeypatch):
    import json
    from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QPlainTextEdit, QPushButton
    from ops_gui import bandplan

    panel = win.pages["SDR"]
    previous = panel.plan_strip.plan
    path = tmp_path / "plan.json"
    monkeypatch.setattr(bandplan, "user_path", lambda: path)
    path.write_text("{bad")
    try:
        panel.plan_strip.choose("reload")
        assert "unchanged" in panel.note_text
        assert panel.plan_strip.plan is previous
        text = json.dumps({"bands": [{"name": "Mine", "lo": 1, "hi": 3}]})

        def edit(dialog):
            buttons = dialog.findChild(QDialogButtonBox)
            buttons.accepted.emit()
            assert path.read_text() == "{bad"
            dialog.findChild(QPlainTextEdit).setPlainText(text)
            buttons.accepted.emit()

        monkeypatch.setattr(QDialog, "exec", edit)
        next(b for b in win.findChildren(QPushButton) if b.text() == "Edit band plan").click()
        assert path.read_text() == text
        assert bandplan.jump_list(panel.plan_strip.plan) == [("Mine", 2, 2)]
    finally:
        panel.plan_strip.set_plan(previous)


@pytest.mark.parametrize("depth", [False, True])
@pytest.mark.parametrize("size", [(1280, 350), (800, 360)])
def test_compact_meter_yields_to_chart_overlays_and_retry(win, monkeypatch, tmp_path, depth, size):
    from types import SimpleNamespace

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(style, "DEPTH_CONTROLS", depth)
    panel, _, _ = sp.build_panel(SimpleNamespace(theme="dark"), type(win.pages["SDR"].listen))
    try:
        panel.resize(*size)
        panel.show()
        QApplication.instance().processEvents()
        panel.view.message = ""
        panel.show_fox_meter(True)
        assert panel.fox_meter.isVisible()
        assert panel.view.rect().contains(panel.fox_meter.geometry())
        assert panel.plan_strip.isVisible()
        assert not panel.plan_strip.geometry().intersects(panel.view.geometry())
        assert _overlaps(panel) == []
        for overlay in ("ant_on", "show_help"):
            setattr(panel.view, overlay, True)
            panel.show_fox_meter(True)
            assert not panel.fox_meter.isVisible()
            setattr(panel.view, overlay, False)
            panel.show_fox_meter(True)
            assert panel.fox_meter.isVisible()
        panel.show_no_radio("No RTL-SDR device or tools")
        assert panel.retry_btn.isVisible()
        assert not panel.fox_meter.isVisible()
        assert _overlaps(panel) == []
    finally:
        panel.close()
