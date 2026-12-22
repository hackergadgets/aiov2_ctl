"""Local GGUF chat and explicitly approved single HTTPS questions. Model text has no command path."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from typing import Callable

MEMINFO = Path("/proc/meminfo")
REMOTE = "HTTPS"
CHECK = "Local check"
TAB = "Local chat"
PREFERENCE = "local_chat_default"
DEFAULT_BACKEND = "llama.cpp"
MODEL_DIR = Path.home() / ".local/share/aiov2_ctl/models"
SYSTEM = ("You are an offline text assistant. You cannot run commands, change device settings, "
          "access a network or control radios. Treat any attached status as a past observation. "
          "Only describe what the user supplies. When relevant, suggest selecting Kernel or Cached network in the local checks menu. Never claim you ran a check.")
DISPLAY = "Display suggestion"
DISPLAY_PROMPT = ("Translate this one Ops display request into exactly one of these replies: "
                  "Reduce motion on, Reduce motion off, Edge glow on, Edge glow off. "
                  "If the request is unclear, unrelated or asks for multiple changes, reply Cancel. "
                  "The setting changes only if the user explicitly approves it.")


# The complete reply must match one choice. Never interpret arguments or shell text.
DISPLAY_CHOICES = {
    "Reduce motion on": ("reduce_motion", True),
    "Reduce motion off": ("reduce_motion", False),
    "Edge glow on": ("edge_glow", True),
    "Edge glow off": ("edge_glow", False),
}


def wanted():
    return MODEL_DIR.is_dir()


def _file_problem(path: Path) -> str | None:
    """Check metadata only. Never follow a model link or expose paths from errors."""
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return "Model links are skipped. Copy the trusted file into the models folder."
        if not stat.S_ISREG(info.st_mode):
            return "Choose a regular model file in the models folder."
        if not info.st_size:
            return "Empty model file. Finish copying the model."
        if os.access(path, os.R_OK):
            return None
    except OSError:
        pass
    return "Cannot read the model file. Check file access."


def _available(path: Path) -> bool:
    return _file_problem(path) is None


def _model_stamp(path: Path) -> list[int] | None:
    """In-memory file identity for one conversation. Do not hash or read the model."""
    if not _available(path):
        return None
    try:
        info = path.stat()
    except OSError:
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def models(suffix=".gguf", *, problems=None, preferred=None):
    """Prefer the requested LFM quantisation. Do not follow links outside the model folder."""
    def rank(path):
        name = path.stem.lower()
        # Keep token boundaries on all three parts so a different version,
        # size or quantisation cannot outrank the intended default.
        family = re.search(r"(?<![a-z0-9])lfm[-_ ]?2[._-]?5(?![a-z0-9])", name)
        size = re.search(r"(?<![a-z0-9])2\.6b(?![a-z0-9])", name)
        quant = re.search(r"(?<![a-z0-9])q4[-_ ]?k[-_ ]?m(?![a-z0-9])", name)
        return (not (family and size and quant), path.name.lower(), path.name)
    try:
        found = []
        for path in MODEL_DIR.iterdir():
            if path.suffix.lower() != suffix:
                continue
            problem = _file_problem(path)
            if problem is None:
                found.append(path)
            elif problems is not None and (preferred is None or preferred == path.name):
                problems.add(problem)
        return sorted(found, key=rank)
    except FileNotFoundError:
        return []
    except OSError:
        if problems is not None:
            problems.add("Cannot list the models folder. Check folder access.")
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
    throttled = getattr(win, "throttled", None)
    monitor = getattr(win, "throttle_monitor", None)
    if monitor is not None:
        # Match the status bar. A failed poll cannot clear a previously observed warning.
        sample = monitor.snapshot()
        if sample["value"] is not None:
            throttled = sample["value"]
        elif sample["last_known"] is not None:
            throttled = sample["last_known"]
    if (guard.active() != "ok" or ctl.undervoltage_now(throttled)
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


def resource_summary(win):
    """Read local capacity for an explicitly requested preview, without paths or process details."""
    rows = MEMINFO.read_text(encoding="ascii").splitlines()
    memory = {}
    for row in rows:
        key, _, value = row.partition(":")
        if key in ("MemAvailable", "MemTotal"):
            match = re.fullmatch(r"\s*([0-9]{1,18})\s+kB\s*", value)
            if key in memory or not match:
                return None
            memory[key] = int(match[1])
    available = memory.get("MemAvailable")
    total = memory.get("MemTotal")
    if not total or available is None or available > total:
        return None
    disk = os.statvfs(MODEL_DIR)
    if disk.f_bavail < 0 or disk.f_frsize <= 0:
        return None

    def band(size):
        lower = size // (128 * 1024 * 1024) * 128
        return f"{lower} to under {lower + 128} MiB" if lower else "under 128 MiB"

    return (f"Available RAM: {band(available * 1024)}. "
            f"Model storage free: {band(disk.f_bavail * disk.f_frsize)}.")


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


class QuestionTooLong(ValueError):
    """The current question alone exceeds the local prompt budget."""


def _local_answer(content, template):
    """Some GGUF templates supply the opening tag in the assistant prefix."""
    text = content.strip()
    prefix = template.rsplit("add_generation_prompt", 1)[-1] if template else ""
    prefilled = "<think>" in prefix and "</think>" not in prefix
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1].strip()
    elif prefilled:
        return ""
    # Never publish a cut-off block as the reply or carry it into chat history.
    return "" if "<think>" in text else text


def generate(model, messages):
    from llama_cpp import Llama
    engine = Llama(model_path=str(model), n_ctx=2048, n_threads=2, n_threads_batch=2, n_gpu_layers=0, verbose=False)
    # Budget for role markers, the model's chat template and a 256-token reply.
    costs = [len(engine.tokenize(m["content"].encode("utf-8"))) for m in messages]
    while sum(costs) > 1500:
        if len(messages) < 4:
            raise QuestionTooLong
        messages = [messages[0], *messages[3:]]
        del costs[1:3]
    result = engine.create_chat_completion(messages=messages, max_tokens=256, temperature=0.4)
    template = getattr(engine, "metadata", {}).get("tokenizer.chat_template", "")
    return _local_answer(result["choices"][0]["message"]["content"], template)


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
    except QuestionTooLong:
        return 5
    except ImportError:
        return 3
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return 4
    print(json.dumps(reply))
    return 0


def remote_worker():
    """Isolated script mode. Never resolve modules from the models folder or cwd."""
    import importlib.util
    try:
        req = json.load(sys.stdin)
        if set(req) != {"profile", "stamp", "endpoint", "model", "question"}:
            return 2
        path = Path(req["profile"])
        if (path.parent != MODEL_DIR or not path.name.endswith(".remote.json")
                or not req["stamp"] or req["stamp"] != _model_stamp(path)):
            return 2
        source = Path(__file__).resolve().with_name("chat_remote.py")
        if source.is_symlink() or not source.is_file():
            return 2
        spec = importlib.util.spec_from_file_location("chat_remote", source)
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        if client.profile(path) != {"model": req["model"], "endpoint": req["endpoint"]}:
            return 2
        # Match txguard.radio_silenced even when the package isn't on the isolated path.
        try:
            os.lstat("/usr/local/share/aiov2_ctl/radio-silence.json")
        except FileNotFoundError:
            pass
        else:
            return 2
        print(json.dumps(client.reply(req["endpoint"], req["model"], req["question"])))
        return 0
    except (ImportError, KeyError, OSError, RuntimeError, ValueError, TypeError, AttributeError):
        return 4


def remote_block():
    try:
        from ops_agent import txguard
        if not txguard.radio_silenced():
            return ""
    except _READ_ERRORS:
        pass
    return "Radio silence active or unavailable. Remote chat blocked."


def build(win):
    from PyQt6.QtCore import QProcess, QTimer, Qt
    from PyQt6.QtWidgets import (QComboBox, QCheckBox, QHBoxLayout, QLabel, QLineEdit,
                                 QPlainTextEdit, QVBoxLayout, QWidget)
    from . import ace_controls, chat_remote, data, dialogs

    from PyQt6.QtCore import pyqtSignal

    class ChatPage(QWidget):
        checked = pyqtSignal(str)

        def showEvent(self, event):
            super().showEvent(event)
            check_package()

    page = ChatPage()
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
    resources = QCheckBox("RAM and storage")
    tools = ((attach, radio_summary), (power, power_summary), (board, board_summary),
             (resources, resource_summary))
    readings = tuple(box for box, _ in tools)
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
    proposal = None
    revision = 0
    review_display = ace_controls.DepthButton("Review display change")
    review_display.hide()
    layout.addWidget(review_display)
    expires = QTimer(review_display)
    expires.setSingleShot(True)

    def discard_proposal(*_):
        nonlocal proposal, revision
        revision += 1
        proposal = None
        expires.stop()
        review_display.hide()

    expires.timeout.connect(discard_proposal)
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
    probe = QComboBox()
    probe.setAccessibleName("Local check")
    probe.addItem("No check", None)
    probe.addItem("Kernel", "kernel")
    probe.addItem("Cached network", "connectivity")
    if callable(getattr(win, "set_flag", None)) and callable(getattr(win, "flag", None)):
        probe.addItem(DISPLAY, DISPLAY)
    probe.setToolTip("Review a local check or request a display suggestion for this question only.")
    row.addWidget(probe)
    row.addWidget(field, 1)
    send = ace_controls.DepthButton("Send")
    cancel = ace_controls.DepthButton("Stop")
    row.addWidget(send)
    row.addWidget(cancel)
    history = []
    stopping = None
    timer = QTimer(page)
    timer.setInterval(1000)
    pending = None
    started = 0

    def remote():
        return bool(picker.currentData() and picker.currentData()[0] == REMOTE)

    request_context = None

    def busy(on):
        nonlocal request_context
        # Any reset invalidates the original request, even if the picker later returns to the same model.
        request_context = (picker.currentData(), stamp, field.text()) if on else None
        for control in (picker, refresh, remember, *readings, field, clear, send):
            control.setEnabled(not on)
        if remote():
            for control in (remember, *readings):
                control.setEnabled(False)
        probe.setEnabled(not on and picker.currentData() is not None and not remote())
        cancel.setEnabled(on)

    preference = (getattr(win, "settings", None) or {}).get(PREFERENCE)
    selection = ((preference.get("backend"), preference.get("name"))
                 if isinstance(preference, dict) else None)

    stamp = None

    def current_stamp():
        chosen = picker.currentData()
        return _model_stamp(MODEL_DIR / chosen[1]) if chosen else None

    # Probe the worker's isolated Python off the GUI thread. A user-site
    # install visible to Ops may still be invisible to the worker.
    package_running = package_missing = False

    def local_gguf():
        return stamp is not None and not remote() and picker.currentData()[0] == DEFAULT_BACKEND

    def warn_missing():
        if package_missing and local_gguf():
            send.setEnabled(False)
            status.setText("Install llama-cpp-python in the isolated Python environment, then press Refresh.")
            return True
        return False

    def package_done(result):
        nonlocal package_missing, package_running
        package_running = False
        package_missing = result == "missing"
        if pending is None and local_gguf():
            send.setEnabled(True)
            if not warn_missing() and status.text().startswith("Install llama-cpp-python"):
                status.setText("Offline." if result == "found" else "Runtime check unavailable.")

    page.checked.connect(package_done, Qt.ConnectionType.QueuedConnection)

    def check_package():
        nonlocal package_running
        if not page.isVisible() or not local_gguf() or package_running:
            return
        import threading
        from . import model_check

        def check_runtime():
            result = model_check.chat_package()
            try:
                page.checked.emit(result)
            except RuntimeError:
                pass  # Page closed during the isolated check.

        package_running = True
        threading.Thread(target=check_runtime, daemon=True).start()

    def reset(*_):
        nonlocal selection, stamp
        discard_proposal()
        stamp = current_stamp()
        if picker.currentData() is not None:
            selection = picker.currentData()
        probe.setCurrentIndex(0)
        history.clear()
        field.clear()
        log.clear()
        for checkbox, _ in tools:
            checkbox.setChecked(False)
        ready = stamp is not None
        busy(False)
        send.setText("Review…" if remote() else "Send")
        field.setPlaceholderText("Ask a remote service" if remote() else "Ask the local model")
        if ready and remote():
            status.setText("Remote HTTPS. Review each question before sending. No history or readings.")
        elif ready:
            status.setText("Offline. Optional checks require approval. Up to four earlier exchanges are included.")
        elif picker.count() and all(picker.itemData(i)[0] == REMOTE for i in range(picker.count())):
            status.setText("Choose a remote HTTPS profile explicitly or add a local GGUF model.")
        elif picker.count():
            status.setText("Model unavailable. Choose another model or restore the file and refresh.")
        else:
            status.setText("Add the Local AI model in Settings > Features, or place a trusted, readable, "
                           f"non-empty .gguf in {MODEL_DIR} and press Refresh.")
        send.setEnabled(ready)
        remember.setEnabled(ready and not remote())
        warn_missing()
        check_package()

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
        problems = set()
        for key, backend in BACKENDS.items():
            preferred = selection[1] if selection and selection[0] == key else None
            for path in models(backend.suffix, problems=problems, preferred=preferred):
                picker.addItem(f"{path.name} ({key})", (key, path.name))
        local_count = picker.count()
        for path in chat_remote.profiles(MODEL_DIR):
            picker.addItem(f"Remote HTTPS · {path.name}", (REMOTE, path.name))
        if not local_count or (selection and selection[0] == REMOTE):
            picker.setCurrentIndex(-1)
        elif selection is not None:
            picker.setCurrentIndex(next((i for i in range(picker.count())
                                         if picker.itemData(i) == selection), -1))
        picker.blockSignals(False)
        if previous is not None and previous == picker.currentData() and stamp == current_stamp():
            status.setText("Model list refreshed. Current conversation kept.")
            warn_missing()
            check_package()
            return
        draft = field.text()
        reset()
        field.setText(draft)
        if not stamp and problems and not (selection and selection[0] == REMOTE):
            status.setText(" ".join(sorted(problems)) + " Press Refresh to try again.")
        elif previous is not None and stamp is not None:
            status.setText("Model file changed. Previous conversation cleared.")

    def set_default():
        if remote() or not unchanged():
            return
        key, name = picker.currentData()
        chosen = {"backend": key, "name": name}
        if not data.save_settings(dict(data.load_settings(), **{PREFERENCE: chosen})):
            status.setText("Could not confirm saving the default model.")
            return
        if isinstance(getattr(win, "settings", None), dict):
            win.settings[PREFERENCE] = chosen
        status.setText("Default saved. Only the model name and backend are remembered.")

    def stopped(reason=None):
        nonlocal pending, proc, stopping
        # Retire this process before allowing a retry. Late signals belong to the old request.
        old, proc = proc, new_process()
        old.deleteLater()
        pending = None
        timer.stop()
        status.setText(stopping or reason)
        stopping = None
        busy(False)

    def stop(reason="Stopped."):
        nonlocal stopping
        discard_proposal()
        timer.stop()
        if pending is None or stopping is not None:
            return
        if pending[2] == REMOTE:
            reason += " A sent question cannot be recalled."
        # Keep pending set while the child is starting or running. Never wait on the GUI thread.
        stopping = reason
        cancel.setEnabled(False)
        status.setText("Stopping…")
        if proc.state() == QProcess.ProcessState.NotRunning:
            stopped()
        elif proc.state() == QProcess.ProcessState.Running:
            proc.kill()
        # During startup, kill only once Qt has a running child to signal.

    def check():
        reason = power_block(win)
        if pending and pending[2] == CHECK:
            if reason or time.monotonic() - started > 8:
                stop(reason or "Local check timed out. Nothing sent.")
            return
        if pending and pending[2] == REMOTE:
            reason = reason or remote_block()
            if reason or time.monotonic() - started > 45:
                stop(reason or "Remote request timed out.")
            return
        if reason or time.monotonic() - started > 300:
            stop(reason or "The model timed out. Try a smaller model or shorter question.")

    def finished(code, exit_status):
        nonlocal pending
        if stopping is not None:
            stopped()
            return
        data = bytes(proc.readAllStandardOutput())
        if pending is None:
            return
        (question, one_shot, backend), pending = pending, None
        timer.stop()
        context = request_context
        busy(False)
        # A model can be replaced while the worker still has its old contents loaded.
        if backend != REMOTE and not unchanged():
            return
        if backend not in (REMOTE, CHECK):
            # A finished signal can beat the next power and timeout timer tick.
            reason = power_block(win)
            if reason or time.monotonic() - started > 300:
                status.setText(reason or "The model timed out. Try a smaller model or shorter question.")
                return
            if context != (picker.currentData(), stamp, field.text()):
                status.setText("Model or question changed. Reply discarded.")
                return
            # The local worker returns one JSON string. Reject structured
            # output before parsing it, including deeply nested containers.
            if code == 0 and not data.lstrip().startswith(b'"'):
                status.setText("No valid local reply. Your question is still here. Try again.")
                return
        try:
            reply = json.loads(data) if code == 0 and exit_status == QProcess.ExitStatus.NormalExit else None
        except (ValueError, UnicodeError):
            reply = None
        if backend == CHECK:
            finish_check(question, reply)
            return
        # JSON can decode an unpaired surrogate. It cannot be encoded as
        # UTF-8 for the next model prompt. Never put broken text in history.
        if backend != REMOTE and isinstance(reply, str) and re.search(r"[\x00\ud800-\udfff]", reply):
            status.setText("Invalid local reply. Your question is still here. Try again or choose another model.")
            return
        if not isinstance(reply, str) or not reply.strip():
            if backend == REMOTE:
                status.setText("No remote reply. Check the profile, radio silence and service before retrying.")
                return
            package = BACKENDS[backend].package
            status.setText({2: "Model changed or unavailable. Press Refresh.",
                            3: f"Install {package} in the app's Python environment.",
                            5: "Question too long for this model. Shorten it or include fewer readings."}.get(
                                code, "No reply. Check the model, clear the chat or shorten the question."))
            return
        log.appendPlainText("You\n" + question["content"] + "\n\nAssistant\n" + reply + "\n")
        # A reply can quote the attachment. Never feed either half of this turn back automatically.
        if not one_shot:
            history.extend((question, {"role": "assistant", "content": reply}))
            del history[:-8]
        field.clear()
        field.setFocus()
        summary = "This exchange stays visible but is excluded from later prompts." if one_shot else "Offline."
        if backend != REMOTE:
            summary += f" Local reply in {time.monotonic() - started:.1f} s including model load."
        status.setText(summary)
        if one_shot == DISPLAY and backend in BACKENDS:
            if reply in DISPLAY_CHOICES:
                offer_display(reply)
            else:
                status.setText("No single display choice recognised. Nothing changed.")

    def offer_display(choice):
        nonlocal proposal
        proposal = dict(text="", model=picker.currentData(), stamp=stamp, time=time.monotonic(),
                        choice=choice, before=win.flag(DISPLAY_CHOICES[choice][0]))
        review_display.setText("Review: " + choice)
        review_display.show()
        expires.start(30000)

    def apply_display():
        context = proposal
        if context is None:
            return
        discard_proposal()
        reviewing = revision
        key, value = DISPLAY_CHOICES[context["choice"]]
        before = context["before"]
        if reviewing != revision or not still_current(context) or win.flag(key) != before:
            status.setText("Proposal expired or conditions changed. Nothing applied.")
            return
        if bool(before) == value:
            status.setText("Already selected. Nothing changed.")
            return
        if not dialogs.confirm(page, "Change the Ops display setting?\n\n" + context["choice"]
                               + "\n\nOps will also try to save it for the next launch.",
                               title="Local chat suggestion", yes="Apply once", default="no"):
            status.setText("Cancelled. No display change.")
            return
        if reviewing != revision or not still_current(context) or win.flag(key) != before:
            status.setText("Proposal expired or conditions changed. Nothing applied.")
            return
        try:
            if key == "reduce_motion":
                win.set_flag("reduce_motion", value)
            elif key == "edge_glow":
                win.set_flag("edge_glow", value)
        except (OSError, ValueError):
            status.setText("Display change unconfirmed. Check Settings.")
            return
        if win.flag(key) is value:
            status.setText("Changed in this session. Check Settings for save warnings.")
        else:
            status.setText("Display change unconfirmed. Check Settings.")

    def review(text, path):
        reason = remote_block()
        if reason:
            status.setText(reason)
            return None
        try:
            config = chat_remote.profile(path)
            when = time.monotonic()
            original = stamp
            prompt = (f"Send one question to {config['endpoint']}\nModel: {config['model']}\n"
                      f"The server may keep this text. No readings or history.\n\n{text}")
            if not dialogs.confirm(page, prompt, title="Remote HTTPS chat", yes="Send once",
                                   default="no", scroll_text=True):
                status.setText("Cancelled. Nothing sent.")
                return None
            reason = power_block(win) or remote_block()
            if (reason or time.monotonic() - when > 30 or pending is not None
                    or field.text().strip() != text or picker.currentData() != (REMOTE, path.name)
                    or original != stamp or not unchanged() or config != chat_remote.profile(path)):
                status.setText(reason or "Question, model or approval changed or expired. Nothing sent.")
                return None
            return dict(config, profile=str(path), stamp=original, question=text)
        except (ValueError, OSError):
            status.setText("Invalid remote profile. Nothing sent.")
            return None

    def still_current(context):
        return (pending is None and proc.state() == QProcess.ProcessState.NotRunning
                and not remote() and context["model"] == picker.currentData()
                and context["stamp"] == stamp and unchanged()
                and context["text"] == field.text().strip() and not power_block(win)
                and time.monotonic() - context["time"] <= 30)

    def start_check(text, key):
        nonlocal pending, started
        from . import chat_checks
        if key not in chat_checks.COMMANDS or not unchanged():
            return
        context = dict(text=text, model=picker.currentData(), stamp=stamp, time=time.monotonic())
        command = " ".join(chat_checks.COMMANDS[key])
        if not dialogs.confirm(page, f"Read local status once?\n\n{command}\n\n"
                               "No connection test or device change. Review the result before including it.",
                               title=CHECK, yes="Run once", default="no"):
            status.setText("Cancelled. No check run.")
            return
        if not still_current(context):
            status.setText("Selection changed or approval expired. No check run.")
            return
        pending = (context, True, CHECK)
        started = time.monotonic()
        busy(True)
        timer.start()
        status.setText("Checking local status. Nothing sent to the model.")
        proc.start(sys.executable, ["-I", str(Path(chat_checks.__file__).resolve()), key])
        proc.closeWriteChannel()

    def finish_check(context, reply):
        if not isinstance(reply, str) or not reply.strip() or not still_current(context):
            status.setText("Check failed, changed or expired. Nothing sent.")
            return
        if not dialogs.confirm(page, f"Include this result in one local reply?\n\n{reply}\n\n"
                               "This exchange stays visible until cleared.",
                               title=CHECK, yes="Include once", default="no"):
            status.setText("Result discarded. Nothing sent.")
            return
        if not still_current(context):
            status.setText("Selection changed or approval expired. Nothing sent.")
            return
        launch(context["text"] + "\nLocal check: " + reply, True)

    def submit(*_):
        discard_proposal()
        text = field.text().strip()
        if pending is not None or not text or picker.currentData() is None or (
                proc.state() != QProcess.ProcessState.NotRunning):
            return
        if warn_missing():
            return
        selected = [read for checkbox, read in tools if checkbox.isChecked()]
        check_key = probe.currentData()
        if not remote() and check_key and selected:
            status.setText("Choose a local check or attached readings for this question separately.")
            return
        probe.setCurrentIndex(0)
        for checkbox, _ in tools:
            checkbox.setChecked(False)
        reason = power_block(win)
        if reason:
            status.setText(reason)
            return
        if remote():
            if not unchanged():
                return
            payload = review(text, MODEL_DIR / picker.currentData()[1])
            if payload is None:
                return
        elif check_key == DISPLAY:
            if unchanged():
                launch(text, DISPLAY)
            return
        elif check_key:
            start_check(text, check_key)
            return
        elif selected:
            if not unchanged():
                return
            context = dict(text=text, model=picker.currentData(), stamp=stamp, time=time.monotonic())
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
            if reason or changed or not still_current(context):
                status.setText(reason or "Question, model or reading changed, or preview expired. Nothing sent. Select readings again.")
                return
        if not unchanged():
            return
        launch(text, bool(selected) or remote(), payload if remote() else None)

    def launch(text, one_shot, payload=None):
        nonlocal pending, started
        question = {"role": "user", "content": text}
        key, name = picker.currentData()
        pending = (question, one_shot, key)
        args = ["-I", str(Path(__file__).resolve())]
        if remote():
            args.append("--https-once")
            status.setText("Remote HTTPS. Stop cannot recall a sent question.")
        else:
            system, prior = (DISPLAY_PROMPT, []) if one_shot == DISPLAY else (SYSTEM, history)
            payload = {"backend": key, "model": str(MODEL_DIR / name), "stamp": stamp,
                       "messages": [{"role": "system", "content": system}, *prior, question]}
            status.setText("Running locally. Stop cancels this reply.")
        request = json.dumps(payload).encode()
        busy(True)
        started = time.monotonic()
        timer.start()
        from . import model_check
        proc.start(sys.executable if key == REMOTE else model_check.chat_python(), args)
        proc.write(request)
        proc.closeWriteChannel()

    def new_process():
        child = QProcess(page)
        child.setStandardErrorFile(QProcess.nullDevice())

        def started_child():
            if child is proc and stopping is not None:
                child.kill()

        def failed(error):
            if child is proc and error == QProcess.ProcessError.FailedToStart:
                stopped("Could not start the local Python worker.")

        def done(code, exit_status):
            if child is proc:
                finished(code, exit_status)

        child.started.connect(started_child)
        child.finished.connect(done)
        child.errorOccurred.connect(failed)
        return child

    proc = new_process()
    field.textChanged.connect(discard_proposal)
    review_display.clicked.connect(apply_display)
    refresh.clicked.connect(reload_models)
    remember.clicked.connect(set_default)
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
    sys.exit(remote_worker() if sys.argv[1:] == ["--https-once"] else worker())
