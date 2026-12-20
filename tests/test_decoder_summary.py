"""Rescanning should refresh the visible and accessible totals without starting a receiver."""
from types import SimpleNamespace
from unittest.mock import Mock

from ops_gui import decoders_panel as dp
from tests._settle import close_widget


def test_ready_count_tracks_tool_changes(monkeypatch):
    available = set()
    monkeypatch.setattr(dp, "decoder_status", lambda spec: (spec.key in available, []))
    adapter = Mock(running=lambda: False, lines=lambda: [])
    monkeypatch.setattr(dp, "make_adapter", lambda *args: adapter)
    panel, _, _ = dp.build_panel(SimpleNamespace())
    try:
        bar = panel.widget().layout().itemAtPosition(0, 0).widget()
        for keys in ([], ["wxsat"], ["wxsat", "sonde"], []):
            available.clear()
            available.update(keys)
            panel.rescan()
            assert bar.ready_count == len(keys)
            assert bar.accessibleDescription() == f"{len(keys)} of {len(panel.cards)} decoders ready"
        adapter.start.assert_not_called()
    finally:
        close_widget(panel)
