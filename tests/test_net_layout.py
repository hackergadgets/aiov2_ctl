"""The Network tab's wired-link card on the 1280x480 screen: no control drawn over another, none cut off by its
card, the chip labels given the height they need, and every control reachable with the arrow keys, with the
depth controls off and on."""
import pytest

from ops_gui import app, data, focusnav, style


@pytest.fixture(scope="module")
def win():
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
    yield w
    data.tab_names = saved
    style.set_depth_controls(False)
    w.set_theme(skin_switch=True)
    w.close()


def show(win, name, depth):
    from PyQt6.QtWidgets import QApplication
    style.set_depth_controls(depth)                 # not win.set_depth_controls: that saves the setting
    win.set_theme(skin_switch=True)
    win.tabs.setCurrentIndex(win.names.index(name))
    for _ in range(5):
        QApplication.processEvents()
    win.resize(1280, 480)
    QApplication.processEvents()
    return win.pages[name]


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
    tags = [t for t in page.findChildren(QLabel) if t.objectName() == "tag"]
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
