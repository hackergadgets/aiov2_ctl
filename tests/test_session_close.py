from unittest.mock import patch

from ops_gui import everything as ev


def test_failed_final_sync_still_closes_and_offers_recovery(tmp_path):
    writer = ev.Writer(directory=tmp_path)
    handle = writer.file
    assert writer.write({"k": "sample", "ts": 42})
    with patch.object(ev.os, "fsync", side_effect=OSError("disk failure")):
        writer.close()
    assert handle.closed
    report = ev.save_report(1, 0, writer.kept["sample"], 0, writer.problem)
    assert not report["ok"]
    assert "could not be confirmed" in ev.save_headline(report, "session.jsonl")


def test_failed_stop_line_is_not_a_successful_save(tmp_path):
    writer = ev.Writer(directory=tmp_path)
    with patch.object(writer.file, "write", side_effect=OSError("full")):
        assert not writer.write({"k": "stop", "ts": 45})
    writer.close()
    assert writer.problem


def test_session_directory_is_synced_on_creation(tmp_path):
    with patch.object(ev.gps_track, "sync_directory", side_effect=OSError("directory failure")):
        writer = ev.Writer(directory=tmp_path)
        writer.close()
    assert writer.problem


def test_stop_and_full_notice_respect_reserved_space(tmp_path):
    writer = ev.Writer(directory=tmp_path, reserve=512)
    with patch.object(ev, "disk_free", return_value=512):
        assert not writer.write({"k": "sample", "ts": 42})
        assert not writer.write({"k": "stop", "ts": 45})
    writer.close()
    assert writer.size == 0
    assert writer.problem
