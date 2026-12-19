"""The Satellites tab at 1280x480: the pictures browser keeps its sizes (no squashed, overlapping or clipped
widgets) in every look, with depth controls off and on. The passes scroll independently of the pictures and action keys."""
import pytest
from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtWidgets import QApplication

from ops_gui import app, data, files_panel, satpass_panel


def _rect_in(w, ancestor):
    return QRect(w.mapTo(ancestor, QPoint(0, 0)), w.size())


@pytest.fixture(scope="module")
def win(offline_layout, tmp_path_factory):
    mp = pytest.MonkeyPatch()
    cfg = tmp_path_factory.mktemp("cfg")
    mp.setenv("XDG_CONFIG_HOME", str(cfg))
    mp.setattr(files_panel, "store_roots",
               lambda roots=None: {"satpass": (str(cfg / "none"), "sat", False)})
    mp.setattr(satpass_panel.satpass.TleCache, "refresh", lambda self, timeout=20: None)
    QApplication.instance() or QApplication([])
    # A fresh config would open the first-run guided tour from a deferred showEvent timer; its overlay takes the
    # arrow keys, so whether nav reaches the pass list depended on when that timer fired. Mark it seen.
    from ops_gui import tour
    data.save_settings({tour.SEEN_KEY: True})
    w = app.build_window()
    allp = list(w.pages)
    mp.setattr(data, "tab_names", lambda *a, **k: allp)
    w.resize(1280, 480)
    w.show()
    w.rebuild_tabs()
    try:
        yield w
    finally:
        w.set_depth_controls(False)                 # back to the pixel skin, so later tests do not inherit a look
        w.set_spectral_look(None)
        offline_layout(w)
        mp.undo()


@pytest.mark.parametrize("look", ["pixel", "orbiter", "cyber", "terminal"])
@pytest.mark.parametrize("depth", [False, True])
def test_pictures_fit_without_overlap_at_480(win, look, depth):
    qt = QApplication.instance()
    win.set_theme_choice("light" if depth else "dark")
    win.set_spectral_look(look)
    win.set_depth_controls(depth)
    qt.processEvents()
    win.tabs.setCurrentIndex(win.names.index("Satellites"))
    for _ in range(5):
        qt.processEvents()
    win.resize(1280, 480)
    qt.processEvents()
    sat = win.pages["Satellites"]
    pics = sat.pictures
    assert "No satellite pictures yet" in pics.image.text()

    assert win.size().width() == 1280
    assert win.size().height() == 480
    widgets = [sat.list, pics, sat.status, sat.tune_b, pics.prev_b, pics.next_b, pics.files_b,
               sat.title, sat.age, sat.filter, sat.sort, sat.weather_note, sat.weather_b]
    rects = [_rect_in(w, sat) for w in widgets]
    for r in rects:
        assert sat.rect().contains(r), (r, sat.rect())
    for i, a in enumerate(rects):
        for b in rects[i + 1:]:
            assert not a.intersects(b), (a, b)
    assert sat.list.height() >= 2 * satpass_panel.ROW_H
    assert len({r.center().y() for r in rects[3:7]}) == 1
    for w in (pics.title, pics.image):
        assert pics.rect().contains(w.geometry())
    assert all(b.property("aceCompact") for b in widgets[3:7])

    # the empty-state text fits in its label
    fm = pics.image.fontMetrics()
    cr = pics.image.contentsRect()
    need = fm.boundingRect(QRect(0, 0, cr.width(), 10000), int(0x1000), pics.image.text()).height()
    assert need <= cr.height() + 2


def test_pass_list_scrolls_and_preserves_selection(win):
    import time
    from PyQt6.QtCore import Qt

    from tests._settle import settle
    qt = QApplication.instance()
    # Show the tab here rather than relying on the parametrised test above having left it showing: under xdist
    # this test can be the first in its worker, and nav into a hidden page goes nowhere.
    win.tabs.setCurrentIndex(win.names.index("Satellites"))
    settle(win, win=win)
    sat = win.pages["Satellites"]
    now = time.time()
    sat._passes = [
        {"sat": "AO-91" if i % 2 else "Unknown", "norad": 43017 if i % 2 else 99999,
         "aos": now + 60 * i, "los": now + 600 + 60 * i, "max_el": 30,
         "az_aos": 90, "az_los": 270, "id": str(i)}
        for i in range(24)
    ]
    sat._refresh_passes()
    qt.processEvents()
    assert sat.list.count() == 24
    assert sat.list.verticalScrollBar().maximum() > 0
    win.nav_to(sat.list)
    for _ in range(15):
        assert win.nav("down")
    assert sat.list.selected == 15
    assert sat.list.verticalScrollBar().value() > 0
    assert sat.tune_b.isEnabled()
    assert sat.list.viewport().rect().contains(sat.list.visualItemRect(sat.list.currentItem()))
    sat.sort.setCurrentIndex(sat.sort.findData("receivable"))
    assert sat.list.selected_row()["id"] == "15"
    sat.filter.setCurrentIndex(sat.filter.findData("unknown"))
    assert sat.list.count() == 12
    assert not sat.tune_b.isEnabled()
    for _ in range(5):
        win.nav_to(sat.list)
        win.nav("down")
    for _ in range(5):
        win.nav("up")
    assert sat.list.selected == 0
    assert sat.list.verticalScrollBar().value() == 0
