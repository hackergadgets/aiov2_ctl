"""More voices for Squelch: every voice with its maker, licence and size, and what the online ones need.

Settings > Accessibility > Squelch opens it with Get more voices. What a voice is lives in ops_agent.voices, and how it is
fetched in ops_agent.voice_setup. Nothing is downloaded before a yes here, and nothing here changes which voice speaks,
except removing the one in use."""
import threading

from ops_agent import voice_setup, voices

TITLE = "Voices for Squelch"
ABOUT = ("The usual voice is always here and speaks whenever another cannot. A download asks first and goes in your own folder. "
         "Pick who speaks with Voice in Settings.")
FIELDS = {                                                  # service: ((name, label, what to type, whether it is secret), ...)
    "server": (("url", "Address", "192.168.1.20:8880", False), ("voice", "Voice name", "Left empty, alloy", False),
               ("key", "Key", "Only if your server asks for one", True)),
    "azure": (("key", "Key", "From your Speech resource in Azure", True), ("region", "Region", "uksouth", False),
              ("voice", "Voice name", "Left empty, en-GB-RyanNeural", False)),
}
BAD = {"url": "That address cannot be used. Type a name or number on your network with its port, or an https address.",
       "region": "That is not a region. Azure shows it beside the key, such as uksouth.",
       "key": "That key could not be kept. It must be one plain word."}


def summary(saved):
    """The lines under Voice in Settings: what leaves the device, and whether the voice failed."""
    voice = voices.VOICES[voices.saved_id(saved)]
    if voice.id == voices.USUAL:
        return ""
    if not voice.installed(saved):
        return f"{voice.name} is not ready, so the usual voice speaks. See Get more voices."
    return " ".join(filter(None, (voices.leaves(voice, saved), voices.fault(voice))))


def choices(saved):
    """[(id, words)] for the Voice list: what can be used now, and the one picked even when it cannot."""
    picked = voices.VOICES[voices.saved_id(saved)]
    ready = voices.installed(saved)
    rows = [(voice.id, f"{voice.name} ({voices.place(voice, saved)})") for voice in ready]
    return rows if picked in ready else rows + [(picked.id, f"{picked.name} (not ready)")]


def question(voice):
    """What is asked before a download."""
    size = voice_setup.size(voice.id)
    lines = [f"Download {voice.name}? It is {voice_setup.megabytes(size)}.", f"Maker: {voice.maker}.", f"Licence: {voice.licence}.",
             f"Free space: {voice_setup.megabytes(voice_setup.free())}. It needs {voice_setup.megabytes(voice_setup.needs_free(voice.id))} "
             "while it is added, and less after."]
    if voice.about == voices.UNOFFICIAL:
        lines.append(voices.UNOFFICIAL)
    if voice.sends_to:
        lines.append(f"Once you pick it, it sends what he says to {voice.sends_to}.")
    return "\n\n".join(lines)


