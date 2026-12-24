"""Settings > Audio: what plays, what listens, how the microphone is used by the whole app, and the app's own sounds.

The microphone is open here only while this page is in front, to move the level blocks. Nothing it hears is written down:
the test keeps three seconds in memory, plays them back and drops them."""
import time

from PyQt6 import sip
from PyQt6.QtCore import QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QApplication, QComboBox, QWidget

from ops_agent import sound_devices as sound
from ops_agent.sound_devices import INPUT, OUTPUT

from . import audio_devices, dictate_panel, push_to_talk, settings_sections, style, usb_kind, volume, volume_ui

TEST_S = 3
PEAK_S = 1.5                                                # how long the highest block stays lit
RETRY_S = 5                                                 # before a microphone that would not open is tried again
NO_SERVER = "No sound server. Nothing here can be changed until PipeWire or PulseAudio is running."
KEPT = "The meter only looks at how loud it is. The test is kept in memory for the few seconds it takes, then dropped. Nothing is saved."
SPEAK = "Speak as you usually would. Aim for the blocks to reach two thirds of the way."
LOUD_GAIN = "Above 100 percent the sound is stretched, so hiss grows with your voice. Go there only if you are too quiet."
MIC = usb_kind.ICONS["microphone"]
KEY = (42, 32)


class GainBar(volume_ui.VolumeBar):
    """The volume control again, working the microphone's gain."""
    PICTURES = MIC, MIC
    WHAT = "Input gain"
    TIPS = ("Stop the microphone hearing anything, in every program", "Turn the microphone back on", "How loud the microphone is taken",
            "No microphone was found")
    NAMES = ("Mute the microphone", "Unmute the microphone", "Less gain", "More gain")


class Level(QWidget):
    """How loud the microphone is now, as blocks, with the highest one held for a moment."""
    BLOCKS = 30

    def __init__(self):
        super().__init__()
        self.now, self.peak, self.peak_at = 0.0, 0.0, 0.0
        self.setFixedHeight(22)
        self.setMinimumWidth(120)
        self.setAccessibleName("Microphone level")

    def show_level(self, level):
        now, before = time.monotonic(), (round(self.now * self.BLOCKS), round(self.peak * self.BLOCKS))
        self.now = level
        if level >= self.peak or now - self.peak_at > PEAK_S:
            self.peak, self.peak_at = level, now
        if before != (round(self.now * self.BLOCKS), round(self.peak * self.BLOCKS)):
            self.update()

    def paintEvent(self, _event):
        t, p = style.TOKENS[style.theme()], QPainter(self)
        p.fillRect(self.rect(), QColor(t["border"]))
        box = self.rect().adjusted(2, 2, -2, -2)
        p.fillRect(box, QColor(t["field"]))
        inside, lit, top = box.adjusted(1, 1, -1, -1), round(self.now * self.BLOCKS), round(self.peak * self.BLOCKS)
        for i in range(self.BLOCKS):
            left, right = (inside.left() + round(inside.width() * n / self.BLOCKS) for n in (i, i + 1))
            if i < lit or i == top - 1:
                p.fillRect(left, inside.top(), max(1, right - left - 1), inside.height(), QColor(t["accent" if i < lit else "text"]))
        p.end()


