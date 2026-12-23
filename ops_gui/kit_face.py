"""The small pixel face that shows when the kit is talking or listening. Its mouth is a signal trace.

Drawn from a grid in the theme's own colours, so it follows every skin. It moves only while it has something to do, and
not at all with Reduce motion on."""
import math

COLS, ROWS = 20, 16
IDLE, TALKING, LISTENING, THINKING = "idle", "talking", "listening", "thinking"
WORDS = {IDLE: "Ready", TALKING: "Talking", LISTENING: "Listening", THINKING: "Thinking"}
EYES = (5, 13)                                              # the left column of each two-wide eye


def cells(mood, tick=0):
    """{(column, row): 'frame' | 'eye' | 'nose' | 'mouth'} for one frame of the face."""
    out = {}
    for x in range(2, COLS - 2):
        out[x, 1] = out[x, ROWS - 2] = "frame"
    for y in range(3, ROWS - 3):
        out[1, y] = out[COLS - 2, y] = "frame"
    for x, y in ((2, 2), (COLS - 3, 2), (2, ROWS - 3), (COLS - 3, ROWS - 3)):
        out[x, y] = "frame"
    out[COLS // 2, 0] = "frame"                            # its aerial
    shift = (0, 1, 0, -1)[tick // 3 % 4] if mood == THINKING else 0
    blink = mood != LISTENING and tick % 40 == 39
    for left in EYES:
        for x in (left, left + 1):
            for y in ((6,) if blink else (4, 5, 6, 7) if mood == LISTENING else (5, 6)):
                out[x + shift, y] = "eye"
    for x, y in ((9, 7), (10, 7), (8, 8), (9, 8), (10, 8)):
        out[x, y] = "nose"
    for x in range(5, COLS - 5):
        if mood == TALKING:
            tall = abs(math.sin(x * 1.3 + tick * 0.9) * math.sin(x * 0.5 + tick * 0.4))
            high = round(tall * 2)
            for y in range(max(10, 11 - high), 12 + high) if x % 2 else (11,):
                out[x, y] = "mouth"
        elif mood == LISTENING:
            if x % 2 == 0:
                out[x, 11] = "mouth"
        elif mood == THINKING:
            if (x + tick) % 4 == 0:
                out[x, 11] = "mouth"
        else:
            out[x, 11 if 6 < x < COLS - 7 else 10] = "mouth"
    return out


def build(parent, mood_of=None, size=80):
    """The face as a widget. `mood_of()` is asked for its mood a few times a second."""
    from PyQt6.QtCore import QTimer
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import QWidget
    from . import style

    class Face(QWidget):
        def __init__(self):
            super().__init__(parent)
            self.mood, self.tick = IDLE, 0
            self.setFixedSize(size, size * ROWS // COLS)
            self.setAccessibleName("Kit face: Ready")
            self.timer = QTimer(self)
            self.timer.setInterval(120)
            self.timer.timeout.connect(self.step)

        def showEvent(self, event):
            self.timer.start()
            super().showEvent(event)

        def hideEvent(self, event):
            self.timer.stop()
            super().hideEvent(event)

        def still(self):
            win = self.window()
            return bool((getattr(win, "settings", None) or {}).get("reduce_motion"))

        def step(self):
            mood = mood_of() if mood_of is not None else self.mood
            if mood != self.mood:
                self.mood, self.tick = mood, 0
                self.setAccessibleName("Kit face: " + WORDS[mood])
            elif self.still():
                return
            else:
                self.tick += 1
            self.update()

        def paintEvent(self, _event):
            colours = style.TOKENS[style.theme()]
            inks = {"frame": QColor(style.MUTED[style.theme()]), "eye": QColor(colours["text"]), "mouth": QColor(colours["accent"]), "nose": QColor(colours["accent2"])}
            step = max(1, min(self.width() // COLS, self.height() // ROWS))
            left, top = (self.width() - step * COLS) // 2, (self.height() - step * ROWS) // 2
            painter = QPainter(self)
            for (x, y), part in cells(self.mood, self.tick).items():
                painter.fillRect(left + x * step, top + y * step, step, step, inks[part])
            painter.end()

    return Face()
