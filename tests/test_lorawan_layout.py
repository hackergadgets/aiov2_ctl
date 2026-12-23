"""The LoRaWAN page in the real window: everything on it is reached with the D-pad and nothing is cut off (#478)."""
import os

import pytest

from ops_agent import lorawan as lw
from tests.test_net_layout import reachable, show, win  # noqa: F401  (win is the shared window fixture)


@pytest.mark.parametrize("depth", [False, True])
def test_the_page_fits_1280x720_and_the_dpad_reaches_it(win, depth):  # noqa: F811
    from PyQt6.QtWidgets import QApplication
    from tests._settle import settle
    if "LoRa" not in win.names:
        win.tabs.addTab(win.pages["LoRa"], "LoRa")
        win.names = [*win.names, "LoRa"]
    panel = show(win, "LoRa", depth)
    win.resize(1280, 720)
    page = panel.lorawan
    panel.setCurrentWidget(page)
    for i in range(12):
        frame = lw.decode(bytes.fromhex("40") + bytes((i, 0x22, 0x33, 0x26)) + bytes.fromhex("80050001AABBCCDD1122"))
        page.log.add({"time": "10:00:00", "mhz": 868.1, "sf": 12, "rssi": -118.5, "snr": -12.25, **frame})
    page.changed = True
    page.channel.setCurrentIndex(page.channel.count() - 1)
    page.show_limit()
    page.refresh()
    settle(win, win=win)
    QApplication.processEvents()
    mine, missed = reachable(win, panel)
    controls = (page.region, page.way, page.channel, page.sf, page.go, page.save, page.table, page.feed)
    for control in controls:
        assert control in mine, control.accessibleName()
        assert page.rect().contains(control.geometry()), control.accessibleName()
    assert not missed, missed
    assert win.width() == 1280 and win.height() == 720
    for label in (page.status, page.count, page.limit):
        assert label.height() >= label.heightForWidth(label.width())
    assert not page.table.horizontalScrollBar().maximum()
    if os.environ.get("LORAWAN_SHOT"):
        win.grab().save(os.environ["LORAWAN_SHOT"] + f"{int(depth)}.png")
