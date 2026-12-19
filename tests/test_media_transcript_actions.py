"""Media must not turn a read-only transcript search into an expensive background job."""
import os
from unittest.mock import Mock

import pytest

from ops_agent import files_store, transcribe
from ops_gui import media


@pytest.fixture
def recording(tmp_path, monkeypatch):
    wav = tmp_path / "sample.wav"
    wav.write_bytes(b"fixture")
    text = wav.with_suffix(".txt")
    text.write_text("[00:00:01.000 --> 00:00:02.000] fixture words\n")
    root = Mock()
    root.recording_path.return_value = str(wav)
    monkeypatch.setattr(files_store, "FilesStore", lambda: root)
    recognise = Mock(side_effect=AssertionError("unexpected recognition"))
    monkeypatch.setattr(transcribe, "transcribe", recognise)
    return wav, text, recognise


def test_search_intent_survives_a_missing_transcript(recording):
    wav, text, recognise = recording
    action = media.transcript_action(wav)
    assert action == "search"
    assert media.run_transcript_action(wav, action) == (str(text), [(1.0, 2.0, "fixture words")])
    text.unlink()
    with pytest.raises(transcribe.TranscribeError, match="No speech recognition"):
        media.run_transcript_action(wav, action)
    recognise.assert_not_called()
    assert media.transcript_action(wav) == "transcribe"
    recognise.side_effect = None
    media.run_transcript_action(wav, "transcribe")
    recognise.assert_called_once_with(str(wav))


@pytest.mark.parametrize("damage", ["old", "empty", "linked"])
def test_uncertain_text_is_flagged_and_never_overwritten(recording, damage):
    wav, text, recognise = recording
    if damage == "old":
        os.utime(text, (1, 1))
    elif damage == "empty":
        text.write_bytes(b"")
    else:
        text.unlink()
        text.symlink_to(wav)
    action = media.transcript_action(wav)
    assert action == "review"
    with pytest.raises(transcribe.TranscribeError, match="Review"):
        media.run_transcript_action(wav, action)
    recognise.assert_not_called()
    assert text.exists()
