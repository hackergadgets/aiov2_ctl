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
        (root / name).write_bytes(b"fixture")
    (root / "link.gguf").symlink_to(root / "a.gguf")
    return root


@pytest.fixture
def win():
    guard = SimpleNamespace(last={"percent": 75}, last_tick=time.monotonic(),
                            active=lambda: "ok", shed=False, countdown_ends=None)
    return SimpleNamespace(batt_guard=guard, throttled=0)


def test_unavailable_files_are_skipped_and_rechecked(folder, monkeypatch):
    model = folder / "a.gguf"
    preferred = folder / "LFM2.5-2.6B-Q4_K_M.gguf"
    preferred.write_bytes(b"")
    assert chat.models() == [model]
    monkeypatch.setattr(chat, "os", SimpleNamespace(access=lambda path, mode: False, R_OK=4))
    assert not chat.models()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"model": str(model), "messages": []})))
    assert chat.worker() == 2


def test_preferred_size_is_exactly_two_point_six_billion(folder):
    for size in ("26B", "12.6B", "2.6BETA", "x2.6B", "2.6B2"):
        (folder / f"A-LFM2.5-{size}-Q4_K_M.gguf").write_bytes(b"fixture")
    assert chat.models()[0].name == "LFM2.5-2.6B-Q4_K_M.gguf"


@pytest.mark.parametrize("current,previous,blocked", [
    (None, 1, True), (None, 0, False), (None, None, False),
    (0, 1, False), (1, 0, True), (0x10000, 1, False),
])
def test_guard_respects_last_warning_until_an_actual_clear(win, current, previous, blocked):
    win.throttled = None
    win.throttle_monitor = SimpleNamespace(snapshot=lambda: {"value": current, "last_known": previous})
    assert bool(chat.power_block(win)) is blocked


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
    monkeypatch.setattr("ops_gui.model_check.chat_package", lambda: "found")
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
    win.ask = lambda text: "gps active" in text and "secret" not in text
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
            end = time.monotonic() + 20
            while not field.isEnabled() and time.monotonic() < end:
                QTest.qWait(10)
            assert f"<b>text</b> {2 + i * 2}" in log.toPlainText()
            assert "including model load" in page.findChild(QtWidgets.QLabel).text()
        assert captures == [True, True] and not attach.isChecked()
        assert "gps active" in log.toPlainText() and "secret" not in log.toPlainText()
        picker.setCurrentIndex(1)
        assert not log.toPlainText()
        field.setText("wait")
        buttons["Send"].click()
        assert not picker.isEnabled()
        def wait_for_cleanup():
            end = time.monotonic() + 20
            while not picker.isEnabled() and time.monotonic() < end:
                QTest.qWait(10)

        buttons["Stop"].click()
        wait_for_cleanup()
        assert picker.isEnabled() and field.text() == "wait"
        assert not log.toPlainText()
        buttons["Send"].click()
        win.batt_guard.shed = True
        page.findChild(QtCore.QTimer).timeout.emit()
        wait_for_cleanup()
        assert picker.isEnabled() and not log.toPlainText()
        from ops_gui import app as gui
        assert page in gui.closing_listeners(SimpleNamespace(pages={chat.TAB: page}))
    finally:
        page.stop()
        page.close()


def test_local_adapter_dispatch(folder, monkeypatch, capsys):
    calls = []
    adapter = chat.LocalBackend(".fake", "test", lambda path, messages: calls.append(path) or "text")
    monkeypatch.setitem(chat.BACKENDS, "extra", adapter)
    model = folder / "test.fake"
    model.write_bytes(b"fixture")
    for backend, path, code in (("extra", model, 0), ("other", model, 2), ("extra", folder / "a.gguf", 2),
                                ("extra", folder.parent / "test.fake", 2), ([], model, 2)):
        request = {"backend": backend, "model": str(path), "messages": []}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
        assert chat.worker() == code
    assert calls == [model]
    assert json.loads(capsys.readouterr().out) == "text"


