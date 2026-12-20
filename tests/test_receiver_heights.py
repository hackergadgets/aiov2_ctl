"""Use GPS socket input, including receivers which omit the deprecated alt field."""
import json

import pytest

from ops_gui import fieldlog, gps_panel, gps_track
from tests.test_gps_reconnect import make_gps


def reading(mode, **values):
    return json.dumps(dict({"class": "TPV", "mode": mode, "lat": 51, "lon": 0}, **values)) + "\n"


@pytest.mark.parametrize("msl", [0, -7.5, 83])
def test_height_survives_engine_and_exports(msl):
    engine, _ = make_gps([reading(3, alt=210, altMSL=msl, altHAE=44),
                          reading(2, alt=210, altMSL=msl, altHAE=44, climb=3)])
    engine.read()
    fix = engine.current_fix()
    assert fix["alt"] == fix["altMSL"] == msl
    assert fix["altHAE"] == 44
    fields = fieldlog.gps_fields(fix, {})
    assert fields["alt_msl"] == msl and fields["alt_hae"] == 44
    assert gps_panel.waypoint_line(fix, "t").endswith(f",{msl:.1f}\n")
    track = []
    assert gps_track.add_point(track, fix, now=1)
    assert track[0]["alt"] == msl
    engine.read()
    flat = engine.current_fix()
    assert flat["lat"] == 51 and flat["mode"] == 2
    assert all(flat.get(key) is None for key in ("alt", "altMSL", "altHAE", "climb"))


@pytest.mark.parametrize("fields,expected", [
    ({"altMSL": 12}, 12), ({"altHAE": 45}, None), ({"alt": 30}, 30),
    ({"altMSL": False, "alt": 30}, None), ({"altMSL": 1e9}, None),
])
def test_never_substitute_ellipsoid_height_for_sea_level(fields, expected):
    engine, _ = make_gps([reading(3, **fields)])
    engine.read()
    assert engine.current_fix()["alt"] == expected
