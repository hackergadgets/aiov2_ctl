"""The folder tab bar repaints only what a hover changes, and the pane's frame is drawn from a cache that matches a
fresh render and is dropped when the look changes."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QEnterEvent, QImage, QRegion
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QStylePainter, QWidget

from ops_gui import foldertabs as f
from tests._settle import close_widget

# Override the application skin image so the border colour is what the cache test changes.
SHEET = """
QTabWidget::pane { border-image: none; border: 2px solid %s; background: #203040; }
QTabBar::tab { min-width: 90px; padding: 6px; background: #406080; }
QTabBar::tab:hover { background: #a0c040; }
QTabBar::tab:selected { background: #c04060; }
"""

app = QApplication.instance() or QApplication([])


def idle():
    for _ in range(5):
        app.processEvents()


def make(border="#ff8800", width=420):
    w = f.FolderTabWidget()
    w.setStyleSheet(SHEET % border)
    for i in range(10):
        w.addTab(QLabel(f"page {i}"), f"Tab {i}")
    w.resize(width, 200)
    w.show()
    idle()
    return w


def pane_only(w):
    """The widget's own paintEvent output (no children), onto a see-through image."""
    img = QImage(w.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    w.render(img, QPoint(), QRegion(), QWidget.RenderFlag(0))
    return img


def uncached(w):
    img = QImage(w.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QStylePainter(img, w)
    w.paint_uncached(p)
    p.end()
    return img


class HoverRepaintTests(unittest.TestCase):
    def setUp(self):
        self.w = make()
        self.bar = self.w.tabBar()
        self.assertTrue(self.bar.inset(), "the test needs the tabs to overflow")
        self.calls = []
        real = self.bar.update

        def spy(*args):
            self.calls.append(args)
            return real(*args)
        self.bar.update = spy

    def tearDown(self):
        close_widget(self.w)

    def move_to(self, i):
        QTest.mouseMove(self.bar, self.bar.tabRect(i).center() + QPoint(self.bar.inset(), 0))
        idle()

    def test_a_hover_change_repaints_only_the_two_tabs(self):
        self.move_to(1)
        self.assertEqual(self.bar.hovered(), {1})
        self.calls.clear()
        self.move_to(2)
        self.assertEqual(self.bar.hovered(), {2})
        self.assertTrue(self.calls, "the newly hovered tab is repainted")
        allowed = QRegion(self.bar.tab_area(1)) + QRegion(self.bar.tab_area(2))
        for args in self.calls:
            self.assertEqual(len(args), 1, "never a whole-bar update()")
            got = QRegion(args[0])
            self.assertTrue((got - allowed).isEmpty(), "only the old and new tab are repainted")
        self.assertLess(allowed.boundingRect().width(), self.bar.width())

    def test_moving_within_one_tab_repaints_nothing(self):
        self.move_to(1)
        self.calls.clear()
        QTest.mouseMove(self.bar, self.bar.tabRect(1).center() + QPoint(self.bar.inset() + 3, 1))
        idle()
        self.assertEqual(self.calls, [])

    def test_partial_repaints_leave_the_same_picture_as_a_full_one(self):
        self.move_to(1)
        self.move_to(3)
        shown = self.bar.grab().toImage()
        self.bar.repaint()
        self.assertEqual(shown, self.bar.grab().toImage())

    def test_entering_an_arrow_that_cannot_scroll_repaints_nothing(self):
        left, _ = self.bar.scrollers()
        self.assertFalse(left.isEnabled())                       # at the start, nowhere to scroll back to
        self.calls.clear()
        left.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
        app.sendEvent(left, QEnterEvent(QPointF(3, 3), QPointF(3, 3), QPointF(3, 3)))
        app.sendEvent(left, QEnterEvent(QPointF(4, 3), QPointF(4, 3), QPointF(4, 3)))
        self.assertLessEqual(len(self.calls), 1)
        for args in self.calls:
            self.assertEqual(len(args), 1)
            self.assertLessEqual(args[0].width(), left.width() + 4 * f.OVERLAP)


class PaneFrameCacheTests(unittest.TestCase):
    def tearDown(self):
        close_widget(self.w)

    def test_the_cached_frame_matches_an_uncached_render(self):
        self.w = make()
        for i in (0, 3, 1):
            self.w.setCurrentIndex(i)
            idle()
            self.assertEqual(pane_only(self.w), uncached(self.w), f"tab {i}")
            self.assertEqual(pane_only(self.w), uncached(self.w), f"tab {i}, from the cache")

    def test_a_tab_switch_reuses_the_frame(self):
        self.w = make()
        pane_only(self.w)
        first = self.w._frame[1]
        self.w.setCurrentIndex(2)
        idle()
        pane_only(self.w)
        self.assertIs(self.w._frame[1], first)

    def test_a_look_change_drops_the_cache(self):
        self.w = make()
        before = pane_only(self.w)
        self.w.setStyleSheet(SHEET % "#00ff00")
        idle()
        after = pane_only(self.w)
        self.assertNotEqual(before, after)
        self.assertEqual(after, uncached(self.w))

    def test_a_resize_redraws_the_frame(self):
        self.w = make()
        pane_only(self.w)
        self.w.resize(500, 260)
        idle()
        self.assertEqual(pane_only(self.w), uncached(self.w))


if __name__ == "__main__":
    unittest.main()
