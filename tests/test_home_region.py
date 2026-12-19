import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtCore import QRect, Qt
    from PyQt6.QtGui import QRegion
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QFrame, QVBoxLayout, QWidget
    _app = QApplication.instance() or QApplication([])
    _ok = True
except Exception:
    _ok = False

from ops_gui.home_panel import build_panel, feature_tiles, region_rects_of
from types import SimpleNamespace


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

    def test_depth_soft_keys_form_one_cassette(self):
        from ops_gui import ace_controls, pixel, style

        win = SimpleNamespace(presentation_suspended=True, home_key=Mock())
        with patch("ops_gui.home_panel.safe_shutdown_state", return_value=False):
            home = build_panel(win)
        self.addCleanup(home.close)
        home.resize(901, 480)
        home.show()
        _app.processEvents()

        flat = pixel.layout(home.width(), home.height())["keys"]
        with patch.object(style, "DEPTH_CONTROLS", False):
            self.assertEqual(home.key_rects(), flat)

        with patch.object(style, "DEPTH_CONTROLS", True), \
                patch.object(ace_controls, "paint_cassette", wraps=ace_controls.paint_cassette) as paint:
            keys = home.key_rects()
            self.assertEqual(len(keys), 6)
            self.assertEqual(keys[0][0], flat[0][0])
            self.assertEqual(keys[-1][0] + keys[-1][2], flat[-1][0] + flat[-1][2])
            for i, (x, y, w, h) in enumerate(keys):
                self.assertEqual(home.hit(x, y + h // 2), ("key", i))
                self.assertEqual(home.hit(x + w - 1, y + h // 2), ("key", i))
                if i:
                    self.assertEqual(x, keys[i - 1][0] + keys[i - 1][2])

            home.grab()
            self.assertEqual(paint.call_count, 1)
            _, frame, items = paint.call_args.args
            self.assertEqual(frame.getRect(), (keys[0][0], keys[0][1],
                                               sum(key[2] for key in keys), keys[0][3]))
            self.assertEqual([item[0] for item in items], [" ".join(key) for key in pixel.SOFT_KEYS])
            self.assertTrue(all(not item[1] for item in items))

            paint.reset_mock()
            centre = home.rect_of(("key", 2)).center()
            QTest.mousePress(home, Qt.MouseButton.LeftButton, pos=centre)
            home.grab()
            self.assertEqual([item[0] for item in paint.call_args.args[2] if item[1]],
                             ["F3 TERMINAL"])
            QTest.mouseRelease(home, Qt.MouseButton.LeftButton, pos=centre)
            win.home_key.assert_called_once_with(2)

        with patch.object(style, "DEPTH_CONTROLS", False):
            self.assertEqual(home.key_rects(), flat)

    def test_home_fits_480_pixel_window_in_all_looks(self):
        from itertools import combinations
        from ops_gui import pixel, spectral_style, style
        from ops_gui.foldertabs import FolderTabWidget

        previous_look, previous_depth = style.SPECTRAL, style.DEPTH_CONTROLS
        previous_theme = style.theme()
        previous_sheet, previous_font, previous_palette = _app.styleSheet(), _app.font(), _app.palette()

        def restore_look():
            style.set_depth_controls(previous_depth)
            style.switch(_app, previous_look, mode=previous_theme, save=False)
            _app.setStyleSheet(previous_sheet)
            _app.setFont(previous_font)
            _app.setPalette(previous_palette)

        self.addCleanup(restore_look)
        window = QWidget()
        self.addCleanup(window.close)
        layout = QVBoxLayout(window)
        layout.setContentsMargins(8, 6, 8, 0)
        layout.setSpacing(4)
        tabs = FolderTabWidget()
        layout.addWidget(tabs, 1)
        status = QFrame()
        status.setFixedHeight(24)
        layout.addWidget(status)
        win = SimpleNamespace(presentation_suspended=True)
        with patch("ops_gui.home_panel.safe_shutdown_state", return_value=False):
            home = build_panel(win)
        tabs.addTab(home, "Home")
        for look in (None, *spectral_style.look_ids()):
            for depth in (False, True):
                with self.subTest(look=look or "Pixel", depth=depth):
                    style.set_depth_controls(depth)
                    style.switch(_app, look, save=False)
                    home.refresh_palette()
                    # Populate all six slots, including the optional companion and Wi-Fi.
                    for i, name in enumerate((*pixel.RACK_NAMES[:4], "BLUETOOTH", "WIFI")):
                        home.content["rack", i] = (name, "off", "OFF", i < 4, False, None)
                    window.resize(1280, 480)
                    window.show()
                    _app.processEvents()
                    home.sync_accessible_controls({})
                    _app.processEvents()
                    self.assertEqual(window.size().height(), 480)
                    self.assertEqual(window.size().width(), 1280)
                    self.assertTrue(window.rect().contains(QRect(home.mapTo(window, home.rect().topLeft()),
                                                                home.size())))
                    rack = [QRect(*rect) for rect in home.lay["rack"]]
                    keys = [QRect(*rect) for rect in home.key_rects()]
                    self.assertEqual(len(rack), 6)
                    self.assertEqual(len(keys), 6)
                    panels = [QRect(*rect) for rect in pixel.all_rects(home.lay)]
                    for rect in panels + rack + keys:
                        self.assertTrue(home.rect().contains(rect))
                    for first, second in combinations(panels, 2):
                        self.assertFalse(first.intersects(second))
                    for first, second in combinations(rack + keys, 2):
                        self.assertFalse(first.intersects(second))
                    for rect in rack:
                        self.assertTrue(home.rect_of("rack_panel").contains(rect))
                    targets = home.nav_targets()
                    for first, second in combinations([QRect(*rect) for _, rect in targets], 2):
                        self.assertFalse(first.intersects(second))
                    for key, rect in targets:
                        button = home.accessible_controls[key]
                        self.assertEqual(button.geometry(), QRect(*rect))
                        self.assertTrue(home.rect().contains(button.geometry()))
                        centre = button.geometry().center()
                        self.assertEqual(home.hit(centre.x(), centre.y()), key)
                    self.assertEqual(home.accessible_controls["row", 5].accessibleName(), "WIFI")
                    self.assertEqual(home.accessible_controls["key", 5].accessibleName(), "Record Everything")
                    self.assertFalse(home.grab().isNull())


class FeatureTileSummaries(unittest.TestCase):
    def test_active_radio_summaries(self):
        radio = {
            "wifi": {"state": "active", "data": {"survey_aps": [{}]}},
            "bt": {"state": "active", "data": {"heard_count": 0}},
            "mesh": {"state": "active", "data": {}},
            "gps": {"state": "active", "data": {"fix": {"mode": 3}, "used": 7}},
            "sdr": {"state": "active", "data": {"mhz": 105.0}},
        }
        names = ("Wi-Fi", "Bluetooth", "LoRa", "GPS", "SDR")
        seeker = SimpleNamespace(active=True, scanning=True, low=100, high=120, direction=-1)
        self.assertEqual(feature_tiles(radio, names, mesh_count=4, seeker=seeker), (
            ("Wi-Fi", "Running", "1 access point"),
            ("Bluetooth", "Running", "0 devices"),
            ("LoRa", "Running", "4 nodes"),
            ("GPS", "Running", "3D fix, 7 satellites"),
            ("SDR", "Scanning", "105.000 MHz, 75%"),
        ))

    def test_off_and_missing_readings_do_not_claim_activity(self):
        radio = {"mesh": {"state": "off", "data": {}},
                 "sdr": {"state": "off", "data": {"mhz": 100}}}
        self.assertEqual(feature_tiles(radio, ("LoRa", "SDR"), mesh_count=3), (
            ("LoRa", "Off", "Mesh receiver"), ("SDR", "Off", "SDR receiver")))
        self.assertEqual(feature_tiles({}, ("Wi-Fi",), wifi_scanning=True),
                         (("Wi-Fi", "Scanning", "Scan in progress"),))
        self.assertEqual(feature_tiles({}, ("Wi-Fi",), wifi_count=2),
                         (("Wi-Fi", "Idle", "2 networks"),))
        self.assertEqual(feature_tiles({}, ()), ())

    def test_next_pass_uses_held_future_or_current_pass(self):
        passes = [{"sat": "Later", "aos": 400, "los": 500},
                  {"sat": "Expired", "aos": 10, "los": 90},
                  {"sat": "Next", "aos": 160, "los": 220}]
        self.assertEqual(feature_tiles({}, ("Satellites",), passes=passes, now=100),
                         (("Satellites", "Upcoming", "Next in 1 min"),))
        self.assertEqual(feature_tiles({}, ("Satellites",), passes=passes, now=180),
                         (("Satellites", "Pass now", "Next on now"),))
        self.assertEqual(feature_tiles({}, ("Satellites",), passes=passes, now=500),
                         (("Satellites", "Idle", "Open to calculate passes"),))
