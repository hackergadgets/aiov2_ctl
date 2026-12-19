"""On the 1280x480 screen the Everything card and the Radio readout keep room for their whole text."""
import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QTextDocument
from PyQt6.QtWidgets import QApplication, QLabel

from ops_gui import app, data, style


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


@pytest.fixture(params=[False, True], ids=["flat", "depth"])
def win(request, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark"})
    qt = QApplication.instance()
    w = app.build_window()
    w.resize(1280, 480)
    w.show()
    qt.processEvents()
    if request.param:
        w.set_depth_controls(True)
        qt.processEvents()
    pages = list(w.pages)
    monkeypatch.setattr(data, "tab_names", lambda *a, **k: pages)
    w.rebuild_tabs()
    qt.processEvents()
    try:
        yield w
    finally:
        w.close()
        style.set_depth_controls(False)


def _show(win, name):
    qt = QApplication.instance()
    win.tabs.setCurrentIndex(list(win.names).index(name))
    for _ in range(5):
        qt.processEvents()
    win.resize(1280, 480)
    qt.processEvents()
    return win.pages[name]


def _label(page, start):
    return next(lb for lb in page.findChildren(QLabel) if lb.isVisible() and lb.text().startswith(start))


def test_everything_card_keeps_room_for_its_text(win):
    page = _show(win, "Everything")
    for start in ("No session running.", "Records what the sources", "<"):
        label = _label(page, start)
        need, have = _needs(label)
        assert need <= have + 2, (start, need, have)
        assert page.rect().contains(label.mapTo(page, label.rect().bottomRight()))


def test_radio_readout_keeps_room_for_its_text(win):
    page = _show(win, "Radio")
    for start in ("Open the SDR tab", "---.-"):
        need, have = _needs(_label(page, start))
        assert need <= have + 2, (start, need, have)
