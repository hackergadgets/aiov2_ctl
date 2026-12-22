"""The Windows tab: a card for each open window, to switch to or close from the D-pad.

Optional, off until "Open windows" is switched on in Settings > Platform. Everything about finding windows and
what they cost is in ops_agent.open_windows; this only draws it. The looking is done on a thread, since it runs
another program, and only while this tab is on the screen and the app is the one being used.

There are no pictures of the windows: the page shows each program's icon instead, and docs/wiki/Open-Windows.md
says why. When the desktop does not allow windows to be listed the page gives the reason, never an empty grid."""
import os
import shutil
import threading

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QSizePolicy,
                             QVBoxLayout, QWidget)

from ops_agent import open_windows as core
from . import apps, dialogs, style
from .ace_controls import DepthButton

TAB = "Windows"
SETTING = "open_windows_on"
TICK_MS = 4000
CARD_HEIGHT = 225                   # the least a card needs; past six windows the page scrolls
LOOKING = "Looking for open windows."
NOTHING = "No other windows are open."


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def menu_entries():
    """{program id in lower case: its menu entry}, which gives a window its proper name and icon."""
    dirs = apps.data_dirs(os.environ, os.path.expanduser("~"))
    found = apps.find_apps(dirs, os.listdir, _read, shutil.which, apps.desktops(os.environ))
    return {app["id"].lower(): app for app in found}


def entry_for(app_id, entries):
    """The menu entry of a program id, which may be the whole entry name or only its last part."""
    wanted = app_id.lower()
    if wanted in entries:
        return entries[wanted]
    fits = [app for key, app in entries.items() if key.rpartition(".")[2] == wanted]
    return fits[0] if len(fits) == 1 else None


class Card(QFrame):
    """One window. Its two buttons are ordinary buttons, so the app's D-pad finds them by itself."""

    def __init__(self, window, name, icon, big):
        super().__init__()
        self.setObjectName("card")
        self.window_info = window
        self.setMinimumHeight(CARD_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(6)
        box.addStretch(1)
        picture = QLabel()
        size = 64 if big else 32
        picture.setPixmap(icon.pixmap(size, size))
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(picture)
        self.name = self._line(name, 24)
        head.addWidget(self.name, 1)
        box.addLayout(head)
        self.title = self._line(core.clean(window.title) or "No title")
        self.title.setWordWrap(True)
        self.title.setMaximumHeight(44)
        self.age, self.cost = self._line(""), self._line("")
        self.cost.setWordWrap(True)
        for label in (self.title, self.age, self.cost):
            box.addWidget(label)
        row = QHBoxLayout()
        self.switch_b, self.close_b = DepthButton("Switch"), DepthButton("Close")
        for button in (self.switch_b, self.close_b):
            row.addWidget(button, 1)
        self.switch_b.setAccessibleName(f"Switch to {name}")
        self.close_b.setAccessibleName(f"Close {name}")
        box.addSpacing(4)
        box.addLayout(row)
        box.addStretch(1)
        self.show_window(window)

    @staticmethod
    def _line(text, px=16):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)            # a title is whatever a web page says it is
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        label.setStyleSheet(f'font-family: "{style.PIXEL_FAMILY[px]}"; font-size: {px}px;')
        return label

    def show_window(self, window):
        """New figures for the same window."""
        self.window_info = window
        self.age.setText(core.age_text(window.age))
        self.cost.setText(core.cost_text(window))


