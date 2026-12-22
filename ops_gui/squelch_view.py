"""Squelch: the small face beside the corner keys, and the full-screen view it opens to talk or type to.

A request goes to ops_agent.squelch_words first, which works offline, then to the chosen assistant. Anything the kit
should do goes through ops_gui.squelch_control, which asks before it changes a power rail. The microphone is open only
between two presses of Talk or F7. Closing the view stops the microphone, the voice and any question being asked."""
import queue
import threading
import time

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea,
                             QVBoxLayout, QWidget)

from ops_agent import dictate, narrate, squelch_agent, squelch_words

from . import ace_controls, data, focusnav, kit_face, squelch_cards, style

NAME = "Squelch"
ON, VOICE, AGENT, TOLD = "squelch_on", "squelch_voice", "squelch_agent", "squelch_told"
CHOICES = tuple(squelch_agent.NAMES.items())
HELLO = "Press Talk and ask me something, or type it. Try: tune to 98.8, CB channel 19, or open the map."
NO_CONTROLS = "The controls for that are not in this copy of the app."
MARGIN, MOST_LINES = 44, 60
SECOND_TRY = ("play_station", "find_stations")
REPEAT_S = 90                                               # the same words are not read out again within this
PROGRESS = ((9, "Still working on it."), (30, "Still waiting for {}."), (80, "This one is taking a while. Press Stop to give up."))


def saved_agent(settings):
    value = (settings or {}).get(AGENT)
    return value if value in squelch_agent.NAMES else squelch_agent.AUTO


def speaks(settings):
    return (settings or {}).get(VOICE) is not False


def save(win, key, value):
    win.settings[key] = value
    if data.save_settings(dict(data.load_settings(), **{key: value})) is False and hasattr(win, "say"):
        win.say("Setting changed, but save unconfirmed. Recheck after restart.", 12)


def control(win, name, args, done):
    """Carry out one action. `done(result)` may come from another thread."""
    try:
        from . import squelch_control
        if name not in squelch_control.ACTIONS:
            raise ImportError(name)
    except ImportError:
        done({"ok": False, "text": NO_CONTROLS, "card": None})
        return
    try:
        squelch_control.run_async(win, name, args, done)
    except Exception as exc:
        done({"ok": False, "text": f"That did not work: {type(exc).__name__}", "card": None})


# ---- the small face

