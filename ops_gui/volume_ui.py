"""The volume control: a mute key, a strip of blocks to drag and the percentage, all on the uConsole's own volume."""
from PyQt6.QtCore import QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QAbstractSlider, QGridLayout, QHBoxLayout, QLabel, QWidget

from . import ace_controls, pixelicon, style, volume

SPEAKER = ("....#......", "...##...#..", "..###.#..#.", "#####..#.#.", "#####..#.#.", "#####..#.#.", "#####..#.#.", "..###.#..#.",
           "...##...#..", "....#......")
SILENT = ("....#......", "...##......", "..###......", "#####.#...#", "#####..#.#.", "#####...#..", "#####..#.#.", "..###.#...#",
          "...##......", "....#......")
MINUS = ("........", "........", "........", "########", "########", "........", "........", "........")
PLUS = ("...##...", "...##...", "...##...", "########", "########", "...##...", "...##...", "...##...")


def icon(rows, scale=2):
    t = style.TOKENS[style.theme()]
    return pixelicon.bitmap_icon(rows, QColor(t["text"]), scale, QColor(t["muted"]))


def picture_key(width, height, name, press):
    """A small key with a pixel picture on it. Its owner sets the picture, in the colours of the moment."""
    key = ace_controls.DepthButton()
    key.setObjectName("row")
    key.setProperty("aceCompact", True)
    key.setStyleSheet("padding: 0px; min-width: 0px; min-height: 0px;")
    key.setFixedSize(width, height)
    key.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    key.setAccessibleName(name)
    key.setToolTip(name)
    key.clicked.connect(lambda _=False: press())
    return key