class WindowsPanel(QWidget):
    seen = pyqtSignal(object)               # a Listing, from the thread that looked
    acted = pyqtSignal(bool, str)           # whether a switch or close was accepted, and what to say

    def __init__(self, win=None, backend=None, entries=None):
        super().__init__()
        self.win = win
        self.backend = backend or core.choose_backend()
        self.entries = entries
        self.meter = core.Meter()
        self.cards, self.keys, self.busy = [], None, False
        self.seen.connect(self.show_listing)
        self.acted.connect(self._after)
        self.timer = QTimer(self)
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self._tick)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(6)
        self.message = QLabel(LOOKING)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.message, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.hide()
        root.addWidget(self.scroll, 1)
        self.note = QLabel("")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        root.addWidget(self.note)

    # ---- looking, only while the page is on the screen
    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        self.refresh()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.timer.stop()

    def _tick(self):
        if QApplication.applicationState() == Qt.ApplicationState.ApplicationActive:
            self.refresh()

    def _in_background(self, signal, work):
        def body():
            result = work()
            try:
                signal.emit(*result)
            except RuntimeError:                                # the app closed while this was looking
                pass
        threading.Thread(target=body, daemon=True).start()

    def look(self):
        """One listing. Runs on the thread; the menu entries are read once, the first time."""
        if self.entries is None:
            self.entries = menu_entries()
        commands = {key: app["argv"][0] for key, app in self.entries.items() if app["argv"]}
        title = self.win.windowTitle() if hasattr(self.win, "windowTitle") else ""
        try:
            return core.snapshot(self.backend, self.meter, commands, own_title=title)
        except Exception as exc:                                # a page that stops looking for good would be worse
            return core.Listing(reason=f"The windows could not be read: {exc}")

    def refresh(self):
        if self.busy:
            return
        self.busy = True
        self._in_background(self.seen, lambda: (self.look(),))

    # ---- drawing
    def show_listing(self, listing):
        self.busy = False
        text = listing.reason or ("" if listing.windows else NOTHING)
        if text:
            self.message.setText(text)
            self._clear()
        else:
            keys = [w.key for w in listing.windows]
            if keys != self.keys:
                self._rebuild(listing.windows)
                self.keys = keys
            else:
                for card, window in zip(self.cards, listing.windows):
                    card.show_window(window)
        self.message.setVisible(bool(text))
        self.scroll.setVisible(not text)

    def _clear(self):
        self.cards, self.keys = [], None
        old = self.scroll.takeWidget()
        if old is not None:
            old.deleteLater()

    def _focused(self):
        """(card number, window key, which button) of the highlight, or None when it is not on a card."""
        for i, card in enumerate(self.cards):
            for which in ("switch_b", "close_b"):
                if getattr(card, which).hasFocus():
                    return i, card.window_info.key, which
        return None

    def _rebuild(self, windows):
        held = self._focused()
        self._clear()
        page = QWidget()
        grid = QGridLayout(page)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)
        places = core.layout(len(windows))
        for window, (row, column, rows, columns) in zip(windows, places):
            entry = entry_for(window.app_id, self.entries or {})
            name = entry["name"] if entry else core.clean(window.app_id) or "Unknown program"
            card = Card(window, name, self._icon(window.app_id, entry, name), big=len(windows) <= 2)
            card.switch_b.clicked.connect(lambda _=False, c=card: self.switch(c.window_info))
            card.close_b.clicked.connect(lambda _=False, c=card, n=name: self.close_window(c.window_info, n))
            grid.addWidget(card, row, column, rows, columns)
            self.cards.append(card)
        for column in range(1 + max(place[1] + place[3] - 1 for place in places)):
            grid.setColumnStretch(column, 1)
        self.scroll.setWidget(page)
        if held:                                                # keep the highlight where the person left it
            index, key, which = held
            same = next((c for c in self.cards if c.window_info.key == key), None)
            getattr(same or self.cards[min(index, len(self.cards) - 1)], which).setFocus()

    def _icon(self, app_id, entry, name):
        wanted = [entry["icon"]] if entry else []
        for icon_name in wanted + [app_id, app_id.lower()]:
            if icon_name and not os.path.isabs(icon_name) and QIcon.hasThemeIcon(icon_name):
                return QIcon.fromTheme(icon_name)
            path = apps.icon_file(icon_name, apps.data_dirs(os.environ, os.path.expanduser("~")), os.path.isfile)
            icon = QIcon(path) if path else QIcon()
            if not icon.isNull() and not icon.pixmap(64, 64).isNull():
                return icon
        return self._letter(name)

    @staticmethod
    def _letter(name):
        colours = style.TOKENS[style.theme()]
        picture = QPixmap(64, 64)
        picture.fill(QColor(colours["row"]))
        painter = QPainter(picture)
        font = QFont(painter.font())
        font.setPixelSize(32)
        painter.setFont(font)
        painter.setPen(QColor(colours["text"]))
        painter.drawText(picture.rect(), Qt.AlignmentFlag.AlignCenter, apps.initial(name))
        painter.end()
        return QIcon(picture)

    # ---- acting
    def switch(self, window):
        self.note.setText("")
        self._in_background(self.acted, lambda: self.backend.switch(window))

    def close_window(self, window, name):
        """Ask first: B is next to A, and a program that does not offer to save would lose work."""
        title = core.clean(window.title)
        text = f"Close {name}?" + (f"\n\n{title}" if title and title != name else "")
        if dialogs.confirm(self, text, "Close window", yes="Close"):
            self.note.setText(f"Asked {name} to close. It may ask you to save first.")
            self._in_background(self.acted, lambda: self.backend.close(window))

    def _after(self, ok, message):
        if message or not ok:
            self.note.setText(message or "The desktop did not do that.")
        if self.isVisible():
            QTimer.singleShot(400, self.refresh)                # give the window a moment to go
