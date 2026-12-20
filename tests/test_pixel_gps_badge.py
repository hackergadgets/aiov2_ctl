"""Home badge and fix notification inputs, using only synthetic gpsd lines."""
import json

import pytest

from ops_gui import pixel


def tpv(mode, **fields):
    return json.dumps({"class": "TPV", "mode": mode, **fields})


@pytest.mark.parametrize("mode", [True, False, 3.0, "2", -1, 4, None])
def test_bad_mode_clears_an_earlier_fix(mode):
    assert pixel.parse_gpsd([tpv(3), tpv(mode)]) == (None, None)


@pytest.mark.parametrize("fields", [
    {"lat": 91, "lon": 0}, {"lat": 0, "lon": -181}, {"lat": 1},
    {"lon": 1}, {"lat": True, "lon": 0}, {"lat": "0", "lon": 0},
    {"lat": 0, "lon": float("nan")}, {"lat": float("inf"), "lon": 0},
])
def test_invalid_coordinates_do_not_light_a_fix_badge(fields):
    gps = pixel.parse_gpsd([tpv(3), tpv(2, **fields)])
    assert gps == (None, None)
    assert pixel.rack_rows({"rails": {"GPS": "on"}}, gps)[0] == ("GPS", "warn", "WAITING")


def test_mode_only_no_fix_boundaries_and_recovery():
    for mode in range(4):
        assert pixel.parse_gpsd([tpv(mode)]) == (mode, None)
    for lat, lon in [(-90, 180), (90, -180), (0, 0)]:
        assert pixel.parse_gpsd([tpv(4), tpv(3, lat=lat, lon=lon)]) == (3, None)
    assert pixel.parse_gpsd([tpv(3), tpv(1, lat=None)]) == (1, None)


def test_only_boolean_true_counts_and_a_bad_sky_clears_the_count():
    sats = [{"used": value} for value in (True, False, "false", 1, {}, [1], None)]
    sky = json.dumps({"class": "SKY", "satellites": [*sats, None, {}]})
    assert pixel.parse_gpsd(["[" * 2000 + "]" * 2000, sky, tpv(2)]) == (2, 1)
    assert pixel.parse_gpsd([sky, '{"class":"SKY","satellites":{}}']) == (None, None)
    assert pixel.parse_gpsd([sky, '{"class":"SKY","satellites":[]}']) == (None, 0)