class Strip(QAbstractSlider):
    """Twenty blocks, one for each five percent. `knob` adds a chunky key to take hold of."""

    def __init__(self, sound, knob=False, height=30):
        super().__init__()
        self.sound, self.knob = sound, knob
        self.most = getattr(sound, "most", 100)
        self.setRange(0, self.most)
        self.setSingleStep(volume.STEP)
        self.setPageStep(2 * volume.STEP)
        self.setOrientation(Qt.Orientation.Horizontal)
        self.setFixedHeight(height)
        self.setMinimumWidth(80)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Volume")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.valueChanged.connect(self.moved)

    def moved(self, value):
        if self.sound.ready and value != self.sound.level:
            self.sound.set(value)

    def follow(self):
        self.blockSignals(True)
        self.setValue(self.sound.level or 0)
        self.blockSignals(False)
        self.setEnabled(self.sound.ready)
        self.update()

    def side(self):
        return 9 if self.knob else 0

    def take(self, x):
        room = max(1, self.width() - 2 * self.side() - 1)
        self.setValue(volume.STEP * round(max(0, min(1, (x - self.side()) / room)) * self.most / volume.STEP))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.take(event.position().x())

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.take(event.position().x())

    def mouseReleaseEvent(self, _event):
        self.setSliderDown(False)

    def wheelEvent(self, event):
        way = event.angleDelta().y()
        if way:
            self.sound.step(1 if way > 0 else -1)
        event.accept()

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Minus):
            self.sound.step(-1)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.sound.step(1)
        elif key == Qt.Key.Key_M:
            self.sound.mute()
        else:
            event.ignore()                                  # up and down leave it

    def paintEvent(self, _event):
        t = style.TOKENS[style.theme()]
        p = QPainter(self)
        side, high = self.side(), 12 if self.knob else self.height()
        box = QRect(side, (self.height() - high) // 2, self.width() - 2 * side, high)
        p.fillRect(box, QColor(t["border"]))
        p.fillRect(box.adjusted(2, 2, -2, -2), QColor(t["field"]))
        inside, level = box.adjusted(3, 3, -3, -3), self.value()
        live = self.sound.ready and not self.sound.muted
        many = 20 if inside.width() >= 60 else 10           # a narrow strip gets fewer, wider blocks
        for i in range(many):
            left, right = (inside.left() + round(inside.width() * n / many) for n in (i, i + 1))
            if level > i * self.most / many:
                p.fillRect(left, inside.top(), right - left - 1, inside.height(), QColor(t["accent" if live else "muted"]))
        if self.knob:
            x = side + round((box.width() - 1) * level / self.most)
            grip = QRect(x - 9, (self.height() - 26) // 2, 18, 26)
            held = self.hasFocus() or self.underMouse()
            p.fillRect(grip, QColor(t["accent" if held else "muted"]))
            p.fillRect(grip.adjusted(2, 2, -2, -2), QColor(t["btn"]))
            for at in (-3, 1):                              # two lines to grip
                p.fillRect(x + at, grip.top() + 7, 2, 12, QColor(t["text" if self.isEnabled() else "muted"]))
        elif self.hasFocus():
            p.fillRect(box.left(), box.bottom() - 1, box.width(), 2, QColor(t["text"]))
        p.end()


class VolumeBar(QWidget):
    """Mute, the strip and the percentage, with - and + when `keys`. `knob` is for the larger one in the Media tab, and
    `stacked` puts the strip under the keys for a corner."""
    PICTURES = SPEAKER, SILENT
    WHAT = "Volume"
    TIPS = ("Mute everything the uConsole plays", "Turn the sound back on", "The uConsole's volume", "No sound output was found")
    NAMES = ("Mute", "Unmute", "Quieter", "Louder")

    def __init__(self, sound=None, keys=True, knob=False, stacked=False, key=(30, 28)):
        super().__init__()
        self.sound = sound or volume.system()
        self.mute_key = picture_key(*key, self.NAMES[0], self.sound.mute)
        self.less = picture_key(*key, self.NAMES[2], lambda: self.sound.step(-1))
        self.more = picture_key(*key, self.NAMES[3], lambda: self.sound.step(1))
        self.strip = Strip(self.sound, knob, 34 if knob else 11 if stacked else 18)
        self.strip.setAccessibleName(self.WHAT)
        self.share = QLabel("")
        self.share.setFont(style.pixel_font(16))
        self.share.setStyleSheet('font-family: "Spleen 8x16"; font-size: 16px; background: transparent;')
        self.share.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.share.setFixedWidth(64 if not stacked else 42)
        self.stacked = stacked
        if stacked:
            grid = QGridLayout(self)
            grid.setContentsMargins(5, 4, 5, 5)
            grid.setSpacing(3)
            for column, part in enumerate((self.mute_key, self.less, self.share, self.more)):
                grid.addWidget(part, 0, column)
            grid.addWidget(self.strip, 1, 0, 1, 4)
        else:
            row = QHBoxLayout(self)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            for part in (self.mute_key, *((self.less,) if keys else ()), self.strip, *((self.more,) if keys else ()), self.share):
                row.addWidget(part, int(part is self.strip))
        if not keys:
            self.less.setParent(self)
            self.more.setParent(self)
            self.less.hide()
            self.more.hide()
        self.dressed = None
        self.timer = QTimer(self)                           # another program or the keyboard's own keys may change it
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.sound.refresh)
        self.sound.changed.connect(self.follow)
        self.follow()

    def keys(self):
        return [key for key in (self.mute_key, self.less, self.more) if not key.isHidden()]

    def showEvent(self, event):
        super().showEvent(event)
        self.sound.refresh()
        self.timer.start()
        self.follow()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def follow(self):
        """Show the level as it is now."""
        sound, t = self.sound, style.TOKENS[style.theme()]
        look = (sound.muted or not sound.ready, t["text"], t["muted"])
        if look != self.dressed:
            self.dressed = look
            for key, rows in ((self.mute_key, self.PICTURES[bool(look[0])]), (self.less, MINUS), (self.more, PLUS)):
                scale = 2 if key.height() >= 34 and key is self.mute_key else 1
                key.setIcon(icon(rows, scale))
                key.setIconSize(QSize(len(rows[0]) * scale, len(rows) * scale))
        for key in (self.mute_key, self.less, self.more):
            key.setEnabled(sound.ready)
        self.mute_key.setAccessibleName(self.NAMES[bool(sound.muted)])
        self.mute_key.setToolTip(self.TIPS[bool(sound.muted)])
        words = sound.words()
        self.share.setText({"No sound": "None", "Muted": "Mute"}.get(words, words) if self.stacked else words)
        self.setAccessibleName(f"{self.WHAT}, {words.lower()}")
        self.strip.setToolTip(self.TIPS[2 if sound.ready else 3])
        self.strip.follow()

    def changeEvent(self, event):
        super().changeEvent(event)
        if hasattr(self, "strip") and event.type() == event.Type.StyleChange:
            QTimer.singleShot(0, self.follow)

    def paintEvent(self, _event):
        if self.stacked:
            t, p = style.TOKENS[style.theme()], QPainter(self)
            p.fillRect(self.rect(), QColor(t["border"]))
            p.fillRect(self.rect().adjusted(2, 2, -2, -2), QColor(t["panel"]))
            p.end()
