"""Decoders whose programs are missing stay out of sight until asked for, and only when they can be set up."""
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QPushButton

from ops_gui import decoders_panel
from tests._settle import close_widget

app = QApplication.instance() or QApplication([])


def _build(monkeypatch, ready, win=None):
    monkeypatch.setattr(decoders_panel, "decoder_status",
                        lambda spec: (spec.key in ready, [] if spec.key in ready else ["a-missing-tool"]))
    monkeypatch.setattr(decoders_panel, "cached_which", lambda name: None)
    monkeypatch.setattr(decoders_panel, "_local_decoder", lambda key: None)
    win = win or SimpleNamespace(theme="dark", show_decoder_feature=lambda key: None)
    page, _, _ = decoders_panel.build_panel(win)
    page.resize(1280, 720)
    page.show()
    app.processEvents()
    return page


def _more(page):
    return next(b for b in page.widget().findChildren(QPushButton) if b.text().startswith(("Add decoders", "Hide")))


def _visible(page):
    return {card.spec.key for card in page.cards if card.isVisible()}


def test_only_usable_decoders_show_until_more_are_asked_for(monkeypatch):
    page = _build(monkeypatch, {"sensors", "adsb", "remotes"})
    try:
        assert _visible(page) == {"sensors", "adsb", "remotes"}
        more = _more(page)
        assert more.isVisible() and more.text().startswith("Add decoders: ")
        more.click()
        app.processEvents()
        shown = _visible(page)
        # Package features and source builds can be set up from their card. A decoder with no setup this app
        # can review (TETRA, OP25, pagers without an installer feature) is never listed while its tool is absent.
        assert {"ais", "dab", "hfdl", "wxsat"} <= shown
        assert not {"tetra", "p25dmr"} & shown
        assert all(card.setup_available() for card in page.cards
                   if card.isVisible() and card.spec.key not in {"sensors", "adsb", "remotes"})
        assert _more(page).text() == "Hide decoders that are not set up"
        _more(page).click()
        app.processEvents()
        assert _visible(page) == {"sensors", "adsb", "remotes"}
    finally:
        close_widget(page)


def test_a_decoder_that_becomes_ready_joins_the_list(monkeypatch):
    ready = {"remotes"}
    page = _build(monkeypatch, ready)
    try:
        assert _visible(page) == {"remotes"}
        ready.add("dab")
        page.rescan()
        app.processEvents()
        assert _visible(page) == {"remotes", "dab"}
    finally:
        close_widget(page)


def test_nothing_is_offered_when_everything_is_ready(monkeypatch):
    every = {spec.key for spec in decoders_panel.DECODERS + decoders_panel.EXTRAS}
    page = _build(monkeypatch, every)
    try:
        assert _visible(page) == every
        assert not _more(page).isVisible() if any(
            b.text().startswith(("Add decoders", "Hide")) for b in page.widget().findChildren(QPushButton)) else True
    finally:
        close_widget(page)


def test_jumping_to_a_hidden_decoder_lists_it_only_when_it_can_be_set_up(monkeypatch):
    page = _build(monkeypatch, {"remotes"})
    try:
        assert page.focus_decoder("tetra") is False and "tetra" not in _visible(page)
        assert page.focus_decoder("dab") is True
        app.processEvents()
        assert "dab" in _visible(page)
    finally:
        close_widget(page)


def test_headings_with_no_decoder_on_screen_are_hidden(monkeypatch):
    page = _build(monkeypatch, {"remotes"})
    try:
        grid = page.widget().layout()
        on_screen = [grid.itemAt(i).widget() for i in range(grid.count())]
        assert sum(1 for w in on_screen if w.isVisible()) == 4      # the bar, one heading, one card, Add decoders
    finally:
        close_widget(page)