class CornerFace(QAbstractButton):
    """A key of its own in the row of corner keys, so it never covers another control."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setFixedSize(44, 44)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Talk to " + NAME)
        self.setToolTip(f"Talk to {NAME}")
        self.face = kit_face.build(self, self.mood, 40)
        self.face.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.face.move(2, 6)
        self.clicked.connect(lambda: open(win))

    def mood(self):
        view = getattr(self.win, "squelch", None)
        return view.mood() if view is not None and not sip.isdeleted(view) else kit_face.IDLE

    def paintEvent(self, _event):
        if self.underMouse() or self.isDown():
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(style.TOKENS[style.theme()]["tab_hover"]))
            painter.end()

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)


def corner(win):
    """The small face for this window, or None while the setting is off. Safe to call again after a change."""
    face = getattr(win, "squelch_face", None)
    if not win.settings.get(ON):
        if face is not None:
            win.squelch_face = None
            face.hide()
            face.deleteLater()
        close(win)
        return None
    if face is None:
        holder = win.tabs.cornerWidget(Qt.Corner.TopRightCorner) if getattr(win, "tabs", None) is not None else None
        if holder is None or holder.layout() is None:
            return None
        face = win.squelch_face = CornerFace(win)
        holder.layout().insertWidget(0, face)
        face.show()
        holder.adjustSize()
    return face


# ---- the full view

class View(QWidget):
    def __init__(self, win):
        super().__init__(win)
        self.win, self.found = win, queue.Queue()
        self.turn = 0                                       # goes up at each stop, so late answers are dropped
        self.phase, self.recorder, self.since = "idle", None, 0.0
        self.job, self.voice, self.asked = None, None, ""
        self.session = ""                                   # Claude Code's own id for this conversation
        self.instead = ""                                   # what to say if an assistant cannot do better
        self.last_said, self.asking_since, self.updates = ("", 0.0), None, 0
        self.lines = []
        self.setObjectName("squelchView")
        self.setProperty("typing_zone", True)               # the app's single letter shortcuts stay out of it
        self.setAccessibleName(NAME)

        self.outer = QHBoxLayout(self)
        self.outer.setSpacing(24)
        side = QVBoxLayout()
        self.outer.addLayout(side)
        side.addStretch(1)
        self.face = kit_face.build(self, self.mood, 240)
        side.addWidget(self.face, 0, Qt.AlignmentFlag.AlignHCenter)
        self.word = QLabel("")
        self.word.setFont(style.pixel_font(24))
        self.word.setAlignment(Qt.AlignmentFlag.AlignCenter)
        side.addSpacing(8)
        side.addWidget(self.word)
        side.addSpacing(8)
        keys = QHBoxLayout()
        keys.setSpacing(10)
        side.addLayout(keys)
        side.addStretch(1)
        self.talk_key = self.key("Talk", self.talk, 150)
        self.talk_key.setToolTip("Press to talk, press again when you have finished (F7)")
        self.stop_key = self.key("Stop", self.stop, 110)
        self.stop_key.setToolTip("Stop talking, listening or asking")
        keys.addWidget(self.talk_key)
        keys.addWidget(self.stop_key)

        main = QVBoxLayout()
        main.setSpacing(8)
        self.outer.addLayout(main, 1)
        top = QHBoxLayout()
        top.setSpacing(10)
        main.addLayout(top)
        title = QLabel(NAME)
        title.setFont(style.pixel_font(32))
        top.addWidget(title)
        top.addStretch(1)
        top.addWidget(QLabel("Ask"))
        self.picker = QComboBox()
        self.picker.setAccessibleName("Assistant to ask")
        for value, name in CHOICES:
            self.picker.addItem(name, value)
        self.picker.setFixedHeight(40)
        self.picker.currentIndexChanged.connect(self.choose)
        top.addWidget(self.picker)
        self.close_key = self.key("Close", lambda: close(win), 100)
        top.addWidget(self.close_key)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setAccessibleName("Conversation")
        self.scroll.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        page = QWidget()
        page.setObjectName("squelchPage")
        self.log = QVBoxLayout(page)
        self.log.setContentsMargins(12, 10, 12, 10)
        self.log.setSpacing(6)
        self.log.addStretch(1)
        self.scroll.setWidget(page)
        self.scroll.verticalScrollBar().rangeChanged.connect(lambda _low, high: self.scroll.verticalScrollBar().setValue(high))
        main.addWidget(self.scroll, 1)

        row = QHBoxLayout()
        row.setSpacing(10)
        main.addLayout(row)
        self.field = QLineEdit()
        self.field.setMaxLength(squelch_agent.LONGEST_QUESTION)
        self.field.setPlaceholderText("Type here, or press Talk")
        self.field.setAccessibleName("Message to " + NAME)
        self.field.setFixedHeight(44)
        self.field.returnPressed.connect(self.send)
        row.addWidget(self.field, 1)
        self.send_key = self.key("Send", self.send, 100)
        row.addWidget(self.send_key)

        self.ring = QFrame(self)                            # shows which control the D-pad is on
        self.ring.setObjectName("squelchRing")
        self.ring.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.tick)
        self.checked = 0.0
        self.make_room()
        QApplication.instance().focusChanged.connect(self.mark)
        QApplication.instance().aboutToQuit.connect(self.shutdown)
        self.add(NAME, HELLO)
        self.hide()

    def key(self, text, press, width):
        made = ace_controls.DepthButton(text)
        made.setProperty("aceCompact", True)
        made.setFixedSize(width, 44)
        made.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        made.clicked.connect(lambda _=False: press())
        return made

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(style.TOKENS[style.theme()]["bg"]))
        painter.end()

    def dress(self):
        t = style.TOKENS[style.theme()]
        self.setStyleSheet(
            f"QLabel {{ color: {t['text']}; background: transparent; }}"
            f"QScrollArea, QWidget#squelchPage {{ background: {t['panel']}; }}"
            f"QScrollArea {{ border: 1px solid {t['border']}; }}"
            f"QLineEdit {{ background: {t['field']}; color: {t['text']}; border: 1px solid {t['border']}; padding: 4px 10px; }}"
            f"QFrame#squelchRing {{ background: transparent; border: 2px solid {t['accent']}; }}")
        for line in self.lines:
            self.dress_line(line)

    # ---- the conversation

    def add(self, who, text, agent=""):
        line = QLabel(squelch_agent.plain(text))
        line.setTextFormat(Qt.TextFormat.PlainText)         # a reply is never read as markup
        line.setWordWrap(True)
        line.setProperty("mine", who != NAME)
        line.setAccessibleName(f"{who}: {text}")
        if agent in squelch_agent.NAMES:
            line.setToolTip(f"Answered by {squelch_agent.NAMES[agent]}")
        self.log.addWidget(line, 0, Qt.AlignmentFlag.AlignRight if who != NAME else Qt.AlignmentFlag.AlignLeft)
        self.lines.append(line)
        self.dress_line(line)
        self.widen(line)
        while len(self.lines) > MOST_LINES:
            old = self.lines.pop(0)
            self.log.removeWidget(old)
            old.deleteLater()

    def dress_line(self, line):
        t = style.TOKENS[style.theme()]
        mine = line.property("mine")
        line.setStyleSheet(f"QLabel {{ background: {t['row'] if mine else t['card']}; color: {t['text']}; padding: 6px 10px; "
                           f"border: none; border-{'right' if mine else 'left'}: 3px solid {t['accent2' if mine else 'accent']}; }}")

    def widen(self, line):
        """As wide as its words, up to most of the page, so short lines stay small."""
        line.ensurePolished()
        room = max(200, int(self.scroll.viewport().width() * .85))
        want = max(line.fontMetrics().horizontalAdvance(part) for part in line.text().split("\n")) + 34
        wide = min(room, want)
        tall = line.fontMetrics().boundingRect(0, 0, wide - 24, 100000, Qt.TextFlag.TextWordWrap, line.text()).height()
        line.setFixedSize(wide, tall + 14)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QTimer.singleShot(0, self.refit)

    def refit(self):
        for line in self.lines:
            self.widen(line)
        self.mark()

    def make_room(self, left=0, top=0, right=0, bottom=0):
        """Keep clear of the edge glows, and of the cards that slid in from them."""
        sides = [max(MARGIN, deep + 10 if deep else 0) for deep in (left, top, right, bottom)]
        self.outer.setContentsMargins(*sides)
        QTimer.singleShot(0, self.refit)

    def mood(self):
        if self.phase == "listening":
            return kit_face.LISTENING
        if self.phase in ("hearing", "asking"):
            return kit_face.THINKING
        return kit_face.TALKING if self.voice is not None and self.voice.busy() else kit_face.IDLE

    def show_state(self):
        mood = self.mood()
        self.word.setText(kit_face.WORDS[mood])
        listening, thinking = mood == kit_face.LISTENING, mood == kit_face.THINKING
        self.talk_key.setText("Done" if listening else "Talk")
        self.talk_key.setEnabled(not thinking)
        self.stop_key.setEnabled(mood != kit_face.IDLE)
        self.send_key.setEnabled(not thinking and not listening)
        self.field.setReadOnly(listening)

    def speak(self, text):
        if not speaks(self.win.settings) or not self.isVisible():
            return
        if self.voice is None:
            self.voice = narrate.Narrator()
        said, now = squelch_agent.brief(text), time.monotonic()
        if said == self.last_said[0] and now - self.last_said[1] < REPEAT_S:
            return                                          # it is on the screen; hearing it again helps nobody
        self.last_said = (said, now)
        self.voice.say(said)

    def progress(self):
        """A word now and then while something is slow, and never the same one twice."""
        if self.phase != "asking":
            self.asking_since, self.updates = None, 0
            return
        now = time.monotonic()
        self.asking_since = self.asking_since or now
        if self.updates < len(PROGRESS) and now - self.asking_since >= PROGRESS[self.updates][0]:
            agent = squelch_agent.NAMES.get(getattr(self.job, "agent", ""), "")
            self.speak(PROGRESS[self.updates][1].format(agent if agent else "an answer"))
            self.updates += 1

    def answer(self, text, agent=""):
        self.phase = "idle"
        self.add(NAME, text, agent)
        self.speak(text)
        self.show_state()

    # ---- talking

    def talk(self):
        if self.phase == "listening":
            self.finish()
        elif self.phase == "idle":
            self.begin()

    def begin(self):
        if self.voice is not None:
            self.voice.hush()                               # or it would hear itself
        if dictate.engine() is None:
            self.answer(dictate.SPEECH_MISSING)
            return
        self.recorder = dictate.Recorder()
        try:
            self.recorder.start()
        except dictate.DictateError as exc:
            self.recorder = None
            self.answer(str(exc))
            return
        self.phase, self.since = "listening", time.monotonic()
        self.show_state()

    def finish(self):
        self.phase = "hearing"
        recorder, self.recorder, turn = self.recorder, None, self.turn

        def work():
            try:
                heard = ("heard", turn, recorder.text())
            except dictate.DictateError as exc:
                heard = ("failed", turn, str(exc))
            except Exception as exc:                        # it must not stay stuck on Thinking
                heard = ("failed", turn, f"That did not work: {type(exc).__name__}")
            self.found.put(heard)
        threading.Thread(target=work, name="squelch-hearing", daemon=True).start()
        self.show_state()

    # ---- asking

    def send(self):
        text = self.field.text().strip()
        if text and self.phase == "idle":
            self.field.clear()
            self.submit(text)

    def submit(self, text):
        if self.voice is not None:
            self.voice.hush()
        self.add("You", text)
        self.asked, self.instead = text, ""
        action = squelch_words.parse(text, getattr(self.win, "names", ()))
        if action is None:
            self.ask(text)
            return
        self.perform(*action)

    def perform(self, name, args, agent=""):
        self.phase, turn = "asking", self.turn
        self.show_state()
        control(self.win, name, args, lambda result: self.found.put(("done", turn, result, name, agent)))

    def ask(self, text, skip_local=False):
        self.phase, self.asked, turn = "asking", text, self.turn
        job = self.job = squelch_agent.Job()
        choice, told = saved_agent(self.win.settings), tuple(self.win.settings.get(TOLD) or ())
        block = self.power_block() if choice != squelch_agent.CLAUDE else ""
        tabs, session = tuple(getattr(self.win, "names", ())), self.session

        def work():
            try:
                reply = squelch_agent.ask(text, choice, job, session, told, block, tabs, skip_local)
            except Exception as exc:
                reply = squelch_agent.Reply(False, f"That did not work: {type(exc).__name__}")
            self.found.put(("reply", turn, reply))
        threading.Thread(target=work, name="squelch-asking", daemon=True).start()
        self.show_state()

    def power_block(self):
        try:
            from . import local_chat
            return local_chat.power_block(self.win)
        except Exception:
            return "Power reading unavailable. Wait for a fresh reading."

    def replied(self, reply):
        self.job = None
        if self.instead and (reply.consent or not reply.ok):
            self.answer(self.instead)                       # no new question to answer for the sake of a second try
            return
        self.instead = ""
        if reply.consent:
            company, name = squelch_agent.COMPANY[reply.consent], squelch_agent.NAMES[reply.consent]
            from . import dialogs
            turn = self.turn
            yes = dialogs.confirm(
                self.win, f"I cannot answer that on the uConsole. To ask {name}, your words go over the internet to {company}.\n\n"
                f"{name} can also read what the kit's controls report, such as the battery, radios and stations. This is asked "
                f"once. You can choose Local model at any time.", f"Send this to {company}?", yes="Send", no="Cancel")
            if turn != self.turn or not self.isVisible():
                return
            if yes:
                save(self.win, TOLD, sorted({*(self.win.settings.get(TOLD) or ()), reply.consent}))
                self.ask(self.asked, skip_local=True)
            else:
                self.answer("Nothing was sent.")
            return
        if reply.session:
            self.session = reply.session
        if reply.action is not None:
            self.perform(*reply.action, agent=reply.agent)
        else:
            self.answer(reply.text, reply.agent)

    def did(self, result, name, agent):
        result = result if isinstance(result, dict) else {}
        if not result.get("ok") and not agent and name in SECOND_TRY and self.asked:
            self.instead = str(result.get("text") or "That did not work.")
            self.ask(self.asked)                            # perhaps a word was misheard, which an assistant can put right
            return
        self.answer(str(result.get("text") or ("Done." if result.get("ok") else "That did not work.")), agent)
        if result.get("ok") and result.get("card"):
            squelch_cards.show(self.win, result["card"])
        if result.get("ok") and name == "open_tab":         # the tab is the answer, so get out of its way
            close(self.win)

    def choose(self, _index):
        self.session = ""
        save(self.win, AGENT, self.picker.currentData())

    def stop(self):
        """Stop listening, asking and speaking. What is already playing on a radio carries on."""
        self.turn += 1
        if self.recorder is not None:
            self.recorder.discard()
            self.recorder = None
        if self.job is not None:
            self.job.stop()
            self.job = None
        if self.voice is not None:
            self.voice.hush()
        self.phase = "idle"
        if self.isVisible():
            self.show_state()

    def shutdown(self):
        """The app is closing."""
        self.timer.stop()
        self.stop()
        squelch_agent.WORKER.end()
        if self.voice is not None:
            self.voice.close()
            self.voice = None

    def tick(self):
        self.progress()
        while True:
            try:
                kind, turn, value, *rest = self.found.get_nowait()
            except queue.Empty:
                break
            if turn != self.turn:
                continue
            if kind == "heard":
                self.phase = "idle"
                self.submit(value)
            elif kind == "failed":
                self.answer(value)
            elif kind == "reply":
                self.replied(value)
            else:
                self.did(value, *rest)
        now = time.monotonic()
        if self.phase == "listening" and (not self.recorder.alive() or now - self.since >= dictate.LONGEST):
            self.finish()
        if self.job is not None and self.job.agent == squelch_agent.LOCAL and now - self.checked > 1:
            self.checked = now
            why = self.power_block()
            if why:
                self.stop()
                self.answer(why)
        if self.isVisible():
            self.show_state()
            self.stay_on_top()

    # ---- the window around it

    def stay_on_top(self, force=False):
        """Over the page and the player drawer, under the cards and the glows. Notices and questions stay above."""
        kids = self.win.children()
        drawer = getattr(self.win, "nowplaying", None)
        if force or drawer in kids and drawer.isVisible() and kids.index(drawer) > kids.index(self):
            self.raise_()
            squelch_cards.deck(self.win).settle()

    def controls(self):
        found = [self.talk_key, self.stop_key, self.picker, self.close_key, self.scroll, self.field, self.send_key]
        found += [c.stop_key for c in squelch_cards.deck(self.win).cards if c.stop_key is not None]
        return [w for w in found if w.isVisible() and w.isEnabled()]

    def mark(self, *_):
        if sip.isdeleted(self) or not self.isVisible():
            return
        focus = QApplication.focusWidget()
        if focus is None or not self.isAncestorOf(focus):
            self.ring.hide()
            return
        self.ring.setGeometry(QRect(focus.mapTo(self, QPoint(0, 0)), focus.size()).adjusted(-3, -3, 3, 3))
        self.ring.show()
        self.ring.raise_()

    def move_focus(self, way):
        focus = QApplication.focusWidget()
        if focus is self.scroll:
            bar = self.scroll.verticalScrollBar()
            if focusnav.passes_through("text", way, bar.value() <= bar.minimum(), bar.value() >= bar.maximum()):
                bar.setValue(bar.value() + (-60 if way == "up" else 60))
                return
        rects = {}
        for w in self.controls():
            at = w.mapTo(self.win, QPoint(0, 0))
            rects[w] = (at.x(), at.y(), w.width(), w.height())
        goal = focusnav.dialog_target(focus, list(rects.items()), way) if focus in rects else self.field
        if goal is not None:
            goal.setFocus(Qt.FocusReason.OtherFocusReason)

    def press(self):
        focus = QApplication.focusWidget()
        if isinstance(focus, QAbstractButton):
            focus.click()
        elif isinstance(focus, QComboBox):
            focus.showPopup()
        elif focus is self.field:
            self.send()

    def act(self, action):
        """The uConsole's own buttons: A presses, B closes, X talks."""
        if action in ("up", "down", "left", "right"):
            self.move_focus(action)
        elif action == "a":
            self.press()
        elif action == "b":
            close(self.win)
        elif action == "x":
            self.talk()

    def key_event(self, obj, event):
        """Every key while the view is open. True when it has been used up."""
        if event.type() == QEvent.Type.ShortcutOverride:
            event.accept()                                  # no app shortcut fires; it comes back as a key press
            return True
        focus = QApplication.focusWidget()
        if not obj.isWidgetType():
            return False
        if focus is None or not (self.isAncestorOf(focus) or focus in self.controls()):
            self.field.setFocus()
            focus = self.field
        elif obj is not focus:
            return True                                     # what the control left over must not reach the page below
        key = event.key()
        way = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right"}.get(key)
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Back):
            close(self.win)
        elif key == Qt.Key.Key_F7:
            if not event.isAutoRepeat():
                self.talk()
        elif way and not (focus is self.field and way in ("left", "right") and self.field.text()):
            self.move_focus(way)
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            stops = self.controls()
            at = stops.index(focus) if focus in stops else 0
            stops[(at + (1 if key == Qt.Key.Key_Tab else -1)) % len(stops)].setFocus(Qt.FocusReason.TabFocusReason)
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.value() + (bar.pageStep() if key == Qt.Key.Key_PageDown else -bar.pageStep()))
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.press()
        elif focus is self.field:
            return False
        elif event.text().isprintable() and event.text().strip():
            self.field.setFocus()                           # typing anywhere starts a message
            self.field.insert(event.text())
        return True

    def eventFilter(self, obj, event):
        if obj is self.win and event.type() == QEvent.Type.Resize:
            self.setGeometry(self.win.rect())
        return False


