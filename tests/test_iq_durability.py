"""Use temporary files only, with no receiver."""
import json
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


@pytest.mark.parametrize("rate", ["2400000", -1, True, 0, 1.5, 1_000_000_001])
def test_recovery_refuses_invalid_rate_before_truncating(tmp_path, rate):
    path = tmp_path / "interrupted.cu8"
    path.write_bytes(b"abcde")
    sidecar = Path(recorder.sidecar_path(path))
    original = json.dumps({"sample_rate": rate, "complete": False}).encode()
    sidecar.write_bytes(original)
    with pytest.raises(recorder.Refused, match="sample rate"):
        recorder.recover(path)
    assert path.read_bytes() == b"abcde"
    assert sidecar.read_bytes() == original


@pytest.mark.parametrize("end", [None, 1003 / 2_400_000, 1.0])
@pytest.mark.parametrize("tail", [b"", b"x"])
def test_trim_to_end_keeps_every_complete_iq_sample(tmp_path, end, tail):
    path = tmp_path / "source.cu8"
    samples = b"ab" * 1002 + b"xy"
    path.write_bytes(samples + tail)
    Path(recorder.sidecar_path(path)).write_text('{"sample_rate":2400000}')
    result = recorder.trim_iq(path, 0, end)
    assert Path(result).read_bytes() == samples
    assert recorder.read_sidecar(result)["bytes"] == len(samples)
    assert path.read_bytes() == samples + tail
