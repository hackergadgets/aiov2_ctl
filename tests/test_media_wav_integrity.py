"""Offline regression checks for the shared Media recording catalogue and WAV cuts."""

import wave

import pytest

from ops_agent import recorder


def _audio(path):
    samples = bytes(1564 * 2) + b"\x01\x00"
    with wave.open(str(path), "wb") as writer:
        writer.setparams((1, 2, 48000, 0, "NONE", ""))
        writer.writeframes(samples)
    return samples


def test_bad_headers_do_not_hide_playable_audio(tmp_path):
    good = tmp_path / "good.wav"
    _audio(good)
    data = good.read_bytes()
    bad = tmp_path / "missing-rate.wav"
    bad.write_bytes(data[:24] + bytes(4) + data[28:])
    broken = tmp_path / "bad-chunk.wav"
    broken.write_bytes(data[:12] + b"JUNK" + bytes([255]) * 4)
    entries = {e["name"]: e for e in recorder.list_recordings(str(tmp_path))}
    assert entries[good.name]["seconds"] == 1565 / 48000
    for path in (bad, broken):
        assert entries[path.name]["seconds"] is None
        assert entries[path.name]["sample_rate"] is None
    with pytest.raises(recorder.Refused, match="sample rate"):
        recorder.trim(str(bad), 0)


def test_auto_trim_refuses_zero_channels(tmp_path):
    path = tmp_path / "bad.wav"
    _audio(path)
    data = path.read_bytes()
    path.write_bytes(data[:22] + bytes(2) + data[24:])
    with pytest.raises(recorder.Refused, match="channels"):
        recorder.activity(str(path))


def test_trim_to_end_keeps_last_sample(tmp_path):
    path = tmp_path / "good.wav"
    samples = _audio(path)
    cut = recorder.trim(str(path), 0.01)
    with wave.open(cut, "rb") as reader:
        assert reader.readframes(reader.getnframes()) == samples[480 * 2:]
