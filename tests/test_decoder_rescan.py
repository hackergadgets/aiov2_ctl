"""Rescanning should refresh the visible and accessible totals without starting a receiver."""
from types import SimpleNamespace
from unittest.mock import Mock

from ops_gui import decoders_panel as dp
from tests._settle import close_widget


def test_failed_start_updates_total_and_rescan_clears_stale_dependency_warning(monkeypatch):
    available = True
    win = SimpleNamespace(show_decoder_feature=Mock(), say=Mock())
    adapter = Mock(running=lambda: False, lines=lambda: [], status="Stopped")
    monkeypatch.setattr(dp, "make_adapter", lambda *args: adapter)
    monkeypatch.setattr(dp, "decoder_status", lambda spec, *args: (
        (available, [] if available else ["satdump"]) if spec.key == "wxsat" else (False, ["fixture"])))
    panel, _, _ = dp.build_panel(win)
    try:
        bar = panel.widget().layout().itemAtPosition(0, 0).widget()
        card = next(card for card in panel.cards if card.spec.key == "wxsat")
        assert bar.ready_count == 1
        available = False
        card.btn.click()
        adapter.start.assert_not_called()
        assert bar.ready_count == 0 and bar.accessibleDescription().startswith("0 of ")
        assert card.btn.text() == "Set up"
        assert "satdump" in card.state.text()
        available = True
        panel.rescan()
        card.tick()
        assert bar.ready_count == 1 and card.btn.text() == "Start"
        assert "Not installed" not in card.state.text()
        adapter.start.assert_not_called()
    finally:
        close_widget(panel)
