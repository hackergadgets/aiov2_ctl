"""Exercise directory churn with local files only."""
import os
from pathlib import Path

import pytest

from ops_agent import recorder


def test_vanished_recording_does_not_hide_others(tmp_path, monkeypatch):
    gone = tmp_path / "gone.cu8"
    gone.touch()
    (tmp_path / "kept.cu8").write_bytes(b"abcd")
    original = os.stat

    def disappearing(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == str(gone):
            gone.unlink()
        return info

    monkeypatch.setattr(os, "stat", disappearing)
    rows = recorder.list_recordings(tmp_path)
    assert ("kept.cu8", 4) in [(row["name"], row["size"]) for row in rows]


def test_links_and_non_regular_sidecars_ignored(tmp_path):
    recording = tmp_path / "plain.cu8"
    recording.touch()
    (tmp_path / "linked.cu8").symlink_to(recording)
    (tmp_path / "linked.wav").symlink_to(recording)
    sidecar = Path(recorder.sidecar_path(str(recording)))
    other = tmp_path / "other.json"
    other.write_text('{"sample_rate": 1234}')
    sidecar.symlink_to(other)
    row, = recorder.list_recordings(tmp_path)
    assert row["name"] == recording.name and row["sample_rate"] is None
    if hasattr(os, "mkfifo"):
        sidecar.unlink()
        os.mkfifo(sidecar)
        os.mkfifo(tmp_path / "pipe.wav")
        assert recorder.list_recordings(tmp_path) == [row]


@pytest.mark.parametrize("change", ["remove", "replace", "link", "fifo"])
def test_wav_changed_between_stat_and_open(tmp_path, monkeypatch, change):
    target = tmp_path / "audio.wav"
    target.touch()
    other = tmp_path / "other"
    other.write_bytes(b"not the original")
    original = os.open
    seen = []

    def replace(path, flags, *args, **kwargs):
        if path == str(target):
            seen.append(path)
            target.unlink()
            if change == "replace":
                other.rename(target)
            elif change == "link":
                target.symlink_to(other)
            elif change == "fifo":
                assert flags & os.O_NONBLOCK
                os.mkfifo(target)
        return original(path, flags, *args, **kwargs)

    if change == "fifo" and not hasattr(os, "mkfifo"):
        pytest.skip("requires named pipes")
    monkeypatch.setattr(os, "open", replace)
    assert recorder.list_recordings(tmp_path) == []
    assert seen == [str(target)]
