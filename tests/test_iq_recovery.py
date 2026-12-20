"""Interrupted recordings in temporary folders. No receiver or live data."""
import json
import os

import pytest

from ops_agent import recorder


@pytest.fixture
def pair(tmp_path):
    iq = tmp_path / "test.cu8"
    iq.write_bytes(b"abcde")
    side = iq.with_suffix(".json")
    side.write_text(json.dumps({"format": "cu8", "sample_rate": 2, "complete": False}))
    return iq, side


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("link", ["symbolic", "hard"])
def test_refuse_linked_pair(pair, index, link):
    saved = [p.read_bytes() for p in pair]
    path = pair[index]
    original = path.rename(path.with_suffix(".original"))
    if link == "symbolic":
        path.symlink_to(original)
    else:
        path.hardlink_to(original)
    with pytest.raises(recorder.Refused):
        recorder.recover(pair[0])
    assert [p.read_bytes() for p in pair] == saved
    assert original.read_bytes() == saved[index]


@pytest.mark.parametrize("index", [0, 1])
def test_replacement_while_reading(pair, index, monkeypatch):
    iq, side = pair
    original = json.load

    def swap(*args, **kwargs):
        result = original(*args, **kwargs)
        replacement = iq.with_suffix(".new")
        replacement.write_bytes(b"unrelated")
        replacement.replace(pair[index])
        return result

    monkeypatch.setattr(json, "load", swap)
    with pytest.raises(recorder.Refused):
        recorder.recover(iq)
    assert pair[index].read_bytes() == b"unrelated"
    if index:
        assert iq.read_bytes() == b"abcde"
    else:
        assert not json.loads(side.read_text())["complete"]


@pytest.mark.parametrize("odd", [True, False])
def test_raw_sync_precedes_publication_even_on_retry(pair, monkeypatch, odd):
    iq, side = pair
    if not odd:
        iq.write_bytes(b"abcd")
    before = side.read_bytes()

    def fail(fd):
        assert os.path.samestat(iq.stat(), os.fstat(fd))
        assert iq.read_bytes() == b"abcd"
        raise OSError("failed data sync")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        with pytest.raises(OSError, match="failed data sync"):
            recorder.recover(iq)
    assert side.read_bytes() == before
    result = recorder.recover(iq)
    assert result["complete"] and result["bytes"] == 4 and result["duration_s"] == 1
    assert recorder.recover(iq) == result


def test_replacement_during_metadata_sync(pair, monkeypatch):
    iq, side = pair
    sync = os.fsync

    def swap(fd):
        sync(fd)
        if not os.path.samestat(iq.stat(), os.fstat(fd)):
            side.write_bytes(b"new metadata")

    monkeypatch.setattr(os, "fsync", swap)
    with pytest.raises(recorder.Refused):
        recorder.recover(iq)
    assert side.read_bytes() == b"new metadata"
    assert set(iq.parent.iterdir()) == set(pair)


def test_recording_grows_during_sync(pair, monkeypatch):
    iq, side = pair
    sync = os.fsync

    def append(fd):
        sync(fd)
        if os.path.samestat(iq.stat(), os.fstat(fd)):
            with iq.open("ab") as stream:
                stream.write(b"ef")

    monkeypatch.setattr(os, "fsync", append)
    with pytest.raises(recorder.Refused):
        recorder.recover(iq)
    assert iq.read_bytes() == b"abcdef"
    assert not json.loads(side.read_text())["complete"]


def test_unrelated_file_is_not_truncated(pair):
    iq, _ = pair
    unrelated = iq.rename(iq.with_suffix(".wav"))
    with pytest.raises(recorder.Refused):
        recorder.recover(unrelated)
    assert unrelated.read_bytes() == b"abcde"
