"""The Security page of the Tools tab: the security tools on this machine, grouped and searchable, with presets.

The catalogue, the field checks and the text of a preset all come from ops_agent.sectools (no Qt). This page only
lists them, asks for a preset's fields and hands the finished line to the Terminal tab, which types it at a fresh
prompt and leaves Enter to the person. The page starts no tool itself: the one command it runs is `ip`, to read
this kit's own addresses and routes for the suggestions.

Off by default, behind Settings > Platform > Security tools. The page is built the first time it is switched on.
"""
import os
import subprocess
import threading

from ops_agent import sectools

FLAG = "security_tools"
TAB = "Security"
OTHER = "\0other"                           # the menu's "something else" row: never a value a field could hold


def recent_path():
    from . import data
    return os.path.join(os.path.dirname(data.settings_path()), "sectools.json")


def read_kit(run=subprocess.run):
    """(ip address output, ip route output) as JSON text, '' for one that could not be read. Read only."""
    out = []
    ip = sectools.find_program(sectools.BY_KEY["ip"])
    for command in (sectools.ADDRESS_COMMAND, sectools.ROUTE_COMMAND):
        try:
            out.append(run([ip[1], *command[1:]], capture_output=True, text=True, timeout=3).stdout if ip else "")
        except (OSError, subprocess.SubprocessError, ValueError):
            out.append("")
    return tuple(out)


def terminal_page(win):
    """The live Terminal tab, brought to the front, or None when it is off, hidden or could not start."""
    if not callable(getattr(win, "open_tab", None)) or not win.open_tab("Terminal"):
        return None
    page = getattr(win, "pages", {}).get("Terminal")
    return page if callable(getattr(page, "type_text", None)) else None


def sync(win, tabs):
    """Add the page to the Tools tab's inner tabs, or take it away, to match its switch."""
    page = getattr(win, "sectools_page", None)
    index = tabs.indexOf(page) if page is not None else -1
    if not win.flag(FLAG):
        if index >= 0:
            tabs.removeTab(index)
        return
    if page is None:
        page = win.sectools_page = build(win)
        tabs.recolour = page.recolour           # the window calls this on a change of look
    if index < 0:
        tabs.addTab(page, TAB)


