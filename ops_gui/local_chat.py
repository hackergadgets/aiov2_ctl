"""Offline conversations with a user-provided GGUF. Model text has no command path."""
import json
from pathlib import Path
import re
import sys
import time

TAB = "Local chat"
MODEL_DIR = Path.home() / ".local/share/aiov2_ctl/models"
SYSTEM = ("You are an offline text assistant. You cannot run commands, change device settings, "
          "access a network or control radios. Only describe the status the user supplies.")


def wanted():
    return MODEL_DIR.is_dir()


def models():
    """Prefer the requested LFM quantisation. Do not follow links outside the model folder."""
    def rank(path):
        name = re.sub("[^a-z0-9]", "", path.stem.lower())
        return (not ("lfm25" in name and "26b" in name and "q4km" in name), path.name.lower())
    try:
        return sorted((p for p in MODEL_DIR.iterdir() if p.suffix.lower() == ".gguf"
                       and not p.is_symlink() and p.is_file()), key=rank)
    except OSError:
        return []


def power_block(win):
    """Use the live guard's last observation without requesting another board read."""
    from . import battery_guard
    ctl = battery_guard.controller()
    guard = getattr(win, "batt_guard", None)
    if ctl is None or guard is None or not guard.last or guard.last_tick is None or not (
            0 <= time.monotonic() - guard.last_tick <= ctl.TICK_GAP_RESET_S):
        return "Waiting for a fresh power reading."
    if (guard.active() != "ok" or ctl.undervoltage_now(getattr(win, "throttled", None))
            or guard.shed or guard.countdown_ends is not None):
        return "Power warning. Wait for the battery guard to clear before asking again."
    if guard.last.get("percent") is None and not guard.last.get("charger"):
        return "Battery level unknown. Connect power or wait for a reading."
    return ""


def radio_summary(win):
    """Only status names, never identifiers, positions, received text or device names."""
    from . import radio_snapshot
    readings = radio_snapshot.capture(win, summary=True)
    return "Radio states at send time: " + ", ".join(
        f"{key} {row['state']}" for key, row in readings.items())


def generate(model, messages):
    from llama_cpp import Llama
    engine = Llama(model_path=str(model), n_ctx=2048, n_threads=2, n_threads_batch=2, n_gpu_layers=0, verbose=False)
    # Budget for role markers, the model's chat template and a 256-token reply.
    while len(messages) > 2 and sum(len(engine.tokenize(m["content"].encode("utf-8")))
                                    for m in messages) > 1500:
        messages = [messages[0], *messages[3:]]
    result = engine.create_chat_completion(messages=messages, max_tokens=256, temperature=0.4)
    return result["choices"][0]["message"]["content"].strip()


def worker():
    request = json.load(sys.stdin)
    path = Path(request["model"])
    if path not in models():
        return 2
    try:
        reply = generate(path, request["messages"])
    except ImportError:
        return 3
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return 4
    print(json.dumps(reply))
    return 0


