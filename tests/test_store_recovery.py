"""Disposable I/Q captures only."""
import os
from pathlib import Path

import pytest

from ops_agent.files_store import Denied, FilesStore
from ops_agent import recorder


def test_stalled_writer_cannot_be_recovered_until_closed(tmp_path):
    store = FilesStore({"recordings": (str(tmp_path), "test", False)})
    writer = recorder.IQWriter(100e6, 48000, folder=str(tmp_path), min_free_bytes=0)
    writer.write(b"abcde")
    writer._fh.flush()
    with pytest.raises(Denied):
        store.recover_recording(writer.path)
    os.utime(writer.path, (100, 100))
    assert store.recordings()[0]["interrupted"]
    with pytest.raises(Denied, match="still in use"):
        store.recover_recording(writer.path)
    assert Path(writer.path).read_bytes() == b"abcde"
    writer._fh.close()  # simulated interruption before sidecar completion
    result = store.recover_recording(writer.path)
    assert result["recovered"] and result["bytes"] == 4
    assert Path(writer.path).read_bytes() == b"abcd"
    assert not store.recordings()[0]["interrupted"]
    os.utime(writer.path, (100, 100))
    with pytest.raises(Denied, match="already complete"):
        store.recover_recording(writer.path)


def test_replaced_selection_never_follows_neighbour_link(tmp_path):
    store = FilesStore({"recordings": (str(tmp_path), "test", False)})
    original = tmp_path / "another.cu8"
    original.write_bytes(b"capture")
    alias = tmp_path / "old.cu8"
    alias.symlink_to(original)
    for method in (store.delete_recording, store.recover_recording):
        with pytest.raises(Denied):
            method(alias)
    assert original.read_bytes() == b"capture"
