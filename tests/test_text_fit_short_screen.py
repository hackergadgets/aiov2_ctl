"""Text and controls keep their space on the 1280x480 screen, in flat and depth looks."""
import time
import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QFontMetrics, QImage, QPainter, QTextDocument
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton

from ops_gui import ace_controls, app, data, style


def _needs(label):
    """The height the label's text needs at its width, and the height it has."""
    rect = label.contentsRect()
    fm = label.fontMetrics()
    text = label.text()
    if Qt.mightBeRichText(text):
        doc = QTextDocument()
        doc.setHtml(text)
        text = doc.toPlainText()
    if label.wordWrap():
        need = fm.boundingRect(QRect(0, 0, max(1, rect.width()), 10000), int(Qt.TextFlag.TextWordWrap),
                               text).height()
    else:
        need = fm.height() * len(text.split("\n"))
    return need, rect.height()


@pytest.fixture(scope="module", params=[False, True], ids=["flat", "depth"])
def win(offline_layout, request, tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("short-screen")))
        data.save_settings({"theme": "dark", style.DEPTH_KEY: request.param, "guided_tour_seen": True})
        qt = QApplication.instance()
        w = app.build_window()
        w.resize(1280, 480)
        w.show()
        qt.processEvents()
        pages = list(w.pages)
        monkeypatch.setattr(data, "tab_names", lambda *a, **k: pages)
        w.rebuild_tabs()
        qt.processEvents()
        try:
            yield w
        finally:
            offline_layout(w)
            style.set_depth_controls(False)
            style.switch(qt, None, "dark", save=False)


def _show(win, name):
    qt = QApplication.instance()
    win.tabs.setCurrentIndex(list(win.names).index(name))
    for _ in range(5):
        qt.processEvents()
    win.resize(1280, 480)
    qt.processEvents()
    assert (win.width(), win.height()) == (1280, 480)
    return win.pages[name]


def _label(page, start):
    end = time.monotonic() + 20                             # some text comes from a thread, late on a busy machine
    while True:
        found = [lb for lb in page.findChildren(QLabel) if lb.isVisible() and lb.text().startswith(start)]
        if found or time.monotonic() > end:
            assert found, f"no visible label starts with {start!r}"
            return found[0]
        QApplication.processEvents()
        time.sleep(0.01)


def test_everything_card_keeps_room_for_its_text(win):
    page = _show(win, "Everything")
    for start in ("Compare readings over time", "Sessions are saved privately", "<"):
        label = _label(page, start)
        need, have = _needs(label)
        assert need <= have + 2, (start, need, have)
        assert page.rect().contains(label.mapTo(page, label.rect().bottomRight()))


def test_radio_readout_keeps_room_for_its_text(win):
    page = _show(win, "Radio")
    for start in ("Open the SDR tab", "---.-"):
        need, have = _needs(_label(page, start))
        assert need <= have + 2, (start, need, have)


def assert_full_depth_label(button):
    class LabelPainter(QPainter):
        def drawText(self, rect, flags, text):
            metrics = QFontMetrics(self.font())
            self.labels.append((text, metrics.horizontalAdvance(text), rect.width(),
                                metrics.height(), rect.height()))
            super().drawText(rect, flags, text)

    image = QImage(button.size(), QImage.Format.Format_ARGB32)
    painter = LabelPainter(image)
    painter.labels = []
    ace_controls.paint_depth_face(painter, button.rect(), text=button.text(), font=button.font(), circle=False)
    painter.end()
    assert painter.labels
    for text, width, available_width, height, available_height in painter.labels:
        assert text == button.text(), (button.text(), text, button.size())
        assert width <= available_width
        assert height <= available_height


def test_network_depth_key_labels_fit(win):
    if not style.DEPTH_CONTROLS:
        pytest.skip("Depth label painting only")
    page = _show(win, "Network")
    for button in (page.listen_b, page.sweep_b, page.ports_b, page.refresh_b, page.scan_b):
        assert_full_depth_label(button)


def test_radio_presets_clear_caption(win):
    original_depth = style.DEPTH_CONTROLS
    try:
        for depth in (original_depth, not original_depth):
            if style.DEPTH_CONTROLS != depth:
                win.set_depth_controls(depth)
            page = _show(win, "Radio")
            if not page._preset_buttons:                     # a fresh radio has none: save two to lay out
                saved = [{"f": 88.1, "n": "Saved one"}, {"f": 98.8, "n": ""}]
                page._fav_store.load = lambda: [dict(fav) for fav in saved]
                page._rebuild_presets()
                QApplication.instance().processEvents()
            caption = _label(page, "Presets")
            caption_bounds = QRect(caption.mapTo(page, caption.rect().topLeft()), caption.size())
            viewport = page.presets_scroll.viewport()
            for button in page.receiver.findChildren(QPushButton):
                if not page.presets.isAncestorOf(button) and button.isVisible():
                    bounds = QRect(button.mapTo(page, button.rect().topLeft()), button.size())
                    assert not bounds.intersects(caption_bounds.adjusted(-4, -4, 4, 4))
            assert page._preset_buttons
            for _, button in page._preset_buttons:
                assert button.mapTo(page, button.rect().topLeft()).x() >= caption_bounds.right() + 8
                assert button.mapTo(viewport, button.rect().topLeft()).y() >= 3
                assert button.height() >= button.minimumSizeHint().height()
                assert button.mapTo(viewport, button.rect().bottomLeft()).y() < viewport.height()
            assert not page.grab().isNull()
    finally:
        if style.DEPTH_CONTROLS != original_depth:
            win.set_depth_controls(original_depth)
            QApplication.processEvents()


def test_settings_desktop_entry_fits(win, monkeypatch):
    from ops_gui import startup
    import os

    path = os.path.expanduser("~/" + "long-directory/" * 20 + startup.FILE)
    monkeypatch.setattr(startup, "diagnostic", lambda: startup.Outcome("disabled", path, "Start-up is off."))
    for look in (None, "orbiter", "cyber", "terminal"):
        win.set_spectral_look(look)
        page = _show(win, "Settings")
        win.settings_refresh()
        QApplication.processEvents()
        label = _label(page, "Desktop entry: ")
        assert label.text().startswith("Desktop entry: ~")
        assert label.text().endswith(".desktop")
        assert "…" in label.text()
        assert label.fontMetrics().horizontalAdvance(label.text()) <= label.contentsRect().width()
        assert label.toolTip() == "Desktop entry: " + path
