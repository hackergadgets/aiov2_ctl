"""Orbiter's starfield and HUD corner brackets (#6): deterministic, cached, and only on the Orbiter look."""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import panel_widgets, spectral_style as ss, style  # noqa: E402


def test_star_points_are_deterministic_and_inside():
    a = ss.star_points(800, 480)
    assert a == ss.star_points(800, 480)
    assert len(a) == ss.STAR_COUNT
    assert all(0 <= x <= 800 and 0 <= y <= 480 for x, y, _, _ in a)
    assert {s for _, _, s, _ in a} == {1, 2}
    assert all(0.1 < op < 0.4 for *_, op in a)


def test_only_orbiter_has_stars_and_corners():
    assert ss.look_has("stars", "orbiter") and ss.look_has("corners", "orbiter")
    assert not ss.look_has("stars", "cyber") and not ss.look_has("corners", "terminal")


def test_pixel_skin_has_no_corners():
    old = style.SPECTRAL
    try:
        style.SPECTRAL = None
        assert not panel_widgets.wants_corners()
        style.SPECTRAL = "orbiter"
        assert panel_widgets.wants_corners()
        style.SPECTRAL = "cyber"
        assert not panel_widgets.wants_corners()
    finally:
        style.SPECTRAL = old


def test_starfield_pixmap_is_cached_per_size(qapp=None):
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    one = ss.starfield_pixmap(320, 200, "#daeef0")
    assert one is ss.starfield_pixmap(320, 200, "#daeef0")
    other = ss.starfield_pixmap(640, 400, "#daeef0")
    assert other is not one and other.width() == 640
    assert len(ss._star_cache) <= 4


def test_corners_paint_in_the_token_colour():
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QColor, QImage, QPainter
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    img = QImage(60, 40, QImage.Format.Format_ARGB32)
    img.fill(QColor("#000000"))
    p = QPainter(img)
    ss.paint_corners(p, QRect(0, 0, 60, 40), "orbiter", colour="#123456")
    ss.paint_corners(p, QRect(0, 0, 60, 40), "cyber", colour="#ffffff")   # flat look: draws nothing
    p.end()
    assert img.pixelColor(0, 0).name() == "#123456"
    assert img.pixelColor(30, 20).name() == "#000000"


def test_dress_cards_filters_only_card_frames():
    from PyQt6.QtWidgets import QApplication, QFrame, QVBoxLayout, QWidget
    QApplication.instance() or QApplication([])
    root = QWidget()
    lay = QVBoxLayout(root)
    card = QFrame()
    card.setObjectName("card")
    lay.addWidget(card)
    lay.addWidget(QFrame())
    assert panel_widgets.dress_cards(root) == 1
    assert panel_widgets.dress_cards(root) == 1