class MicTest(QWidget):
    """Runs the meter while it can be seen, and the test. It has no look of its own: the page puts its parts in the card."""

    def __init__(self, win, devices, level, words, key, probe=sound.Probe, player=sound.Player):
        super().__init__()
        self.win, self.devices, self.level, self.words, self.key = win, devices, level, words, key
        self.make_probe, self.make_player = probe, player
        self.probe, self.player, self.phase, self.device = None, None, "", ""
        self.failed_at = None
        self.setFixedHeight(1)
        key.clicked.connect(self.press)
        self.timer = QTimer(self)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.tick)
        QApplication.instance().aboutToQuit.connect(self.stop)

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        self.stop()
        super().hideEvent(event)

    def stop(self):
        """Let the microphone go, and forget anything kept from it."""
        for part in (self.probe, self.player):
            if part is not None:
                part.close() if part is self.probe else part.stop()
        self.probe, self.player, self.phase = None, None, ""
        if not sip.isdeleted(self.level):
            self.level.show_level(0.0)

    def why_not(self):
        """Why the microphone is not opened now, or ''."""
        device = self.devices.current(INPUT)
        if not self.devices.ready:
            return "" if self.devices.found is None else NO_SERVER
        if device is None:
            return "No microphone was found. Plug one in, or connect a headset."
        if self.win.squelch_open() is not None or dictate_panel.listening(self.win):
            return "The microphone is in use for talking, so the meter is resting."
        if device.muted:
            return "The microphone is muted."
        if self.failed_at is not None and time.monotonic() - self.failed_at < RETRY_S:
            return "The microphone could not be opened. " + ("" if sound.shutil.which("parecord") else sound.TOOLS_MISSING)
        return ""

    def tick(self):
        if self.phase == "playing":
            if self.player.done.is_set():
                failed, self.player, self.phase = self.player.failed, None, ""
                self.words.setText("The test could not be played. Check the output." if failed else SPEAK)
            return
        why, device = self.why_not(), self.devices.current(INPUT)
        name = device.name if device is not None else ""
        if self.probe is not None and (why or name != self.device or self.probe.failed or not self.in_front()):
            self.failed_at = time.monotonic() if self.probe.failed else None
            self.stop()
        elif self.probe is None and not why and name and self.in_front():
            self.probe, self.device = self.make_probe(), name
            self.probe.start()
        live = self.probe is not None
        self.key.setEnabled(live and not self.phase)
        self.level.show_level(sound.meter(self.probe.level) if live else 0.0)
        if self.phase == "recording" and self.probe.full():
            clip = self.probe.take()
            self.stop()                                     # or it would hear itself played back
            self.player, self.phase = self.make_player(clip), "playing"
            self.player.start()
            self.key.setEnabled(False)
            self.words.setText("That is how you sound. Playing it back...")
        elif not self.phase:
            if self.words.text() != (why or SPEAK):
                self.words.setText(why or SPEAK)

    def in_front(self):
        """Never open while another program has the screen."""
        return QApplication.activeWindow() is not None and not self.win.saver_showing()

    def press(self):
        if self.probe is not None and not self.phase:
            self.phase = "recording"
            self.probe.keep(TEST_S)
            self.key.setEnabled(False)
            self.words.setText(f"Say something. Listening for {TEST_S} seconds...")


def roomy(bar):
    """Keep the keys their full size in a row that would rather give the room to the strip."""
    for key in bar.keys():
        key.setStyleSheet(f"padding: 0px; min-width: {KEY[0]}px; max-width: {KEY[0]}px; min-height: {KEY[1]}px; max-height: {KEY[1]}px;")
    return bar


def chooser(wide=28):
    box = QComboBox()
    box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    box.setMinimumContentsLength(wide)
    box.setMaximumWidth(370)
    return box


def fill(box, rows, chosen, empty):
    """Put (value, words) in the box, if they are different, without telling anybody it changed."""
    rows = rows or [("", empty)]
    if [(box.itemData(i), box.itemText(i)) for i in range(box.count())] != rows:
        if box.view().isVisible():
            return                                          # never while the person is reading the list
        with QSignalBlocker(box):
            box.clear()
            for value, words in rows:
                box.addItem(words, value)
    with QSignalBlocker(box):
        box.setCurrentIndex(max(0, box.findData(chosen)))


