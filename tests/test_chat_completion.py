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
