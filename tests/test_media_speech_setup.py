"""Missing speech tools require an explicit download choice. Never replay a previous click."""
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox, QPushButton, QWidget

from ops_agent import speech_setup, transcribe
from ops_gui import media
from tests._settle import close_widget


@pytest.mark.parametrize("approve", [True, False])
def test_missing_speech_setup_is_explicit(offline_layout, monkeypatch, tmp_path, approve):
    path = tmp_path / "sample.wav"
    path.touch()
    box = QWidget()
    button = QPushButton(box)
    pending = []
    monkeypatch.setattr(media, "in_background", lambda work, done: pending.append((work, done)))
    monkeypatch.setattr(speech_setup, "missing_packages", lambda: [])
    question = Mock(return_value=QMessageBox.StandardButton.Yes if approve else QMessageBox.StandardButton.No)
    monkeypatch.setattr(QMessageBox, "question", question)
    monkeypatch.setattr(QMessageBox, "information", Mock())
    install = Mock(return_value="ready")
    monkeypatch.setattr(speech_setup, "install", install)
    try:
        media._bind_transcript(box, button, lambda: str(path))()
        button.click()
        _, done = pending.pop()
        done(transcribe.SpeechSetupRequired("missing"))
        question.assert_called_once()
        install.assert_not_called()
        if approve:
            assert not button.isEnabled()
            work, finished = pending.pop()
            finished(work())
            install.assert_called_once_with()
        assert not pending and button.isEnabled()
        assert button.text() == "Transcribe offline"
    finally:
        close_widget(box)
