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
        for key in ("wxsat", "adsb"):
            card = cards[key]
            assert card.btn.isEnabled() and card.btn.text() == "Set up"
            card.btn.click()
            win.show_decoder_feature.assert_called_once_with(key)
            win.show_decoder_feature.reset_mock()
        assert not cards["ais"].btn.isEnabled()
        with monkeypatch.context() as patch:
            patch.setattr(cards["ais"], "running", lambda: True)
            cards["wxsat"].btn.click()
            win.show_decoder_feature.assert_not_called()
            win.say.assert_called_once()
        monkeypatch.setattr(dp, "decoder_status", lambda spec: (True, []))
        page.rescan()
        assert cards["wxsat"].btn.text() == "Start"
        adapter.start.assert_not_called()
    finally:
        close_widget(page)
