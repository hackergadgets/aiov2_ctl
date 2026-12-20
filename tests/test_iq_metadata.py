"""Corrupt metadata must never authorise a change to a recording."""
import pytest
from ops_agent import recorder


@pytest.mark.parametrize("fields", [
    '"sample_rate":1,"sample_rate":2',
    '"sample_rate":2,"complete":true,"complete":false',
    '"sample_rate":2,"extra":{"gain":1,"gain":2}',
    '"sample_rate":2,"gain":NaN',
    '"sample_rate":2,"frequency_hz":1e999',
    '"sample_rate":2,"gain":-Infinity',
    '"sample_rate":2,"note":"' + "x"*1048576 + '"',
    '"sample_rate":2,"extra":' + "["*48 + "]"*48,
], ids=["rate", "complete", "nested", "nan", "overflow", "infinite", "oversize", "depth"])
def test_ambiguous_metadata_does_not_authorise_recovery(tmp_path, fields):
    path = tmp_path / "recording.cu8"
    path.write_bytes(b"abcde")
    side = path.with_suffix(".json")
    raw = ("{" + fields + "}").encode()
    side.write_bytes(raw)
    with pytest.raises(recorder.Refused, match="invalid recording sidecar"):
        recorder.recover(path)
    assert path.read_bytes() == b"abcde"
    assert side.read_bytes() == raw
    assert recorder.read_sidecar(path) == {}
    info, = recorder.list_recordings(tmp_path, now=path.stat().st_mtime+120)
    assert info["sample_rate"] is None and info["seconds"] is None and not info["interrupted"]


def test_pretty_printed_recovery_would_exceed_limit(tmp_path, monkeypatch):
    path = tmp_path / "demo.cu8"
    path.write_bytes(b"abcde")
    side = path.with_suffix(".json")
    raw = b'{"sample_rate":2,"complete":false}'
    side.write_bytes(raw)
    monkeypatch.setattr(recorder, "MAX_SIDECAR_BYTES", 64)
    with pytest.raises(recorder.Refused, match="too large"):
        recorder.recover(path)
    assert path.read_bytes() == b"abcde" and side.read_bytes() == raw
