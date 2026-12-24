"""#525 on the real window: with the USB rail off, Wi-Fi Networks, Sense, Survey and Bluetooth each show the note and
one button inside the page at 1280x720 and 1280x480, and nothing is asked just by showing them."""
import pytest

from ops_gui import app, data
from tests._settle import settle


@pytest.fixture(scope="module")
def win(offline_layout):
    from PyQt6.QtWidgets import QApplication
    qt = QApplication.instance() or QApplication([])
    w = app.build_window()
    w.show()
    qt.processEvents()
    # A board status that arrives in the middle would take the place of the one the test gives.
    w.timer.stop()
    w.refresh = lambda *_: None
    settle(win=w)
    assert not w.busy
    try:
        yield w
    finally:
        offline_layout(w)


@pytest.mark.parametrize("height", (720, 480))
def test_each_page_shows_the_usb_offer_inside_the_page(win, height, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    asked = []
    monkeypatch.setattr(win, "ask", lambda text: asked.append(text) or False)
    win.resize(1280, height)
    wifi = win.wifi_panel
    pages = (("Wi-Fi", wifi, wifi.widget(0)), ("Sense", wifi.sense, wifi.sense),
             ("Survey", wifi.survey, wifi.survey), ("Bluetooth", win.pages["Bluetooth"], win.pages["Bluetooth"]))
    for name, owner, page in pages:
        win.snap = dict(win.snap or {}, rails={**data_rails(win), "USB": "off"})
        if name == "Bluetooth":
            page.resize(1280, height - 120)
            page.show()
        else:
            win.tabs.setCurrentIndex(win.names.index("Wi-Fi"))
            wifi.setCurrentWidget(page)
        QApplication.processEvents()
        offer = owner.usb_offer
        assert offer.refresh() == "offer", name
        QApplication.processEvents()
        assert offer.note.isVisible() and offer.button.isVisible(), name
        for widget in (offer.note, offer.button):
            top_left = widget.mapTo(page, widget.rect().topLeft())
            bottom_right = widget.mapTo(page, widget.rect().bottomRight())
            assert page.rect().contains(top_left) and page.rect().contains(bottom_right), (name, widget)
        assert offer.button.width() >= offer.button.sizeHint().width(), name
        assert offer.note.heightForWidth(offer.note.width()) <= offer.note.height() + 1, name
    assert not asked


def data_rails(win):
    return dict(((win.snap or {}).get("rails") or {}), **{r: "on" for r in data.RAILS if r != "USB"})
