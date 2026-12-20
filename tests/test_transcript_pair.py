"""Never attribute one saved transcript to two distinct WAV recordings."""
import subprocess
import wave

import pytest

from ops_agent import transcribe as tr


def wav(path, sample):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(sample * 1600)


def test_same_stem_search_and_force_refuse_ambiguous_text(tmp_path, monkeypatch):
    one, two = tmp_path / "field.wav", tmp_path / "field.WaV"
    wav(one, b"ab")
    if two.exists():
        pytest.skip("requires a case-sensitive filesystem")
    wav(two, b"cd")
    notes = tmp_path / "field.txt"
    text = "[00:00:00.000 --> 00:00:00.100] garden\n"
    notes.write_text(text)
    warnings = []
    assert not tr.search("garden", tmp_path, warn=warnings.append)
    assert len(warnings) == 2 and all("same transcript" in msg for msg in warnings)
    monkeypatch.setattr(tr, "find_tool", lambda *_: pytest.fail("unexpected recognition"))
    for recording in (one, two):
        assert not tr.has_transcript(recording)
        assert tr.read_transcript(recording) == []
        for force in (False, True):
            with pytest.raises(tr.TranscribeError, match="same transcript"):
                tr.transcribe(recording, force=force)
    assert notes.read_text() == text
    two.unlink()
    assert tr.search("garden", tmp_path) == [(str(one), 0.0, "garden")]


def test_second_wav_appears_during_recognition(tmp_path):
    one, two = tmp_path / "demo.WAV", tmp_path / "demo.wav"
    wav(one, b"ab")
    if two.exists():
        pytest.skip("requires a case-sensitive filesystem")

    def recognise(cmd, **kwargs):
        wav(two, b"cd")
        return subprocess.CompletedProcess(cmd, 0, "[00:00:00.000 --> 00:00:00.100] garden", "")

    with pytest.raises(tr.TranscribeError, match="same transcript"):
        tr.transcribe(one, which=lambda _: "fixture", model="fixture", run=recognise)
    assert not one.with_suffix(".txt").exists()
    assert not list(tmp_path.glob(".transcript-*"))


def test_active_wav_cannot_replace_text_or_start_benchmark(tmp_path):
    import numpy as np
    from ops_agent import recorder

    calls = []

    def recognise(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "[00:00:00.000 --> 00:00:00.100] finished", "")

    with recorder.WavWriter(1e8, 16000, folder=tmp_path) as writer:
        writer.write(np.zeros(16000, dtype=np.int16))
        writer._output.flush()  # A quiet writer can already have a valid WAV header.
        text = tr.transcript_path(writer.path)
        with open(text, "w") as stream:
            stream.write("previous text")
        with pytest.raises(tr.TranscribeError, match="still in use"):
            tr.transcribe(writer.path, which=lambda _: "fixture", model="fixture", run=recognise, force=True)
        with pytest.raises(tr.TranscribeError, match="still in use"):
            tr.benchmark(writer.path, folders=[tmp_path], which=lambda _: "fixture", run=recognise)
        assert not calls
        with open(text) as stream:
            assert stream.read() == "previous text"
        writer.write(np.zeros(16000, dtype=np.int16))

    _, segments = tr.transcribe(writer.path, which=lambda _: "fixture", model="fixture", run=recognise, force=True)
    assert segments == [(0.0, 0.1, "finished")] and len(calls) == 1
    assert tr.transcribe(writer.path)[1] == segments
