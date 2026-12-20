"""Bounding and checking what comes off gpsd (issue #257): a partial-line buffer that cannot grow without limit,
a length limit on a single line, light schema checks on decoded JSON, and a bad reading dropped rather than the
whole stream. No gpsd and no receiver are needed: the stand-in socket from the reconnect tests takes their place."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import gps  # noqa: E402
from tests.test_gps_reconnect import make_gps, TPV3D, TPV2D  # noqa: E402

BAD_LAT = '{"class":"TPV","mode":3,"lat":999.0,"lon":-0.12,"alt":42}\n'
NAN_LAT = '{"class":"TPV","mode":3,"lat":NaN,"lon":-0.12}\n'
NOFIX = '{"class":"TPV","mode":1}\n'


class SchemaTests(unittest.TestCase):
    def test_a_good_tpv_passes_and_a_no_fix_tpv_passes(self):
        self.assertTrue(gps.tpv_is_sane({"lat": 51.5, "lon": -0.12, "alt": 42}))
        self.assertTrue(gps.tpv_is_sane({"mode": 1}), "a no-fix TPV carries no lat or lon and is still fine")

    def test_values_that_are_not_finite_or_in_range_are_rejected(self):
        self.assertFalse(gps.tpv_is_sane({"lat": float("nan"), "lon": 0.0}))
        self.assertFalse(gps.tpv_is_sane({"lat": float("inf"), "lon": 0.0}))
        self.assertFalse(gps.tpv_is_sane({"lat": 999.0, "lon": 0.0}))
        self.assertFalse(gps.tpv_is_sane({"lat": 51.0, "lon": 200.0}))
        self.assertFalse(gps.tpv_is_sane({"lat": 51.0, "lon": 0.0, "alt": 1e9}))
        self.assertFalse(gps.tpv_is_sane("not a dict"))


class StreamTests(unittest.TestCase):
    def test_a_malformed_reading_is_dropped_and_a_good_one_in_the_same_stream_still_arrives(self):
        g, _ = make_gps([BAD_LAT + TPV3D])
        fix = g.read()
        self.assertIsNotNone(fix, "the good reading still comes through")
        self.assertEqual(fix["lat"], 51.5)
        self.assertEqual(g.readings_rejected, 1)

    def test_a_not_a_number_value_is_dropped(self):
        g, _ = make_gps([NAN_LAT])
        self.assertIsNone(g.read())
        self.assertEqual(g.readings_rejected, 1)

    def test_a_runaway_partial_line_is_dropped_not_kept_growing(self):
        g, _ = make_gps(["x" * (gps.MAX_BUFFER_BYTES + 10)])     # no newline ever
        self.assertIsNone(g.read())
        self.assertEqual(g.buffer, b"", "the runaway buffer is let go of, not kept")
        self.assertEqual(g.readings_rejected, 1)

    def test_a_single_oversized_line_is_dropped_alone(self):
        g, _ = make_gps(["z" * (gps.MAX_LINE_BYTES + 1) + "\n" + TPV3D])
        fix = g.read()
        self.assertEqual(fix["lat"], 51.5, "the good line after the oversized one still arrives")
        self.assertEqual(g.readings_rejected, 1)

    def test_json_that_is_not_an_object_is_rejected(self):
        g, _ = make_gps(["[1,2,3]\n" + "null\n" + TPV3D])
        fix = g.read()
        self.assertEqual(fix["lat"], 51.5)
        self.assertEqual(g.readings_rejected, 2)

    def test_a_sky_message_with_a_broken_shape_does_not_crash(self):
        g, _ = make_gps(['{"class":"SKY","satellites":"nonsense"}\n'])
        self.assertIsNone(g.read())
        self.assertEqual(g.sky_sats, 0)


if __name__ == "__main__":
    unittest.main()


def test_invalid_coordinates_withdraw_actions_and_the_next_fix_recovers():
    for bad in ("true", "9" * 400):
        g, _ = make_gps([TPV3D, TPV3D.replace("51.5", bad), TPV3D])
        g.read()
        assert g.read() is None
        assert g.current_fix() is None
        assert g.last_valid_tpv["lat"] == 51.5
        g.read()
        assert g.current_fix()["lat"] == 51.5


def test_bad_auxiliary_fields_cannot_break_a_live_update():
    g, _ = make_gps(['{"class":"TPV","mode":3,"lat":2,"lon":1,"track":NaN,"speed":"bad","time":{},"epx":[]}' + "\n"
                     '{"class":"SKY","satellites":[{"PRN":1,"used":"false","az":[],"ss":"x","el":13}],"hdop":Infinity}\n'])
    fix = g.read()
    assert fix["track"] is fix["speed"] is fix["time"] is fix["epx"] is None
    assert g.current_fix()["lat"] == 2
    assert g.sky_data[0]["ss"] is g.sky_data[0]["az"] is g.sky_quality["hdop"] is None
    assert g.sky_data[0]["el"] == 13
    assert g.sky_sats == 0


def test_unreadable_json_and_broken_sky_do_not_prevent_recovery():
    g, _ = make_gps(["[" * 7500 + "]" * 7500 + "\n" + TPV3D,
                     '{"class":"SKY","satellites":[false,null]}\n', TPV3D])
    assert g.read()["lat"] == 51.5
    g.read()
    assert not g.sky_quality
    assert g.read()["mode"] == 3


def test_damaged_bytes_cannot_turn_into_different_coordinates():
    for bad in (TPV3D.encode().replace(b'51.5', b'5\xff1.5'),
                TPV3D.replace('"lat":51.5', '"lat":12,"lat":51.5')):
        g, _ = make_gps([bad, TPV3D])
        assert g.read() is None
        assert g.current_fix() is None and g.readings_rejected == 1
        assert g.read()["lat"] == 51.5


def test_oversized_line_cannot_become_a_new_report_midway():
    for start in ("", TPV3D):
        g, _ = make_gps([start + "x" * (gps.MAX_BUFFER_BYTES + 1), TPV3D, TPV2D])
        first = g.read()
        assert bool(first) == bool(start)
        assert g.read() is None
        assert g.readings_rejected == 1
        assert g.read()["mode"] == 2


def test_split_utf8_characters_survive_and_lengths_are_in_bytes():
    raw = TPV3D.replace('"class"', '"device":"é","class"').encode()
    cut = raw.index(b'\xc3') + 1
    long = TPV3D.replace('"class"', '"device":"' + "é" * (gps.MAX_LINE_BYTES // 2) + '","class"')
    g, _ = make_gps([raw[:cut], raw[cut:], long, TPV3D])
    assert g.read() is None
    assert g.read()["mode"] == 3
    assert g.read() is None and g.readings_rejected == 1
    assert g.read()["mode"] == 3