def build(win, page, columns, card, onoff, setting, label, button):
    """The Audio Settings page. Returns (scroll, refresh)."""
    devices, keeper = audio_devices.shared(), audio_devices.keeper(win)
    scroll, lay = page()
    left, right = columns(lay)
    boxes, playing = {}, []

    v = card("Output", left)
    server = label(NO_SERVER)
    server.hide()
    v.addWidget(server)
    boxes[OUTPUT] = chooser()
    setting(v, "Output device", "Where everything plays. If you change this or the microphone in the desktop's settings, that choice is used.", boxes[OUTPUT])
    v.addWidget(label("Volume"))
    loud = roomy(volume_ui.VolumeBar(key=KEY))
    v.addWidget(loud)
    test = button("Test sound")
    setting(v, "Test the output", "Two short notes through the device above.", test)

    v = card("Input", left)
    boxes[INPUT] = chooser()
    setting(v, "Microphone", "Squelch, dictation and other programs all use this one.", boxes[INPUT])
    v.addWidget(label("Input gain"))
    gain = audio_devices.InputGain(devices)
    gain_bar = roomy(GainBar(gain, key=KEY))
    v.addWidget(gain_bar)
    warning = label(LOUD_GAIN, True)
    v.addWidget(warning)
    level = Level()
    v.addWidget(level)
    said = label(SPEAK)
    v.addWidget(said)
    record = button(f"Record {TEST_S} seconds")
    setting(v, "Hear yourself", KEPT, record)
    mic = MicTest(win, devices, level, said, record)
    mic.gain = gain                                         # kept for as long as the page
    v.addWidget(mic)

    v = card("Talking", right)
    mode = chooser(20)
    for value, name in push_to_talk.MODES:
        mode.addItem(name, value)
    setting(v, "How the microphone listens", "For Squelch and for dictation, everywhere in the app.", mode)
    key = chooser(18)
    for value, name in push_to_talk.KEYS:
        key.addItem(name, value)
    setting(v, "Key to hold", push_to_talk.WHAT_KEYS, key)
    meaning = label("")
    v.addWidget(meaning)
    v.addWidget(label("How loud a radio stays under a conversation is in Settings > Accessibility > Squelch.", True))
    refresh_sounds = settings_sections.add_sounds(win, card("Sounds", right), onoff, setting)
    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)

    def pick(kind):
        name = boxes[kind].currentData()
        if name and not keeper.choose(kind, name):
            win.say("That device has gone.")
        show_devices()

    def play():
        for old in playing:
            old.stop()
        playing[:] = [sound.Player(sound.chime(), 48000)]
        playing[0].start()

    def show_devices():
        ready = devices.ready
        server.setVisible(devices.found is not None and not ready)
        for kind, empty in ((OUTPUT, "No output found"), (INPUT, "No microphone found")):
            here, now = devices.of(kind), devices.current(kind)
            fill(boxes[kind], [(d.name, ("In use: " if d.default else "") + d.label) for d in here], now.name if now else None, empty)
            boxes[kind].setEnabled(bool(here))
        test.setEnabled(bool(devices.of(OUTPUT)))
        warning.setVisible(gain.ready and gain.level > 100)

    def show_mode():
        chosen = push_to_talk.saved_mode(win.settings)
        for box, value in ((mode, chosen), (key, push_to_talk.saved_key(win.settings))):
            with QSignalBlocker(box):
                box.setCurrentIndex(box.findData(value))
        key.setEnabled(chosen == push_to_talk.HOLD)
        said_now = push_to_talk.explain(win.settings)
        if meaning.text() != said_now:                      # the same words again would lay the page out again
            meaning.setText(said_now)

    def refresh():
        refresh_sounds()
        show_mode()
        show_devices()

    for kind, box in boxes.items():
        box.activated.connect(lambda _index, kind=kind: pick(kind))
    for box, name in ((mode, push_to_talk.MODE), (key, push_to_talk.KEY)):
        box.currentIndexChanged.connect(lambda _index, box=box, name=name: (push_to_talk.choose(win, name, box.currentData()), show_mode()))
    test.clicked.connect(lambda _=False: play())
    watch = Watch(scroll, devices)
    watch.show_devices = show_devices
    devices.changed.connect(watch.follow)
    refresh()
    return scroll, refresh


class Watch(QWidget):
    """Reads the devices when the page comes up, and now and then while it shows."""

    def __init__(self, scroll, devices):
        super().__init__(scroll.widget())
        self.devices = devices
        self.setFixedSize(1, 1)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.show_devices = lambda: None
        self.timer = QTimer(self)
        self.timer.setInterval(audio_devices.EVERY_MS)
        self.timer.timeout.connect(devices.refresh)

    def follow(self):
        self.show_devices()

    def showEvent(self, event):
        super().showEvent(event)
        self.devices.refresh()
        volume.system().refresh(True)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)
