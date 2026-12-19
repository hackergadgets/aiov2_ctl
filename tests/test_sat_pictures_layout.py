"""The Satellites tab at 1280x480: the pictures browser keeps its sizes (no squashed, overlapping or clipped
widgets) in every look, with depth controls off and on. The body scrolls rather than squashing."""
import pytest
from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtWidgets import QApplication

from ops_gui import app, data, files_panel, satpass_panel


def _rect_in(w, ancestor):
    return QRect(w.mapTo(ancestor, QPoint(0, 0)), w.size())


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    cfg = tmp_path_factory.mktemp("cfg")
    mp.setenv("XDG_CONFIG_HOME", str(cfg))
    mp.setattr(files_panel, "store_roots",
               lambda roots=None: {"satpass": (str(cfg / "none"), "sat", False)})
    mp.setattr(satpass_panel.satpass.TleCache, "refresh", lambda self, timeout=20: None)
    QApplication.instance() or QApplication([])
    w = app.build_window()
    allp = list(w.pages)
    mp.setattr(data, "tab_names", lambda *a, **k: allp)
    w.resize(1280, 480)
    w.show()
    w.rebuild_tabs()
    yield w
    w.close()
    mp.undo()


@pytest.mark.parametrize("look", ["pixel", "orbiter", "cyber", "terminal"])
@pytest.mark.parametrize("depth", [False, True])
def test_pictures_fit_without_overlap_at_480(win, look, depth):
    qt = QApplication.instance()
    if look != "pixel":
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

    body = sat.scroll.widget()
    # the scroll body never shrinks below what its layout needs
    assert body.height() >= body.layout().minimumSize().height()

    # every child of the pictures browser sits wholly inside it
    for w in (pics.title, pics.image, pics.prev_b, pics.next_b, pics.files_b):
        assert pics.rect().contains(w.geometry()), (w, w.geometry(), pics.rect())
        assert w.height() >= w.minimumSizeHint().height() or w.height() >= w.minimumHeight()

    # the empty-state label and the keys do not overlap
    img = _rect_in(pics.image, body)
    for b in (pics.prev_b, pics.next_b, pics.files_b):
        assert not img.intersects(_rect_in(b, body)), b.text()

    # list, pictures, Tune to pass and the status stack top to bottom inside the body
    order = [sat.list, pics, sat.tune_b, sat.status]
    rects = [_rect_in(w, body) for w in order]
    for r in rects:
        assert body.rect().contains(r)
    for a, b in zip(rects, rects[1:]):
        assert a.bottom() < b.top()

    # the empty-state text fits in its label
    fm = pics.image.fontMetrics()
    cr = pics.image.contentsRect()
    need = fm.boundingRect(QRect(0, 0, cr.width(), 10000), int(0x1000), pics.image.text()).height()
    assert need <= cr.height() + 2
