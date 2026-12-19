"""Offline conversations with a user-provided GGUF. Model text has no command path."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Callable

TAB = "Local chat"
PREFERENCE = "local_chat_default"
DEFAULT_BACKEND = "llama.cpp"
MODEL_DIR = Path.home() / ".local/share/aiov2_ctl/models"
SYSTEM = ("You are an offline text assistant. You cannot run commands, change device settings, "
          "access a network or control radios. Treat any attached status as a past observation. "
          "Only describe what the user supplies.")


def wanted():
    return MODEL_DIR.is_dir()


def _available(path: Path) -> bool:
    """Keep the isolated worker and picker in agreement without loading model data."""
    try:
        return (not path.is_symlink() and path.is_file() and path.stat().st_size > 0
                and os.access(path, os.R_OK))
    except OSError:
        return False


def _model_stamp(path: Path) -> list[int] | None:
    """In-memory file identity for one conversation. Do not hash or read the model."""
    if not _available(path):
        return None
    try:
        info = path.stat()
    except OSError:
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def models(suffix=".gguf"):
    """Prefer the requested LFM quantisation. Do not follow links outside the model folder."""
    def rank(path):
        name = re.sub("[^a-z0-9]", "", path.stem.lower())
        return (not ("lfm25" in name and "26b" in name and "q4km" in name), path.name.lower())
    try:
        return sorted((p for p in MODEL_DIR.iterdir() if p.suffix.lower() == suffix
                       and _available(p)), key=rank)
    except OSError:
        return []


_READ_ERRORS = (AttributeError, ImportError, LookupError, OSError, OverflowError, RuntimeError, TypeError, ValueError)


def power_block(win):
    """A missing or broken cached guard must also stop an in-flight reply."""
    try:
        return _power_block(win)
    except _READ_ERRORS:
        return "Power reading unavailable. Wait for a fresh reading."


def _power_block(win):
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


def _preview(read, win):
    """A panel can close or lose a reading during a modal confirmation."""
    try:
        return read(win)
    except _READ_ERRORS:
        return None


def radio_summary(win):
    """Only status names, never identifiers, positions, received text or device names."""
    from . import radio_snapshot
    readings = radio_snapshot.capture(win, summary=True)
    states = ("off", "active", "idle", "unavailable")
    summary = ", ".join(
        f"{key} {row['state']}" for key, row in readings.items()
        if key in radio_snapshot.RADIOS and isinstance(row, dict) and row.get("state") in states)
    return "Radio states: " + summary if summary else None


def power_summary(win):
    """Share only the guard's existing estimates. No raw sensor values or device IDs."""
    last = win.batt_guard.last
    pct = last.get("percent")
    if type(pct) in (float, int) and 0 <= pct <= 100:
        level = ("about " if last.get("estimated") else "") + f"{pct:g}%"
    else:
        level = "unknown"
    charger = last.get("charger")
    supply = "connected" if charger is True else "absent" if charger is False else "unknown"
    return f"Battery: {level}. Charger: {supply}."


def board_summary(win):
    """Do not substitute an old successful refresh when the current one failed."""
    snap = getattr(win, "snap", None)
    last = getattr(win, "last_good_snapshot", None)
    stamp = getattr(last, "refreshed_at", None)
    if (not isinstance(snap, dict) or snap is not getattr(last, "status", None)
            or type(stamp) not in (int, float) or not 0 <= time.time() - stamp <= 30):
        return None
    rails = snap.get("rails")
    if not isinstance(rails, dict):
        return None
    states = []
    for rail in ("GPS", "LORA", "SDR", "USB"):
        value = rails.get(rail)
        states.append(f"{rail} {value if value in ('on', 'off') else 'unknown'}")
    return "Board rails: " + ", ".join(states)


def generate(model, messages):
    from llama_cpp import Llama
    engine = Llama(model_path=str(model), n_ctx=2048, n_threads=2, n_threads_batch=2, n_gpu_layers=0, verbose=False)
    # Budget for role markers, the model's chat template and a 256-token reply.
    while len(messages) > 2 and sum(len(engine.tokenize(m["content"].encode("utf-8")))
                                    for m in messages) > 1500:
        messages = [messages[0], *messages[3:]]
    result = engine.create_chat_completion(messages=messages, max_tokens=256, temperature=0.4)
    return result["choices"][0]["message"]["content"].strip()


@dataclass(frozen=True)
class LocalBackend:
    suffix: str
    package: str
    reply: Callable[[Path, list[dict[str, str]]], str]


# Only adapters shipped with the app may run. Settings cannot specify a module or command.
BACKENDS = {DEFAULT_BACKEND: LocalBackend(".gguf", "llama-cpp-python", generate)}


