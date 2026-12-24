"""The What works on my kit page, and the plain sheet it is drawn on: a title, lines to walk down, and keys along the bottom.

The looking is done in kit_works, away from the window's thread. Opening this switches nothing on."""
import subprocess
import threading

from . import kit_works

CHECKING = "Checking... Nothing is switched on to look."
COLOURS = {kit_works.READY: "toast_good", kit_works.BENCH: "toast_info", kit_works.SETUP: "toast_warn",
           kit_works.PART: "muted", kit_works.UNKNOWN: "muted"}
WIDE, HIGH, TAG_W = 1000, 660, 126


def make_sheet():
    """The class, made once Qt is wanted."""
    from PyQt6.QtCore import QEvent, Qt, pyqtSignal
    from PyQt6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

    from . import dialogs, style

    class Sheet(QDialog):
        """Up and down walk the lines and then the keys, and each line scrolls into sight. Left and right change key."""
        found = pyqtSignal(object)

        def __init__(self, win, title, keys, wide=WIDE, high=HIGH):
            super().__init__(win)
            self.win, self.stops, self.keys, self.lines = win, [], [], []
            self.t = style.TOKENS[style.theme()]
            self.setWindowTitle(title)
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
            head = QLabel(title)
            head.setObjectName("title")
            lay.addWidget(head)
            self.said = self.words("", True)
            lay.addWidget(self.said)
            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            lay.addWidget(self.scroll, 1)
            self.fresh()
            row = QHBoxLayout()
            row.setProperty("aceCassette", False)
            row.setSpacing(12)
            row.addStretch(1)
            for name, pressed in keys:
                key = QPushButton(name)
                key.setAutoDefault(False)
                key.setMinimumWidth(130)
                key.clicked.connect(pressed or self.accept)
                key.installEventFilter(self)
                row.addWidget(key)
                self.keys.append(key)
            lay.addLayout(row)
            self.setFixedSize(min(wide, max(320, win.width() - 40)), min(high, max(240, win.height() - 24)))
            self.keys[-1].setFocus()

        def say(self, text):
            self.said.setText(text)
            self.said.setVisible(bool(text))

        def words(self, text, muted=False):
            said = QLabel(text)
            said.setTextFormat(Qt.TextFormat.PlainText)
            said.setWordWrap(True)
            said.setStyleSheet(f"font-size: {11 if muted else 13}pt; color: {self.t['muted' if muted else 'text']};")
            return said

        def fresh(self):
            """An empty list."""
            inner = QWidget()
            self.list = QVBoxLayout(inner)
            self.list.setContentsMargins(0, 0, 10, 0)
            self.list.setSpacing(4)
            self.scroll.setWidget(inner)
            self.stops, self.lines = [], []

        def group(self, name):
            tag = QLabel(name.upper())
            tag.setObjectName("tag")
            self.list.addSpacing(8)
            self.list.addWidget(tag, 0, Qt.AlignmentFlag.AlignLeft)

        def line(self, title, about="", tag=None, action=None):
            """One line. `tag` is (words, colour name) shown on its left, `action` is (key's words, what it does)."""
            box = QFrame()
            box.setObjectName("sheetLine")
            across = QHBoxLayout(box)
            across.setContentsMargins(8, 4, 8, 4)
            across.setSpacing(12)
            if tag:
                mark = QLabel(tag[0])
                mark.setFont(style.pixel_font(16))
                mark.setStyleSheet(f"color: {self.t[tag[1]]};")
                mark.setFixedWidth(TAG_W)
                across.addWidget(mark)
            left = QVBoxLayout()
            left.setSpacing(1)
            left.addWidget(self.words(title))
            if about:
                left.addWidget(self.words(about, True))
            across.addLayout(left, 1)
            box.setAccessibleName(". ".join(part for part in (title, tag[0] if tag else "", about) if part))
            stop = box
            if action:
                stop = QPushButton(action[0])
                stop.setAutoDefault(False)
                stop.setMinimumWidth(140)
                stop.setAccessibleName(f"{action[0]}: {title}")
                stop.setAccessibleDescription(about)
                stop.clicked.connect(lambda _checked=False, do=action[1]: do())
                across.addWidget(stop, 0, Qt.AlignmentFlag.AlignVCenter)
            stop.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            stop.installEventFilter(self)
            self.light(box, False)
            self.stops.append(stop)
            self.lines.append(box)
            self.list.addWidget(box)

        def filled(self):
            self.list.addStretch(1)
            style.crisp_fonts(self)

        def light(self, box, on):
            box.setStyleSheet(f"QFrame#sheetLine {{ background: transparent; border: 2px solid "
                              f"{self.t['accent'] if on else 'transparent'}; border-radius: 0px; }}")

        def walk(self, at, way):
            if way in ("left", "right"):
                if at in self.keys:
                    self.keys[max(0, min(len(self.keys) - 1, self.keys.index(at) + (1 if way == "right" else -1)))].setFocus()
                return
            ways = [*self.stops, self.keys[-1]]
            here = ways.index(at) if at in ways else len(ways) - 1
            there = max(0, min(len(ways) - 1, here + (1 if way == "down" else -1)))
            ways[there].setFocus(Qt.FocusReason.OtherFocusReason)

        def eventFilter(self, obj, event):
            kind = event.type()
            if kind in (QEvent.Type.FocusIn, QEvent.Type.FocusOut) and obj in self.stops:
                at = self.stops.index(obj)
                self.light(self.lines[at], kind == QEvent.Type.FocusIn)
                if kind == QEvent.Type.FocusIn:
                    if at == 0:
                        self.scroll.verticalScrollBar().setValue(0)   # the heading over the first line too
                    self.scroll.ensureWidgetVisible(self.lines[at], 0, 40)
            if kind != QEvent.Type.KeyPress or event.modifiers() not in (
                    Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
                return False
            way = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right"}.get(event.key())
            if way:
                self.walk(obj, way)
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not event.isAutoRepeat() and hasattr(obj, "click"):
                    obj.click()
                return True
            return False

    return Sheet


def show(win, sheet):
    """Put a sheet on the screen without stopping the app behind it. One at a time."""
    old = getattr(win, "sheet", None)
    if old is not None:
        old.reject()

    def gone(_result):
        if win.sheet is sheet:
            win.sheet = None
        sheet.deleteLater()
    win.sheet = sheet
    sheet.finished.connect(gone)
    sheet.open()
    return sheet


def act(win, action):
    """What a line's key does. Each place asks before it installs anything."""
    what, key = action
    if what == "feature":
        win.show_decoder_feature(key)
    elif what == "decoder":
        from .sdr_panel import open_decoder
        open_decoder(win, key)
    elif what == "speech":
        from . import squelch_view
        squelch_view.go_to_setup(win, squelch_view.SPEECH)
    elif what == "extras":
        try:
            subprocess.Popen(["aiov2_ctl", "--extras", "--window"], start_new_session=True, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError:
            win.say("Extras from other people could not be opened.", 6)
    else:
        win.goto_settings("Platform")


def fill(sheet, rows):
    sheet.fresh()
    if rows is None:
        sheet.say("The check did not finish. Press Check again.")
    else:
        sheet.say(kit_works.summary(rows))
        sheet.list.addWidget(sheet.words(f"{kit_works.ABOUT} {kit_works.POWER}", True))

    def leave(action):
        sheet.accept()
        act(sheet.win, action)
    for area in kit_works.AREAS:
        mine = [row for row in rows or () if row.area == area]
        if mine:
            sheet.group(area)
        for row in mine:
            sheet.line(row.title, row.reason, (kit_works.WORDS[row.state], COLOURS[row.state]),
                       (kit_works.KEYS[row.action[0]], lambda action=row.action: leave(action)) if row.action else None)
    sheet.filled()


def check(sheet, look):
    """Look again, off the window's thread."""
    win = sheet.win
    sheet.fresh()
    sheet.say(CHECKING)
    sheet.keys[0].setEnabled(False)
    sheet.keys[-1].setFocus()
    asked = {"rails": dict((getattr(win, "snap", None) or {}).get("rails") or {}),
             "flags": {flag: bool(win.flag(flag)) for flag in kit_works.FLAGS}, "marauder": bool(getattr(win, "marauder_shown", False))}

    def work():
        try:
            rows = kit_works.judge(look(**asked))
        except Exception:                                   # one odd device must not leave the page saying Checking
            rows = None
        try:
            sheet.found.emit(rows)
        except RuntimeError:
            pass                                            # closed while it was looking
    threading.Thread(target=work, name="kit-works", daemon=True).start()


def open(win, look=None):
    look = look or kit_works.gather
    sheet = make_sheet()(win, kit_works.TITLE, (("Check again", lambda: check(sheet, look)), ("Close", None)))

    def show_rows(rows):
        fill(sheet, rows)
        sheet.keys[0].setEnabled(True)
    sheet.found.connect(show_rows)
    check(sheet, look)
    return show(win, sheet)
