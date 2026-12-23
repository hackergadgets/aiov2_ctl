"""The Network tab's wired-link card on the 1280x480 screen: no control drawn over another, none cut off by its
card, the chip labels given the height they need, and every control reachable with the arrow keys, with the
depth controls off and on."""
import pytest

from ops_gui import app, data, focusnav, style


@pytest.fixture(scope="module")
def win(offline_layout):
    from PyQt6.QtWidgets import QApplication
    qt = QApplication.instance() or QApplication([])
    w = app.build_window()
    w.resize(1280, 480)
    w.show()
    qt.processEvents()
    pages = list(w.pages)
    saved = data.tab_names
    data.tab_names = lambda *a, **k: pages
    w.rebuild_tabs()
    qt.processEvents()
    try:
        yield w
    finally:
        data.tab_names = saved
        style.set_depth_controls(False)
        w.set_theme(skin_switch=True)
        offline_layout(w)


def show(win, name, depth):
    from PyQt6.QtWidgets import QApplication
    style.set_depth_controls(depth)                 # not win.set_depth_controls: that saves the setting
    win.set_theme(skin_switch=True)
    from tests._settle import settle
    win.tabs.setCurrentIndex(win.names.index(name))
    QApplication.processEvents()
    win.resize(1280, 480)
    page = win.pages[name]
    # Settle: a depth/theme switch queues relayouts and deferred recolours, and the window's background refresh
    # (started at build) queues results that rebuild tabs / change the header later still. Wait for both.
    settle(win, win=win)
    return page


def reachable(win, page):
    """The page's controls the arrow keys reach from where down from the tabs lands (focusnav's geometry)."""
    _, widgets = win.nav_focus()
    rects = {id(w): win.nav_rect(w) for w in widgets}
    todo, seen = [win.nav_into_page(widgets)], set()
    while todo:
        w = todo.pop()
        if w is None or id(w) in seen:
            continue
        seen.add(id(w))
        for d in focusnav.DIRECTIONS:
            todo.append(focusnav.next_in_direction(rects[id(w)], [(o, rects[id(o)]) for o in widgets if o is not w], d))
    mine = [w for w in widgets if page.isAncestorOf(w)]
    return mine, [w for w in mine if id(w) not in seen]


@pytest.mark.parametrize("depth", [False, True])
def test_wired_link_card_has_no_overlaps_or_clipping(win, depth):
    page = show(win, "Network", depth)
    controls = [page.listen_b, page.sweep_b, page.ports_b, page.refresh_b,
                page.tier, page.gentle, page.scan_b, page.speed_b, page.report_b]
    for i, a in enumerate(controls):
        for b in controls[i + 1:]:
            hit = a.geometry().intersected(b.geometry())
            assert hit.width() <= 2 or hit.height() <= 2, (a, b)
    for c in controls:
        assert c.parentWidget().rect().contains(c.geometry()), c
        assert c.height() >= c.minimumSizeHint().height(), c
    from PyQt6.QtWidgets import QLabel
    tags = [t for t in page.findChildren(QLabel) if t.objectName() == "tag" and t.isVisibleTo(page)]
    assert len(tags) == 3
    for lab in tags + [page.title, page.traffic_note, page.mqtt_note]:
        assert lab.height() >= lab.minimumSizeHint().height() or lab.height() >= lab.heightForWidth(lab.width())
    traffic_bottom = page.traffic_b.mapTo(page, page.traffic_b.rect().bottomLeft()).y()
    assert page.traffic_note.mapTo(page, page.traffic_note.rect().topLeft()).y() >= traffic_bottom


@pytest.mark.parametrize("depth", [False, True])
def test_network_controls_are_all_reachable_by_arrows(win, depth):
    page = show(win, "Network", depth)
    mine, missed = reachable(win, page)
    assert page.tier in mine and page.gentle in mine
    assert not missed, missed


def test_report_button_still_shows_the_report(win, monkeypatch, tmp_path):
    page = show(win, "Network", False)
    from ops_gui import reports
    monkeypatch.setattr(reports, "save_net_report", lambda html, folder: str(tmp_path / "report.html"))
    page.last_result = {"profiles": [], "findings": []}
    page.last_meta = {"folder": str(tmp_path)}
    page.sync()
    page.report_b.click()
    assert page.report_view is not None and page.report_view.isVisible()
    page.report_view.close()


@pytest.mark.parametrize("depth", [False, True])
def test_passive_traffic_shows_conversations(win, monkeypatch, depth):
    from PyQt6.QtWidgets import QApplication
    from ops_agent.traffic import Traffic

    page = show(win, "Network", depth)
    monkeypatch.setitem(win.settings, "traffic_monitor", True)

    class Capture:
        traffic = Traffic()

        def running(self):
            return True

        def stop(self):
            pass

    page.capture = Capture()
    try:
        page.sync_extra()
        assert page.conversation_note.isVisible()
        assert "No conversations yet." in page.conversation_note.text()

        traffic = page.capture.traffic
        for src, dst in [("192.168.1.2", "192.168.1.1"), ("192.168.1.1", "192.168.1.2"),
                         ("fd00::1", "fd00::2")]:
            traffic.add({"src": src, "dst": dst, "proto": "UDP", "size": 40})
        page.sync_extra()
        QApplication.processEvents()
        assert "3 packets" in page.traffic_note.text()
        assert page.conversation_note.text().splitlines() == [
            "Conversations (packets)", "192.168.1.1 <-> 192.168.1.2 (2)", "fd00::1 <-> fd00::2 (1)",
        ]
        note = page.conversation_note
        assert note.height() >= note.heightForWidth(note.width())
        assert note.parentWidget().rect().contains(note.geometry())
        assert not note.geometry().intersects(page.traffic_note.geometry())
        assert not note.geometry().intersects(page.mqtt_note.geometry())
        monkeypatch.setitem(win.settings, "traffic_monitor", False)
        page.sync_extra()
        assert page.capture is None
        assert note.isHidden() and not note.text()
    finally:
        page.stop_traffic()


@pytest.mark.parametrize("depth", [False, True])
def test_the_modem_card_fits_and_its_button_is_reachable(win, depth):
    import json
    page = show(win, "Network", depth)
    page.modem_busy = "status"
    page.on_modem("status", json.dumps({
        "modems": [{"state": "registered", "network": "Example Mobile", "summary": "Example LTE Stick: ready to connect"}],
        "connection": {"set_up": True, "active": False}, "notes": ["A long note about the order of routes. " * 6]}))
    try:
        from tests._settle import settle
        settle(win, win=win)
        assert page.modem_box.isVisibleTo(page) and page.modem_b.text() == "Connect"
        for w in (page.modem_title, page.modem_detail, page.modem_b):
            assert w.parentWidget().rect().contains(w.geometry()), w
        assert page.modem_detail.height() >= page.modem_detail.heightForWidth(page.modem_detail.width())
        assert not page.modem_detail.geometry().intersects(page.modem_b.geometry())
        mine, missed = reachable(win, page)
        assert page.modem_b in mine and not missed, missed
    finally:
        page.modem_box.hide()
