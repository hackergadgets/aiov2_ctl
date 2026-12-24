"""The Comms plan tab: PACE, check-ins, contacts, repeaters and the channels worth knowing.

A front end over ops_agent.comms_plan (the private file) and ops_agent.comms_channels (the reference). One row of
buttons picks the section, one list shows it, and Enter or A on a row does the obvious thing: edit it, or listen to
a channel. Listening hands a frequency to the SDR tab the way Favourites does, so the usual receiver and rail
questions still apply. It is receive only.

This page keeps what is in the plan to itself. An assistant can read it only through ops_agent.data_sources, which is off
until the person turns it on or says yes on the screen. It is never passed to win.say() or the notifier, because those can end up
in the app log and the log goes into the debug report.
"""
import time

from ops_agent import comms_channels, comms_plan

TAB = "Comms plan"
FLAG = "comms_plan_on"
SECTIONS = (("pace", "PACE"), ("checkins", "Check-ins"), ("contacts", "Contacts"),
            ("repeaters", "Repeaters"), ("channels", "Channels"))
ONE = {"pace": "PACE line", "checkins": "check-in", "contacts": "contact", "repeaters": "repeater"}
PRIVATE = "Kept on this device in a file only you can read. It is not put in reports, recovery bundles or MQTT."
GUIDE = {
    "pace": "Four ways to reach each other. Try them in this order. Press Enter on a line to fill it in.",
    "checkins": "When you check in, in local time.",
    "contacts": "Nobody is listed yet. Press Add to start.",
    "repeaters": "No repeaters yet. Press Add to start. Listen tunes the receiver to the output.",
    "channels": "Press Enter on a channel to listen to it. Nothing here transmits.",
}


def headers(section):
    if section == "channels":
        return ("Channel", "MHz", "Mode", "Who may transmit")
    first = ("Order",) if section == "pace" else ()
    return first + tuple(field.label for field in comms_plan.FIELDS[section])


def cells(section, plan, channels=()):
    """The list as rows of text."""
    if section == "channels":
        return [(c.name, comms_channels.mhz_text(c.hz), c.mode, c.who) for c in channels]
    keys = [field.key for field in comms_plan.FIELDS[section]]
    if section == "pace":
        return [(label, *(plan["pace"][key][k] for k in keys)) for key, label in comms_plan.PACE]
    return [tuple(row[k] for k in keys) for row in plan[section]]


def tuned(engine, mhz):
    """True when the receiver took the frequency (its queued tune, or where it is now)."""
    if engine is None:
        return False
    pending = getattr(engine, "pending_freq", None)
    now = pending if pending is not None else getattr(engine, "freq_mhz", None)
    return isinstance(now, (int, float)) and abs(now - mhz) < 0.0005


def channel_list():
    from . import bandplan
    return comms_channels.reference(bandplan.load(bandplan.user_path()), bandplan.load(bandplan.DEFAULT_PATH))


