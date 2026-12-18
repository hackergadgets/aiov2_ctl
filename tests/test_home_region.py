import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtGui import QRegion, QGuiApplication
    _app = QGuiApplication.instance() or QGuiApplication([])
    _ok = True
except Exception:
    _ok = False

from ops_gui.home_panel import feature_tiles, region_rects_of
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
