"""File metadata and offscreen controls only. No worker or model loads."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QProcess
from PyQt6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QPushButton

from ops_gui import local_chat as chat


@pytest.mark.parametrize("problem,advice", [
    ("empty", "Empty model file"),
    ("link", "Model links are skipped"),
    ("denied", "Check file access"),
    ("folder", "Check folder access"),
])
def test_refresh_explains_unavailable_default_without_switching(tmp_path, monkeypatch, problem, advice):
    app = QApplication.instance() or QApplication([])
    start = Mock(side_effect=AssertionError("unexpected worker"))
    monkeypatch.setattr(QProcess, "start", start)
    monkeypatch.setattr(chat, "MODEL_DIR", tmp_path)
    preferred = tmp_path / "chosen.gguf"
    other = tmp_path / "other.gguf"
    other.write_bytes(b"fixture")
    preferred.write_bytes(b"fixture")
    pref = {"backend": chat.DEFAULT_BACKEND, "name": preferred.name}
    win = SimpleNamespace(settings={chat.PREFERENCE: pref})
    page = chat.build(win)
    picker = page.findChild(QComboBox)
    field = page.findChild(QLineEdit)
    buttons = {b.text(): b for b in page.findChildren(QPushButton)}
    field.setText("unsent question")
    assert picker.currentData()[1] == preferred.name
    with monkeypatch.context() as patch:
        if problem == "empty":
            preferred.write_bytes(b"")
        elif problem == "link":
            preferred.unlink()
            preferred.symlink_to(other)
        elif problem == "denied":
            patch.setattr(chat, "os", SimpleNamespace(access=lambda p, mode: p != preferred, R_OK=4))
        else:
            patch.setattr(chat.Path, "iterdir", Mock(side_effect=PermissionError("private detail")))
        buttons["Refresh"].click()
        text = page.findChild(QLabel).text()
        assert advice in text and "Refresh" in text and "private detail" not in text
        assert picker.currentIndex() == -1 and not buttons["Send"].isEnabled()
    preferred.unlink()
    preferred.write_bytes(b"repaired fixture")
    buttons["Refresh"].click()
    assert picker.currentData()[1] == preferred.name and buttons["Send"].isEnabled()
    assert field.text() == "unsent question"
    start.assert_not_called()
    page.close()
    app.processEvents()