def build(win):
    from PyQt6.QtCore import QObject, Qt, pyqtSignal
    from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QScrollArea,
                                 QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
    from . import dialogs, panel_widgets, style

    class Signals(QObject):
        kit = pyqtSignal(str, str)

    def words(text="", muted=False):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setStyleSheet("font-size: 13pt;" + (" color: #9e9e9e;" if muted else ""))
        return label

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.installed = {}
            self.kit = ("", "")
            self.presets = []                       # [(Preset, its button)] for the tool on show
            self.signals = Signals(self)
            self.signals.kit.connect(self.on_kit)

            outer = QVBoxLayout(self)
            outer.setContentsMargins(10, 10, 10, 10)
            outer.setSpacing(8)
            self.notice = words(sectools.NOTICE + " " + sectools.TYPED_NOTE)
            outer.addWidget(self.notice)
            self.search = QLineEdit()
            self.search.setClearButtonEnabled(True)
            self.search.setPlaceholderText("Search by tool, or by what you want to know")
            self.search.setAccessibleName("Search security tools")

            panes = QHBoxLayout()
            panes.setSpacing(10)
            outer.addLayout(panes, 1)
            # A tree, though it has one level: the D-pad knows how to step over a tree's headings.
            self.tools = QTreeWidget()
            self.tools.setAccessibleName("Security tools by group")
            self.tools.setHeaderHidden(True)
            self.tools.setRootIsDecorated(False)
            self.tools.setIndentation(0)
            self.tools.setUniformRowHeights(True)
            self.tools.setColumnCount(2)
            self.tools.header().setStretchLastSection(False)
            self.tools.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            self.tools.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            left = QVBoxLayout()                    # the search box is no wider than the list, so right from the
            left.setSpacing(8)                      # list goes to the tool on show and not up to the box
            left.addWidget(self.search)
            left.addWidget(self.tools, 1)
            panes.addLayout(left, 2)

            detail = QFrame()
            detail.setObjectName("card")
            lay = QVBoxLayout(detail)
            lay.setSpacing(8)
            self.name = words()
            self.name.setObjectName("title")
            self.name.setStyleSheet("")
            self.summary, self.status = words(), words(muted=True)
            for label in (self.name, self.summary, self.status):
                lay.addWidget(label)
            self.help_b = self.button("Open its help in Terminal", self.open_help)
            self.add_b = self.button("", self.add_group)
            lay.addWidget(self.help_b)
            lay.addWidget(self.add_b)
            self.preset_box = QVBoxLayout()
            self.preset_box.setSpacing(4)
            lay.addLayout(self.preset_box)
            self.forget_b = self.button("Forget what I typed before", self.forget)
            lay.addWidget(self.forget_b)
            lay.addStretch(1)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(detail)
            panes.addWidget(scroll, 3)

            self.search.textChanged.connect(lambda _text: self.fill())
            self.tools.currentItemChanged.connect(lambda *_items: self.show_tool())
            self.tools.itemActivated.connect(lambda *_item: self.open_help())
            self.recolour()
            self.look()

        def recolour(self):
            t = style.TOKENS["light" if getattr(win, "theme", "dark") == "light" else "dark"]
            self.tools.setStyleSheet(
                f"QTreeWidget {{ background: {t['field']}; color: {t['text']}; border: 1px solid {t['border']}; }}"
                "QTreeWidget::item { padding: 5px 6px; }"
                f"QTreeWidget::item:selected {{ background: {t['accent']}; "
                f"color: {style.readable_text(t['accent'])}; }}"
                f"QTreeWidget:focus {{ border-color: {t['accent']}; }}")

        def button(self, text, slot):
            b = QPushButton(text)
            b.setStyleSheet("font-size: 13pt; text-align: left;")
            b.clicked.connect(lambda _checked=False: slot())
            return b

        # ---- what is here
        def showEvent(self, event):
            super().showEvent(event)
            self.look()
            threading.Thread(target=self.read_kit, daemon=True).start()

        def look(self):
            """Look for the programs again, so a group added in Settings shows without a restart."""
            self.installed = sectools.installed_tools()
            self.fill()

        def read_kit(self):
            result = read_kit()
            try:
                self.signals.kit.emit(*result)
            except RuntimeError:
                pass                                # the window closed while it was reading

        def on_kit(self, addresses, routes):
            self.kit = (addresses, routes)

        # ---- the list
        def tool(self):
            item = self.tools.currentItem()
            return sectools.BY_KEY.get(item.data(0, Qt.ItemDataRole.UserRole)) if item else None

        def fill(self):
            before = self.tool()
            self.tools.blockSignals(True)
            try:
                self.tools.clear()
                chosen = first = None
                for _key, title, tools in sectools.grouped(self.search.text()):
                    heading = QTreeWidgetItem([title, f"{sum(t.key in self.installed for t in tools)} of {len(tools)}"])
                    heading.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    font = heading.font(0)
                    font.setBold(True)
                    heading.setFont(0, font)
                    self.tools.addTopLevelItem(heading)
                    for tool in tools:
                        state = "Installed" if tool.key in self.installed else "Not installed"
                        item = QTreeWidgetItem(["  " + tool.key, state])
                        item.setData(0, Qt.ItemDataRole.UserRole, tool.key)
                        self.tools.addTopLevelItem(item)
                        first = first or item
                        if before is not None and tool.key == before.key:
                            chosen = item
                if chosen or first:
                    self.tools.setCurrentItem(chosen or first)
            finally:
                self.tools.blockSignals(False)
            self.show_tool()

        def show_tool(self):
            tool = self.tool()
            for _preset, button in self.presets:
                button.hide()
            while self.preset_box.count():
                widget = self.preset_box.takeAt(0).widget()
                if widget is not None:
                    widget.hide()
                    widget.deleteLater()
            self.presets = []
            here = tool is not None and tool.key in self.installed
            feature = sectools.missing_feature(tool, self.installed) if tool else ""
            self.name.setText(tool.key if tool else "No matching tools")
            self.summary.setText(tool.summary if tool else "Try a shorter search.")
            group = sectools.GROUP_TITLES[tool.group] if tool else ""
            self.status.setText("" if tool is None else f"{group}. Installed." if here else f"{group}. Not installed.")
            self.help_b.setVisible(here)
            self.add_b.setVisible(bool(feature) and callable(getattr(win, "show_decoder_feature", None)))
            self.add_b.setText(f"Find the {group.lower()} tools in Settings > Features")
            self.forget_b.setVisible(bool(sectools.load_recent(recent_path())))
            if tool is None:
                return
            if tool.note:
                self.preset_box.addWidget(words(tool.note, True))
            for preset in sectools.presets_for(tool.key):
                button = self.button(preset.title, lambda p=preset: self.type_preset(p))
                button.setEnabled(here)
                button.setAccessibleDescription(sectools.preview(preset))
                self.preset_box.addWidget(button)
                self.preset_box.addWidget(words(sectools.preview(preset), True))
                self.presets.append((preset, button))
            style.crisp_fonts(self)

        # ---- what the buttons do
        def add_group(self):
            tool = self.tool()
            feature = sectools.missing_feature(tool, self.installed) if tool else ""
            if feature:
                win.show_decoder_feature(feature)   # shows its row; only Add there starts an install

        def open_help(self):
            from . import terminal
            tool = self.tool()
            program = self.installed.get(tool.key) if tool else None
            if program is None:
                return
            page = self.terminal()
            if page is not None:
                page.open_with(sectools.help_argv(tool, program, terminal.shell_command()[0]))

        def terminal(self):
            page = terminal_page(win)
            if page is not None:
                return page
            if "Terminal" in getattr(win, "names", ()):
                win.say("The terminal could not start. The Terminal tab says why.", 8)
            elif getattr(win, "terminal_on", False):
                win.say("The Terminal tab is hidden by the current kit mode.", 8)
            elif dialogs.confirm(self, "This needs the Terminal tab, which is not installed. Open its row in "
                                       "Settings > Features?", TAB, yes="Open Settings"):
                win.show_decoder_feature("terminal")
            return None

        def ask_field(self, field, recent):
            """One field's value, checked, or None when the person backs out. Suggestions first, then typing."""
            title, question = sectools.FIELDS[field]
            offered = sectools.suggestions(field, *self.kit, recent=recent)
            if offered:
                rows = [dialogs.MenuOption(value, value) for value in offered]
                value = dialogs.menu(self, rows + [dialogs.MenuOption("Type something else", OTHER)], title, question)
                if value is None or value != OTHER:
                    return value
            text, wrong = "", ""
            while True:
                text = dialogs.prompt(self, (wrong + " " if wrong else "") + question, title, initial=text, ok="Next")
                if text is None:
                    return None
                value, wrong = sectools.check_field(field, text)
                if not wrong:
                    return value

        def type_preset(self, preset):
            """Ask for the fields, then type the line at a fresh prompt. It is never run from here."""
            program = self.installed.get(preset.tool)
            if program is None:
                return
            recent, values = sectools.load_recent(recent_path()), {}
            for field in sectools.fields_of(preset):
                values[field] = self.ask_field(field, recent)
                if values[field] is None:
                    return
            try:
                line = sectools.typed_text(preset, values, program)
            except ValueError as error:             # a file taken away while the questions were being answered
                win.say(str(error), 8)
                return
            page = self.terminal()
            if page is None:
                return
            if not page.type_text(line):
                win.say("The command could not be typed.", 8)
                return
            for field, value in values.items():
                recent = sectools.remember(recent, field, value)
            if values:
                self.forget_b.setVisible(sectools.save_recent(recent_path(), recent))
            win.say("Typed, not run. Read it, then press Enter to run it.", 8)

        def forget(self):
            if not sectools.save_recent(recent_path(), {}):
                win.say("What you typed before could not be removed.", 8)
            self.show_tool()

    page = Page()
    panel_widgets.dress_cards(page)
    style.crisp_fonts(page)
    return page