def open(win):
    """Show the full view. Does nothing while a tour, a kit test or the screensaver has the screen."""
    if getattr(win, "tour_overlay", None) is not None or getattr(win, "_closing", False):
        return None
    view = getattr(win, "squelch", None)
    if view is None:
        view = win.squelch = View(win)
        win.installEventFilter(view)
    if view.isVisible():
        return view
    with_agent = view.picker.findData(saved_agent(win.settings))
    view.picker.blockSignals(True)
    view.picker.setCurrentIndex(with_agent)
    view.picker.blockSignals(False)
    view.setGeometry(win.rect())
    view.dress()
    view.came_from = QApplication.focusWidget()
    view.show()
    view.stay_on_top(force=True)
    view.show_state()
    view.timer.start()
    view.field.setFocus()
    view.refit()
    if saved_agent(win.settings) in (squelch_agent.AUTO, squelch_agent.LOCAL) and not view.power_block():
        threading.Thread(target=squelch_agent.warm_local, name="squelch-warming", daemon=True).start()
    return view


def close(win):
    """Leave the full view, stopping the microphone, the voice and any question."""
    view = getattr(win, "squelch", None)
    if view is None or not view.isVisible():
        return
    view.stop()
    view.timer.stop()
    view.hide()
    came_from = getattr(view, "came_from", None)
    if came_from is not None and not sip.isdeleted(came_from) and came_from.isVisible():
        came_from.setFocus()
    else:
        win.setFocus()


def opened(win):
    """The view when it has the screen, so keys and buttons go to it, else None."""
    view = getattr(win, "squelch", None)
    return view if view is not None and view.isVisible() else None


def shutdown(win):
    view = getattr(win, "squelch", None)
    if view is not None:
        view.shutdown()
