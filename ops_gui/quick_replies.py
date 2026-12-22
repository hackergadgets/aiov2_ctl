"""
Quick replies for the mesh chats (#533): a short list of ready-made messages, sent with one press.

The list is the person's own, edited in Settings, LoRa. A quick reply is plain saved text and nothing is ever filled
in, so it cannot pick up a position; text that looks like coordinates is refused as well. This file never sends:
the bar only reports which reply was pressed, and the LoRa tab hands it to the function a typed message uses, with
the same Allow sending switch and the same checks. Nothing here answers a message by itself.

The rules at the top are pure (no Qt, no radio) so they can be tested; the two widgets below import Qt when built.
"""
import re

from ops_agent import meshcore_engine

SETTINGS_KEY = "mesh_quick_replies"            # the saved list; absent means the defaults, empty means none
SHOW_FLAG = "mesh_quick_replies_on"            # Settings switch: True shows the bar in Messages. Off by default
MAX_BYTES = meshcore_engine.MAX_TEXT           # the smaller of the two meshes, so one list fits both
MAX_REPLIES = 8                                # two rows of four on the uConsole screen
COLUMNS = 4
DEFAULTS = ("Copy that", "On my way", "Can you repeat that?", "Give me five minutes", "All OK here", "Signing off")

# Two figures with three or more decimals close together, a geo: link, or degrees and minutes.
_POSITION = re.compile(r"\d{1,3}\.\d{3,}\D{1,12}\d{1,3}\.\d{3,}|\bgeo:|\d\s*°\s*\d", re.IGNORECASE)


def tidy(text):
    """One line with single spaces, as it would go on the air. Anything that is not text becomes ""."""
    return " ".join(text.split()) if isinstance(text, str) else ""


def refusal(text, others=()):
    """Why `text` cannot be a quick reply alongside `others`, or "" when it can."""
    text = tidy(text)
    if not text:
        return "Type a reply first."
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return "That has a character that cannot be sent."
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in text):
        return "That has a character that cannot be sent."
    if size > MAX_BYTES:
        return f"Too long for one mesh message ({size} of {MAX_BYTES} bytes)."
    if _POSITION.search(text):
        return "That looks like a position. Quick replies never include one."
    if text.casefold() in {tidy(o).casefold() for o in others}:
        return "That reply is already on the list."
    return ""


def clean(values):
    """The usable replies from a saved list, in order: bad, repeated and surplus entries are left out."""
    out = []
    for value in values if isinstance(values, (list, tuple)) else ():
        if len(out) < MAX_REPLIES and not refusal(value, out):
            out.append(tidy(value))
    return out


def replies(settings):
    """The list to show. The defaults stand in only when none has been saved: an emptied list stays empty."""
    saved = settings.get(SETTINGS_KEY) if isinstance(settings, dict) else None
    return clean(saved if isinstance(saved, list) else DEFAULTS)


def add(current, text):
    """(new list, why not). The list comes back unchanged when the reply is refused."""
    why = refusal(text, current)
    if not why and len(current) >= MAX_REPLIES:
        why = f"The list is full ({MAX_REPLIES} replies). Remove one first."
    return (list(current), why) if why else (list(current) + [tidy(text)], "")


def change(current, old, text):
    """(new list, why not) with `old` reworded in place."""
    if old not in current:
        return list(current), "Choose a reply to change."
    why = refusal(text, [r for r in current if r != old])
    return (list(current), why) if why else ([tidy(text) if r == old else r for r in current], "")


def remove(current, old):
    if old not in current:
        return list(current), "Choose a reply to remove."
    return [r for r in current if r != old], ""


def move(current, old, step):
    """(new list, why not) with `old` moved up (-1) or down (1); at either end it stays where it is."""
    if old not in current:
        return list(current), "Choose a reply to move."
    out = list(current)
    at = out.index(old)
    out.insert(max(0, min(len(out) - 1, at + step)), out.pop(at))
    return out, ""


def load():
    from . import data
    return replies(data.load_settings())


def save(values):
    """Merge into the latest saved settings, as the other preferences do. True once written."""
    from . import data
    return data.save_settings(dict(data.load_settings(), **{SETTINGS_KEY: clean(values)}))


def bar_state(blocked, note, viewed, channel, destination):
    """(can press, line of text) for the bar. `blocked` is why a message cannot go now. `viewed` is the conversation
    on screen (None for all) and `channel` the one sent on: a reply is held when they differ, because it would go
    to other people than the ones being read."""
    if not blocked and channel is None:
        blocked = "Waiting for mesh."
    if blocked:
        return False, note or blocked
    if viewed is not None and viewed != channel:
        return False, "This conversation is not the one you send on. Change Send on in the Mesh tab to reply here."
    return True, note or destination


