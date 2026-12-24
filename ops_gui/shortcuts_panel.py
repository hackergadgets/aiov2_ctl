"""A grid of bookmarks for visible Ops tabs. Only an explicit press navigates."""

KEY = "shortcut_slots"
TAB = "Shortcuts"
PREFERRED = ("GPS", "Radio", "Decoders", "Files", "Media", "Local AI", "Map", "Apps", "Settings")
MAX_ROWS = 32


def defaults(names):
    ordered = list(dict.fromkeys(name for name in (*PREFERRED, *names) if name in names and name != TAB))
    return (ordered + [""] * 9)[:9]


def slots(settings, names):
    saved = settings.get(KEY)
    if not isinstance(saved, list) or not 9 <= len(saved) <= 3 * MAX_ROWS or len(saved) % 3:
        return defaults(names)
    return [s if isinstance(s, str) and s != TAB and len(s) <= 128 and s.isprintable() else "" for s in saved]


def build_panel(win):
    from PyQt6.QtCore import QRect, Qt
    from PyQt6.QtGui import QColor, QPainter, QPixmap
    from PyQt6.QtWidgets import (
        QAbstractButton, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
        QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
    )
    from . import apps, data, dialogs, rail_links, resources, style, tool_index, tour_keys

    gap = 8
    descriptions = {entry.tab: entry.text for entry in tool_index.ENTRIES if entry.group == "tab"}
    descriptions.update((entry.name, entry.text) for entry in tool_index.ENTRIES if entry.name in data.MERGED_TABS)
    icons = {}

    def rail_off(name):
        """The rail label when this shortcut's tab is hidden only because its rail is off, else ''."""
        if not name or not callable(getattr(win, "open_tab", None)):
            return ""
        offer = resources.tab_offer(name, win.names, (getattr(win, "snap", None) or {}).get("rails"))
        return offer["label"] if offer["kind"] == "rail_on" else ""

    def icon(name):
        if name not in icons:
            key = {"Local AI": "Terminal", "AI Console": "Terminal", "Map": "GPS"}.get(name, name)
            icons[name] = QPixmap(data.tab_icon_path(key, 64) or data.tab_icon_path("Apps", 64) or "")
        return icons[name]

    class Tile(QAbstractButton):
        def __init__(self, index):
            super().__init__()
            self.index = index
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.customContextMenuRequested.connect(lambda _: page.choose(index))
            self.clicked.connect(lambda: page.activate(index))

        def keyPressEvent(self, event):
            key = Qt.Key
            if event.key() in (key.Key_Return, key.Key_Enter):
                self.click()
                return
            direction = {key.Key_Left: "left", key.Key_Right: "right",
                         key.Key_Up: "up", key.Key_Down: "down"}.get(event.key())
            if not direction:
                return super().keyPressEvent(event)
            dest = apps.grid_step(self.index, len(page.tiles), 3, direction)
            if dest is not None:
                page.tiles[dest].setFocus()
                page.scroll.ensureWidgetVisible(page.tiles[dest], 0, 0)
            elif direction == "up":
                page.edit.setFocus()

        def paintEvent(self, event):
            colours = style.TOKENS[style.theme()]
            selected = page.moving == self.index
            focus = selected or self.hasFocus() or self.underMouse()
            p = QPainter(self)
            depth = 4 if style.DEPTH_CONTROLS else 0
            w, h = self.width(), self.height() - depth
            if depth:
                p.fillRect(4, 6, w - 8, h + depth - 6, QColor(colours["border"]))
                if self.isDown():
                    p.translate(0, depth)
            edge = QColor(colours["accent" if focus else "border"])
            fill = QColor(colours["row" if focus or self.isDown() else "card"])
            for inset, colour in ((0, edge), (3 if focus else 2, fill)):
                p.fillRect(inset + 4, inset, w - 2 * inset - 8, h - 2 * inset, colour)
                p.fillRect(inset, inset + 4, w - 2 * inset, h - 2 * inset - 8, colour)
            size = 64 if h >= 110 else 32
            x = 24 if size == 64 else 16
            name = page.values[self.index]
            live = name in page.names and bool(name)
            if live:
                p.drawPixmap(QRect(x, (h - size) // 2, size, size), icon(name))
            else:
                p.setPen(QColor(colours["muted"]))
                p.setFont(style.pixel_font(32))
                p.drawText(QRect(x, 0, size, h), Qt.AlignmentFlag.AlignCenter, "+")
            start = x * 2 + size
            label = name if live else ("Unavailable" if name else "Add shortcut")
            if name and not live and rail_off(name):
                label = f"{name}: rail off"
            width = max(0, w - start - 60)
            p.setPen(QColor(colours["text" if live else "muted"]))
            for px in (32, 24, 16) if h >= 110 else (24, 16):
                p.setFont(style.pixel_font(px))
                if p.fontMetrics().horizontalAdvance(label) <= width:
                    break
            p.drawText(QRect(start, 0, width, h), Qt.AlignmentFlag.AlignVCenter,
                       p.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, width))
            p.setFont(style.pixel_font(16))
            p.setPen(QColor(colours["toast_info" if page.editing or selected else "muted"]))
            p.drawText(QRect(w - 56, 0, 40, h), Qt.AlignmentFlag.AlignCenter,
                       "Move" if selected else "Edit" if page.editing else f"{self.index + 1:02}")
            p.end()

    class View(QScrollArea):
        def resizeEvent(self, event):
            super().resizeEvent(event)
            page.fit()

    class Page(QWidget):
        editing = False
        moving = None
        names = ()
        values = None

        def paintEvent(self, event):
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(style.TOKENS[style.theme()]["bg"]))
            p.end()

        def setup(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(10, 6, 10, 8)
            root.setSpacing(gap)
            bar = QHBoxLayout()
            root.addLayout(bar)
            self.heading = QLabel("Shortcuts")
            self.heading.setObjectName("title")
            bar.addWidget(self.heading, 1)
            self.edit, self.add, self.reset = [QPushButton(t) for t in ("Edit", "Add row", "Reset")]
            self.edit.clicked.connect(lambda: self.mode(not self.editing))
            self.add.clicked.connect(self.add_row)
            self.reset.clicked.connect(self.restore)
            for button in (self.add, self.reset, self.edit):
                bar.addWidget(button)
            self.scroll = View()
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroll.setWidgetResizable(True)
            self.body = QWidget()
            self.grid = QGridLayout(self.body)
            self.grid.setContentsMargins(0, 0, 0, 0)
            self.grid.setSpacing(gap)
            self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
            for col in range(3):
                self.grid.setColumnStretch(col, 1)
            self.tiles = []
            self.scroll.setWidget(self.body)
            root.addWidget(self.scroll, 1)
            self.refresh()

        def fit(self):
            height = max(48, (self.scroll.viewport().height() - 2 * gap) // 3)
            for tile in self.tiles:
                tile.setFixedHeight(height)
            self.body.setMinimumHeight((height + gap) * (len(self.tiles) // 3) - gap)
            self.grid.setGeometry(self.body.rect())

        def refresh(self):
            names = tuple(n for n in win.names if n != TAB)
            values = slots(win.settings, names)
            names += tuple(n for n in data.MERGED_TABS if rail_links.section_here(win, n))   # a tile saved for one still opens it
            if self.values == values and self.names == names:
                return
            self.moving = None
            self.values, self.names = values, names
            while len(self.tiles) > len(values):
                tile = self.tiles.pop()
                self.grid.removeWidget(tile)
                tile.hide()
                tile.deleteLater()
            while len(self.tiles) < len(values):
                index = len(self.tiles)
                tile = Tile(index)
                self.grid.addWidget(tile, *divmod(index, 3))
                self.tiles.append(tile)
            self.fit()
            self.mode(self.editing)

        def mode(self, editing, moving=None):
            self.editing, self.moving = editing, moving
            self.heading.setText(f"Swap slot {moving + 1} with…" if moving is not None
                                 else "Choose a shortcut to edit" if editing else "Shortcuts")
            self.edit.setText("Done" if editing else "Edit")
            for button in (self.add, self.reset):
                button.setVisible(editing and moving is None)
            self.add.setEnabled(len(self.values) < MAX_ROWS * 3)
            tour_keys.size_tour_keys(self.add, self.reset, self.edit)
            for tile, name in zip(self.tiles, self.values):
                live = name and name in self.names
                rail = "" if live else rail_off(name)
                title = name if live else f"{name}: rail off" if rail else "Unavailable" if name else "Add shortcut"
                verb = ("Swap with" if moving is not None else "Edit" if editing or not (live or rail)
                        else "Open" if live else "Turn on the rail for")
                tile.setAccessibleName(f"{verb} {tile.index + 1} · {title}")
                tile.setToolTip(descriptions.get(name, name) if live
                                else f"Needs the {rail} rail. Press to turn it on." if rail
                                else "Choose a visible tab")
                tile.update()

        def save(self, values):
            current = data.load_settings()
            if values is None:
                current.pop(KEY, None)
            else:
                current[KEY] = values
            if not data.save_settings(current):
                dialogs.info(self, "Could not confirm saving shortcuts. Please try again.")
                return False
            if values is None:
                win.settings.pop(KEY, None)
            else:
                win.settings[KEY] = values
            self.refresh()
            return True

        def restore(self):
            if dialogs.confirm(self, "Replace your shortcuts and extra rows with the default grid?", yes="Reset"):
                self.save(None)

        def add_row(self):
            if len(self.values) < 3 * MAX_ROWS and self.save(self.values + [""] * 3):
                self.grid.activate()
                self.tiles[-3].setFocus()
                self.scroll.ensureWidgetVisible(self.tiles[-1], 0, 0)

        def activate(self, index):
            name = self.values[index]
            if self.moving is not None:
                src = self.moving
                updated = self.values.copy()
                updated[src], updated[index] = updated[index], updated[src]
                if updated == self.values or self.save(updated):
                    self.mode(True)
            elif not self.editing and name and name not in self.names and rail_off(name):
                win.open_tab(name)                  # asks the usual rail question; opens once the rail is up
            elif self.editing or not name or name not in self.names:
                self.choose(index)
            elif name in win.names:
                win.goto(win.names.index(name))
            elif rail_links.section_here(win, name):
                win.open_tab(name)
            else:
                self.refresh()

        def choose(self, index):
            original = self.values
            name = original[index]
            box = QDialog(self)
            box.setWindowTitle("Edit shortcut")
            dialogs.opaque_panel(box)
            layout = QVBoxLayout(box)
            layout.setContentsMargins(18, 16, 18, 16)
            layout.setSpacing(16)
            label = QLabel(f"Shortcut {index + 1}")
            label.setObjectName("title")
            layout.addWidget(label)
            picker = QComboBox()
            picker.setAccessibleName("Destination tab")
            picker.addItems(sorted((n for n in self.names if n in win.names), key=str.casefold))
            picker.setCurrentIndex(picker.findText(name))
            picker.setPlaceholderText("Choose a tab")
            layout.addWidget(picker)
            row = QHBoxLayout()
            layout.addLayout(row)
            move, clear, cancel, assign = [QPushButton(t) for t in ("Move", "Clear", "Cancel", "Assign")]
            tour_keys.size_tour_keys(move, clear, cancel, assign)
            for button in (move, clear, cancel, assign):
                row.addWidget(button)
                button.setAutoDefault(False)
            move.setEnabled(bool(name))
            clear.setEnabled(bool(name))
            assign.setEnabled(picker.currentIndex() >= 0)
            picker.currentIndexChanged.connect(lambda i: assign.setEnabled(i >= 0))
            cancel.clicked.connect(box.reject)
            assign.clicked.connect(box.accept)
            move.clicked.connect(lambda: box.done(2))
            clear.clicked.connect(lambda: box.done(3))
            result = box.exec()
            box.deleteLater()
            if self.values != original:
                return
            if result == 2:
                self.mode(True, index)
            elif result == 3 or (result == 1 and picker.currentText() in win.names):
                updated = self.values.copy()
                updated[index] = "" if result == 3 else picker.currentText()
                self.save(updated)

    page = Page()
    page.setup()
    return page
