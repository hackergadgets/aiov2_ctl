"""Exercise HTTPS chat consent offscreen. No real workers, settings, radios or endpoints."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6 import QtCore, QtWidgets

from ops_agent import txguard
from ops_gui import chat_remote, data, dialogs, local_chat as chat


ENDPOINT = "https://example.test/v1/chat/completions"
MODEL = "org/model:small"


@pytest.fixture
def ui(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    path = tmp_path / "test.remote.json"
    path.write_text(json.dumps(dict(endpoint=ENDPOINT, model=MODEL)))
    monkeypatch.setattr(chat, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(chat, "power_block", lambda win: win.block)
    monkeypatch.setattr(data, "save_settings", Mock(side_effect=AssertionError("unexpected save")))
    monkeypatch.setattr(chat_remote, "reply", Mock(side_effect=AssertionError("unexpected network")))
    win = SimpleNamespace(block="", settings={})
    state = SimpleNamespace(now=100, path=path, win=win, silent=False, consent=Mock(return_value=True),
                            starts=[], writes=[], kills=[])
    monkeypatch.setattr(chat, "time", SimpleNamespace(monotonic=lambda: state.now))
    monkeypatch.setattr(txguard, "radio_silenced", lambda *args: state.silent)
    monkeypatch.setattr(dialogs, "confirm", state.consent)
    process = QtCore.QProcess
    running = set()

    def start(proc, exe, args):
        running.add(proc)
        state.starts.append(args)

    def finish():
        running.discard(state.proc)
        state.proc.finished.emit(0, process.ExitStatus.NormalExit)

    monkeypatch.setattr(process, "state", lambda proc: process.ProcessState.Running if proc in running
                        else process.ProcessState.NotRunning)
    monkeypatch.setattr(process, "start", start)
    monkeypatch.setattr(process, "write", lambda proc, buf: state.writes.append(json.loads(buf)))
    monkeypatch.setattr(process, "closeWriteChannel", lambda proc: None)
    monkeypatch.setattr(process, "readAllStandardOutput", lambda proc: b'"<b>answer</b>"')
    monkeypatch.setattr(process, "kill", lambda proc: state.kills.append(proc))
    monkeypatch.setattr(process, "waitForFinished", lambda *args: True)
    page = chat.build(win)
    state.picker = page.findChild(QtWidgets.QComboBox)
    state.field = page.findChild(QtWidgets.QLineEdit)
    state.log = page.findChild(QtWidgets.QPlainTextEdit)
    state.boxes = page.findChildren(QtWidgets.QCheckBox)
    state.timer = page.findChild(QtCore.QTimer)
    state.proc = page.findChild(process)
    state.button = lambda text: next(b for b in page.findChildren(QtWidgets.QPushButton) if b.text() == text)
    state.finish = finish
    try:
        yield state
    finally:
        page.stop()
        page.close()
        page.deleteLater()
        app.processEvents()


def choose(ui):
    i = next(i for i in range(ui.picker.count()) if ui.picker.itemData(i)[0] == "HTTPS")
    ui.picker.setCurrentIndex(i)
    ui.field.setText("What is amber?")
    return ui.button("Review…")


def test_each_question_reviewed_no_default_history_or_tools(ui):
    assert ui.picker.currentIndex() == -1
    review = choose(ui)
    assert not ui.button("Set default").isEnabled()
    assert ui.boxes and all(not b.isEnabled() for b in ui.boxes)
    assert not ui.starts
    review.click()
    ui.consent.assert_called_once()
    assert ui.consent.call_args.kwargs["default"] == "no"
    preview = str(ui.consent.call_args)
    assert all(value in preview for value in (ENDPOINT, MODEL, "What is amber?"))
    assert len(ui.starts) == 1 and ui.starts[0][-1] == "--https-once"
    assert ui.starts[0][0] == "-I" and "amber" not in str(ui.starts)
    expected = dict(profile=str(ui.path), stamp=chat._model_stamp(ui.path), endpoint=ENDPOINT,
                    model=MODEL, question="What is amber?")
    assert ui.writes == [expected]
    ui.finish()
    assert "<b>answer</b>" in ui.log.toPlainText()
    assert not ui.button("Set default").isEnabled()
    assert all(not b.isEnabled() for b in ui.boxes)
    ui.field.setText("Next question")
    ui.field.returnPressed.emit()
    assert ui.consent.call_count == 2
    assert ui.writes == [expected, dict(expected, question="Next question")]
    assert "amber" not in str(ui.consent.call_args)
    assert not ui.win.settings


@pytest.mark.parametrize("reason", ["decline", "silence", "power", "changed", "removed", "edited", "expired"])
def test_recheck_after_review(ui, reason):
    review = choose(ui)

    def during_review(*args, **kwargs):
        if reason == "silence":
            ui.silent = True
        elif reason == "power":
            ui.win.block = "Power warning"
        elif reason == "changed":
            ui.path.write_text(json.dumps(dict(endpoint=ENDPOINT, model="different")))
        elif reason == "removed":
            ui.path.unlink()
        elif reason == "expired":
            ui.now += 31
        elif reason == "edited":
            ui.field.setText("not approved")
        return reason != "decline"

    ui.consent.side_effect = during_review
    review.click()
    ui.consent.assert_called_once()
    assert not ui.starts and not ui.writes


@pytest.mark.parametrize("reason", ["silence", "power"])
def test_block_before_review(ui, reason):
    review = choose(ui)
    if reason == "power":
        ui.win.block = "Power warning"
    else:
        ui.silent = True
    review.click()
    ui.consent.assert_not_called()
    assert not ui.starts and not ui.writes


def test_cancel_discards_late_reply_and_keeps_tools_disabled(ui):
    choose(ui).click()
    assert len(ui.writes) == 1
    ui.button("Stop").click()
    assert ui.kills == [ui.proc]
    ui.finish()
    assert "answer" not in ui.log.toPlainText()
    assert ui.button("Review…").isEnabled()
    assert not ui.button("Set default").isEnabled()
    assert all(not b.isEnabled() for b in ui.boxes)


@pytest.mark.parametrize("reason", ["silence", "power", "timeout"])
def test_safety_timer_stops_pending_request(ui, reason):
    choose(ui).click()
    assert ui.timer.isActive()
    if reason == "silence":
        ui.silent = True
    elif reason == "power":
        ui.win.block = "Battery warning"
    else:
        ui.now += 46
    ui.timer.timeout.emit()
    assert not ui.timer.isActive()
    assert ui.kills == [ui.proc]
    ui.finish()
    assert not ui.log.toPlainText()


def test_unavailable_guard_fails_closed(ui, monkeypatch):
    monkeypatch.setattr(txguard, "radio_silenced", Mock(side_effect=OSError))
    choose(ui).click()
    ui.consent.assert_not_called()
    assert not ui.starts and not ui.writes
