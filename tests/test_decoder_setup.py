"""Missing optional dependencies should lead to review, never start reception."""
from types import SimpleNamespace
from unittest.mock import Mock

from ops_gui import decoders_panel as dp
from tests._settle import close_widget


def test_decoder_setup_respects_running_receivers_and_rescan(monkeypatch):
    win = SimpleNamespace(show_decoder_feature=Mock(), say=Mock())
    monkeypatch.setattr(dp, "decoder_status", lambda spec: (False, list(spec.tools)))
    adapter = Mock(running=lambda: False, lines=lambda: [])
    monkeypatch.setattr(dp, "make_adapter", lambda *args: adapter)
    page, _, _ = dp.build_panel(win)
    try:
        cards = {card.spec.key: card for card in page.cards}
        for key, feature in (("wxsat", "wxsat"), ("adsb", "adsb"), ("dab", "dab"),
                             ("sensors", "sensors433"), ("aprs", "aprs"), ("epirb", "iqfiles"),
                             ("navtex", "wxalerts"), ("same", "wxalerts")):
            card = cards[key]
            assert card.btn.isEnabled() and card.btn.text() == "Set up"
            card.btn.click()
            win.show_decoder_feature.assert_called_once_with(feature)
            win.show_decoder_feature.reset_mock()
        assert cards["ais"].btn.isEnabled() and cards["ais"].btn.text() == "Set up"
        with monkeypatch.context() as patch:
            patch.setattr(cards["ais"], "running", lambda: True)
            cards["sensors"].btn.click()
            win.show_decoder_feature.assert_not_called()
            win.say.assert_called_once()
        monkeypatch.setattr(dp, "decoder_status", lambda spec: (True, []))
        page.rescan()
        for key in ("wxsat", "adsb", "dab", "sensors", "aprs", "epirb", "navtex", "same", "ais"):
            assert cards[key].btn.text() == "Start"
            assert not cards[key].btn.toolTip()
        adapter.start.assert_not_called()
    finally:
        close_widget(page)


def test_dab_tool_disappears_before_start(monkeypatch):
    win = SimpleNamespace(show_decoder_feature=Mock(), say=Mock())
    available = True
    monkeypatch.setattr(dp, "decoder_status", lambda spec, *args: (
        available, [] if available else list(spec.tools)))
    adapter = Mock(running=lambda: False, lines=lambda: [], rows=lambda: [],
                   status="", slide_version=None)
    monkeypatch.setattr(dp, "make_adapter", lambda *args: adapter)
    page, _, _ = dp.build_panel(win)
    try:
        dab = next(card for card in page.cards if card.spec.key == "dab")
        available = False
        dab.btn.click()
        adapter.start.assert_not_called()
        win.show_decoder_feature.assert_not_called()
        assert dab.btn.text() == "Set up"
        dab.btn.click()
        win.show_decoder_feature.assert_called_once_with("dab")
        adapter.running = lambda: True
        page.rescan()
        assert dab.btn.text() == "Stop" and not dab.btn.toolTip()
        dab.btn.click()
        adapter.stop.assert_called_once()
        win.show_decoder_feature.assert_called_once_with("dab")
    finally:
        close_widget(page)


def test_library_gates_do_not_require_a_tuner_for_saved_files(monkeypatch):
    specs = {s.key: s for s in dp.DECODERS}
    monkeypatch.setattr(dp, "_library_ready", lambda name: name == "numpy")
    assert dp.decoder_status(specs["epirb"], lambda tool: None) == (True, [])
    assert dp.decoder_status(specs["same"], lambda tool: None) == (False, ["rtl_fm"])
    assert dp.decoder_status(specs["navtex"], lambda tool: tool) == (False, ["scipy.signal"])
    adapter = Mock()
    request = Mock()
    ok, detail = dp.start_decoder(adapter, specs["navtex"], which=lambda tool: tool, request=request)
    assert not ok and "scipy.signal" in detail
    adapter.start.assert_not_called()
    request.assert_not_called()
    monkeypatch.setattr(dp, "_library_ready", lambda name: False)
    assert dp.decoder_status(specs["epirb"], lambda tool: tool) == (False, ["numpy"])
