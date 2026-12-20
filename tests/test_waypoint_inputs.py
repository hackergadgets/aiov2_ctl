import os
import subprocess
import sys

import pytest

from ops_gui.gps_track import append_record, read_waypoints_status


def test_waypoint_pipe_never_waits_for_writer(tmp_path):
    pipe = tmp_path / "waypoints.csv"
    os.mkfifo(pipe)
    subprocess.run([sys.executable, "-B", "-c",
                    "from ops_gui.gps_track import read_waypoints_status; import sys; "
                    "assert read_waypoints_status(sys.argv[1]) == ([], 'unreadable')", str(pipe)],
                   check=True, timeout=5)
    with pytest.raises(OSError):
        append_record(pipe, "test")


def test_linked_waypoints_are_neither_read_nor_modified(tmp_path):
    target = tmp_path / "other.csv"
    data = "time,lat,lon,alt\n12,51,0,2\n"
    target.write_text(data)
    path = tmp_path / "waypoints.csv"
    path.symlink_to(target)
    assert read_waypoints_status(path) == ([], "unreadable")
    with pytest.raises(OSError):
        append_record(path, "test")
    assert target.read_text() == data
