"""Squelch: the small face beside the corner keys, and the full-screen view it opens to talk or type to.

A request goes to ops_agent.squelch_words first, which works offline, then to the chosen assistant. Anything the kit
should do goes through ops_gui.squelch_control, which asks before it changes a power rail. The microphone is open only
between two presses of Talk, F7 or the microphone key, while one of them is held if push to talk is chosen, or during a
conversation the person started, and the screen says so all the while (push_to_talk.py has the ways to listen). Closing the view stops the microphone, the voice and any question being asked."""
import queue
import re
import threading
import time

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QBitmap, QBrush, QColor, QPainter, QPixmap, QRegion
from PyQt6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea,
                             QVBoxLayout, QWidget)

from ops_agent import dictate, ears, mcp_links, squelch_agent, squelch_words, toolbox, voice

from . import (ace_controls, data, dialogs, dither, focusnav, kit_face, pixelicon, push_to_talk, skin, squelch_body as him, squelch_cards,
               squelch_dance, squelch_head, squelch_stage, style, usb_kind, volume_ui)

NAME = "Squelch"
LOUD_WIDE = 136                                             # the volume in the corner of his face view
KEYS_STAY = 5                                               # seconds his face's keys stay once nothing moves
ON, VOICE, AGENT, TOLD = "squelch_on", "squelch_voice", "squelch_agent", "squelch_told"
FULL, HEAD, GUIDANCE = "squelch_full", "squelch_head", "squelch_guidance"
CHOICES = tuple(squelch_agent.NAMES.items())
HELLO = "Press Conversation and just talk, or type to me. Try: tune to 98.8, CB channel 19, or open the map."
HINT = "Press Conversation and just talk. Try: tune to 98.8"
HINT_ON, HINT_TALK = "Microphone on. Just talk to me.", "Microphone on. Press Done when you have finished."
HINT_HELD, HINT_TURN = "Microphone on. Let go when you have finished.", "Hold the key down while you talk to me."
HINT_PRESS = "Press Talk, speak, then press it again."
QUIET = ("I have switched the microphone off, as it has been quiet. Press Conversation to carry on.",
         "I have ended the conversation, as it has been quiet. Press Conversation to carry on.")
NO_CONTROLS = "The controls for that are not in this copy of the app."
MARGIN, MOST_LINES = 44, 60
SECOND_TRY = ("play_station", "find_stations")
REPEAT_S = 90                                               # the same words are not read out again within this
TAIL_S, SILENCE_S, SLEEP_S, EARLIER_S = .3, 120, 90, 180    # seconds
PROGRESS = ((9, "Still working on it."), (30, "Still waiting for {}."), (80, "This one is taking a while. Press Stop to give up."))
BYE = re.compile(r"(?:ok(?:ay)? )?(?:good ?bye|bye(?: bye)?|bye for now|stop listening|end (?:the )?conversation|that's all|"
                 r"go to sleep)(?: squelch)?(?: thanks| thank you)?")
ENOUGH = re.compile(r"(?:ok(?:ay)? )?(?:stop(?: it| talking)?|quiet|be quiet|shush|hush|enough|that's enough|shut up|never ?mind|"
                    r"cancel|thanks|thank you|ok(?:ay)?)(?: squelch)?")
MOODS = {him.LISTENING: kit_face.LISTENING, him.STOPPED: kit_face.LISTENING, him.THINKING: kit_face.THINKING,
         him.HEARD: kit_face.THINKING, him.TALKING: kit_face.TALKING}
NO = re.compile(r"\b(?:no|nope|nah|not|don't|do not|cancel|stop|leave it|never ?mind|wait)\b")
YES = re.compile(r"(?:squelch )?(?:yes|yeah|yep|yup|yea|aye|sure|ok|okay|please do|go ahead|go on|go for it|do it|allow it|that's fine|"
                 r"of course|absolutely|definitely|please)\b.{0,40}")
ALWAYS = re.compile(r"(?:squelch )?(?:(?:yes|yeah|yep|ok|okay) )?(?:please )?always(?: please| allow it| allow)?")
ONCE = re.compile(r"(?:squelch )?(?:(?:yes|yeah|yep|ok|okay) )?(?:just |only )?(?:this |the )?once(?: please| only| this time)?")
WAIT_S = 25                                                 # for a spoken yes or no
# How loud a radio, music or a film is beside a conversation, as a part of its own level.
IN_CHAT = .5                                                # between turns: easy to hear
HIS_TURN = .2                                               # while he speaks: under his voice
TALKED_OVER = .12                                           # while a person speaks, so the speech reader hears them
YES_OR_NO = .08                                             # while a spoken yes or no is waited for
HOLD_S = .6                                                 # it comes back up only this long after the speech ends
RADIO = "squelch_radio"                                     # the setting that scales all of those
RADIO_LEVELS = {"quiet": .5, "balanced": 1.0, "loud": 1.6}
RADIO_CHOICES = (("quiet", "Quiet"), ("balanced", "Balanced"), ("loud", "Loud"))
VOICE_LOUDNESS = .12                                        # his voice at its usual volume, 0 to 1 of full scale
SPEECH = "speech"
SETUP_NAMES = {SPEECH: "speech", squelch_agent.LOCAL: "Local AI", squelch_agent.CLAUDE: "Claude Code", squelch_agent.CODEX: "Codex"}
WHERE = {SPEECH: "Media has a Transcribe key that sets it up. It stays on this device.",
         squelch_agent.LOCAL: "It is in Settings, under Features. It works with no internet once it is there, and asks before the download.",
         squelch_agent.CLAUDE: "The AI Console installs it and signs you in. You need your own Claude account.",
         squelch_agent.CODEX: "The AI Console installs it and signs you in. You need your own ChatGPT account."}
PLACES = ((squelch_agent.LOCAL, "Local AI", "On this device, with no internet"), (squelch_agent.CLAUDE, "Claude Code", "With your Claude account"),
          (squelch_agent.CODEX, "Codex", "With your ChatGPT account"))


def go_to_setup(win, what):
    """Leave Squelch and open the place that sets this up, at the right spot. Each place asks before it installs anything."""
    close(win)
    if what == squelch_agent.LOCAL:
        win.show_decoder_feature("localai")
    elif what == SPEECH:
        win.open_tab("Media")
    else:
        win.open_tab("AI Console")
        page = win.pages.get("AI Console")
        if hasattr(page, "set_up"):
            page.set_up(what)


def saved_agent(settings):
    value = (settings or {}).get(AGENT)
    return value if value in squelch_agent.NAMES else squelch_agent.AUTO


