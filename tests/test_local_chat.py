"""Local chat UI with synthetic power readings, dummy GGUF names and a fake worker."""
import io
import json
import sys
import time
from types import SimpleNamespace

import pytest

from ops_gui import local_chat as chat


@pytest.fixture
def folder(tmp_path, monkeypatch):
    root = tmp_path / "models"
    monkeypatch.setattr(chat, "MODEL_DIR", root)
    assert not chat.wanted()
    root.mkdir()
    assert chat.wanted() and not chat.models()
    for name in ("a.gguf", "LFM2.5-2.6B-Q4_K_M.gguf", "notes.txt"):
        (root / name).touch()
    (root / "link.gguf").symlink_to(root / "a.gguf")
    return root


@pytest.fixture
def win():
    guard = SimpleNamespace(last={"percent": 75}, last_tick=time.monotonic(),
                            active=lambda: "ok", shed=False, countdown_ends=None)
    return SimpleNamespace(batt_guard=guard, throttled=0)


def test_guard(win):
    assert not chat.power_block(win)
    win.throttled = "throttled=0x1"
    assert chat.power_block(win)
    win.throttled = 0
    win.batt_guard.active = lambda: "low"
    assert chat.power_block(win)
    win.batt_guard.active = lambda: "ok"
    win.batt_guard.last_tick -= 1000
    assert chat.power_block(win)
    assert chat.power_block(SimpleNamespace())


def test_worker_rechecks_selection_and_never_executes_text(folder, monkeypatch, capsys):
    assert [p.name for p in chat.models()] == ["LFM2.5-2.6B-Q4_K_M.gguf", "a.gguf"]
    calls = []
    class Model:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def tokenize(self, content):
            return content

        def create_chat_completion(self, **kwargs):
            calls.append(kwargs)
            return {"choices": [{"message": {"content": "<b>print('text')</b>"}}]}
    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(Llama=Model))
    for name, result in (("link.gguf", 2), ("a.gguf", 0)):
        request = {"model": str(folder / name), "messages": [
            {"role": "system", "content": "local"}, {"role": "user", "content": "old"},
            {"role": "assistant", "content": "x" * 1600}, {"role": "user", "content": "hi"}]}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
        assert chat.worker() == result
    assert json.loads(capsys.readouterr().out) == "<b>print('text')</b>"
    assert len(calls) == 2 and calls[0]["model_path"] == str(folder / "a.gguf")
    assert calls[1]["messages"] == [request["messages"][0], request["messages"][-1]]


def test_chat_offscreen(folder, win, monkeypatch):
    from PyQt6 import QtCore, QtWidgets
    from PyQt6.QtTest import QTest
    from ops_gui import radio_snapshot
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    scripts = []
    real_start = QtCore.QProcess.start
    def start(proc, executable, args):
        assert executable == sys.executable and args[0] == "-I" and len(args) == 2
        scripts.append(args)
        code = """import sys,json,time
m=json.load(sys.stdin)["messages"]
if m[-1]["content"]=="wait": time.sleep(15)
print(json.dumps("<b>text</b> " + str(len(m))))
"""
        real_start(proc, executable, ["-I", "-c", code])
    monkeypatch.setattr(QtCore.QProcess, "start", start)
    captures = []
    def snapshot(window, summary):
        captures.append(summary)
        return {"gps": {"state": "active", "data": {"private": "secret"}}}
    monkeypatch.setattr(radio_snapshot, "capture", snapshot)
    page = chat.build(win)
    page.resize(720, 360)
    page.show()
    app.processEvents()
    try:
        field = page.findChild(QtWidgets.QLineEdit)
        log = page.findChild(QtWidgets.QPlainTextEdit)
        picker = page.findChild(QtWidgets.QComboBox)
        attach = page.findChild(QtWidgets.QCheckBox)
        buttons = {b.text(): b for b in page.findChildren(QtWidgets.QPushButton)}
        assert picker.currentText().startswith("LFM") and not scripts
        field.setText("hold")
        win.throttled = 1
        buttons["Send"].click()
        assert not scripts
        win.throttled = 0
        for i in range(2):
            attach.setChecked(i == 1)
            field.setText("hello")
            field.returnPressed.emit()
            end = time.monotonic() + 3
            while not field.isEnabled() and time.monotonic() < end:
                QTest.qWait(10)
            assert f"<b>text</b> {2 + i * 2}" in log.toPlainText()
        assert captures == [True] and not attach.isChecked()
        assert "gps active" in log.toPlainText() and "secret" not in log.toPlainText()
        picker.setCurrentIndex(1)
        assert not log.toPlainText()
        field.setText("wait")
        buttons["Send"].click()
        assert not picker.isEnabled()
        buttons["Stop"].click()
        assert picker.isEnabled() and field.text() == "wait"
        assert not log.toPlainText()
        buttons["Send"].click()
        win.batt_guard.shed = True
        page.findChild(QtCore.QTimer).timeout.emit()
        assert picker.isEnabled() and not log.toPlainText()
        from ops_gui import app as gui
        assert page in gui.closing_listeners(SimpleNamespace(pages={chat.TAB: page}))
    finally:
        page.stop()
        page.close()
