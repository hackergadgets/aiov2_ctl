"""What the assistants can read: every data source with a switch for Local AI and one for Claude and Codex.

Settings > Accessibility > Squelch and Squelch's own Data key both open it. The list and its rules are in
ops_agent.data_sources. Every switch is saved as it is moved."""
from ops_agent import data_sources as ds

TITLE = "What the assistants can read"
ABOUT = ("Local AI stays on this uConsole. What Claude and Codex read goes over the internet to the company behind them. If one "
         "asks for something that is off, you are asked here first: once, always or no.")
WHO = ((ds.LOCAL, "Local AI"), (ds.OUTSIDE, "Claude and Codex"))
EXACT_TITLE = "Exact positions for Claude and Codex"
EXACT_ABOUT = "Off, they get the nearest town in place of a position."


def summary(settings):
    """How many sources each may read, for the line in Settings."""
    rows = ds.switches(settings or {}).values()
    said = ", ".join(f"{sum(row[who] for row in rows)} for {name}" for who, name in WHO)
    return said + (", with exact positions" if (settings or {}).get(ds.EXACT) is True else "")


def groups():
    """[(group, its sources)] in display order."""
    found = {}
    for source in ds.SOURCES.values():
        found.setdefault(source.group, []).append(source)
    return list(found.items())


def build(win):
    """The panel. `rows` holds its switches as they are laid out, and `switches` finds one by (source key, who)."""
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

    from . import dialogs, squelch_view, style
    t = style.TOKENS[style.theme()]
    Switch = type(win.power_page.auto_switch)               # the window's own switch, as in Settings

    class Panel(QDialog):
        def __init__(self):
            super().__init__(win)
            self.rows, self.switches = [], {}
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
            self.line(EXACT_TITLE, EXACT_ABOUT, [("", win.settings.get(ds.EXACT) is True, self.exact, (ds.EXACT, ds.OUTSIDE))])
            now = ds.switches(win.settings)
            for group, sources in groups():
                tag = QLabel(group.upper())
                tag.setObjectName("tag")
                self.list.addWidget(tag, 0, Qt.AlignmentFlag.AlignLeft)
                for source in sources:
                    self.line(source.title, source.about, [
                        (name, now[source.key][who], lambda on, key=source.key, who=who: self.change(key, who, on), (source.key, who))
                        for who, name in WHO])
            self.list.addStretch(1)
            self.close_key = QPushButton("Close")
            self.close_key.setAutoDefault(False)
            self.close_key.setMinimumWidth(130)
            self.close_key.clicked.connect(self.accept)
            self.close_key.installEventFilter(self)
            lay.addWidget(self.close_key, 0, Qt.AlignmentFlag.AlignRight)
            self.rows.append([self.close_key])
            self.setFixedSize(min(900, max(320, win.width() - 40)), min(660, max(240, win.height() - 24)))
            style.crisp_fonts(self)
            self.rows[0][0].setFocus()

        def words(self, text, muted=False):
            said = QLabel(text)
            said.setTextFormat(Qt.TextFormat.PlainText)
            said.setWordWrap(True)
            said.setStyleSheet(f"font-size: {10 if muted else 13}pt; color: {t['muted' if muted else 'text']};")
            return said

        def line(self, title, about, keys):
            """One source: its name and what it is, then its switches with a name over each."""
            box = QFrame()
            box.setObjectName("setting")
            across = QHBoxLayout(box)
            across.setContentsMargins(2, 4, 2, 4)
            across.setSpacing(18)
            left = QVBoxLayout()
            left.setSpacing(1)
            left.addStretch(1)
            left.addWidget(self.words(title))
            left.addWidget(self.words(about, True))
            left.addStretch(1)
            across.addLayout(left, 1)
            row = []
            for name, on, changed, key in keys:
                column = QVBoxLayout()
                column.setSpacing(2)
                if name:
                    said = QLabel(name)
                    said.setFont(style.pixel_font(16))
                    said.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    column.addWidget(said)
                holder = QFrame()                           # its edge shows which switch the D-pad is on
                holder.setObjectName("sourceKey")
                around = QHBoxLayout(holder)
                around.setContentsMargins(4, 4, 4, 4)
                switch = Switch()
                switch.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                switch.setAccessibleName(f"{title}: {name}" if name else title)
                switch.setAccessibleDescription(about)
                switch.setChecked(on)
                switch.set_knob(1.0 if on else 0.0)
                switch.toggled.connect(switch.show_state)
                switch.clicked.connect(changed)
                switch.installEventFilter(self)
                around.addWidget(switch)
                column.addWidget(holder, 0, Qt.AlignmentFlag.AlignHCenter)
                holder.setMinimumSize(holder.sizeHint())
                self.light(switch, False)
                across.addLayout(column)
                row.append(switch)
                self.switches[key] = switch
            self.rows.append(row)
            self.list.addWidget(box)

        def change(self, key, who, on):
            squelch_view.save(win, ds.SETTING, ds.switched(win.settings, key, who, on))

        def exact(self, on):
            squelch_view.save(win, ds.EXACT, bool(on))

        def light(self, switch, on):
            switch.parentWidget().setStyleSheet(
                f"QFrame#sourceKey {{ background: transparent; border: 2px solid {t['accent'] if on else 'transparent'}; border-radius: 0px; }}")

        def move_on(self, at, way):
            """Up and down go from row to row and keep to the same side. Left and right change side."""
            down = next(i for i, row in enumerate(self.rows) if at in row)
            along = self.rows[down].index(at) - len(self.rows[down])      # from the right, so one switch lines up with the last
            if way in ("left", "right"):
                along += 1 if way == "right" else -1
                if not -len(self.rows[down]) <= along < 0:
                    return
            else:
                down += 1 if way == "down" else -1
                if not 0 <= down < len(self.rows):
                    return
                along = max(along, -len(self.rows[down]))
            self.rows[down][along].setFocus(Qt.FocusReason.OtherFocusReason)

        def eventFilter(self, obj, event):
            kind = event.type()
            if kind in (QEvent.Type.FocusIn, QEvent.Type.FocusOut) and obj is not self.close_key:
                self.light(obj, kind == QEvent.Type.FocusIn)
                if kind == QEvent.Type.FocusIn:
                    self.scroll.ensureWidgetVisible(obj, 0, 60)
            if kind != QEvent.Type.KeyPress or event.modifiers() not in (
                    Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
                return False
            way = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right"}.get(event.key())
            if way:
                self.move_on(obj, way)
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if not event.isAutoRepeat():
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