def build_bar(chosen):
    """The row of quick replies. `chosen(text)` is called when a person presses one, and at no other time."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QFrame, QGridLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

    class ReplyButton(QPushButton):
        def __init__(self, text):
            super().__init__()
            self.reply = text
            self.setStyleSheet("font-size: 12pt;")
            self.setAccessibleName("Send quick reply: " + text)
            self.setToolTip(text.replace("&", "&amp;").replace("<", "&lt;"))
            self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self.clicked.connect(lambda _=False: chosen(self.reply))
            self.fit()

        def fit(self):
            shown = self.fontMetrics().elidedText(self.reply, Qt.TextElideMode.ElideRight, max(40, self.width() - 28))
            self.setText(shown.replace("&", "&&"))

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.fit()

    class Bar(QFrame):
        def __init__(self):
            super().__init__()
            self.setObjectName("card")
            self.shown, self.buttons = None, []
            lay = QVBoxLayout(self)
            lay.setContentsMargins(6, 3, 6, 4)
            lay.setSpacing(3)
            self.line = QLabel("")
            self.line.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            self.line.setWordWrap(True)
            lay.addWidget(self.line)
            self.holder = QWidget()              # held and released as one, so focus does not walk along the row
            self.grid = QGridLayout(self.holder)
            self.grid.setContentsMargins(0, 0, 0, 0)
            self.grid.setSpacing(4)
            for column in range(COLUMNS):
                self.grid.setColumnStretch(column, 1)
            lay.addWidget(self.holder)
            self.holder.setEnabled(False)

        def set_replies(self, values):
            if values == self.shown:
                return
            self.shown = list(values)
            for button in self.buttons:
                self.grid.removeWidget(button)
                button.hide()
                button.deleteLater()
            self.buttons = [ReplyButton(text) for text in values]
            for i, button in enumerate(self.buttons):
                self.grid.addWidget(button, i // COLUMNS, i % COLUMNS)
            self.holder.setVisible(bool(values))

        def show_state(self, ready, line):
            if self.shown == []:
                line = "No quick replies on your list. Add some in Settings, LoRa."
            self.holder.setEnabled(bool(ready))
            if self.line.text() != line:
                self.line.setText(line)

    return Bar()


def build_settings(win, v, onoff, setting, label, button):
    """Fill the Quick replies card `v` in Settings, LoRa. Every edit starts from the list on disk and is saved at
    once; nothing here sends."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QHBoxLayout, QLineEdit, QListWidget, QWidget

    show = onoff(lambda on: win.set_flag(SHOW_FLAG, bool(on)))
    show.setChecked(win.flag(SHOW_FLAG) is True)
    setting(v, "Show quick replies", "Adds your replies as buttons under the messages in the LoRa tab. Pressing one "
            "sends it straight away on the channel you send on, and only while Allow sending is on.", show)
    holder = QWidget()
    listw = QListWidget()
    listw.setAccessibleName("Quick replies")
    listw.setStyleSheet("font-size: 13pt;")
    listw.setFixedHeight(190)
    entry = QLineEdit()
    entry.setAccessibleName("Quick reply text")
    entry.setPlaceholderText("Reply text")
    entry.setStyleSheet("font-size: 13pt;")
    warn = label("", True)

    def selected():
        item = listw.currentItem()
        return item.text() if item is not None else None

    def refill(keep=None):
        listw.clear()
        listw.addItems(load())
        found = listw.findItems(keep, Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchCaseSensitive) if keep else []
        if found:
            listw.setCurrentItem(found[0])

    def store(result, keep=None):
        values, why = result
        if not why and not save(values):
            why = "The list could not be saved."
        warn.setText(why)
        if not why:
            refill(keep)
        return not why

    def do_add():
        if store(add(load(), entry.text()), tidy(entry.text())):
            entry.clear()

    def do_change():
        if store(change(load(), selected(), entry.text()), tidy(entry.text())):
            entry.clear()

    actions = (("Add", do_add), ("Change selected", do_change),
               ("Up", lambda: store(move(load(), selected(), -1), selected())),
               ("Down", lambda: store(move(load(), selected(), 1), selected())),
               ("Remove", lambda: store(remove(load(), selected()))),
               ("Use defaults", lambda: win.ask("Replace your quick replies with the default list?")
                and store((list(DEFAULTS), ""))))
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(4)
    holder.buttons = {}
    for text, act in actions:
        b = button(text)
        b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        b.clicked.connect(lambda _=False, act=act: act())
        holder.buttons[text] = b
        row.addWidget(b)
    row.addStretch(1)
    listw.itemClicked.connect(lambda item: entry.setText(item.text()))
    listw.itemActivated.connect(lambda item: entry.setText(item.text()))
    entry.returnPressed.connect(do_add)
    v.addWidget(listw)
    v.addWidget(entry)
    v.addWidget(holder)
    v.addWidget(warn)
    v.addWidget(label(f"Up to {MAX_REPLIES} replies of {MAX_BYTES} bytes each, so each one fits a single message on "
                      "Meshtastic and MeshCore. Choose a reply to bring its text back for changing. Replies are "
                      "sent as written and never include your position.", True))
    holder.show_switch, holder.list, holder.entry, holder.warn = show, listw, entry, warn
    refill()
    return holder