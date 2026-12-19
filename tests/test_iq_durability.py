"""Use temporary files only, with no receiver."""
import os
from pathlib import Path

import pytest

from ops_agent import recorder


def writer(folder):
    return recorder.IQWriter(1e8, 48000, folder=str(folder), min_free_bytes=0)


def test_race_for_name_keeps_other_capture(tmp_path, monkeypatch):
    path = tmp_path / "existing.cu8"
    path.write_bytes(b"prior")
    monkeypatch.setattr(recorder, "_unique_path", lambda *args: str(path))
    with pytest.raises(FileExistsError):
        writer(tmp_path)
    assert path.read_bytes() == b"prior"


def test_private_data_and_sidecar_ignore_fixed_temp(tmp_path, monkeypatch):
    path = tmp_path / "clip.cu8"
    monkeypatch.setattr(recorder, "_unique_path", lambda *args: str(path))
    sidecar = Path(recorder.sidecar_path(str(path)))
    pending = Path(str(sidecar) + ".tmp")
    pending.write_bytes(b"prior")
    with writer(tmp_path) as w:
        w.write(b"abcd")
    assert pending.read_bytes() == b"prior"
    for item in (path, sidecar):
        assert not item.stat().st_mode & 0o077


def test_sync_failure_marks_recording_failed(tmp_path, monkeypatch):
    w = writer(tmp_path)
    w.write(b"abcd")
    fd = w._fh.fileno()
    real = os.fsync

    def sync(number):
        if number == fd and w._fh is not None:
            raise OSError("sync failed")
        real(number)

    monkeypatch.setattr(os, "fsync", sync)
    w.close()
    assert w.stopped == "write_error"
    assert recorder.read_sidecar(w.path)["failed"]


def test_failed_final_metadata_does_not_become_success(tmp_path, monkeypatch):
    w = writer(tmp_path)
    w.write(b"abcd")

    def fail(*args):
        raise OSError("missing card")

    monkeypatch.setattr(recorder, "_write_json_atomic", fail)
    for _ in range(2):
        with pytest.raises(OSError, match="missing card"):
            w.close()
    assert not recorder.read_sidecar(w.path)["complete"]


def test_uncertain_trim_sync_keeps_published_pair(tmp_path, monkeypatch):
    from ops_agent import persistence

    with writer(tmp_path) as w:
        w.write(b"abcd")

    def fail(*args):
        raise OSError("directory sync")

    monkeypatch.setattr(persistence, "sync_directory", fail)
    clip = str(tmp_path / "trim.cu8")
    with pytest.raises(OSError, match="directory sync"):
        recorder.trim_iq(w.path, 0, out_path=clip)
    assert Path(clip).read_bytes() == b"abcd"
    assert recorder.read_sidecar(clip)["bytes"] == 4