def saved_radio(settings):
    value = (settings or {}).get(RADIO)
    return value if isinstance(value, str) and value in RADIO_LEVELS else "balanced"


def speaks(settings):
    return (settings or {}).get(VOICE) is not False


def on_air(win):
    """What a radio is playing now, in a few words for the plate over his eyes: a frequency or a station's name, else ""."""
    from . import squelch_control as control
    engine = getattr(control, "sdr_engine", lambda _win: None)(win)
    if engine is not None and getattr(engine, "audio_enabled", False):
        words, link = control.sdr_words(engine), getattr(engine, "link_state", "ok")
        return words if link == "ok" else f"{words}: " + ("waiting for the SDR" if link == "retrying" else "SDR not answering")
    state, name = getattr(control, "station_playing", lambda _win: (None, ""))(win)
    return name if state and state.get("playing") and name != "a file" else ""


def spectrum(win):
    """The receiver's newest line for the waterfall, or None."""
    from . import squelch_control as control
    engine = getattr(control, "sdr_engine", lambda _win: None)(win)
    return getattr(engine, "spectrum", None) or None


def wave(win):
    """The shape of the radio's sound for his mouth, or () when there is none to be had."""
    from . import squelch_control as control
    engine = getattr(control, "sdr_engine", lambda _win: None)(win)
    return getattr(engine, "heard_wave", tuple)() or ()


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