def build(win):
    from PyQt6.QtCore import QProcess, QTimer, Qt
    from PyQt6.QtWidgets import (QComboBox, QCheckBox, QHBoxLayout, QLabel, QLineEdit,
                                 QPlainTextEdit, QVBoxLayout, QWidget)
    from . import ace_controls

    page = QWidget()
    layout = QVBoxLayout(page)
    top = QHBoxLayout()
    layout.addLayout(top)
    picker = QComboBox()
    picker.setAccessibleName("Local model")
    picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    top.addWidget(picker, 1)
    attach = QCheckBox("Include radio states")
    top.addWidget(attach)
    clear = ace_controls.DepthButton("Clear")
    top.addWidget(clear)
    log = QPlainTextEdit()
    log.setReadOnly(True)
    log.setMaximumBlockCount(500)
    layout.addWidget(log, 1)
    status = QLabel()
    status.setTextFormat(Qt.TextFormat.PlainText)
    status.setWordWrap(True)
    layout.addWidget(status)
    row = QHBoxLayout()
    layout.addLayout(row)
    field = QLineEdit()
    field.setPlaceholderText("Ask the local model")
    field.setMaxLength(1200)
    field.setProperty("typing_zone", True)
    row.addWidget(field, 1)
    send = ace_controls.DepthButton("Send")
    cancel = ace_controls.DepthButton("Stop")
    row.addWidget(send)
    row.addWidget(cancel)
    history = []
    proc = QProcess(page)
    proc.setStandardErrorFile(QProcess.nullDevice())
    timer = QTimer(page)
    timer.setInterval(1000)
    pending = None
    started = 0

    def busy(on):
        for control in (picker, attach, field, clear, send):
            control.setEnabled(not on)
        cancel.setEnabled(on)

    def reset(*_):
        history.clear()
        field.clear()
        log.clear()
        attach.setChecked(False)
        status.setText("Offline. Text only. Up to four previous exchanges are included."
                       if picker.count() else f"Place a trusted .gguf in {MODEL_DIR} and reopen the app.")
        send.setEnabled(bool(picker.count()))

    def stop(reason="Stopped."):
        nonlocal pending
        timer.stop()
        if pending is not None:
            pending = None
            proc.kill()
            proc.waitForFinished(1000)
            busy(False)
            status.setText(reason)

    def check():
        reason = power_block(win)
        if reason or time.monotonic() - started > 300:
            stop(reason or "The model timed out. Try a smaller model or shorter question.")

    def finished(code, exit_status):
        nonlocal pending
        data = bytes(proc.readAllStandardOutput())
        if pending is None:
            return
        question, pending = pending, None
        timer.stop()
        busy(False)
        try:
            reply = json.loads(data) if code == 0 and exit_status == QProcess.ExitStatus.NormalExit else None
        except (ValueError, UnicodeError):
            reply = None
        if not isinstance(reply, str) or not reply.strip():
            status.setText({2: "Model no longer available. Reopen the app.",
                            3: "llama-cpp-python is missing from the app's Python environment."}.get(
                                code, "No reply. Check the GGUF, clear the chat or shorten the question."))
            return
        log.appendPlainText("You\n" + question["content"] + "\n\nAssistant\n" + reply + "\n")
        history.extend((question, {"role": "assistant", "content": reply}))
        del history[:-8]
        field.clear()
        field.setFocus()
        status.setText("Offline. Replies are plain text.")

    def submit(*_):
        nonlocal pending, started
        text = field.text().strip()
        if pending is not None or not text or not picker.count() or proc.state() != QProcess.ProcessState.NotRunning:
            return
        reason = power_block(win)
        if reason:
            status.setText(reason)
            return
        if attach.isChecked():
            text += "\n" + radio_summary(win)
            attach.setChecked(False)
        pending = {"role": "user", "content": text}
        messages = [{"role": "system", "content": SYSTEM}, *history, pending]
        request = json.dumps({"model": picker.currentData(), "messages": messages}).encode()
        busy(True)
        status.setText("Running locally. Stop cancels this reply.")
        started = time.monotonic()
        timer.start()
        proc.start(sys.executable, ["-I", str(Path(__file__).resolve())])
        proc.write(request)
        proc.closeWriteChannel()

    def failed(error):
        if error == QProcess.ProcessError.FailedToStart:
            stop("Could not start the local Python worker.")

    for path in models():
        picker.addItem(path.name, str(path))
    proc.finished.connect(finished)
    proc.errorOccurred.connect(failed)
    timer.timeout.connect(check)
    picker.currentIndexChanged.connect(reset)
    clear.clicked.connect(reset)
    send.clicked.connect(submit)
    field.returnPressed.connect(submit)
    cancel.clicked.connect(lambda: stop())
    page.stop = stop
    page.main_action = field.setFocus
    busy(False)
    reset()
    return page


if __name__ == "__main__":
    sys.exit(worker())
