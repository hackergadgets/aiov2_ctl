"""Press to talk inside the Ops app: a small panel in the corner while it listens, then the words go where the cursor was.

The panel never takes the keyboard, so the box or terminal being typed in keeps it. With nowhere to type, the words are
shown and copied instead. The work itself is in ops_agent.dictate."""
import threading
import time

from ops_agent import dictate

from . import kit_face, push_to_talk


def target_of(widget):
    """A function that puts text in this widget, or None when it does not take typing."""
    from PyQt6.QtWidgets import QLineEdit, QPlainTextEdit, QTextEdit
    own = getattr(widget, "take_dictation", None)            # the terminals
    if callable(own):
        return own
    if isinstance(widget, QLineEdit) and widget.isEnabled() and not widget.isReadOnly() and \
            widget.echoMode() == QLineEdit.EchoMode.Normal:     # never into a password box
        return widget.insert
    if isinstance(widget, (QTextEdit, QPlainTextEdit)) and widget.isEnabled() and not widget.isReadOnly():
        return widget.insertPlainText
    return None


def panel(win):
    """The window's one panel, made when it is first needed."""
    if getattr(win, "dictation", None) is None:
        win.dictation = build(win)
    return win.dictation


def toggle(win):
    """One press of the key: start listening, or stop and use the words."""
    panel(win).press()


def listening(win):
    return getattr(getattr(win, "dictation", None), "phase", "") == "listening"


def build(win):
    from PyQt6 import sip
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel
    from . import style

    class Panel(QFrame):
        def __init__(self):
            super().__init__(win)
            self.setObjectName("dictation")
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.phase, self.recorder, self.target, self.found, self.since = "off", None, None, None, 0.0
            row = QHBoxLayout(self)
            row.setContentsMargins(12, 10, 12, 10)
            self.face = kit_face.build(self, self.mood)
            row.addWidget(self.face)
            self.words = QLabel("")
            self.words.setWordWrap(True)
            self.words.setTextFormat(Qt.TextFormat.PlainText)
            self.words.setMinimumWidth(260)
            row.addWidget(self.words, 1)
            self.timer = QTimer(self)
            self.timer.setInterval(100)
            self.timer.timeout.connect(self.tick)
            QApplication.instance().aboutToQuit.connect(self.give_up)
            self.hide()

        def mood(self):
            return {"listening": kit_face.LISTENING, "thinking": kit_face.THINKING}.get(self.phase, kit_face.IDLE)

        def press(self):
            if self.phase == "listening":
                self.finish()
            elif self.phase != "thinking":
                self.begin()

        def hold(self):
            """The push to talk key went down. True when it is listening."""
            if self.phase not in ("listening", "thinking"):
                self.begin("Listening. Let go of the key when you have finished.")
                return self.phase == "listening"
            return False

        def let_go(self, said=True):
            if self.phase == "listening":
                if said:
                    self.finish()
                else:
                    self.give_up()
                    self.rest(push_to_talk.TIP)

        def begin(self, words="Listening. Press F7 again when you have finished."):
            widget = QApplication.focusWidget()
            self.target = (widget, target_of(widget)) if widget is not None else (None, None)
            if dictate.engine() is None:
                self.rest(dictate.SPEECH_MISSING)
                return
            self.recorder = dictate.Recorder()
            try:
                self.recorder.start()
            except dictate.DictateError as exc:
                self.rest(str(exc))
                return
            self.phase, self.since = "listening", time.monotonic()
            self.say(words)
            self.timer.start()

        def finish(self):
            self.phase, self.found = "thinking", None
            self.say("Turning that into text...")
            recorder, self.recorder = self.recorder, None

            def work():
                try:
                    found = (True, recorder.text())
                except dictate.DictateError as exc:
                    found = (False, str(exc))
                except Exception as exc:                        # the panel must not stay stuck on Thinking
                    found = (False, f"That did not work: {type(exc).__name__}")
                self.found = found
            threading.Thread(target=work, name="dictation", daemon=True).start()

        def tick(self):
            if self.phase == "listening":
                if not self.recorder.alive() or time.monotonic() - self.since >= dictate.LONGEST:
                    self.finish()
            elif self.phase == "thinking" and self.found is not None:
                (worked, text), self.found = self.found, None
                self.use(text) if worked else self.rest(text)
            elif self.phase == "resting" and time.monotonic() - self.since > 8:
                self.phase = "off"
                self.timer.stop()
                self.hide()

        def use(self, text):
            widget, put = self.target
            if put is not None and not sip.isdeleted(widget) and widget.isVisible():
                put(text)
                self.rest("Typed: " + text)
            else:
                QApplication.clipboard().setText(text)
                self.rest("Copied: " + text)

        def rest(self, text):
            self.phase, self.since = "resting", time.monotonic()
            self.say(text)
            self.timer.start()

        def say(self, text):
            self.words.setText(text if len(text) <= 240 else text[:237] + "...")
            t = style.TOKENS[style.theme()]
            self.setStyleSheet(f"QFrame#dictation {{ background: {t['card']}; border: 2px solid {t['accent']}; }}")
            self.setFixedWidth(min(460, max(300, win.width() - 32)))
            self.adjustSize()
            self.move(max(0, win.width() - self.width() - 16), max(0, win.height() - self.height() - 40))
            self.show()
            self.raise_()

        def give_up(self):
            """The app is closing: stop the microphone and delete what it heard."""
            if self.recorder is not None:
                self.recorder.discard()
                self.recorder = None

    return Panel()
