"""Pure helpers behind the GPS tab."""
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import gps_panel as gp  # noqa: E402


class GpsPanelTests(unittest.TestCase):
    def test_fix_labels(self):
        self.assertEqual(gp.fix_label(3), "3D fix")
        self.assertEqual(gp.fix_label(None), "No fix")

    def test_coordinates(self):
        self.assertEqual(gp.format_coords(51.5074, -0.1278), "51.50740 N, 0.12780 W")
        self.assertEqual(gp.format_coords(-33.9, 151.2, 2), "33.90 S, 151.20 E")
        self.assertEqual(gp.format_coords(None, 1), "")

    def test_compass(self):
        self.assertEqual(gp.compass_point(0), "N")
        self.assertEqual(gp.compass_point(90), "E")
        self.assertEqual(gp.compass_point(359), "N")
        self.assertEqual(gp.compass_point(225), "SW")
        self.assertEqual(gp.compass_point(None), "-")

    def test_speed(self):
        self.assertEqual(gp.speed_text(10), "36.0 km/h  (22.4 mph)")
        self.assertEqual(gp.speed_text(None), "-")

    def test_sky_positions(self):
        x, y = gp.sky_xy(0, 0, 100)          # due north on the horizon
        self.assertAlmostEqual(x, 0, places=6)
        self.assertAlmostEqual(y, -100, places=6)
        x, y = gp.sky_xy(90, 0, 100)         # due east on the horizon
        self.assertAlmostEqual(x, 100, places=6)
        self.assertAlmostEqual(gp.sky_xy(123, 90, 100)[0], 0, places=6)   # zenith is the centre
        self.assertIsNone(gp.sky_xy(None, 10, 100))

    def test_sat_rows_sorted_and_filtered(self):
        rows = gp.sat_rows([{"prn": 1, "ss": 20, "used": False}, {"prn": 2, "ss": 40, "used": True},
                            {"prn": 3, "ss": 0}, {"prn": 4, "ss": 20, "used": True}])
        self.assertEqual([r["prn"] for r in rows], [2, 4, 1])

    def test_sky_signature_tracks_only_drawn_fields(self):
        base = [{"prn": 1, "az": 100, "el": 30, "ss": 40, "used": True}]
        # A changed field that the plot shows produces a different signature.
        moved = [{"prn": 1, "az": 101, "el": 30, "ss": 40, "used": True}]
        self.assertNotEqual(gp.sky_signature(base), gp.sky_signature(moved))
        # A field the plot never draws leaves the signature unchanged.
        extra = [{"prn": 1, "az": 100, "el": 30, "ss": 40, "used": True, "gnssid": 7}]
        self.assertEqual(gp.sky_signature(base), gp.sky_signature(extra))
        # Truthy and falsy "used" normalise so only a real change counts.
        self.assertEqual(gp.sky_signature([{"prn": 1, "used": True}]),
                         gp.sky_signature([{"prn": 1, "used": 1}]))
        self.assertEqual(gp.sky_signature(None), ())

    def test_bars_signature_tracks_only_drawn_fields(self):
        base = [{"prn": 2, "ss": 40, "used": True}]
        self.assertEqual(gp.bars_signature(base),
                         gp.bars_signature([{"prn": 2, "ss": 40, "used": True, "az": 9}]))
        self.assertNotEqual(gp.bars_signature(base), gp.bars_signature([{"prn": 2, "ss": 41, "used": True}]))
        # Order matters, since the bars are drawn left to right in order.
        a = [{"prn": 1, "ss": 30, "used": False}, {"prn": 2, "ss": 20, "used": False}]
        self.assertNotEqual(gp.bars_signature(a), gp.bars_signature(list(reversed(a))))
        # Only the first 24 bars are drawn, so a 25th row does not change the signature.
        many = [{"prn": i, "ss": 30, "used": False} for i in range(24)]
        self.assertEqual(gp.bars_signature(many), gp.bars_signature(many + [{"prn": 99, "ss": 5}]))
        self.assertEqual(gp.bars_signature(None), ())

    def test_fix_age_in_words(self):
        self.assertEqual(gp.fix_age_text(5), "5s ago")
        self.assertEqual(gp.fix_age_text(59), "59s ago")
        self.assertEqual(gp.fix_age_text(90), "1m ago")
        self.assertEqual(gp.fix_age_text(3600), "1h ago")
        self.assertEqual(gp.fix_age_text(None), "")

    def test_headline_tells_a_live_fix_from_a_stale_one(self):
        # A current fix shows its quality.
        self.assertEqual(gp.fix_headline(3, live=True, have_last_known=True), "3D fix")
        self.assertEqual(gp.fix_headline(2, live=True, have_last_known=True), "2D fix")
        # An old position is clearly marked, never shown as a current fix.
        self.assertEqual(gp.fix_headline(3, live=False, have_last_known=True), "Last known")
        # Nothing yet.
        self.assertEqual(gp.fix_headline(None, live=False, have_last_known=False), "No fix")

    def test_waypoints_are_private_and_need_a_position(self):
        self.assertIsNone(gp.waypoint_line({"lat": None, "lon": 1}))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x", "waypoints.csv")
            self.assertEqual(gp.save_waypoint({"lat": 51.5, "lon": -0.1, "alt": 12.34}, path), path)
            gp.save_waypoint({"lat": 51.6, "lon": -0.2}, path)
            lines = open(path).read().splitlines()
            self.assertEqual(lines[0], "time,lat,lon,alt_m")
            self.assertEqual(len(lines), 3)
            self.assertIn("51.500000,-0.100000,12.3", lines[1])
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertIsNone(gp.save_waypoint(None, path))


class GpsTimeReadout(unittest.TestCase):
    def test_not_running_and_unsynced(self):
        self.assertEqual(gp.gpstime_readout({}, []), "chrony is not running")
        self.assertEqual(gp.gpstime_readout({"stratum": 2}, [{"state": "+", "name": "x"}]),
                         "Not synchronised to GPS time yet")

    def test_gps_source_with_stratum_and_offset(self):
        tracking = {"stratum": 1, "offset_s": 1.23e-6}
        sources = [{"state": "*", "mode": "#", "name": "GPS"}]
        text = gp.gpstime_readout(tracking, sources)
        self.assertIn("Synchronised to GPS (GPS)", text)
        self.assertIn("stratum 1", text)
        self.assertIn("off by +1.2 us", text)

    def test_network_source_without_offset(self):
        text = gp.gpstime_readout({"stratum": 3}, [{"state": "*", "mode": "^", "name": "ntp"}])
        self.assertIn("(network)", text)
        self.assertNotIn("off by", text)


if __name__ == "__main__":
    unittest.main()
