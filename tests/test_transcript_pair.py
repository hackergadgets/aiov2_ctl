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
