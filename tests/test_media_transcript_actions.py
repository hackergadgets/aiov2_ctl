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


def test_missing_player_still_allows_wav_search_and_explicit_transcription(recording, monkeypatch):
    from PyQt6 import QtCore, QtWidgets
    from PyQt6.QtTest import QTest

    wav, text, recognise = recording
    catalogue = [dict(kind="iq", name="raw.cu8", path=str(wav.with_suffix(".cu8")))]
    monkeypatch.setattr(media, "_load_qt", lambda: None)
    monkeypatch.setattr(media, "_sdr_recordings", lambda: catalogue)
    pending, results = [], []
    monkeypatch.setattr(media, "in_background", lambda work, done: pending.append((work, done)))
    notice = Mock()
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", notice)

    def inspect(dialog):
        query = dialog.findChild(QtWidgets.QLineEdit)
        query.setText("FIXTURE")
        output = dialog.findChild(QtWidgets.QPlainTextEdit)
        results.append((output.accessibleName(), output.toPlainText()))
        if len(results) == 2:
            query.setText("unmatched")
            assert any("Skipped 1 invalid timestamp." in label.text()
                       for label in dialog.findChildren(QtWidgets.QLabel))
            assert output.toPlainText() == "No matching lines."

    monkeypatch.setattr(QtWidgets.QDialog, "exec", inspect)
    panel = media.build(None)
    panel.show()
    try:
        picker = panel.findChild(QtWidgets.QComboBox)
        assert not picker.count() and not picker.isEnabled()
        catalogue.append(dict(kind="audio", name=wav.name, path=str(wav)))
        panel.refresh()
        assert picker.count() == 1 and picker.currentData() == str(wav)
        assert picker.isEnabled() and picker.accessibleName()
        button = next(b for b in panel.findChildren(QtWidgets.QPushButton) if b.text() == "Search transcript")
        assert button.isVisible() and not pending
        QTest.keyClick(button, QtCore.Qt.Key.Key_Space)
        work, done = pending.pop()
        assert not button.isEnabled()
        done(work())
        assert results == [("Timestamped transcript results", text.read_text())]
        button.click()
        work, done = pending.pop()
        text.write_text(text.read_text() + "[00:00:08.000 --> 00:00:03.000] backwards\n")
        done(work())
        assert results[1] == results[0]
        button.click()
        work, done = pending.pop()
        text.unlink()
        with pytest.raises(transcribe.TranscribeError) as error:
            work()
        done(error.value)
        notice.assert_called_once()
        recognise.assert_not_called()
        assert button.isEnabled() and button.text() == "Transcribe offline"
        recognise.side_effect = None
        recognise.return_value = (str(text), [(1, 2, "fixture words")])
        button.click()
        work, done = pending.pop()
        catalogue.clear()
        panel.refresh()
        done(work())
        recognise.assert_called_once_with(str(wav))
        assert len(results) == 2 and not button.isVisible()
    finally:
        panel.close()
        panel.deleteLater()


def test_search_recovers_valid_lines_around_invalid_utf8(recording):
    wav, text, recognise = recording
    first = text.read_bytes()
    damaged = b"[00:00:02.000 --> 00:00:03.000] private words\xff\n"
    last = b"[00:00:03.000 --> 00:00:04.000] other words\n"
    text.write_bytes(first + damaged + last)
    warnings = []
    saved, rows = media.run_transcript_action(wav, "search", warn=warnings.append)
    assert saved == str(text)
    assert rows == [(1.0, 2.0, "fixture words"), (3.0, 4.0, "other words")]
    assert warnings == ["Skipped 1 line with invalid UTF-8."]
    assert transcribe.read_transcript(wav) == []  # no silent reuse as a complete cache
    assert transcribe.search("words", wav.parent) == [
        (str(wav), 1.0, "fixture words"), (str(wav), 3.0, "other words")]
    recognise.assert_not_called()
    assert text.read_bytes() == first + damaged + last
