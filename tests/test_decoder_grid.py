"""Decoders layout only. No tools, receiver, downloads or services."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from ops_gui import decoders_panel, style
from tests._settle import close_widget


@pytest.mark.parametrize("look,depth", [(None, True), (None, False), ("orbiter", True)])
def test_grid_reflows_in_place_with_full_controls(monkeypatch, look, depth):
    app = QApplication.instance()
    previous = style.SPECTRAL, style.theme(), style.DEPTH_CONTROLS
    monkeypatch.setattr(decoders_panel, "decoder_status", lambda spec: (True, []))
    adapter = Mock(lines=lambda: [], running=lambda: False)
    monkeypatch.setattr(decoders_panel, "make_adapter", lambda *args: adapter)
    style.set_depth_controls(depth)
    style.switch(app, look, save=False)
    page, _, _ = decoders_panel.build_panel(SimpleNamespace())
    try:
        cards = {c.spec.key: c for c in page.cards}
        page.show()
        order = None
        for width, height, columns in [(1280, 480, 3), (1280, 720, 3), (960, 480, 2),
                                       (420, 480, 1), (1280, 720, 3)]:
            page.resize(width, height)
            for _ in range(4):
                app.processEvents()
            assert page.horizontalScrollBar().maximum() == 0
            assert len({c.x() for c in page.cards}) == columns
            visual = sorted(page.cards, key=lambda c: (c.y(), c.x()))
            if order is None:
                order = visual
            assert visual == order
            for i, card in enumerate(visual):
                assert card.isVisible() and page.widget().rect().contains(card.geometry())
                assert all(not card.geometry().intersects(other.geometry()) for other in visual[:i])
                assert card.height() >= card.layout().heightForWidth(card.width())
                for label in card.details:
                    assert label.height() >= label.heightForWidth(label.width())
                if card.btn is not None:
                    assert not card.state.geometry().intersects(card.btn.geometry())
                    assert card.btn.height() <= 40
                    assert card.state.height() >= card.state.heightForWidth(card.state.width())
            if width == 1280:
                assert page.widget().height() < 2000
        card = cards["sonde"]
        assert page.focus_decoder(card.spec.key)
        app.processEvents()
        assert card.btn.hasFocus()
        assert page.viewport().rect().contains(card.btn.mapTo(page.viewport(), card.btn.rect().center()))
        QTest.keyClick(card.btn, Qt.Key.Key_Tab)
        assert card.save_weather.hasFocus()
        card.box.show()
        card.box.setPlainText("Synthetic weather reading")
        for _ in range(4):
            app.processEvents()
        assert card.rect().contains(card.box.geometry())
        assert not card.box.geometry().intersects(card.btn.geometry())
        adapter.start.assert_not_called()
    finally:
        close_widget(page)
        style.set_depth_controls(previous[2])
        style.switch(app, previous[0], previous[1], save=False)