@pytest.mark.parametrize("removed", [True, False])
def test_model_preference_and_refresh(folder, win, monkeypatch, removed):
    from PyQt6 import QtCore, QtWidgets
    from ops_gui import data
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(QtCore.QProcess, "start", lambda *a: pytest.fail("unexpected worker"))
    saved = []
    monkeypatch.setattr(data, "load_settings", lambda: {"theme": "dark"})
    monkeypatch.setattr(data, "save_settings", lambda values: saved.append(values) or True)
    win.settings = {}
    page = chat.build(win)
    picker = page.findChild(QtWidgets.QComboBox)
    buttons = {b.text(): b for b in page.findChildren(QtWidgets.QPushButton)}
    picker.setCurrentIndex(1)
    page.findChild(QtWidgets.QLineEdit).setText("private")
    assert not saved
    buttons["Set default"].click()
    assert saved == [{"theme": "dark", chat.PREFERENCE: {"backend": "llama.cpp", "name": "a.gguf"}}]
    page.close()
    page = chat.build(win)
    picker = page.findChild(QtWidgets.QComboBox)
    buttons = {b.text(): b for b in page.findChildren(QtWidgets.QPushButton)}
    assert picker.currentData() == ("llama.cpp", "a.gguf")
    log = page.findChild(QtWidgets.QPlainTextEdit)
    log.setPlainText("keep")
    (folder / "b.gguf").write_bytes(b"fixture")
    buttons["Refresh"].click()
    assert picker.count() == 3 and log.toPlainText() == "keep"
    if removed:
        (folder / "a.gguf").unlink()
    else:
        (folder / "a.gguf").write_bytes(b"")
    buttons["Refresh"].click()
    assert not log.toPlainText() and picker.currentIndex() == -1
    assert not buttons["Send"].isEnabled() and not buttons["Set default"].isEnabled()
    picker.setCurrentIndex(0)
    assert buttons["Send"].isEnabled()
    monkeypatch.setattr(data, "save_settings", lambda values: False)
    buttons["Set default"].click()
    assert win.settings[chat.PREFERENCE]["name"] == "a.gguf"
    assert "Could not confirm" in page.findChild(QtWidgets.QLabel).text()
    page.close()
    app.processEvents()


def test_board_requires_fresh_current_data(win):
    win.snap = {"rails": {"USB": "on", "GPS": "off", "SDR": "secret", "serial": "private"}}
    win.last_good_snapshot = SimpleNamespace(status=win.snap, refreshed_at=time.time())
    assert chat.board_summary(win) == "Board rails: GPS off, LORA unknown, SDR unknown, USB on"
    win.last_good_snapshot.refreshed_at -= 31
    assert chat.board_summary(win) is None
    win.last_good_snapshot.refreshed_at = time.time()
    win.snap = {}
    assert chat.board_summary(win) is None
    win.batt_guard.last = {"estimated": True, "percent": 88, "charger": False, "name": "secret"}
    assert chat.power_summary(win) == "Battery: about 88%. Charger: absent."
    win.batt_guard.last = {"percent": "secret", "charger": "private"}
    assert chat.power_summary(win) == "Battery: unknown. Charger: unknown."