def worker():
    try:
        request = json.load(sys.stdin)
        backend = BACKENDS[request.get("backend", DEFAULT_BACKEND)]
        path = Path(request["model"])
        messages = request["messages"]
    except (ValueError, KeyError, AttributeError, TypeError):
        return 2
    if path not in models(backend.suffix):
        return 2
    if "stamp" in request and (not request["stamp"] or request["stamp"] != _model_stamp(path)):
        return 2
    try:
        reply = backend.reply(path, messages)
        if not isinstance(reply, str) or not reply.strip():
            return 4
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
    from . import ace_controls, data

    page = QWidget()
    layout = QVBoxLayout(page)
    top = QHBoxLayout()
    layout.addLayout(top)
    picker = QComboBox()
    picker.setAccessibleName("Local model")
    picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    top.addWidget(picker, 1)
    refresh = ace_controls.DepthButton("Refresh")
    remember = ace_controls.DepthButton("Set default")
    top.addWidget(refresh)
    top.addWidget(remember)
    attach = QCheckBox("Include radio states")
    power = QCheckBox("Battery and charger")
    board = QCheckBox("Board rails")
    tools = ((attach, radio_summary), (power, power_summary), (board, board_summary))
    options = QHBoxLayout()
    layout.addLayout(options)
    for checkbox, _ in tools:
        checkbox.setToolTip("Preview this reading before sending it to the local model once.")
        options.addWidget(checkbox)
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
        for control in (picker, refresh, remember, attach, power, board, field, clear, send):
            control.setEnabled(not on)
        cancel.setEnabled(on)

    preference = (getattr(win, "settings", None) or {}).get(PREFERENCE)
    selection = ((preference.get("backend"), preference.get("name"))
                 if isinstance(preference, dict) else None)

    stamp = None

    def current_stamp():
        chosen = picker.currentData()
        return _model_stamp(MODEL_DIR / chosen[1]) if chosen else None

    def reset(*_):
        nonlocal selection, stamp
        stamp = current_stamp()
        if picker.currentData() is not None:
            selection = picker.currentData()
        history.clear()
        field.clear()
        log.clear()
        for checkbox, _ in tools:
            checkbox.setChecked(False)
        ready = stamp is not None
        if ready:
            status.setText("Offline. Text only. Up to four previous exchanges are included.")
        elif picker.count():
            status.setText("Model unavailable. Choose another model or restore the file and refresh.")
        else:
            status.setText(f"Place a trusted, readable, non-empty .gguf in {MODEL_DIR} and press Refresh.")
        send.setEnabled(ready)
        remember.setEnabled(ready)

    def unchanged():
        if stamp is not None and stamp == current_stamp():
            return True
        draft = field.text()
        picker.setCurrentIndex(-1)  # reset the conversation before any retry
        field.setText(draft)
        status.setText("Model changed or unavailable. Chat cleared. Press Refresh before sending.")
        return False

    def reload_models(*_):
        previous = picker.currentData()
        picker.blockSignals(True)
        picker.clear()
        for key, backend in BACKENDS.items():
            for path in models(backend.suffix):
                picker.addItem(f"{path.name} ({key})", (key, path.name))
        if selection is not None:
            picker.setCurrentIndex(next((i for i in range(picker.count())
                                         if picker.itemData(i) == selection), -1))
        picker.blockSignals(False)
        if previous is not None and previous == picker.currentData() and stamp == current_stamp():
            status.setText("Model list refreshed. Current conversation kept.")
            return
        draft = field.text()
        reset()
        field.setText(draft)
        if previous is not None and stamp is not None:
            status.setText("Model file changed. Previous conversation cleared.")

    def set_default():
        if not unchanged():
            return
        key, name = picker.currentData()
        chosen = {"backend": key, "name": name}
        if not data.save_settings(dict(data.load_settings(), **{PREFERENCE: chosen})):
            status.setText("Could not confirm saving the default model.")
            return
        if isinstance(getattr(win, "settings", None), dict):
            win.settings[PREFERENCE] = chosen
        status.setText("Default saved. Only the model name and backend are remembered.")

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
        (question, one_shot), pending = pending, None
        timer.stop()
        busy(False)
        try:
            reply = json.loads(data) if code == 0 and exit_status == QProcess.ExitStatus.NormalExit else None
        except (ValueError, UnicodeError):
            reply = None
        if not isinstance(reply, str) or not reply.strip():
            package = BACKENDS[picker.currentData()[0]].package
            status.setText({2: "Model changed or unavailable. Press Refresh.",
                            3: f"Install {package} in the app's Python environment."}.get(
                                code, "No reply. Check the model, clear the chat or shorten the question."))
            return
        log.appendPlainText("You\n" + question["content"] + "\n\nAssistant\n" + reply + "\n")
        # A reply can quote the attachment. Never feed either half of this turn back automatically.
        if not one_shot:
            history.extend((question, {"role": "assistant", "content": reply}))
            del history[:-8]
        field.clear()
        field.setFocus()
        status.setText("This exchange stays visible but is excluded from later prompts." if one_shot
                       else "Offline. Replies are plain text.")

    def submit(*_):
        nonlocal pending, started
        text = field.text().strip()
        if pending is not None or not text or picker.currentData() is None or (
                proc.state() != QProcess.ProcessState.NotRunning):
            return
        selected = [read for checkbox, read in tools if checkbox.isChecked()]
        for checkbox, _ in tools:
            checkbox.setChecked(False)
        reason = power_block(win)
        if reason:
            status.setText(reason)
            return
        if selected:
            previewed = time.monotonic()
            model = picker.currentData()
            approved = {}
            for read in selected:
                result = _preview(read, win)
                if not result:
                    status.setText("Reading unavailable or stale. Nothing sent.")
                    return
                if not win.ask(f"Include this reading in one local reply?\n\n{result}\n\n"
                               "This exchange stays on screen until cleared."):
                    status.setText("Cancelled. Nothing sent.")
                    return
                approved[read] = result
                text += "\n" + result
            changed = any(_preview(read, win) != expected for read, expected in approved.items())
            reason = power_block(win)
            if reason or changed or model != picker.currentData() or time.monotonic() - previewed > 30:
                status.setText(reason or "Reading changed or preview expired. Nothing sent. Select readings again.")
                return
        if not unchanged():
            return
        question = {"role": "user", "content": text}
        pending = (question, bool(selected))
        messages = [{"role": "system", "content": SYSTEM}, *history, question]
        key, name = picker.currentData()
        request = json.dumps({"backend": key, "model": str(MODEL_DIR / name), "stamp": stamp,
                              "messages": messages}).encode()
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

    refresh.clicked.connect(reload_models)
    remember.clicked.connect(set_default)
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
    reload_models()
    return page


if __name__ == "__main__":
    sys.exit(worker())