class Job:
    """One download on its own thread. The panel looks at it from time to time."""

    def __init__(self, voice, install=None):
        self.voice, self.total, self.done, self.halt, self.over, self.why = voice, voice_setup.size(voice.id), 0, False, False, ""
        self.install = install or voice_setup.install
        self.thread = threading.Thread(target=self._run, name="voice-download", daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self.install(self.voice.id, moved=self._moved, stop=lambda: self.halt)
        except voice_setup.Stopped:
            self.why = "Stopped. Nothing was changed."
        except (OSError, ValueError, RuntimeError) as exc:
            self.why = f"Not added: {exc}" if str(exc) and not isinstance(exc, OSError) or isinstance(exc, PermissionError) else \
                "Not added: the files could not be written."
        except Exception as exc:
            self.why = f"Not added: {type(exc).__name__}."
        self.over = True

    def _moved(self, count):
        self.done += count

    def words(self):
        if self.halt:
            return "Stopping"
        if self.done >= self.total:
            return "Setting it up and trying it"
        return f"Downloading, {100 * self.done // max(1, self.total)}% of {voice_setup.megabytes(self.total)}"


def build(win):
    """The panel. `rows` holds its keys and boxes as they are laid out, `keys` finds a voice's key, `boxes` a service's box."""
    from PyQt6.QtCore import QEvent, Qt, QTimer
    from PyQt6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget

    from . import dialogs, focusnav, squelch_view, style
    t = style.TOKENS[style.theme()]

    class Panel(QDialog):
        def __init__(self):
            super().__init__(win)
            self.rows, self.keys, self.boxes, self.states, self.job = [], {}, {}, {}, None
            self.setWindowTitle(TITLE)
            self.setModal(True)
            self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
            dialogs.opaque_panel(self)
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            card = QFrame()
            card.setObjectName("card")
            outer.addWidget(card)
            lay = QVBoxLayout(card)
            lay.setContentsMargins(18, 14, 18, 14)
            lay.setSpacing(8)
            head = QLabel(TITLE)
            head.setObjectName("title")
            lay.addWidget(head)
            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            inner = QWidget()
            self.list = QVBoxLayout(inner)
            self.list.setContentsMargins(0, 0, 10, 0)
            self.list.setSpacing(6)
            self.scroll.setWidget(inner)
            lay.addWidget(self.scroll, 1)
            self.list.addWidget(self.words(ABOUT, True))
            group = None
            for voice in voices.VOICES.values():
                if voice.group != group:
                    group = voice.group
                    tag = QLabel(group.upper())
                    tag.setObjectName("tag")
                    self.list.addWidget(tag, 0, Qt.AlignmentFlag.AlignLeft)
                self.line(voice)
            self.list.addStretch(1)
            self.close_key = self.key("Close", self.accept)
            lay.addWidget(self.close_key, 0, Qt.AlignmentFlag.AlignRight)
            self.rows.append([self.close_key])
            self.setFixedSize(min(900, max(320, win.width() - 40)), min(660, max(240, win.height() - 24)))
            self.look = QTimer(self)
            self.look.setInterval(250)
            self.look.timeout.connect(self.follow)
            self.finished.connect(self.leave)
            self.show_states()
            style.crisp_fonts(self)
            next(key for key in self.keys.values() if key.isEnabled()).setFocus()

        def words(self, text, muted=False):
            said = QLabel(text)
            said.setTextFormat(Qt.TextFormat.PlainText)
            said.setWordWrap(True)
            said.setStyleSheet(f"font-size: {10 if muted else 13}pt; color: {t['muted' if muted else 'text']};")
            return said

        def key(self, text, press):
            made = QPushButton(text)
            made.setAutoDefault(False)
            made.setMinimumWidth(130)
            made.clicked.connect(lambda _=False: press())
            made.installEventFilter(self)
            return made

        def line(self, voice):
            """One voice: its name, what it is, its maker, licence and state, then its key, and boxes for what it needs."""
            box = QFrame()
            box.setObjectName("setting")
            down = QVBoxLayout(box)
            down.setContentsMargins(2, 4, 2, 6)
            down.setSpacing(4)
            across = QHBoxLayout()
            across.setSpacing(18)
            down.addLayout(across)
            left = QVBoxLayout()
            left.setSpacing(1)
            left.addWidget(self.words(voice.name))
            left.addWidget(self.words(voice.about, True))
            left.addWidget(self.words(f"Maker: {voice.maker}. Licence: {voice.licence}.", True))
            if voice.sends_to:
                left.addWidget(self.words(f"{'Your network' if voice.where == voices.NETWORK else 'Online'}, sends what he says to "
                                          f"{voice.sends_to}.", True))
            state = self.states[voice.id] = self.words("", True)
            state.setStyleSheet(f"font-size: 10pt; color: {t['text']};")
            left.addWidget(state)
            across.addLayout(left, 1)
            for name, label, hint, secret in FIELDS.get(voice.id, ()):
                self.field(down, voice, name, label, hint, secret)
            if voice.kind != "espeak":
                key = self.keys[voice.id] = self.key("Get", lambda: self.press(voice))
                (across if voice.kind == "package" else down).addWidget(key, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
                self.rows.append([key])
            self.list.addWidget(box)

        def field(self, down, voice, name, label, hint, secret):
            row = QHBoxLayout()
            row.setSpacing(10)
            said = self.words(label, True)
            said.setFixedWidth(110)
            row.addWidget(said)
            box = self.boxes[voice.id, name] = QLineEdit()
            box.setMaxLength(300)
            box.setAccessibleName(f"{voice.name}: {label}")
            box.setPlaceholderText(hint)
            if secret:
                box.setEchoMode(QLineEdit.EchoMode.Password)
            else:
                box.setText(voices.service(win.settings, voice.id).get(name, ""))
            box.installEventFilter(self)
            row.addWidget(box, 1)
            down.addLayout(row)
            self.rows.append([box])

        def state(self, voice):
            """(what is said about it, its key's word, whether the key can be pressed)"""
            if voice.kind == "espeak":
                return "Installed." if self.usual() else "Not installed. Add it with: sudo apt install espeak-ng", "", False
            if self.job and self.job.voice is voice and not self.job.over:
                return self.job.words(), "Stop", not self.job.halt
            if voice.kind != "package":
                ready = "Ready to pick." if voice.installed(win.settings) else "Not set up."
                return ready + (" A key is saved." if voices.has_key(voice.id) else ""), "Save", True
            if voice.installed():
                return "Installed.", "Remove", self.job is None
            why = voice_setup.unavailable(voice.id)
            if why:
                return why, "Get", False
            return f"Not installed. {voice_setup.megabytes(voice.size())} to download.", "Get", self.job is None

        def usual(self):
            from ops_agent import narrate
            return bool(narrate.tool())

        def show_states(self, told=None):
            """`told` is (voice id, words) for what just happened to one of them."""
            for voice in voices.VOICES.values():
                said, word, on = self.state(voice)
                if told and told[0] == voice.id:
                    said = f"{told[1]} {said}"
                if self.states[voice.id].text() != said:
                    self.states[voice.id].setText(said)
                key = self.keys.get(voice.id)
                if key is not None:
                    key.setText(word)
                    key.setAccessibleName(f"{word} {voice.name}")
                    if key.isEnabled() != on:
                        if not on and key.hasFocus():
                            self.close_key.setFocus()
                        key.setEnabled(on)
                box = self.boxes.get((voice.id, "key"))
                if box is not None:
                    box.setPlaceholderText("Saved, and not shown. Type another to change it" if voices.has_key(voice.id) else
                                           next(row[2] for row in FIELDS[voice.id] if row[0] == "key"))

        def press(self, voice):
            if voice.kind != "package":
                return self.save(voice)
            if self.job is not None:
                self.job.halt = self.job.voice is voice
                return self.show_states()
            if voice.installed():
                return self.remove(voice)
            if not dialogs.confirm(self, question(voice), title="Add a voice", yes="Download", text_width=460):
                return None
            self.job = Job(voice)
            self.look.start()
            return self.show_states()

        def remove(self, voice):
            if not dialogs.confirm(self, f"Remove {voice.name}? You can download it again.", title="Remove a voice", yes="Remove"):
                return
            told = "Removed."
            try:
                if voices.saved_id(win.settings) == voice.id:
                    squelch_view.save(win, voices.SETTING, voices.USUAL)
                    told = "Removed. The usual voice speaks now."
                voices.KEEPER.end()
                voice_setup.remove(voice.id)
            except (OSError, RuntimeError):
                told = "It could not be removed just now."
            self.show_states((voice.id, told))

        def save(self, voice):
            """Keep what was typed for a server or for Azure. An empty address or region clears it, and its key with it."""
            typed = {name: self.boxes[voice.id, name].text().strip() for name, *_ in FIELDS[voice.id]}
            key, main = typed.pop("key"), "url" if voice.id == "server" else "region"
            held = {voices.SERVICES: voices.with_service(win.settings, voice.id, **typed)}
            if typed[main] and not (voices.server_address(held) if main == "url" else voices.azure_region(held)):
                return self.show_states((voice.id, BAD[main]))
            if (key or not typed[main]) and not voices.save_key(voice.id, key if typed[main] else ""):
                return self.show_states((voice.id, BAD["key"]))
            squelch_view.save(win, voices.SERVICES, held[voices.SERVICES])
            voices.worked(voice)
            self.boxes[voice.id, "key"].clear()
            return self.show_states((voice.id, "Saved." if typed[main] else "Cleared, with its key."))

        def follow(self):
            """How the download is going."""
            if self.job is None or not self.job.over:
                return self.show_states()
            job, self.job = self.job, None
            self.look.stop()
            return self.show_states((job.voice.id, job.why or "Added. Pick it with Voice in Settings."))

        def leave(self, _result=0):
            """Closing ends a download, so nothing goes on out of sight."""
            self.look.stop()
            if self.job is not None:
                self.job.halt = True

        def move_on(self, at, way):
            """Up and down go from row to row, past any key that is off."""
            down = next(i for i, row in enumerate(self.rows) if at in row)
            step = 1 if way == "down" else -1
            down += step
            while 0 <= down < len(self.rows) and not self.rows[down][0].isEnabled():
                down += step
            if 0 <= down < len(self.rows):
                self.rows[down][0].setFocus(Qt.FocusReason.OtherFocusReason)

        def eventFilter(self, obj, event):
            kind = event.type()
            if kind == QEvent.Type.FocusIn and obj is not self.close_key:
                self.scroll.ensureWidgetVisible(obj, 0, 90)
            if kind != QEvent.Type.KeyPress or event.modifiers() not in (
                    Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
                return False
            typing = isinstance(obj, QLineEdit)
            way = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right"}.get(event.key())
            if way:
                if typing and focusnav.passes_through("line", way):
                    return False
                if way in ("up", "down"):
                    self.move_on(obj, way)
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if typing:
                    self.move_on(obj, "down")
                elif not event.isAutoRepeat():
                    obj.click()
                return True
            return False

    return Panel()


def manage(win, refresh=lambda: None):
    panel = build(win)
    try:
        panel.exec()
    finally:
        panel.deleteLater()
    refresh()
