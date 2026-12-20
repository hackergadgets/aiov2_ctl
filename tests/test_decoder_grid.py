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
    monkeypatch.setattr(decoders_panel, "cached_which", lambda name: None)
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
                    if card.repair is not None:
                        assert card.repair.isVisible() and card.repair.height() <= 40
                        assert card.repair.width() >= card.repair.fontMetrics().horizontalAdvance("Repair")
                        assert not card.repair.geometry().intersects(card.state.geometry())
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


@pytest.mark.parametrize("look,theme", [(None, "dark"), (None, "light"), ("orbiter", "dark")])
def test_decoder_headers_keep_complete_titles_and_statuses(monkeypatch, look, theme):
    from PyQt6.QtGui import QColor, QFontMetrics

    app = QApplication.instance()
    previous = style.SPECTRAL, style.theme(), style.DEPTH_CONTROLS
    missing = ["rtl_433"]
    monkeypatch.setattr(decoders_panel, "decoder_status", lambda spec: (not missing, missing.copy()))
    monkeypatch.setattr(decoders_panel, "cached_which", lambda name: None)
    adapter = Mock(lines=lambda: [], running=lambda: False)
    monkeypatch.setattr(decoders_panel, "make_adapter", lambda *args: adapter)
    style.set_depth_controls(True)
    style.switch(app, look, theme, save=False)
    page, _, _ = decoders_panel.build_panel(SimpleNamespace(theme=theme, show_decoder_feature=lambda key: None))
    try:
        page.resize(1280, 720)
        page.show()
        page.expanded = True                 # a decoder that still needs setting up is listed only on request
        card = next(c for c in page.cards if c.spec.key == "sensors")
        header = card.header
        for tools in (["rtl_433"], ["long_tool_" * 8, "more_tools"], []):
            missing[:] = tools
            page.rescan()
            for _ in range(5):
                app.processEvents()
            assert header.title == card.spec.title
            assert header.status == decoders_panel.status_text(not tools, tools)
            title, status, led, title_font, status_font = header.parts(header.width())
            assert all(header.rect().contains(r) for r in (title, status, led))
            assert not title.intersects(status) and not title.intersects(led)
            assert not led.intersects(status)
            if tools:
                if len(tools) > 1:
                    assert status.top() > title.bottom()
                assert header.colour == style.TOKENS[theme]["toast_warn"]
            else:
                assert header.colour == style.good_colour(theme)
            for rect, font, text in ((title, title_font, header.title), (status, status_font, header.status)):
                bounds = QFontMetrics(font).boundingRect(rect, header.flags, text)
                assert bounds.width() <= rect.width() and bounds.height() <= rect.height()
            image = header.grab().toImage()
            point = led.center() * image.devicePixelRatio()
            assert image.pixelColor(point).name() == QColor(header.colour).name()
            assert len({c.height() for c in page.cards if c.y() == card.y()}) == 1
            assert all(c.header.height() >= c.header.heightForWidth(c.header.width()) for c in page.cards if c.isVisible())
        monkeypatch.setattr(card, "running", lambda: True)
        card.refresh()
        assert header.status == "Running" and header.colour == style.TOKENS[theme]["toast_info"]
    finally:
        close_widget(page)
        style.set_depth_controls(previous[2])
        style.switch(app, previous[0], previous[1], save=False)


def test_return_from_popup_reconciles_stale_grid_geometry(monkeypatch):
    app = QApplication.instance()
    monkeypatch.setattr(decoders_panel, "decoder_status", lambda spec: (True, []))
    monkeypatch.setattr(decoders_panel, "cached_which", lambda name: None)
    monkeypatch.setattr(decoders_panel, "make_adapter", lambda *args: Mock(lines=lambda: [], running=lambda: False))
    page, _, _ = decoders_panel.build_panel(SimpleNamespace())
    try:
        page.resize(1236, 616)
        page.show()
        for _ in range(5):
            app.processEvents()
        body = page.widget()
        grid = body.layout()
        grid.setGeometry(body.rect().adjusted(0, 0, 0, 900))
        assert grid.geometry() != body.rect()
        page.sync_grid()
        assert grid.geometry() == body.rect()
        assert all(body.rect().contains(card.geometry()) for card in page.cards)
    finally:
        close_widget(page)


@pytest.mark.parametrize("width", [420, 960, 1280])
def test_setup_error_keeps_actions_and_full_diagnostic_on_screen(monkeypatch, width):
    app = QApplication.instance()
    previous = style.SPECTRAL, style.theme(), style.DEPTH_CONTROLS
    monkeypatch.setattr(decoders_panel, "decoder_status", lambda spec: (True, []))
    monkeypatch.setattr(decoders_panel, "cached_which", lambda name: None)
    monkeypatch.setattr(decoders_panel, "make_adapter", lambda *args: Mock(lines=lambda: [], running=lambda: False))
    style.set_depth_controls(True)
    style.switch(app, None, "dark", save=False)
    page, _, _ = decoders_panel.build_panel(SimpleNamespace())
    try:
        page.resize(width, 480)
        page.show()
        for _ in range(5):
            app.processEvents()
        card = next(c for c in page.cards if c.spec.key == "ais")
        error = "AIS setup failed. Permission denied: /tmp/build/" + "9a81c70b" * 8 + ".tar.gz"
        columns = page.columns
        card.state.setText(error)
        for _ in range(5):
            app.processEvents()
        assert page.horizontalScrollBar().maximum() == 0
        assert page.columns == columns
        assert card.state.text() == error
        bounds = card.state.fontMetrics().boundingRect(card.state.rect(), card.state.flags, error)
        assert bounds.width() <= card.state.width() and bounds.height() <= card.state.height()
        assert card.state.height() >= card.state.heightForWidth(card.state.width())
        assert not card.state.geometry().intersects(card.btn.geometry())
    finally:
        close_widget(page)
        style.set_depth_controls(previous[2])
        style.switch(app, previous[0], previous[1], save=False)
