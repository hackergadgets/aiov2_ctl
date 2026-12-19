from unittest.mock import patch

import pytest

from ops_gui import gps_track as track


def test_skips_damaged_rows_without_counting_display_limit(tmp_path):
    path = tmp_path / "track.csv"
    path.write_bytes(b"time,lat,lon,alt_m\na,1,2\nb,3,4\ntorn\nc,91,4\n")
    rows, status, skipped = track._waypoint_report(path, limit=1)
    assert (rows[0]["time"], status, skipped) == ("b", "partial", 2)
    assert track.read_waypoints_status(path, cap=4) == ([], "damaged")


def test_exact_boundary_keeps_first_complete_row(tmp_path):
    path = tmp_path / "track.csv"
    path.write_bytes(b"older,0,0\na,1,2\nb,3,4\n")
    rows, status = track.read_waypoints_status(path, cap=12)
    assert ([row["time"] for row in rows], status) == (["b", "a"], "ok")
    assert track._waypoint_report(path, cap=11)[1:] == ("ok", 0)


def test_append_creates_private_parents_and_reports_directory_failure(tmp_path):
    path = tmp_path / "new" / "nested" / "track.csv"
    with patch.object(track, "sync_directory", side_effect=OSError("sync")) as sync:
        with pytest.raises(OSError, match="sync"):
            track.append_record(path, "a,1,2\n")
    sync.assert_called_once_with(str(path.parent))
    assert path.read_bytes() == b"a,1,2\n"
    assert path.parent.stat().st_mode & 0o077 == 0
