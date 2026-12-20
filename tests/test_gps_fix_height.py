"""Saved positions and heights must refer to the same fix."""
import time

import pytest

from ops_gui import gps_panel, gps_track


def test_losing_3d_fix_keeps_position_without_stale_height(tmp_path):
    track = []
    fix = dict(mode=3, lat=51, lon=0, altMSL=-3, alt=200, altHAE=46)
    assert gps_track.add_point(track, fix, now=0)
    assert gps_panel.waypoint_line(fix, "when").endswith(",-3.0\n")
    fix.update(mode=2, lat=52)
    assert gps_track.add_point(track, fix, now=10)
    assert gps_track.track_stats(track)["alt_max"] == -3
    assert gps_track.gpx_text(track).count("<ele>") == 1
    path = tmp_path / "places.csv"
    gps_panel.save_waypoint(fix, path)
    assert path.read_text().endswith(",52.000000,0.000000,\n")
    assert gps_track.new_track_path(tmp_path, now=0).endswith(time.strftime("track-%Y%m%d-%H%M%S.gpx", time.localtime(0)))


@pytest.mark.parametrize("value", [False, float("inf"), float("nan"), 10 ** 500, "bad", []])
def test_invalid_optional_height_does_not_break_waypoint(value):
    assert gps_panel.waypoint_line(dict(mode=3, lat=0, lon=0, alt=value), "t") == "t,0.000000,0.000000,\n"


@pytest.mark.parametrize("bad", [dict(mode=1), dict(lat=True), dict(lon=181), dict(lat=float("nan"))])
def test_invalid_waypoint_never_creates_file(tmp_path, bad):
    path = tmp_path / "places.csv"
    assert gps_panel.save_waypoint(dict(mode=2, lat=51, lon=0) | bad, path) is None
    assert not path.exists()