def test_status_consent_is_one_shot(folder, win, monkeypatch):
    from PyQt6 import QtCore, QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    requests = []
    monkeypatch.setattr(QtCore.QProcess, "start", lambda *a: None)
    monkeypatch.setattr(QtCore.QProcess, "write", lambda proc, data: requests.append(json.loads(data)))
    monkeypatch.setattr(QtCore.QProcess, "closeWriteChannel", lambda *a: None)
    monkeypatch.setattr(QtCore.QProcess, "readAllStandardOutput", lambda *a: b'"Battery 75%"')
    win.batt_guard.last.update(charger=True)
    win.snap = {"rails": {"GPS": "on"}, "serial": "secret"}
    win.last_good_snapshot = SimpleNamespace(status=win.snap, refreshed_at=time.time())
    page = chat.build(win)
    field = page.findChild(QtWidgets.QLineEdit)
    log = page.findChild(QtWidgets.QPlainTextEdit)
    boxes = {b.text(): b for b in page.findChildren(QtWidgets.QCheckBox)}
    send = next(b for b in page.findChildren(QtWidgets.QPushButton) if b.text() == "Send")
    previews = []

    def select():
        boxes["Battery and charger"].setChecked(True)
        boxes["Board rails"].setChecked(True)
        send.click()
        assert not any(b.isChecked() for b in boxes.values())

    try:
        field.setText("Check available power")
        win.ask = lambda text: previews.append(text) or len(previews) == 1
        select()
        assert not requests and not log.toPlainText() and field.text()
        assert "75%" in previews[0] and "GPS on" in previews[1]
        assert "secret" not in str(previews)
        win.ask = lambda _: setattr(win, "throttled", 1) or True
        select()
        assert not requests
        win.throttled = 0
        win.ask = lambda _: win.snap["rails"].update(GPS="off") or True
        boxes["Board rails"].setChecked(True)
        send.click()
        assert not requests
        win.ask = lambda _: True
        select()
        assert len(requests) == 1 and "secret" not in str(requests)
        proc = page.findChild(QtCore.QProcess)
        proc.finished.emit(0, QtCore.QProcess.ExitStatus.NormalExit)
        assert "75%" in log.toPlainText() and "GPS off" in log.toPlainText()
        field.setText("Another question")
        send.click()
        assert len(requests) == 2 and len(requests[-1]["messages"]) == 2
        assert "75%" not in str(requests[-1]) and "GPS off" not in str(requests[-1])
        proc.finished.emit(0, QtCore.QProcess.ExitStatus.NormalExit)
    finally:
        page.stop()
        page.close()
        app.processEvents()


def test_same_name_model_replacement_drops_context(folder, win, monkeypatch):
    from PyQt6 import QtCore, QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    requests = []
    monkeypatch.setattr(QtCore.QProcess, "start", lambda *a: None)
    monkeypatch.setattr(QtCore.QProcess, "write", lambda proc, data: requests.append(json.loads(data)))
    monkeypatch.setattr(QtCore.QProcess, "closeWriteChannel", lambda *a: None)
    monkeypatch.setattr(QtCore.QProcess, "readAllStandardOutput", lambda *a: b'"private reply"')
    page = chat.build(win)
    picker = page.findChild(QtWidgets.QComboBox)
    model = folder / picker.currentData()[1]
    buttons = {b.text(): b for b in page.findChildren(QtWidgets.QPushButton)}
    field = page.findChild(QtWidgets.QLineEdit)
    log = page.findChild(QtWidgets.QPlainTextEdit)
    proc = page.findChild(QtCore.QProcess)

    def replace():
        replacement = folder / "replacement"
        replacement.write_bytes(model.read_bytes())
        replacement.replace(model)

    try:
        field.setText("private question")
        buttons["Send"].click()
        proc.finished.emit(0, QtCore.QProcess.ExitStatus.NormalExit)
        assert "private reply" in log.toPlainText()
        replace()
        buttons["Refresh"].click()
        assert not log.toPlainText()
        field.setText("new question")
        buttons["Send"].click()
        assert len(requests) == 2 and "private" not in str(requests[-1])
        proc.finished.emit(0, QtCore.QProcess.ExitStatus.NormalExit)
        replace()
        field.setText("draft")
        buttons["Send"].click()
        assert len(requests) == 2 and not log.toPlainText()
        assert field.text() == "draft" and not buttons["Send"].isEnabled()
        assert "Refresh" in page.findChild(QtWidgets.QLabel).text()
        buttons["Refresh"].click()
        assert field.text() == "draft" and buttons["Send"].isEnabled()
        assert len(requests) == 2
        # The old worker may already have loaded the file when it is replaced.
        buttons["Send"].click()
        replace()
        proc.finished.emit(0, QtCore.QProcess.ExitStatus.NormalExit)
        assert not log.toPlainText() and field.text() == "draft"
        assert picker.currentIndex() == -1 and not buttons["Send"].isEnabled()
        buttons["Refresh"].click()
        assert buttons["Send"].isEnabled() and len(requests) == 3
        buttons["Send"].click()
        assert len(requests) == 4 and len(requests[-1]["messages"]) == 2
        assert "private reply" not in str(requests[-1])
        proc.finished.emit(0, QtCore.QProcess.ExitStatus.NormalExit)
        assert "private reply" in log.toPlainText()
    finally:
        page.stop()
        page.close()
        app.processEvents()