def build_form(parent, title, fields, values, accept):
    """The editing dialog: one box per field. `accept(values)` does the save and returns what is wrong, or ''."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import (QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                                 QVBoxLayout)

    from . import dialogs

    box = QDialog(parent)
    box.setWindowTitle(title)
    box.setModal(True)
    box.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
    dialogs.opaque_panel(box)
    outer = QVBoxLayout(box)
    outer.setContentsMargins(0, 0, 0, 0)
    card = QFrame()
    card.setObjectName("card")
    outer.addWidget(card)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(20, 16, 20, 16)
    layout.setSpacing(12)
    head = QLabel(title)
    head.setObjectName("title")
    head.setTextFormat(Qt.TextFormat.PlainText)
    layout.addWidget(head)
    grid = QGridLayout()
    grid.setHorizontalSpacing(14)
    grid.setVerticalSpacing(10)
    grid.setColumnStretch(1, 1)
    layout.addLayout(grid)
    box.entries = {}
    for row, field in enumerate(fields):
        label = QLabel(field.label)
        entry = QLineEdit(values.get(field.key, ""))
        entry.setMaxLength(comms_plan.MAX_TEXT)
        entry.setPlaceholderText(field.hint)
        entry.setAccessibleName(field.label)
        label.setBuddy(entry)
        grid.addWidget(label, row, 0)
        grid.addWidget(entry, row, 1)
        box.entries[field.key] = entry
    box.problem = QLabel("")
    box.problem.setTextFormat(Qt.TextFormat.PlainText)
    box.problem.setWordWrap(True)
    layout.addWidget(box.problem)
    keys = QHBoxLayout()
    keys.addStretch(1)
    box.cancel, box.save = QPushButton("Cancel"), QPushButton("Save")
    for button in (box.cancel, box.save):
        button.setMinimumWidth(130)
        button.setAutoDefault(False)
        keys.addWidget(button)
    box.save.setDefault(True)                    # Enter in any box saves
    layout.addLayout(keys)

    def save():
        problem = accept({key: entry.text() for key, entry in box.entries.items()})
        if problem:
            box.problem.setText(problem)
            bad = next((f.key for f in fields if problem.startswith(f.label + ":")), None)
            if bad:
                box.entries[bad].setFocus()
            return
        box.accept()

    box.save.clicked.connect(save)
    box.cancel.clicked.connect(box.reject)
    box.setMinimumWidth(720)
    next(iter(box.entries.values())).setFocus()
    return box


def checkin_times(path=None):
    """The check-in times and nothing else, for the Home tile. Who they are with stays on this page."""
    return [row["time"] for row in comms_plan.load(path or comms_plan.PLAN_PATH).plan["checkins"]]


def checkin_tile(times, minutes_now):
    """(state, summary) for Home from those times."""
    found = comms_plan.next_checkin({"checkins": [{"time": t} for t in times]}, minutes_now)
    if found is None:
        return "Idle", "No check-in times yet"
    row, wait = found
    away = f"{wait // 60} h {wait % 60:02d} min" if wait >= 60 else f"{wait} min"
    return ("Next", f"{row['time']}, in {away}") if wait else ("Now", row["time"])


def build(win, path=None):
    """The page. `win` is the main window; `path` is for tests."""
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import (QAbstractItemView, QButtonGroup, QHeaderView, QHBoxLayout, QLabel, QTableWidget,
                                 QTableWidgetItem, QVBoxLayout, QWidget)

    from . import dialogs
    from .ace_controls import DepthButton

    store = path or comms_plan.PLAN_PATH

    class CommsPlan(QWidget):
        def __init__(self):
            super().__init__()
            self.section = "pace"
            self.places = {}                     # the row last chosen in each section
            self.loaded = comms_plan.load(store)
            self.channels = channel_list()
            self._build()
            self.timer = QTimer(self)
            self.timer.setInterval(15000)
            self.timer.timeout.connect(self.tell_time)
            self.show_section("pace")

        def _button(self, text, slot, row, width=96):
            button = DepthButton(text)
            button.setProperty("aceCompact", True)
            button.setMinimumWidth(width)
            button.clicked.connect(slot)
            row.addWidget(button)
            return button

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(12, 8, 12, 8)
            root.setSpacing(6)
            bar = QHBoxLayout()
            self.picker = QButtonGroup(self)
            self.section_buttons = {}
            for key, label in SECTIONS:
                button = self._button(label, lambda _=False, k=key: self.show_section(k), bar, 110)
                button.setCheckable(True)
                self.picker.addButton(button)
                self.section_buttons[key] = button
            self.pace_b = self.section_buttons["pace"]          # the guided tour points at this one
            bar.addStretch(1)
            root.addLayout(bar)
            self.next = QLabel("")
            self.next.setTextFormat(Qt.TextFormat.PlainText)
            self.next.setWordWrap(True)
            root.addWidget(self.next)
            self.list = QTableWidget(0, 0)
            self.list.verticalHeader().hide()
            self.list.verticalHeader().setDefaultSectionSize(34)
            self.list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.list.setAlternatingRowColors(True)
            self.list.setShowGrid(False)
            self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.list.itemActivated.connect(lambda _=None: self.activate_row())
            self.list.itemSelectionChanged.connect(self.selected)
            root.addWidget(self.list, 1)
            keys = QHBoxLayout()
            self.listen_b = self._button("Listen", self.listen, keys)
            self.add_b = self._button("Add", self.add, keys)
            self.edit_b = self._button("Edit", self.edit, keys)
            self.remove_b = self._button("Remove", self.remove, keys)
            keys.addStretch(1)
            root.addLayout(keys)
            self.note = QLabel("")
            self.note.setTextFormat(Qt.TextFormat.PlainText)
            self.note.setWordWrap(True)
            root.addWidget(self.note)
            private = QLabel(PRIVATE)
            private.setWordWrap(True)
            root.addWidget(private)

        # ---- showing it
        def showEvent(self, event):
            super().showEvent(event)
            self.tell_time()
            self.timer.start()

        def hideEvent(self, event):
            self.timer.stop()
            super().hideEvent(event)

        def tell_time(self):
            now = time.localtime()
            self.next.setText(comms_plan.next_checkin_text(self.loaded.plan, now.tm_hour * 60 + now.tm_min))

        def row(self):
            i = self.list.currentRow()
            return i if 0 <= i < self.list.rowCount() else None

        def show_section(self, section, row=None):
            self.section = section
            self.section_buttons[section].setChecked(True)
            names = headers(section)
            rows = cells(section, self.loaded.plan, self.channels)
            self.list.blockSignals(True)
            self.list.clear()
            self.list.setColumnCount(len(names))
            self.list.setHorizontalHeaderLabels(names)
            self.list.setRowCount(len(rows))
            for r, values in enumerate(rows):
                for c, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    self.list.setItem(r, c, item)
            header = self.list.horizontalHeader()
            for c in range(len(names)):
                small = names[c] in ("Order", "Time", "MHz", "Mode", "Output MHz", "Input MHz")
                header.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents if small
                                            else QHeaderView.ResizeMode.Stretch)
            if rows:
                wanted = self.places.get(section, 0) if row is None else row
                self.list.selectRow(max(0, min(wanted, len(rows) - 1)))
            self.list.blockSignals(False)
            self.add_b.setVisible(section in comms_plan.LISTS)
            self.edit_b.setVisible(section != "channels")
            self.remove_b.setVisible(section in comms_plan.LISTS)
            self.listen_b.setVisible(section in ("channels", "repeaters"))
            self.tell_time()
            self.selected()

        def selected(self):
            row = self.row()
            if row is not None:
                self.places[self.section] = row
            writable = self.loaded.state != "locked"
            for button in (self.listen_b, self.remove_b):
                button.setEnabled(row is not None)
            self.edit_b.setEnabled(row is not None and writable)
            self.remove_b.setEnabled(row is not None and writable)
            self.add_b.setEnabled(writable)
            if self.section == "channels" and row is not None:
                self.note.setText(comms_channels.describe(self.channels[row]))
            elif self.loaded.note:
                self.note.setText(self.loaded.note)
            elif self.section in ("contacts", "repeaters") and self.list.rowCount():
                self.note.setText("Press Enter on a line to change it.")
            else:
                self.note.setText(GUIDE[self.section])

        def activate_row(self):
            self.listen() if self.section == "channels" else self.edit()

        # ---- changing it
        def commit(self, plan):
            """Save, and only then show the change. Returns what went wrong, or ''."""
            try:
                saved = comms_plan.save(plan, store, self.loaded.state)
            except ValueError as exc:
                return str(exc)
            except OSError as exc:
                return f"The plan could not be saved ({exc.strerror or exc})."
            self.loaded = comms_plan.Loaded(saved, "ok", "")
            return ""

        def form(self, index=None):
            """The dialog for a new row, or for the one at `index`."""
            section, plan = self.section, self.loaded.plan
            if section == "pace":
                key, title = comms_plan.PACE[index]
                values = plan["pace"][key]
            else:
                title = f"{'Add a' if index is None else 'Edit'} {ONE[section]}"
                values = {} if index is None else plan[section][index]

            def accept(new):
                try:
                    if section == "pace":
                        changed, where = comms_plan.set_pace(plan, key, new), index
                    else:
                        changed, where = comms_plan.put_row(plan, section, new, index)
                except ValueError as exc:
                    return str(exc)
                problem = self.commit(changed)
                if not problem:
                    self.show_section(section, where)
                return problem

            return build_form(self, title, comms_plan.FIELDS[section], values, accept)

        def open_form(self, index=None):
            if self.loaded.state == "locked":
                self.selected()
                return
            box = self.form(index)
            box.exec()
            box.deleteLater()
            self.list.setFocus()

        def add(self):
            if self.section in comms_plan.LISTS:
                self.open_form()

        def edit(self):
            row = self.row()
            if row is not None and self.section != "channels":
                self.open_form(row)

        def remove(self):
            row, section = self.row(), self.section
            if row is None or section not in comms_plan.LISTS:
                return
            first = comms_plan.FIELDS[section][0].key
            name = self.loaded.plan[section][row][first]
            if not dialogs.confirm(self, f"Remove the {ONE[section]} {name}?", yes="Remove"):
                return
            problem = self.commit(comms_plan.remove_row(self.loaded.plan, section, row))
            self.show_section(section, row)
            if problem:
                self.note.setText(problem)
            self.list.setFocus()

        # ---- listening
        def listen(self):
            """Tune the receiver to the chosen channel or repeater output. It only ever receives."""
            row = self.row()
            if row is None:
                return
            if self.section == "channels":
                channel = self.channels[row]
                name, mhz, mode = channel.name, channel.hz / 1e6, channel.mode
            elif self.section == "repeaters":
                repeater = self.loaded.plan["repeaters"][row]
                name, mhz, mode = repeater["name"], float(repeater["output"]), "NFM"
            else:
                return
            opener = getattr(win, "open_tab", None)
            if not callable(opener) or not opener("SDR", lambda: self.arrived(name, mhz, mode)):
                self.note.setText("The SDR tab is not available just now, so nothing was tuned.")

        def arrived(self, name, mhz, mode, tries=50):
            """Tune once the shared receiver is up. Leaving the SDR tab while it starts gives up quietly."""
            if win.current_name() != "SDR":
                return
            page = win.pages["SDR"]
            engine = getattr(page, "sdr", None)
            if engine is None:
                if tries > 0:
                    QTimer.singleShot(200, lambda: self.arrived(name, mhz, mode, tries - 1))
                else:
                    self.not_tuned(page, "The receiver did not start, so nothing was tuned.")
                return
            page.jump_to(mhz)
            if not tuned(engine, mhz):
                self.not_tuned(page, f"The receiver could not tune to {mhz:.4f} MHz.")
                return
            if getattr(engine, "modulation", None) != mode:
                page.set_mode(mode)
            self.note.setText(f"Listening to {name}, {mhz:.4f} MHz {mode}.")

        def not_tuned(self, page, text):
            """Say it here and on the SDR tab, which is the one showing by now. No names: only the frequency."""
            self.note.setText(text)
            if hasattr(page, "say"):
                page.say(text)

    return CommsPlan()
