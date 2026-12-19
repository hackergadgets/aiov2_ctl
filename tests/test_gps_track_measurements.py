"""A bad optional GPS field must not cost a usable track."""
import pytest

from ops_gui import gps_track as g


@pytest.mark.parametrize("bad", [True, "n/a", [], float("nan"), float("inf"), 10 ** 500])
def test_coordinate_kept_without_damaged_measurements(bad):
    track = []
    assert g.add_point(track, {"mode": 3, "lat": 51, "lon": 0, "alt": bad, "speed": bad}, now=0)
    assert track[0]["alt"] is track[0]["speed"] is None
    assert g.add_point(track, {"mode": 3, "lat": 52, "lon": 0, "alt": -2.5, "speed": 0}, now=5)
    stats = g.track_stats(track)
    assert stats["alt_min"] == stats["alt_max"] == -2.5
    assert stats["max"] == 0
    text = g.gpx_text(track)
    assert text.count("<trkpt ") == 2 and text.count("<ele>") == 1


def test_recovered_points_omit_only_invalid_measurements():
    points = [{"lat": 51, "lon": 0, "alt": "bad", "speed": -1, "t": 0},
              {"lat": 52, "lon": 0, "alt": float("inf"), "speed": False, "t": 5}]
    stats = g.track_stats(points)
    assert stats["alt_min"] is stats["alt_max"] is stats["max"] is None
    assert "<ele>" not in g.gpx_text(points)