def test_worker_rejects_model_replaced_after_submission(folder, monkeypatch):
    model = folder / "a.gguf"
    request = {"model": str(model), "stamp": chat._model_stamp(model), "messages": []}
    model.write_bytes(b"other model")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    monkeypatch.setitem(chat.BACKENDS, chat.DEFAULT_BACKEND,
                        chat.LocalBackend(".gguf", "fake", lambda *_: pytest.fail("unexpected model load")))
    assert chat.worker() == 2


@pytest.mark.parametrize("case", ["changed", "failed before", "failed after", "expired", "lost power",
                                  "new question", "new file"])
def test_one_shot_rejects_changed_and_failed_previews(folder, win, monkeypatch, case):
    from PyQt6 import QtCore, QtWidgets
    from ops_gui import radio_snapshot
    from unittest.mock import Mock

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    start = Mock()
    monkeypatch.setattr(QtCore.QProcess, "start", start)
    monkeypatch.setattr(QtCore.QProcess, "write", Mock())
    monkeypatch.setattr(QtCore.QProcess, "closeWriteChannel", Mock())
    initial = {"gps": {"state": "active"}}
    error = OSError("private detail")
    results = {"changed": [initial, {"gps": {"state": "idle"}}],
               "failed before": [error], "failed after": [initial, error]}
    capture = Mock(side_effect=results.get(case, [initial, initial]))
    monkeypatch.setattr(radio_snapshot, "capture", capture)
    clock = Mock(return_value=win.batt_guard.last_tick)
    monkeypatch.setattr(chat, "time", SimpleNamespace(monotonic=clock))

    def approve(_):
        if case == "new question":
            field.setText("replacement")
        if case == "new file":
            (folder / "LFM2.5-2.6B-Q4_K_M.gguf").write_bytes(b"replacement")
            next(b for b in page.findChildren(QtWidgets.QPushButton) if b.text() == "Refresh").click()
        if case == "expired":
            clock.return_value += 31
            win.batt_guard.last_tick = clock.return_value
        if case == "lost power":
            win.batt_guard.active = Mock(side_effect=RuntimeError("private detail"))
        return True

    win.ask = Mock(side_effect=approve)
    page = chat.build(win)
    try:
        field = page.findChild(QtWidgets.QLineEdit)
        field.setText("draft")
        attach = page.findChild(QtWidgets.QCheckBox)
        attach.setChecked(True)
        field.returnPressed.emit()
        start.assert_not_called()
        assert win.ask.call_count == (0 if case == "failed before" else 1)
        assert capture.call_count == (1 if case == "failed before" else 2)
        assert all(call.kwargs == {"summary": True} for call in capture.call_args_list)
        assert field.text() == ("replacement" if case == "new question" else "draft")
        assert field.isEnabled() and not attach.isChecked()
        status = page.findChild(QtWidgets.QLabel).text()
        assert "private" not in status and ("Nothing sent" in status or "Power reading unavailable" in status)
    finally:
        page.stop()
        page.close()
        app.processEvents()


def test_resource_summary_has_only_capacity_ranges(folder, monkeypatch):
    info = folder.parent / "meminfo"
    info.write_text("MemTotal: 4194304 kB\nMemAvailable: 1050000 kB\nUser: private\n")
    monkeypatch.setattr(chat, "MEMINFO", info)
    monkeypatch.setattr(chat.os, "statvfs", lambda path: SimpleNamespace(
        f_bavail=100, f_frsize=4096, f_bfree=10000000))
    assert chat.resource_summary(None) == (
        "Available RAM: 1024 to under 1152 MiB. Model storage free: under 128 MiB.")
    for bad in ("MemAvailable: -1 kB", "MemAvailable: 9999999 kB", "MemAvailable: 3 MB",
                "MemAvailable: 123 kB\nMemAvailable: 345 kB"):
        info.write_text("MemTotal: 4194304 kB\n" + bad)
        assert chat.resource_summary(None) is None