class Veil(QWidget):
    """What is behind his keys, drawn over them in more and more squares until they have gone."""
    ORDER = (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)       # which squares of each sixteen come first

    def __init__(self, stage):
        super().__init__(stage)
        self.stage, self.part = stage, 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def cover(self, part, cell=4):
        """Hide this much of what is under it, 0 to 1."""
        self.part = part
        if not 0 < part < 1 or self.width() < 1 or self.height() < 1:
            self.hide()
            return
        tile = QBitmap(4 * cell, 4 * cell)
        tile.clear()
        p = QPainter(tile)
        for at, turn in enumerate(self.ORDER):
            if turn < part * 16:
                p.fillRect(at % 4 * cell, at // 4 * cell, cell, cell, Qt.GlobalColor.color1)
        p.end()
        shape = QBitmap(self.size())
        shape.clear()
        p = QPainter(shape)
        p.fillRect(shape.rect(), QBrush(Qt.GlobalColor.color1, tile))
        p.end()
        self.setMask(QRegion(shape))
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        for layer in (self.stage.pixmap, getattr(self.stage, "looms", None)):
            if layer is not None:
                ratio = layer.devicePixelRatio()
                box = self.geometry()
                p.drawPixmap(self.rect(), layer, QRect(round(box.x() * ratio), round(box.y() * ratio), round(box.width() * ratio), round(box.height() * ratio)))
        p.end()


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
        self.into_field = False                             # the words being spoken go in the message box, unsent
        self.job, self.voice, self.asked = None, None, ""
        self.session = ""                                   # Claude Code's own id for this conversation
        self.instead = ""                                   # what to say if an assistant cannot do better
        self.last_said, self.asking_since, self.updates = ("", 0.0), None, 0
        self.ears, self.reading, self.later, self.cut = None, 0, "", False
        self.radio_part, self.lowered, self.kit_level = 1.0, 0.0, 0.0      # what is played now, when it was last wanted low, how loud
        self.chat_turn, self.stirred, self.spoke_at = 0, time.monotonic(), 0.0
        self.earlier = []                                   # [(when, asked, answered, private)] of the last few
        self.passing = ("", 0.0)                            # a state shown for a moment, and until when
        self.shown, self.shown_since, self.still_face = him.READY, time.monotonic(), None
        self.lines, self.picture, self.picture_key = [], None, None
        self.setObjectName("squelchView")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)     # so the page underneath is not drawn again for nothing
        self.setProperty("typing_zone", True)               # the app's single letter shortcuts stay out of it
        self.setAccessibleName(NAME)

        # The chat, set out as two of Home's panels.
        whole = QVBoxLayout(self)
        whole.setContentsMargins(0, 0, 0, 0)
        self.chat = QWidget()
        whole.addWidget(self.chat)
        self.outer = QHBoxLayout(self.chat)
        self.outer.setSpacing(24)
        self.side = QWidget()
        self.side.setFixedWidth(316)
        side = QVBoxLayout(self.side)
        side.setContentsMargins(8, 8, 8, 14)
        self.outer.addWidget(self.side)
        side.addStretch(1)
        self.face = squelch_stage.Small(self.side, self.look)
        side.addWidget(self.face, 0, Qt.AlignmentFlag.AlignHCenter)
        self.word = QLabel("")
        self.word.setFont(style.pixel_font(16))
        self.word.setAlignment(Qt.AlignmentFlag.AlignCenter)
        side.addSpacing(4)
        side.addWidget(self.word)
        side.addStretch(1)
        self.chat_key = self.key("Conversation", self.converse, 280)
        self.chat_key.setToolTip("Just talk. It waits for a gap, answers, and stops when you talk over it")
        side.addWidget(self.chat_key, 0, Qt.AlignmentFlag.AlignHCenter)
        keys = QHBoxLayout()
        keys.setSpacing(10)
        side.addLayout(keys)
        self.talk_key = self.key("Talk", self.talk, 135, held=True)
        self.stop_key = self.key("Stop", self.stop, 135)
        self.stop_key.setToolTip("Stop talking, listening or asking")
        keys.addStretch(1)
        keys.addWidget(self.talk_key)
        keys.addWidget(self.stop_key)
        keys.addStretch(1)

        main = QVBoxLayout()
        main.setSpacing(12)
        self.outer.addLayout(main, 1)
        top = QHBoxLayout()
        top.setSpacing(10)
        main.addLayout(top)
        title = QLabel(NAME.upper())
        title.setFont(style.pixel_font(32))
        top.addWidget(title)
        top.addStretch(1)
        ask = QLabel("ASK")
        ask.setFont(style.pixel_font(16))
        top.addWidget(ask)
        self.picker = QComboBox()
        self.picker.setAccessibleName("Assistant to ask")
        for value, name in CHOICES:
            self.picker.addItem(name, value)
        self.picker.setFixedHeight(40)
        self.picker.currentIndexChanged.connect(self.choose)
        top.addWidget(self.picker)
        self.voice_key = self.key("Voice on", self.switch_voice, 110)
        top.addWidget(self.voice_key)
        self.face_key = self.key("Face", lambda: self.fill(True), 90)
        self.face_key.setToolTip("Hide the chat and just talk to him")
        top.addWidget(self.face_key)
        self.close_key = self.key("Close", lambda: close(win), 90)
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
        self.log.setContentsMargins(12, 22, 12, 10)
        self.log.setSpacing(6)
        self.log.addStretch(1)
        self.scroll.setWidget(page)
        self.scroll.verticalScrollBar().rangeChanged.connect(lambda _low, high: self.scroll.verticalScrollBar().setValue(high))
        main.addWidget(self.scroll, 1)

        row = QHBoxLayout()
        row.setSpacing(10)
        main.addLayout(row)
        box = QFrame()                                      # the message, with the microphone inside the same box
        box.setObjectName("squelchBox")
        box.setFixedHeight(48)
        inside = QHBoxLayout(box)
        inside.setContentsMargins(4, 2, 4, 2)
        inside.setSpacing(4)
        self.field = QLineEdit()
        self.field.setMaxLength(squelch_agent.LONGEST_QUESTION)
        self.field.setPlaceholderText("Type here, or press the microphone")
        self.field.setAccessibleName("Message to " + NAME)
        self.field.setFixedHeight(40)
        self.field.returnPressed.connect(self.send)
        inside.addWidget(self.field, 1)
        self.mic_key = self.key("", self.dictate, 48, held=True, field=True)
        self.mic_key.setFixedHeight(40)
        self.mic_key.setAccessibleName("Dictate into the message")
        inside.addWidget(self.mic_key)
        row.addWidget(box, 1)
        self.send_key = self.key("Send", self.send, 100)
        row.addWidget(self.send_key)

        # Just him, with the wires from the ports.
        glow = lambda: getattr(win, "edge_overlay", None)   # noqa: E731
        self.whole = squelch_stage.Stage(self, self.look, glow, self.backdrop)
        self.head = squelch_head.Head(self, self.look, glow, self.backdrop, lambda: on_air(win), lambda: spectrum(win),
                                      lambda: wave(win))
        self.whole.hide()
        self.head.hide()
        self.stage = self.head if win.settings.get(HEAD) else self.whole
        self.big_talk = self.key("Talk", self.talk, 110, self.stage, held=True)
        self.big_chat = self.key("Conversation", self.converse, 160, self.stage)
        self.big_voice = self.key("Voice on", self.switch_voice, 110, self.stage)
        self.swap_key = self.key("Just face", self.swap, 130, self.stage)
        self.to_chat = self.key("Chat", lambda: self.fill(False), 110, self.stage)
        self.to_chat.setToolTip("Show the words, and type")
        self.data_key = self.key("Data", self.show_data, 110, self.stage)
        self.data_key.setToolTip("Choose what Local AI, Claude and Codex can read")
        self.big_close = self.key("Close", lambda: close(win), 110, self.stage)
        self.tip_until = 0.0                                # while a word about holding the key shows
        self.moved = time.monotonic()                       # when the pointer or a key last moved
        self.veil = Veil(self.head)                         # his keys go under it, square by square
        self.loud = volume_ui.VolumeBar(stacked=True, key=(26, 24))      # the uConsole's volume, in the corner of his face view
        self.loud.setParent(self.head)
        self.loud.setFixedSize(LOUD_WIDE, 48)
        for key in (*self.big_keys(), self.loud, *self.loud.findChildren(QWidget)):
            key.setMouseTracking(True)
            key.installEventFilter(self)
        self.head.setMouseTracking(True)
        self.head.installEventFilter(self)
        self.head.sinking = self.fade_keys

        self.ring = QFrame(self)                            # shows which control the D-pad is on
        self.ring.setObjectName("squelchRing")
        self.ring.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.tick)
        self.checked = 0.0
        self.next = []                                      # the rest of a request with two parts
        self.pending, self.by_voice = None, False           # an answer being waited for: [then, until, asked twice, reader, again]
        self.choosing = False                               # a question about a source is on the screen
        self.make_room()
        QApplication.instance().focusChanged.connect(self.mark)
        QApplication.instance().aboutToQuit.connect(self.shutdown)
        self.add(NAME, HELLO)
        self.hide()

    def key(self, text, press, width, parent=None, held=False, field=False):
        """A key on the screen. `held` is for one that push to talk listens under, and `field` for the message box's."""
        made = ace_controls.DepthButton(text, parent)
        made.setProperty("aceCompact", True)
        made.setProperty("aceSmallLabel", True)             # every key's words the same size, whatever its height
        made.setFixedSize(width, 44)
        made.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        ptt = getattr(self.win, "ptt", None) if held else None
        if ptt is not None:
            ptt.attach(made, field)
        made.clicked.connect(lambda _=False: ptt is not None and ptt.clicked() or press())
        return made

    # ---- how it looks

    def backdrop(self, painter, rect):
        """The window's own background, as behind every other page."""
        t = style.TOKENS[style.theme()]
        if style.background_fill(self.win.settings.get("background"), style.theme()) is None:
            painter.drawTiledPixmap(rect, dither.gradient_tile(max(1, rect.height()), t["bg"],
                                                               skin.mix(t["bg"], t["accent"], .65 if style.theme() == "dark" else .7)))

    def panels(self):
        """[(rectangle, title)] of Home's panels behind the chat."""
        return [(self.side.geometry(), ""),
                (QRect(self.scroll.mapTo(self.chat, QPoint(0, 0)), self.scroll.size()).adjusted(-2, -2, 2, 2), "TRANSCRIPT")]

    def paintEvent(self, _event):
        painter = QPainter(self)
        if self.chat.isVisible():
            key = (self.width(), self.height(), style.theme(), self.win.settings.get("background"),
                   tuple(style.TOKENS[style.theme()].items()), tuple(rect.getRect() for rect, _ in self.panels()))
            if self.picture is None or key != self.picture_key:
                self.picture_key, self.picture = key, QPixmap(self.size())
                self.picture.fill(QColor(style.TOKENS[style.theme()]["bg"]))
                p = QPainter(self.picture)
                self.backdrop(p, self.rect())
                squelch_stage.glass(p, self.rect())
                for rect, words in self.panels():
                    squelch_stage.panel(p, rect, words)
                p.end()
            painter.drawPixmap(0, 0, self.picture)
        else:
            painter.fillRect(self.rect(), QColor(style.TOKENS[style.theme()]["bg"]))
        painter.end()

    def dress(self):
        t = style.TOKENS[style.theme()]
        self.setStyleSheet(
            f"QLabel {{ color: {t['text']}; background: transparent; }}"
            "QScrollArea, QWidget#squelchPage { background: transparent; border: none; }"
            f"QFrame#squelchBox {{ background: {t['field']}; border: 2px solid {t['border']}; border-radius: 0px; }}"
            f"QFrame#squelchBox QLineEdit {{ background: transparent; color: {t['text']}; border: none; padding: 4px 8px; }}"
            f"QFrame#squelchRing {{ background: transparent; border: 2px solid {t['accent']}; }}")
        self.mic_key.setIcon(pixelicon.bitmap_icon(usb_kind.ICONS["microphone"], QColor(t["text"]), 2, QColor(style.MUTED[style.theme()])))
        self.mic_key.setIconSize(QSize(22, 22))
        self.picture = None
        for line in self.lines:
            self.dress_line(line)

    def fill(self, whole):
        """Just him and the wires, or back to the chat. The choice is kept for next time."""
        self.chat.setVisible(not whole)
        self.stage = self.head if self.win.settings.get(HEAD) else self.whole
        other = self.whole if self.stage is self.head else self.head
        if self.big_talk.parentWidget() is not self.stage:
            for key in self.big_keys():
                key.setParent(self.stage)
                key.show()
            self.stage.set_caption(other.caption)
        self.swap_key.setText("Whole body" if self.stage is self.head else "Just face")
        self.swap_key.setToolTip("Show the rest of him" if self.stage is self.head
                                 else "Only his face, with the radios wired into his brain and the waterfall behind")
        other.hide()
        self.wake()
        self.head.sunk = 0.0
        self.fade_keys(0.0)
        self.stage.setGeometry(self.rect())
        self.stage.setVisible(whole)
        if whole:
            self.stage.lower()
            self.place_keys()
        self.ring.raise_()
        if bool(self.win.settings.get(FULL)) != whole:
            save(self.win, FULL, whole)
        self.home().setFocus()
        self.show_state()
        self.update()

    def wake(self):
        """Something moved: his keys come back, and his face goes up to make room for them."""
        self.moved, self.head.sink_to = time.monotonic(), 0.0

    def faded(self):
        """True while his keys cannot be seen, so that a press only brings them back."""
        return self.stage is self.head and self.head.sunk >= 1

    def fade_keys(self, part):
        """His keys go as his face comes down, and are out of the pointer's way once they have gone."""
        self.place_keys()
        self.veil.setGeometry(0, self.height() - 90, self.width(), 56)
        self.veil.cover(part if self.stage is self.head else 0.0)
        self.mark()

    def swap(self):
        """All of him, or just his face. The choice is kept."""
        save(self.win, HEAD, self.stage is not self.head)
        self.fill(True)
        self.swap_key.setFocus()

    def show_data(self):
        """What the assistants can read, over the top of him."""
        from . import data_sources_ui
        data_sources_ui.manage(self.win)
        self.wake()

    def big_keys(self):
        return (self.big_talk, self.big_chat, self.big_voice, self.swap_key, self.to_chat, self.data_key, self.big_close)

    def home(self):
        """Where the D-pad starts."""
        return self.big_chat if self.stage.isVisible() else self.field

    def place_keys(self):
        keys = self.big_keys()
        x = (self.width() - sum(k.width() for k in keys) - 10 * (len(keys) - 1)) // 2
        gone = self.faded()                                 # off the bottom of the screen, where no pointer finds them
        for key in keys:
            key.move(x, self.height() + 20 if gone else self.height() - 84)
            x += key.width() + 10
        left = self.width() - 40 - LOUD_WIDE
        self.loud.setVisible(left >= x)                     # a narrow window has no room for it beside the keys
        self.loud.move(left, self.height() + 20 if gone else self.height() - 86)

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
        if self.lines[1:]:
            self.stage.set_caption(line.text())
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
        # A short window gets a smaller Squelch, so that his keys still fit under him.
        self.face.resize_to(2 if self.height() >= 560 else 1)
        self.stage.setGeometry(self.rect())
        self.place_keys()
        QTimer.singleShot(0, self.refit)

    def refit(self):
        for line in self.lines:
            self.widen(line)
        self.update()
        self.mark()

    def make_room(self, left=0, top=0, right=0, bottom=0):
        """Keep clear of the edge glows, and of the cards that slid in from them."""
        sides = [max(MARGIN, deep + 10 if deep else 0) for deep in (left, top, right, bottom)]
        self.outer.setContentsMargins(*sides)
        QTimer.singleShot(0, self.refit)

    # ---- how he is

    def talking(self):
        return self.voice is not None and self.voice.busy()

    def sounding(self):
        """Whether his voice may still be in the air. Called from the listening thread too."""
        now = time.monotonic()
        if self.talking():
            self.spoke_at = now
        return now - self.spoke_at < TAIL_S

    def playing(self):
        """How loud the kit is, his own voice too, 0 to 1. Called from the listening thread, so it only reads what duck() kept."""
        volume = voice.settings(self.win.settings).get("volume", voice.SLIDERS["volume"]) / voice.SLIDERS["volume"]
        return self.kit_level + (VOICE_LOUDNESS * volume if self.sounding() else 0.0)

    def by_turns(self):
        """Whether this conversation listens only while a key is held, or between two presses."""
        return self.ears is not None and getattr(self.ears, "by_turns", False)

    def mic_open(self):
        """Whether the conversation's microphone is on now."""
        return self.ears is not None and getattr(self.ears, "open", True)

    def state(self):
        name, until = self.passing
        if time.monotonic() < until:
            return name
        if self.phase == "listening":
            return him.LISTENING
        if self.talking():
            return him.TALKING
        if self.pending is not None and not self.by_turns():
            return him.LISTENING
        if self.phase in ("hearing", "asking") or self.reading:
            return him.THINKING
        if self.mic_open():
            return him.LISTENING
        return him.ASLEEP if time.monotonic() - self.stirred > SLEEP_S and not squelch_dance.awake(self, time.monotonic()) else him.READY

    def pass_through(self, state, seconds):
        self.passing = (state, time.monotonic() + seconds)

    def look(self):
        """Everything the drawing needs to know, and the same again when nothing has changed."""
        state, now = self.state(), time.monotonic()
        if state != self.shown:
            self.shown, self.shown_since = state, now
        still = bool(self.win.settings.get("reduce_motion"))
        tick = 0 if still else int((now - self.shown_since) * 10)
        if state == him.READY and tick % 47 not in (45, 46):
            tick = 0                                        # nothing moves between two blinks
        mouth = self.voice.mouth() if state == him.TALKING else "rest"
        level = round(self.ears.loud() * 5) / 5 if self.ears is not None else .4 if self.phase == "listening" else 0
        return him.Look(state, tick, mouth, 0 if still else level, still)

    def mood(self):
        return MOODS.get(self.state(), kit_face.IDLE)

    def show_state(self):
        state = self.state()
        listening, thinking = self.phase == "listening", self.phase in ("hearing", "asking")
        on, turns, hold = self.ears is not None, self.by_turns(), push_to_talk.saved_mode(self.win.settings) == push_to_talk.HOLD
        tip = time.monotonic() < self.tip_until
        self.word.setText("MICROPHONE ON" if self.mic_open() or listening else ("HOLD TO TALK" if hold else "PRESS TALK") if turns or tip
                          else squelch_agent.NAMES[saved_agent(self.win.settings)].upper())
        for key in (self.talk_key, self.big_talk):
            key.setText("Done" if (listening and not self.into_field or turns and self.mic_open()) and not hold else "Talk")
            key.setEnabled(turns or not thinking and not on and not (listening and self.into_field))
            key.setToolTip("Hold it down while you talk, and let go when you have finished (F7)" if hold
                           else "Press to talk, press again when you have finished (F7)")
        for key in (self.chat_key, self.big_chat):
            key.setText("End conversation" if on and key is self.chat_key else "End" if on else "Conversation")
            key.setEnabled(on or self.phase == "idle")
        self.mic_key.setEnabled(not thinking and not on and (not listening or self.into_field))
        self.mic_key.setDown(listening and self.into_field)
        self.mic_key.setToolTip(("Hold it down and dictate" if hold else "Dictate") + ". The words go in the box for you to check before you send them")
        self.stop_key.setEnabled(on or thinking or listening or self.talking())
        aloud = speaks(self.win.settings)
        for key in (self.voice_key, self.big_voice):
            key.setText("Voice on" if aloud else "Voice off")
            key.setAccessibleName("Squelch's voice is " + ("on" if aloud else "off"))
            key.setToolTip("He says his answers out loud. Press to quieten him" if aloud
                           else "He only writes his answers. Press to hear them")
        self.send_key.setEnabled(not thinking and not listening)
        self.field.setReadOnly(listening)
        self.field.setPlaceholderText(("Listening. Let go when you have finished" if hold else
                                       "Listening. Press the microphone again when you have finished") if listening and self.into_field
                                      else "Type here, or hold the microphone" if hold else "Type here, or press the microphone")
        if tip:
            self.stage.set_caption(push_to_talk.TIP)
        elif state == him.LISTENING and time.monotonic() - self.shown_since > 6 or not self.lines[1:]:
            self.stage.set_caption((HINT_HELD if hold else HINT_TALK) if listening or turns and self.mic_open() else
                                   (HINT_TURN if hold else HINT_PRESS) if turns else HINT_ON if on else HINT)

    def speak(self, text):
        if not speaks(self.win.settings) or not self.isVisible():
            return
        if self.voice is None:
            self.voice = voice.squelch(lambda: self.win.settings)
        said, now = squelch_agent.brief(text), time.monotonic()
        if said == self.last_said[0] and now - self.last_said[1] < REPEAT_S:
            return                                          # it is on the screen; hearing it again helps nobody
        self.last_said = (said, now)
        self.voice.say(said)

    def switch_voice(self):
        """Turn his voice on or off from here. It is the same setting as Speak replies."""
        aloud = not speaks(self.win.settings)
        save(self.win, VOICE, aloud)
        if aloud:
            self.last_said = ("", 0.0)
            self.speak("You can hear me now.")
        else:
            self.hush()
        self.show_state()

    def progress(self):
        """A word now and then while something is slow, and never the same one twice."""
        if self.phase != "asking" or self.pending is not None or self.choosing:
            self.asking_since, self.updates = None, 0
            return
        now = time.monotonic()
        self.asking_since = self.asking_since or now
        if self.updates < len(PROGRESS) and now - self.asking_since >= PROGRESS[self.updates][0]:
            agent = squelch_agent.NAMES.get(getattr(self.job, "agent", ""), "")
            self.speak(PROGRESS[self.updates][1].format(agent if agent else "an answer"))
            self.updates += 1

    def answer(self, text, agent=""):
        self.phase, self.stirred = "idle", time.monotonic()
        self.add(NAME, text, agent)
        self.speak(text)
        self.show_state()

    def remember(self, text, private=False):
        """Keep what was asked and answered for a few minutes, so the next question can lean on it. A private one is only
        ever told to the model on this device."""
        if self.asked:
            self.earlier = [*self.earlier, (time.monotonic(), self.asked, text, private)][-3:]

    # ---- talking

    def talk(self):
        if self.by_turns():                                 # one press opens a turn, the next one ends it
            self.end_turn() if self.mic_open() else self.take_turn()
        elif self.ears is not None:                         # in a conversation this only quietens him
            self.hush()
        elif self.phase == "listening":
            self.finish()
        elif self.phase == "idle":
            self.begin()

    def dictate(self):
        if self.phase == "listening" and self.into_field:
            self.finish()
        elif self.phase == "idle" and self.ears is None:
            self.begin(into_field=True)

    def hold(self, into_field=False):
        """The push to talk key went down. True when he is listening."""
        self.wake()
        if self.by_turns():
            self.take_turn()
            return True
        if self.ears is None and self.phase == "idle":
            self.begin(into_field)
            return self.phase == "listening"
        return False

    def let_go(self, said=True):
        """The key came up. `said` is False when it was only tapped, or was part of a shortcut."""
        if not said:
            self.tip_until = time.monotonic() + 4
        if self.by_turns():
            self.end_turn(said)
        elif self.phase == "listening" and said:
            self.finish()
        elif self.phase == "listening":
            recorder, self.recorder = self.recorder, None
            recorder.discard()
            self.phase, self.into_field = "idle", False
            self.duck()
            self.show_state()

    def take_turn(self):
        """The person has the floor: he stops talking, and the radio gives way at once."""
        self.stirred = time.monotonic()
        if self.talking():
            self.hush()
            self.cut = True
            self.pass_through(him.STOPPED, .3)
        self.ears.begin()
        self.duck()
        self.show_state()

    def end_turn(self, said=True):
        self.stirred = time.monotonic()
        self.ears.end(said)
        self.duck()
        self.show_state()

    def hush(self):
        if self.voice is not None:
            self.voice.hush()

    def ready_to_hear(self):
        if dictate.engine() is None:
            self.offer_setup(SPEECH, "I cannot turn speech into words yet. That needs setting up once.")
            return False
        return True

    def begin(self, into_field=False):
        self.hush()                                         # or it would hear itself
        self.stirred = time.monotonic()
        if not self.ready_to_hear():
            return
        self.recorder = dictate.Recorder()
        try:
            self.recorder.start()
        except dictate.DictateError as exc:
            self.recorder = None
            self.trouble(str(exc))
            return
        self.phase, self.since, self.into_field = "listening", time.monotonic(), into_field
        self.duck()
        self.show_state()

    def finish(self):
        self.phase = "hearing"
        self.duck()
        self.pass_through(him.HEARD, .5)
        recorder, self.recorder, turn, into_field = self.recorder, None, self.turn, self.into_field

        def work():
            try:
                heard = ("heard", turn, recorder.text(), into_field)
            except dictate.DictateError as exc:
                heard = ("failed", turn, str(exc))
            except Exception as exc:                        # it must not stay stuck on Thinking
                heard = ("failed", turn, f"That did not work: {type(exc).__name__}")
            self.found.put(heard)
        threading.Thread(target=work, name="squelch-hearing", daemon=True).start()
        self.show_state()

    def put_in_field(self, text):
        self.phase, self.into_field = "idle", False
        self.show_state()
        before = self.field.text().rstrip()
        self.field.setText(f"{before} {text}".strip())
        self.field.setFocus()

    def trouble(self, text):
        self.answer(text)
        self.pass_through(him.ERROR, 3)

    # ---- a conversation: the microphone stays open and he waits for a gap, or opens for each turn (push_to_talk.py)

    def converse(self):
        if self.ears is not None:
            self.end_conversation()
            return
        if self.phase != "idle" or not self.ready_to_hear():
            return
        self.hush()
        free = push_to_talk.saved_mode(self.win.settings) == push_to_talk.FREE
        listener = ears.Ears(self.sounding, playing=self.playing) if free else ears.ByTurns()
        try:
            listener.start()
        except dictate.DictateError as exc:
            self.trouble(str(exc))
            return
        self.ears, self.stirred, self.cut, self.later = listener, time.monotonic(), False, ""
        self.show_state()

    # ---- a question answered by voice

    @staticmethod
    def yes_no(bare):
        """True or False, or None when it is neither."""
        return False if NO.search(bare) else True if YES.fullmatch(bare) else None

    @staticmethod
    def once_always_no(bare):
        """"once", "always" or "no", or None. A plain yes is only for this once."""
        if NO.search(bare):
            return "no"
        return "always" if ALWAYS.fullmatch(bare) else "once" if ONCE.fullmatch(bare) or YES.fullmatch(bare) else None

    def ask_aloud(self, question, then, reader=None, again="Was that a yes or a no?"):
        """Ask for a yes or a no, or for what `reader` makes of the words. `then` gets the answer, or None when there was no
        clear one."""
        self.answered(None)
        self.add(NAME, question)
        self.pending = [then, time.monotonic() + WAIT_S, False, reader or self.yes_no, again]
        self.say_all(question)
        self.show_state()

    def say_all(self, text):
        """Every word of it, as a warning must not be cut short."""
        if speaks(self.win.settings) and self.isVisible():
            if self.voice is None:
                self.speak("")
            self.voice.say(text)

    def answered(self, answer):
        pending, self.pending = self.pending, None
        if pending is not None:
            pending[0](answer)

    def take_words(self, bare):
        """What was said while a question waits."""
        _then, _until, twice, reader, again = self.pending
        answer = reader(bare)
        if answer is not None or twice:
            return self.answered(answer)
        self.pending[1:3] = [time.monotonic() + WAIT_S, True]
        self.say_all(again)

    def radio_wanted(self):
        """The level for this moment: lowest for a yes or no, then a person, then his own voice, then the time between."""
        if self.ears is not None and self.pending is not None:
            part = YES_OR_NO
        elif self.phase == "listening" or self.ears is not None and self.ears.speaking():
            part = TALKED_OVER
        elif self.talking():
            part = HIS_TURN
        elif self.ears is not None:
            part = IN_CHAT
        else:
            return 1.0
        return min(1.0, part * RADIO_LEVELS[saved_radio(self.win.settings)])

    def duck(self, over=False):
        """The kit's own sound gives way at once, and comes back after a short hold, so it does not pump between words.
        With `over` everything is finished and it comes back straight away."""
        want, now = 1.0 if over else self.radio_wanted(), time.monotonic()
        if want <= self.radio_part:
            self.lowered = now
        if want <= self.radio_part or over or now - self.lowered >= HOLD_S:
            self.radio_part = want
        from . import squelch_control
        change, sounding = (getattr(squelch_control, name, None) for name in ("duck", "sounding"))
        if change is not None:
            change(self.win, self.radio_part)
        self.kit_level = sounding(self.win) if sounding is not None else 0.0

    def end_conversation(self, why=""):
        self.answered(None)
        listener, self.ears = self.ears, None
        self.duck(over=True)
        self.chat_turn += 1                                 # anything still being read is dropped
        self.reading, self.later, self.cut = 0, "", False
        if listener is not None:
            threading.Thread(target=listener.close, name="squelch-ears-close", daemon=True).start()
        if why:
            self.add(NAME, why)
        if self.isVisible():
            self.show_state()

    def listen(self):
        """What the open microphone has picked up since last time."""
        now = time.monotonic()
        if self.talking() or self.phase == "asking" or self.reading:
            self.stirred = now
        if self.pending is not None and (self.talking() or self.reading or self.ears is not None and self.ears.speaking()):
            self.pending[1] = max(self.pending[1], now + 8)
        elif self.pending is not None and now > self.pending[1]:
            self.answered(None)
        while self.ears is not None:
            try:
                kind, value = self.ears.heard.get_nowait()
            except queue.Empty:
                break
            self.stirred = now
            if kind == "start":
                if self.talking():
                    self.hush()
                    self.cut = True
                    self.pass_through(him.STOPPED, .6)
            elif kind == "said":
                self.read(value)
            else:
                self.end_conversation()
                self.trouble(value)
        if self.ears is not None and now - self.stirred > SILENCE_S:
            self.end_conversation(QUIET[self.by_turns()])
        if self.later and self.phase == "idle":
            text, self.later = self.later, ""
            self.submit(text, spoken=True)

    def read(self, samples):
        self.reading += 1
        self.pass_through(him.HEARD, .5)
        turn, cut, self.cut = self.chat_turn, self.cut, False

        def work():
            try:
                text = ears.words(samples)
            except Exception as exc:
                self.found.put(("deaf", turn, str(exc) if isinstance(exc, dictate.DictateError) else type(exc).__name__))
                return
            self.found.put(("spoken", turn, text, cut))
        threading.Thread(target=work, name="squelch-hearing", daemon=True).start()

    def spoken(self, text, cut):
        """Words said in a conversation, perhaps over the top of him."""
        self.reading = max(0, self.reading - 1)
        bare = re.sub(r"[^a-z' ]", "", text.lower()).strip()
        if not bare:
            return
        if self.pending is not None:
            self.add("You", text)
            self.take_words(bare)
            return
        if BYE.fullmatch(bare):
            self.halt()
            self.add("You", text)
            self.end_conversation()
            self.answer("Bye for now.")
        elif cut and ENOUGH.fullmatch(bare):
            self.add("You", text)                           # he has already stopped, which is all that was wanted
        elif self.phase == "asking" and self.job is None:
            self.later = f"{self.later} {text}".strip()     # a control is being worked, so this waits its turn
        elif self.phase == "asking":
            before = self.asked
            self.halt()
            if ENOUGH.fullmatch(bare) or squelch_words.parse_all(text, getattr(self.win, "names", ())):
                self.submit(text, spoken=True) if not ENOUGH.fullmatch(bare) else self.add("You", text)
            else:                                           # more about the same thing, so ask it all together
                self.hush()
                self.add("You", text)
                self.ask(f"{before.rstrip('.?! ')}. {text}")
        else:
            self.submit(text, spoken=True)

    # ---- asking

    def send(self):
        text = self.field.text().strip()
        if text and self.phase == "idle":
            self.field.clear()
            self.submit(text)

    def submit(self, text, spoken=False):
        self.hush()
        self.by_voice = spoken
        self.stirred = time.monotonic()
        self.add("You", text)
        self.asked, self.instead, self.next = text, "", []
        actions = squelch_words.parse_all(text, getattr(self.win, "names", ()))
        if not actions:
            self.ask(text)
            return
        self.next = actions[1:]
        self.perform(*actions[0])

    def perform(self, name, args, agent=""):
        self.phase, turn = "asking", self.turn
        self.show_state()
        control(self.win, name, args, lambda result: self.found.put(("done", turn, result, name, agent)))

    def ask(self, text, skip_local=False):
        """Ask the chosen assistant. Local AI may need a yes first, when what fits the question is switched off."""
        self.phase, self.asked, turn = "asking", text, self.turn
        source = "" if skip_local or self.instead else self.needs_yes(text)
        if not source:
            return self.put(text, skip_local)
        self.show_state()

        def chosen(yes):
            if turn == self.turn:                           # not stopped while the question was open
                self.put(text, skip_local, source if yes else "")
        from . import squelch_control
        self.choosing = True
        try:
            squelch_control.ask_to_read(self.win, source, chosen)
        finally:
            self.choosing = False

    def needs_yes(self, text):
        """The switched-off source to ask the person about before Local AI gets this question, or ''."""
        choice = saved_agent(self.win.settings)
        if choice not in (squelch_agent.AUTO, squelch_agent.LOCAL) or self.power_block():
            return ""
        from . import squelch_control
        source = getattr(squelch_control, "to_ask_about", lambda *_: "")(self.win, text)
        if source and choice == squelch_agent.AUTO and mcp_links.meant(text, mcp_links.active()):
            return ""                                       # it goes straight to Claude or Codex
        return source

    def put(self, text, skip_local=False, allowed=""):
        """Send the question off. `allowed` is a source the person has just let Local AI read."""
        turn = self.turn
        job = self.job = squelch_agent.Job()
        now = time.monotonic()
        recent = [row for row in self.earlier if now - row[0] < EARLIER_S]
        job.own = tuple((asked, said) for _when, asked, said, _private in recent)
        job.earlier = tuple((asked, said) for _when, asked, said, private in recent if not private)
        job.spoken = self.by_voice
        job.guidance = str(self.win.settings.get(GUIDANCE) or "")
        choice, told = saved_agent(self.win.settings), tuple(self.win.settings.get(TOLD) or ())
        block = self.power_block() if choice != squelch_agent.CLAUDE else ""
        tabs, session = tuple(getattr(self.win, "names", ())), self.session
        local, settings = choice in (squelch_agent.AUTO, squelch_agent.LOCAL) and not block and not skip_local, dict(self.win.settings)
        if local:
            job.readings = squelch_agent.readings(text, settings, self.win, also=allowed)

        def work():
            try:
                if local:
                    job.readings = squelch_agent.readings(text, settings, given=job.readings, also=allowed)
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
        if reply.setup:
            self.offer_setup(reply.setup, reply.text)
            return
        if reply.consent:
            company, name = squelch_agent.COMPANY[reply.consent], squelch_agent.NAMES[reply.consent]
            turn = self.turn
            yes = dialogs.confirm(
                self.win, f"I cannot answer that on the uConsole. To ask {name}, your words go over the internet to {company}.\n\n"
                f"{name} can also read what the kit's controls report, such as the battery, radios and stations. This is asked "
                f"once. You can choose Local AI at any time.", f"Send this to {company}?", yes="Send", no="Cancel")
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
        elif self.by_voice and reply.text.strip(" .\"'").upper() == squelch_agent.NOT_ME:
            self.phase = "idle"                             # the radio, or people talking to each other
            self.show_state()
        else:
            if reply.ok:
                self.remember(reply.text, reply.private)
            self.answer(reply.text, reply.agent)

    def offer_setup(self, what, why):
        """Say what is missing and offer to go to the place that puts it right."""
        turn = self.turn
        self.answer(why)
        self.pass_through(him.ERROR, 3)
        if what == squelch_agent.ANY:
            what = dialogs.menu(self.win, [(f"{name}\n{about}", key) for key, name, about in PLACES], "Choose an assistant to set up",
                                why, cancel="Not now")
        elif not dialogs.confirm(self.win, f"{why}\n\n{WHERE[what]}", f"Set up {SETUP_NAMES[what]}?", yes="Set it up", no="Not now"):
            what = None
        if what and turn == self.turn:
            go_to_setup(self.win, what)

    def did(self, result, name, agent):
        result = result if isinstance(result, dict) else {}
        if not result.get("ok") and not agent and name in SECOND_TRY and self.asked:
            self.instead = str(result.get("text") or "That did not work.")
            self.ask(self.asked)                            # perhaps a word was misheard, which an assistant can put right
            return
        if result.get("ok") and self.next and not agent:    # the second half of what was asked
            if result.get("card"):
                squelch_cards.show(self.win, result["card"])
            self.perform(*self.next.pop(0))
            return
        text = str(result.get("text") or ("Done." if result.get("ok") else "That did not work."))
        if name == "status" and re.search(r"batter|charge", self.asked, re.I) and "battery" in text:
            text = text.split(". ")[0].rstrip(".") + "."    # only what was asked about
        kept = toolbox.for_memory(name, text)
        if kept is not None:                                # the next question may go to an outside assistant
            self.remember(kept)
        self.answer(text, agent)
        if result.get("ok") and result.get("card"):
            squelch_cards.show(self.win, result["card"])
        if result.get("ok") and name == "open_tab":         # the tab is the answer, so get out of its way
            close(self.win)

    def choose(self, _index):
        """Keep the choice, and find out now rather than at the first question whether it is ready."""
        self.session = ""
        value, turn = self.picker.currentData(), self.turn
        save(self.win, AGENT, value)
        if value == squelch_agent.AUTO:
            return

        def work():
            if value == squelch_agent.LOCAL:
                why = "" if squelch_agent.local_model() else squelch_agent.NO_LOCAL
            else:
                why = {"missing": squelch_agent.MISSING, "signed-out": squelch_agent.NEEDS_SIGN_IN}.get(
                    squelch_agent.state(value), {}).get(value, "")
            if why:
                self.found.put(("unready", turn, why, value))
        threading.Thread(target=work, name="squelch-checking", daemon=True).start()

    def halt(self):
        """Give up on the question being asked, and on nothing else."""
        self.next = []
        self.turn += 1                                      # first, so that an open question does not carry on
        self.answered(None)
        if self.job is not None:
            self.job.stop()
            self.job = None
        self.phase = "idle"

    def stop(self):
        """Stop listening, asking and speaking. What is already playing on a radio carries on."""
        if self.recorder is not None:
            self.recorder.discard()
            self.recorder = None
        self.halt()
        self.into_field = False
        self.end_conversation()
        self.hush()
        self.duck(over=True)
        if self.isVisible():
            self.show_state()

    def shutdown(self):
        """The app is closing."""
        self.timer.stop()
        listener = self.ears
        self.stop()
        if listener is not None:
            listener.close()                                # wait for it, so nothing outlives the app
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
            if turn != (self.chat_turn if kind in ("spoken", "deaf") else self.turn):
                continue
            if kind == "heard":
                self.phase = "idle"
                if rest[0]:
                    self.put_in_field(value)
                else:
                    self.submit(value, spoken=True)
            elif kind == "failed":
                self.trouble(value)
            elif kind == "spoken":
                self.spoken(value, *rest)
            elif kind == "deaf":
                self.end_conversation()
                self.trouble(value)
            elif kind == "unready":
                if self.phase == "idle" and self.picker.currentData() == rest[0]:
                    self.offer_setup(rest[0], value)
            elif kind == "reply":
                self.replied(value)
            else:
                self.did(value, *rest)
        self.listen()
        self.duck()
        now = time.monotonic()
        if self.phase == "listening" and (not self.recorder.alive() or now - self.since >= dictate.LONGEST):
            self.finish()
        if self.job is not None and self.job.agent == squelch_agent.LOCAL and now - self.checked > 1:
            self.checked = now
            why = self.power_block()
            if why:
                self.halt()
                self.answer(why)
        if self.isVisible():
            if self.stage is self.head and self.head.isVisible() and now - self.moved > KEYS_STAY:
                self.head.sink_to = 1.0
            self.show_state()
            self.stay_on_top()

    # ---- the window around it

    def stay_on_top(self, force=False):
        """Over the page and the player drawer, under the cards and the glows. Notices and questions stay above."""
        kids = self.win.children()
        drawer = getattr(self.win, "nowplaying", None)
        if force or drawer in kids and drawer.isVisible() and kids.index(drawer) > kids.index(self):
            self.raise_()
            film = (getattr(self.win, "pages", None) or {}).get("Media")
            if getattr(film, "pip_active", lambda: False)():
                film.pip_raise()
            squelch_cards.deck(self.win).settle()

    def film_room(self):
        """Where a film plays while he listens: over him, clear of the cards, the words and the keys."""
        top, bottom = 92, self.height() - (170 if self.height() >= 600 else 98)
        high = max(120, bottom - top)
        wide = min(self.width() - 2 * MARGIN, high * 16 // 9)
        return QRect((self.width() - wide) // 2, top, wide, high)

    def controls(self):
        found = [self.chat_key, self.talk_key, self.stop_key, self.picker, self.voice_key, self.face_key, self.close_key, self.scroll,
                 self.field, self.mic_key, self.send_key, *self.big_keys(), *self.loud.keys()]
        found += [c.stop_key for c in squelch_cards.deck(self.win).cards if c.stop_key is not None]
        return [w for w in found if w.isVisible() and w.isEnabled()]

    def mark(self, *_):
        if sip.isdeleted(self) or not self.isVisible():
            return
        focus = QApplication.focusWidget()
        if focus is None or not self.isAncestorOf(focus) or self.faded() and self.head.isAncestorOf(focus):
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
        goal = focusnav.dialog_target(focus, list(rects.items()), way) if focus in rects else self.home()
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
        """The uConsole's own buttons: A presses, B closes, X talks. The first press only brings faded keys back."""
        faded = self.faded()
        self.wake()
        if faded and action in ("up", "down", "left", "right", "a"):
            return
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
        faded = self.faded()
        if event.type() == QEvent.Type.KeyPress:
            self.wake()
        if focus is None or not (self.isAncestorOf(focus) or focus in self.controls()):
            focus = self.home()
            focus.setFocus()
        elif obj is not focus:
            return True                                     # what the control left over must not reach the page below
        key = event.key()
        way = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right"}.get(key)
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_Back):
            close(self.win)
        elif key == Qt.Key.Key_F7:
            if not event.isAutoRepeat():
                self.talk()
        elif faded and (way or key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            pass                                            # the first press only brings his keys back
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
            if self.stage.isVisible():
                self.fill(False)
            self.field.setFocus()                           # typing anywhere starts a message
            self.field.insert(event.text())
        return True

    def eventFilter(self, obj, event):
        if obj is self.win and event.type() == QEvent.Type.Resize:
            self.setGeometry(self.win.rect())
        elif obj is not self.win and event.type() in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.Enter, QEvent.Type.Wheel):
            self.wake()                                     # the trackball moved over his face or its keys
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
    view.stirred = time.monotonic()
    view.fill(bool(win.settings.get(FULL)))
    view.refit()
    if saved_agent(win.settings) in (squelch_agent.AUTO, squelch_agent.LOCAL) and not view.power_block():
        threading.Thread(target=squelch_agent.warm_local, args=(str(win.settings.get(GUIDANCE) or ""),), name="squelch-warming", daemon=True).start()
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
