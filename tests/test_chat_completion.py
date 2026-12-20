"""Drive completion before the next Qt timer tick, without starting an actual worker."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import local_chat as chat


@pytest.mark.parametrize("change", ["power", "timeout", "selection", "roundtrip", "draft"])
def test_local_completion_discards_stale_reply_before_history(tmp_path, monkeypatch, change):
    from PyQt6 import QtCore, QtWidgets

    for name in ("one.gguf", "two.gguf"):
        (tmp_path / name).write_bytes(b"fixture")
    clock = Mock(return_value=100)
    win = SimpleNamespace(reason="")
    monkeypatch.setattr(chat, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(chat, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(chat, "power_block", lambda w: w.reason)
    process = QtCore.QProcess
    requests = []
    monkeypatch.setattr(process, "start", lambda *args: None)
    monkeypatch.setattr(process, "write", lambda p, data: requests.append(json.loads(data)))
    monkeypatch.setattr(process, "closeWriteChannel", lambda p: None)
    monkeypatch.setattr(process, "readAllStandardOutput", lambda p: b'"stale reply"')
    page = chat.build(win)
    try:
        field = page.findChild(QtWidgets.QLineEdit)
        picker = page.findChild(QtWidgets.QComboBox)
        log = page.findChild(QtWidgets.QPlainTextEdit)
        child = page.findChild(process)
        field.setText("first question")
        field.returnPressed.emit()
        assert len(requests) == 1
        if change == "power":
            win.reason = "Power warning."
        elif change == "timeout":
            clock.return_value += 301
        elif change == "draft":
            field.setText("edited question")
        else:
            picker.setCurrentIndex(1)
            if change == "roundtrip":
                picker.setCurrentIndex(0)
            field.setText("first question")
        draft = field.text()
        child.finished.emit(0, process.ExitStatus.NormalExit)
        assert not log.toPlainText()
        assert field.isEnabled() and field.text() == draft
        win.reason = ""
        field.setText("retry")
        field.returnPressed.emit()
        assert len(requests) == 2
        assert [m["role"] for m in requests[-1]["messages"]] == ["system", "user"]
    finally:
        page.stop()
        page.deleteLater()


@pytest.mark.parametrize("broken", [
    pytest.param(b"[" * 5000 + b"]" * 5000, id="deeply-nested"),
    pytest.param(b'"reply \\ud800"', id="unpaired-surrogate"),
    pytest.param(b'"\\u0000"', id="null-character"),
])
def test_bad_local_reply_keeps_draft_and_previous_history(tmp_path, monkeypatch, broken):
    import sys
    from PyQt6 import QtCore, QtWidgets

    (tmp_path / "one.gguf").write_bytes(b"fixture")
    monkeypatch.setattr(chat, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(chat, "power_block", lambda win: "")
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, *_: errors.append(kind))
    process = QtCore.QProcess
    requests = []
    replies = iter([b'"first answer"', broken, json.dumps("second answer 🌦").encode()])
    monkeypatch.setattr(process, "start", lambda *args: None)
    monkeypatch.setattr(process, "write", lambda p, data: requests.append(json.loads(data)))
    monkeypatch.setattr(process, "closeWriteChannel", lambda p: None)
    monkeypatch.setattr(process, "readAllStandardOutput", lambda p: next(replies))
    page = chat.build(SimpleNamespace())
    try:
        field = page.findChild(QtWidgets.QLineEdit)
        log = page.findChild(QtWidgets.QPlainTextEdit)
        child = page.findChild(process)
        field.setText("first question")
        field.returnPressed.emit()
        child.finished.emit(0, process.ExitStatus.NormalExit)
        history = log.toPlainText()
        assert "first answer" in history
        field.setText("second question")
        field.returnPressed.emit()
        child.finished.emit(0, process.ExitStatus.NormalExit)
        assert not errors
        assert log.toPlainText() == history
        assert field.isEnabled() and field.text() == "second question"
        assert "reply" in page.findChild(QtWidgets.QLabel).text().lower()
        field.returnPressed.emit()
        assert requests[-1]["messages"] == requests[-2]["messages"]
        child.finished.emit(0, process.ExitStatus.NormalExit)
        assert "second answer 🌦" in log.toPlainText()
    finally:
        page.stop()
        page.deleteLater()