def test_resources_expire_and_are_disabled_for_remote_profiles(folder, win, monkeypatch):
    from PyQt6 import QtCore, QtWidgets
    from unittest.mock import Mock
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    start = Mock()
    monkeypatch.setattr(QtCore.QProcess, "start", start)
    reading = Mock(side_effect=["Available RAM: 128 MiB", "Available RAM: 256 MiB"])
    monkeypatch.setattr(chat, "resource_summary", reading)
    win.ask = Mock(return_value=True)
    page = chat.build(win)
    try:
        field = page.findChild(QtWidgets.QLineEdit)
        field.setText("Will the model fit?")
        box = next(b for b in page.findChildren(QtWidgets.QCheckBox) if b.text() == "RAM and storage")
        assert not box.isChecked() and box.isEnabled()
        box.setChecked(True)
        field.returnPressed.emit()
        assert "128 MiB" in win.ask.call_args.args[0]
        assert field.text() and not box.isChecked()
        start.assert_not_called()
        picker = page.findChild(QtWidgets.QComboBox)
        picker.addItem("Remote", (chat.REMOTE, "fixture.json"))
        picker.setCurrentIndex(picker.count() - 1)
        assert not box.isEnabled() and not box.isChecked() and reading.call_count == 2
    finally:
        page.stop()
        page.close()
        app.processEvents()


def test_oversize_question_stops_before_inference_without_truncating(folder, monkeypatch):
    from unittest.mock import Mock
    engine = Mock()
    engine.tokenize.side_effect = lambda content: content
    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(Llama=lambda **kwargs: engine))
    request = {"model": str(folder / "a.gguf"), "messages": [
        {"role": "system", "content": "local"}, {"role": "user", "content": "試" * 650}]}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    assert chat.worker() == 5
    engine.create_chat_completion.assert_not_called()


@pytest.mark.parametrize("case", ["ok", "deny-run", "deny-share", "expired", "draft", "low", "failed"])
def test_local_check_consent_and_context(folder, win, monkeypatch, case):
    from PyQt6 import QtCore, QtWidgets
    from PyQt6.QtTest import QTest
    from ops_gui import dialogs

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    scripts, prompts = [], []
    real_start = QtCore.QProcess.start

    def start(proc, executable, args):
        assert executable == sys.executable and args[0] == "-I"
        scripts.append(args)
        if args[1].endswith("chat_checks.py"):
            assert args[2:] == ["kernel"]
            code = 'print(\'"Linux 6.1 aarch64"\')' if case != "failed" else "raise SystemExit(1)"
        else:
            code = """import sys,json
m=json.load(sys.stdin)["messages"]
print(json.dumps(str(len(m)) + " " + m[-1]["content"]))
"""
        real_start(proc, executable, ["-I", "-c", code])

    monkeypatch.setattr(QtCore.QProcess, "start", start)
    page = chat.build(win)
    picker, probe = page.findChildren(QtWidgets.QComboBox)
    field = page.findChild(QtWidgets.QLineEdit)
    log = page.findChild(QtWidgets.QPlainTextEdit)

    def approve(parent, text, **kwargs):
        assert kwargs["default"] == "no"
        prompts.append(text)
        if len(prompts) == 1:
            assert "/usr/bin/uname -srm" in text
            return case != "deny-run"
        assert "Linux 6.1 aarch64" in text
        if case == "low":
            win.batt_guard.shed = True
        if case == "draft":
            field.setText("Changed")
        if case == "expired":
            monkeypatch.setattr(chat, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + 31))
        return case != "deny-share"

    def wait_for_idle():
        end = time.monotonic() + 20
        while not field.isEnabled() and time.monotonic() < end:
            QTest.qWait(10)
        assert field.isEnabled()

    monkeypatch.setattr(dialogs, "confirm", approve)
    try:
        assert probe.currentData() is None
        probe.setCurrentIndex(probe.findData("kernel"))
        field.setText("Which kernel?")
        field.returnPressed.emit()
        wait_for_idle()
        assert probe.currentData() is None
        assert len(prompts) == (1 if case in ("deny-run", "failed") else 2)
        if case == "ok":
            assert len(scripts) == 2 and "2 Which kernel?\nLocal check: Linux 6.1 aarch64" in log.toPlainText()
            field.setText("Next")
            field.returnPressed.emit()
            wait_for_idle()
            assert "2 Next" in log.toPlainText() and len(scripts) == 3
        else:
            assert len(scripts) == int(case != "deny-run")
            assert not log.toPlainText() and field.text()
        picker.addItem("Remote", (chat.REMOTE, "fixture.json"))
        picker.setCurrentIndex(picker.count() - 1)
        assert not probe.isEnabled()
    finally:
        page.stop()
        page.close()
        app.processEvents()


