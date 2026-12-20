"""Decoders card header and police controls stay readable at narrow widths and with tall depth keys."""
from ops_gui import decoders_panel as dp
from tests._settle import close_widget


class W:
    theme = "dark"


def _panel(width=640):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    widget, activate, deactivate = dp.build_panel(W())
    widget.resize(width, 480)
    widget.show()
    app.processEvents()
    return app, widget


def test_status_chip_is_elided_on_the_right_never_clipped_on_the_left():
    app, widget = _panel(420)
    try:
        for card in widget.cards:
            card.missing, card.ready = ["a_very_long_decoder_tool_name", "another_tool"], False
            full, shown = card.chip()[:2]
            assert full.startswith("Not installed")
            if shown != full:
                assert shown.endswith("…") and full.startswith(shown[:-1])
                assert card.toolTip() == full
            else:
                assert card.toolTip() == ""
    finally:
        close_widget(widget)


def test_short_status_chip_fits_whole():
    app, widget = _panel(1280)
    try:
        card = widget.cards[0]
        card.missing, card.ready = ["rtl_433"], False
        full, shown = card.chip()[:2]
        assert shown == full == "Not installed: rtl_433"
    finally:
        close_widget(widget)


def test_monitor_and_hold_call_never_overlap_even_with_tall_keys(monkeypatch):
    from ops_gui import decoders_panel
    monkeypatch.setattr(decoders_panel, "decoder_status", lambda spec: (True, []))   # the card shows only when usable
    for tall in (0, 64):
        app, widget = _panel(1280)
        try:
            card = next(c for c in widget.cards if c.spec.key == "p25dmr")
            for button in [card.btn, *card.controls.values()]:
                button.setMinimumHeight(tall)
            widget.widget().adjustSize()
            app.processEvents()
            monitor, hold = card.btn.geometry(), card.controls["hold"].geometry()
            assert not monitor.intersects(hold)
            assert all(not card.btn.geometry().intersects(b.geometry()) for b in card.controls.values())
            assert card.height() >= card.minimumSizeHint().height()
        finally:
            close_widget(widget)
