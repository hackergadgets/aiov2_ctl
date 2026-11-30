import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtGui import QRegion, QGuiApplication
    _app = QGuiApplication.instance() or QGuiApplication([])
    _ok = True
except Exception:
    _ok = False

from ops_gui.home_panel import region_rects_of


@unittest.skipUnless(_ok, "needs PyQt6 offscreen")
class HomeRegion(unittest.TestCase):
    def test_a_multi_rect_region_gives_rects_without_crashing(self):
        # A QRegion is not iterable on every Qt build; region_rects_of must still
        # return its rectangles (this is the paintEvent path that crashed on device).
        region = QRegion(0, 0, 10, 10).united(QRegion(40, 40, 15, 15))
        rects = region_rects_of(region)
        self.assertTrue(rects)
        self.assertTrue(all(len(t) == 4 for t in rects))
        # every rect must cover something inside the overall bounds
        self.assertTrue(all(w > 0 and h > 0 for (_x, _y, w, h) in rects))