@pytest.mark.parametrize("during_start", [True, False])
def test_stop_does_not_wait_or_reuse_a_cancelled_process(folder, win, monkeypatch, during_start):
    from PyQt6 import QtCore, QtWidgets
    from unittest.mock import Mock

    process = QtCore.QProcess
    states = process.ProcessState
    state = {}
    requests = []
    kill, wait = Mock(), Mock()
    monkeypatch.setattr(process, "state", lambda p: state.get(p, states.NotRunning))
    monkeypatch.setattr(process, "start", lambda p, *args: state.update(
        {p: states.Starting if during_start else states.Running}))
    monkeypatch.setattr(process, "kill", kill)
    monkeypatch.setattr(process, "waitForFinished", wait)
    monkeypatch.setattr(process, "write", lambda p, data: requests.append(json.loads(data)))
    monkeypatch.setattr(process, "closeWriteChannel", lambda p: None)
    monkeypatch.setattr(process, "readAllStandardOutput", lambda p: b'"Late answer"')
    page = chat.build(win)
    try:
        draft = page.findChild(QtWidgets.QLineEdit)
        log = page.findChild(QtWidgets.QPlainTextEdit)
        draft.setText("Keep my draft")
        draft.returnPressed.emit()
        old = next(iter(state))
        page.stop()
        page.stop()
        wait.assert_not_called()
        if during_start:
            state[old] = states.Running
            old.started.emit()
        kill.assert_called_once()
        assert not draft.isEnabled()
        state[old] = states.NotRunning
        draft.returnPressed.emit()
        assert len(requests) == 1
        old.finished.emit(0, process.ExitStatus.NormalExit)
        assert draft.isEnabled() and draft.text() == "Keep my draft" and not log.toPlainText()
        draft.returnPressed.emit()
        assert len(requests) == 2 and requests[0] == requests[1]
        old.finished.emit(0, process.ExitStatus.NormalExit)
        old.errorOccurred.emit(process.ProcessError.FailedToStart)
        assert not draft.isEnabled() and not log.toPlainText()
        current = next(p for p in state if p is not old)
        state[current] = states.NotRunning
        current.errorOccurred.emit(process.ProcessError.FailedToStart)
        assert draft.isEnabled() and "Could not start" in page.findChild(QtWidgets.QLabel).text()
    finally:
        page.stop()
        page.deleteLater()


def test_default_model_requires_exact_family_and_quantisation(folder):
    for name in ("LFM2.50-2.6B-Q4_K_M", "LFM2.5-2.6B-Q4_K_Mixed", "LFM2.5-2.6B-Q4_K_M2"):
        (folder / f"A-{name}.gguf").write_bytes(b"fixture")
    assert chat.models()[0].name == "LFM2.5-2.6B-Q4_K_M.gguf"


@pytest.mark.parametrize("template,content,expected", [
    ("if add_generation_prompt assistant <think>", "draft</think>  42", "42"),
    ("if add_generation_prompt assistant <think>", "cut short", ""),
    ("", "<think>draft</think>\nFinal", "Final"),
    ("", "<think>draft", ""),
    ("", "draft</think>  ", ""),
    ("", "draft</think><think>again", ""),
    ("<think>old</think> add_generation_prompt assistant", "plain", "plain"),
    ("", "<b>plain</b>", "<b>plain</b>"),
])
def test_local_answer_only(template, content, expected):
    assert chat._local_answer(content, template) == expected
