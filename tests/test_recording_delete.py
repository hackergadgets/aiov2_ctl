"""Synthetic captures only. Exercise changes between the two removals."""
import os

import pytest

from ops_agent import recorder


@pytest.fixture
def pair(tmp_path):
    path = tmp_path / "example.cu8"
    path.write_bytes(b"ab")
    note = path.with_suffix(".json")
    note.write_text('{"sample_rate":2400000}')
    return path, note


@pytest.mark.parametrize("missing", [True, False])
def test_failed_delete_keeps_original_sidecar(pair, monkeypatch, missing):
    path, note = pair
    remove = os.remove

    def deny(name):
        if name == str(path):
            raise PermissionError("busy")
        remove(name)

    if missing:
        path.unlink()
    else:
        monkeypatch.setattr(recorder.os, "remove", deny)
    assert recorder.delete_recording(str(path)) is False
    assert path.exists() != missing
    assert note.exists() and recorder.read_sidecar(str(path)) == {"sample_rate": 2400000}


@pytest.mark.parametrize("change", ["main", "sidecar", "created", "edited"])
def test_new_or_changed_capture_is_left_alone(pair, monkeypatch, change):
    path, note = pair
    remove = os.remove
    if change == "created":
        note.unlink()

    def replace(name):
        remove(name)
        if name == str(path):
            if change == "main":
                path.write_bytes(b"new")
            elif change == "sidecar":
                other = note.with_suffix(".tmp")
                other.write_text("replacement")
                other.replace(note)
            else:
                note.write_text("replacement")

    monkeypatch.setattr(recorder.os, "remove", replace)
    assert recorder.delete_recording(str(path)) is True
    if change == "main":
        assert path.read_bytes() == b"new"
        assert recorder.read_sidecar(str(path)) == {"sample_rate": 2400000}
    else:
        assert note.read_text() == "replacement"


def test_replaced_recording_before_removal_keeps_both_files(pair, monkeypatch):
    path, note = pair
    lstat = os.lstat

    def replace(name, *args, **kwargs):
        info = lstat(name, *args, **kwargs)
        if name == str(note):
            other = path.with_suffix(".new")
            other.write_bytes(b"replacement")
            other.replace(path)
        return info

    monkeypatch.setattr(recorder.os, "lstat", replace)
    assert not recorder.delete_recording(str(path))
    assert path.read_bytes() == b"replacement" and note.exists()
