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


def test_cut_stays_private_until_all_samples_are_synced(tmp_path, monkeypatch):
    import os
    import stat
    path, cut = tmp_path / "song.wav", tmp_path / "clip.wav"
    samples = _audio(path)
    sync = os.fsync
    calls = []

    def observe(fd):
        directory = stat.S_ISDIR(os.fstat(fd).st_mode)
        calls.append(directory)
        assert cut.exists() == directory
        sync(fd)

    monkeypatch.setattr(os, "fsync", observe)
    recorder.trim_wav(str(path), 0, out_path=str(cut))
    assert calls == [False, True]
    assert stat.S_IMODE(cut.stat().st_mode) == 0o600
    with wave.open(str(cut), "rb") as clip:
        assert clip.readframes(clip.getnframes()) == samples


@pytest.mark.parametrize("directory", [False, True])
def test_sync_failure_never_exposes_a_partial_cut(tmp_path, monkeypatch, directory):
    import os
    import stat
    path, cut = tmp_path / "song.wav", tmp_path / "clip.wav"
    samples = _audio(path)
    sync = os.fsync

    def fail(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode) == directory:
            raise OSError("sync failure")
        sync(fd)

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="sync failure"):
        recorder.trim_wav(str(path), 0, out_path=str(cut))
    assert set(tmp_path.iterdir()) == ({path, cut} if directory else {path})
    if directory:
        with wave.open(str(cut), "rb") as clip:
            assert clip.readframes(clip.getnframes()) == samples


def test_concurrent_cut_cannot_overwrite_another_file(tmp_path, monkeypatch):
    path, cut = tmp_path / "song.wav", tmp_path / "clip.wav"
    _audio(path)
    read = wave.Wave_read.readframes

    def create_other(self, frames):
        with cut.open("xb") as output:
            output.write(b"another recording")
        return read(self, frames)

    monkeypatch.setattr(wave.Wave_read, "readframes", create_other)
    with pytest.raises(FileExistsError):
        recorder.trim_wav(str(path), 0, out_path=str(cut))
    assert cut.read_bytes() == b"another recording"
    assert set(tmp_path.iterdir()) == {path, cut}


def test_wav_creation_cannot_truncate_an_existing_target(tmp_path, monkeypatch):
    existing = tmp_path / "old.wav"
    existing.write_bytes(b"previous recording")
    monkeypatch.setattr(recorder, "_unique_path", lambda *a: str(existing))
    with pytest.raises(FileExistsError):
        with recorder.WavWriter(100e6, 8000, folder=str(tmp_path)):
            pass
    assert existing.read_bytes() == b"previous recording"


def test_wav_stop_syncs_header_then_directory(tmp_path, monkeypatch):
    import os
    import stat
    sync = os.fsync
    calls = []

    def observe(fd):
        calls.append(stat.S_ISDIR(os.fstat(fd).st_mode))
        sync(fd)

    monkeypatch.setattr(os, "fsync", observe)
    with recorder.WavWriter(100e6, 8000, folder=str(tmp_path)) as writer:
        writer.write([0, 1, 2])
    assert calls == [False, True]
    assert writer.close() == writer.path
    assert stat.S_IMODE(os.stat(writer.path).st_mode) == 0o600
    with wave.open(writer.path, "rb") as fh:
        assert fh.getnframes() == 3


def test_stop_failure_does_not_report_success_on_second_close(tmp_path, monkeypatch):
    import os
    writer = recorder.WavWriter(100e6, 8000, folder=str(tmp_path))
    writer.write([0, 1])

    def full(fd):
        raise OSError("storage full")

    monkeypatch.setattr(os, "fsync", full)
    for attempt in range(2):
        with pytest.raises(OSError, match="storage full"):
            writer.close()
    with wave.open(writer.path, "rb") as fh:
        assert fh.getnframes() == 2


def test_short_wav_catalogue_and_trim_use_only_surviving_frames(tmp_path):
    from ops_gui.sdr_extras import recording_label

    path = tmp_path / "interrupted.wav"
    with wave.open(str(path), "wb") as writer:
        writer.setparams((2, 2, 8000, 0, "NONE", ""))
        writer.writeframes(b"abcd" * 24000)
    # Two seconds of complete frames followed by one stray byte.
    original = path.read_bytes()[:44 + 16000 * 4 + 1]
    path.write_bytes(original)
    entry, = recorder.list_recordings(str(tmp_path))
    assert entry["seconds"] == 2
    assert "truncated" in recording_label(entry)
    with pytest.raises(ValueError, match="ended before"):
        recorder.trim(str(path), 1, 3)
    assert list(tmp_path.iterdir()) == [path]
    cut = recorder.trim(str(path), 1)
    assert path.read_bytes() == original
    with wave.open(cut, "rb") as reader:
        assert reader.getnframes() == 8000
        assert reader.readframes(8000) == b"abcd" * 8000


def test_wav_duration_accounts_for_extra_header_chunks(tmp_path):
    path = tmp_path / "chunked.wav"
    _audio(path)
    raw = path.read_bytes()
    junk = b"JUNK" + (32).to_bytes(4, "little") + bytes(32)
    total = len(raw) + len(junk) - 8
    path.write_bytes(raw[:4] + total.to_bytes(4, "little") + raw[8:36] + junk + raw[36:-10])
    entry, = recorder.list_recordings(str(tmp_path))
    assert entry["seconds"] == 1560 / 48000
