"""User-wired top antenna sockets. Linux reports radio activity, not coax routing."""

LABELS = {"": "Unused", "wifi": "Wi-Fi", "gps": "GPS", "lora": "LoRa", "sdr": "SDR", "bt": "Bluetooth"}
COLOURS = {"wifi": "#3fe0d0", "gps": "#62e06b", "lora": "#ffbc4c", "sdr": "#c995ef", "bt": "#6ab5ff"}
# Suggested centres only, measured from the left of the screen in landscape.
CENTRES = {4: (160, 480, 800, 1120), 7: (64, 243, 410, 576, 755, 960, 1203)}
DEFAULT = [["wifi", 160], ["gps", 480], ["lora", 800], ["sdr", 1120]]


def valid(rows):
    return (isinstance(rows, list) and len(rows) in (0, 4, 7)
            and all(isinstance(r, list) and len(r) == 2 and isinstance(r[0], str) and r[0] in LABELS
                    and type(r[1]) is int and 32 <= r[1] <= 1248 for r in rows)
            and all(b[1] - a[1] >= 64 for a, b in zip(rows, rows[1:])))


def ports(rows):
    if not valid(rows):
        return ()
    return tuple({"id": role, "edge": "top", "offset": centre - 32, "length": 64,
                  "role": "data-out" if role in ("wifi", "lora") else "data-in", "colour": COLOURS[role]}
                 for role, centre in rows if role)


def suggest(snapshot, root=None):
    """Use the board profile even for powered-off receivers. Never probe an RF path."""
    from pathlib import Path
    from .port_activity import _children
    root = Path("/sys") if root is None else root
    phys = _children(root / "class/ieee80211")
    radios = set()
    if phys or any((n / "wireless").is_dir() for n in _children(root / "class/net")):
        radios.add("wifi")
    rails = snapshot.get("rails") or {}
    if isinstance(rails, dict):
        radios.update(k for k in ("sdr", "gps", "lora") if k.upper() in rails)
    if snapshot.get("board_profile") == "v2":
        radios.update(("sdr", "gps", "lora"))
    if _children(root / "class/bluetooth"):
        radios.add("bt")
    proposal = [list(row) for row in DEFAULT]
    if len(phys) > 1:
        roles = ["wifi", "gps", "lora", "sdr", "wifi", "wifi", ""]
        if "bt" in radios:
            roles[-1] = "bt"
        proposal = [[role, x] for role, x in zip(roles, CENTRES[7])]
    return proposal, [label for role, label in LABELS.items() if role in radios]


def move(rows, index, centre, *, swap=True):
    """Moving over another socket swaps roles. The fixed cable centres remain in order."""
    result = [r.copy() for r in rows]
    nearest = min(range(len(rows)), key=lambda i: abs(rows[i][1] - centre))
    if swap and nearest != index and abs(rows[nearest][1] - centre) < 32:
        result[index][0], result[nearest][0] = rows[nearest][0], rows[index][0]
    else:
        low = rows[index - 1][1] + 64 if index else 32
        high = rows[index + 1][1] - 64 if index + 1 < len(rows) else 1248
        if low <= high:
            result[index][1] = max(low, min(high, centre))
    return result


def preview_strip(read, write, read_left=None, write_left=None):
    from PyQt6.QtCore import QRect, Qt
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import QWidget
    from . import style

    class Strip(QWidget):
        drag = None

        def __init__(self):
            super().__init__()
            self.setAccessibleName("Top and left sockets" if read_left else "Top sockets, left to right")
            self.setFixedHeight(160 if read_left else 64)
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.setToolTip("Drag to position. Drop onto another socket to swap.")

        def centre(self, event):
            return round(event.position().x() * 1280 / max(1, self.width()))

        def left_marker(self):
            # One preview pixel per unit of the 80..136 vertical adjustment.
            centre = read_left()[1] if read_left else 80
            return QRect(4, 61 + centre - 80, 204, 38)

        def top_marker(self, rows, i):
            centre = rows[i][1]
            x = round(centre * self.width() / 1280)
            gap = min((abs(r[1] - centre) for j, r in enumerate(rows) if i != j), default=1280)
            wide = gap * self.width() >= 122 * 1280 and 59 <= x <= self.width() - 59
            w = 114 if wide else min(46, int(self.width() / 22))
            return QRect(x - w // 2, 14, w, 42)

        def top_at(self, rows, point):
            for i in range(len(rows)):
                rect = self.top_marker(rows, i)
                stem = QRect(rect.x() + rect.width() // 2 - 2, 0, 4, 17)
                if rect.contains(point) or stem.contains(point):
                    return i
            return None

        def mousePressEvent(self, event):
            if event.button() != Qt.MouseButton.LeftButton:
                return
            rows = read()
            left = read_left() if read_left else None
            point = event.position().toPoint()
            if left and self.left_marker().contains(point):
                self.drag = (rows, left, None, left[1] - point.y())
            else:
                i = self.top_at(rows, point)
                if i is not None:
                    self.drag = (rows, left, i, rows[i][1] - self.centre(event))
            if self.drag:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)

        def mouseMoveEvent(self, event):
            if not self.drag:
                return
            rows, left, i, delta = self.drag
            point = event.position().toPoint()
            result = [row.copy() for row in rows]
            side = left.copy() if left else None
            # Always preview from the press snapshot, including when crossing
            # another marker on the way to the final drop.
            target = self.top_at(rows, point)
            if i is None:
                if target is not None:
                    result[target][0], side[0] = side[0], result[target][0]
                else:
                    side[1] = max(80, min(136, point.y() + delta))
            elif side and self.left_marker().contains(point):
                result[i][0], side[0] = side[0], result[i][0]
            elif target is not None and target != i:
                result[i][0], result[target][0] = result[target][0], result[i][0]
            elif not side or point.y() < 60:
                result = move(rows, i, self.centre(event) + delta, swap=False)
            if side:
                write_left(side)
            write(result)

        def mouseReleaseEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton and self.drag:
                self.mouseMoveEvent(event)
                self.drag = None
                self.setCursor(Qt.CursorShape.OpenHandCursor)

        def paintEvent(self, event):
            q = QPainter(self)
            tokens = style.TOKENS[style.theme()]
            q.fillRect(0, 2, self.width(), 2, QColor(tokens["accent"]))
            rows = read()
            for i, (role, _) in enumerate(rows):
                rect = self.top_marker(rows, i)
                w = rect.width()
                text = f"{i + 1} {LABELS.get(role, 'Unused')}" if w == 114 else str(i + 1)
                x = rect.x() + w // 2
                q.fillRect(x - 2, 0, 4, 17, QColor(tokens["text"]))
                q.fillRect(rect, QColor(tokens["panel"]))
                q.setPen(QColor(COLOURS.get(role, tokens["text"])))
                q.drawRect(rect)
                q.setPen(QColor(tokens["text"]))
                q.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                           q.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, w - 4))
            if read_left:
                role, centre = read_left()
                rect = self.left_marker()
                q.fillRect(rect, QColor(tokens["panel"]))
                q.setPen(QColor(COLOURS.get(role, tokens["text"])))
                q.drawRect(rect)
                q.setPen(QColor(tokens["text"]))
                text = f"Left · {LABELS.get(role, 'Unused')} · {centre}"
                q.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                           q.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, rect.width() - 4))
            q.end()

    return Strip()


def edit(win):
    from PyQt6.QtWidgets import (QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel,
                                 QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)
    from . import data, dialogs

    proposal, detected = suggest(getattr(win, "snap", None) or {})
    stored = win.settings.get("edge_glow_top", proposal)
    rows = stored if valid(stored) else []

    def valid_side(side):
        return (isinstance(side, list) and len(side) == 2 and isinstance(side[0], str)
                and side[0] in LABELS and type(side[1]) is int and 80 <= side[1] <= 136)

    left = win.settings.get("edge_glow_left")
    box = QDialog(win)
    box.setWindowTitle("Top and left antenna sockets")
    dialogs.opaque_panel(box)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 4, 0, 6)
    layout.setSpacing(5)
    note = QLabel("Drag top markers sideways or the left marker up and down. Drop on another to swap. "
                  "Cable order is a suggestion. Detected radios include " + (", ".join(detected) or "no confirmed devices"))
    note.setWordWrap(True)
    layout.addWidget(note)
    count = QComboBox()
    count.setAccessibleName("Mount size")
    for n in (0, 4, 7):
        count.addItem(f"{n} sockets" if n else "No top sockets", n)
    count.setCurrentIndex(count.findData(len(rows)))
    layout.addWidget(count)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    body = QWidget()
    scroll.setWidget(body)
    grid = QGridLayout(body)
    grid.setVerticalSpacing(3)
    layout.addWidget(scroll)
    controls = []
    for i in range(7):
        name = QLabel(f"{i + 1}")
        radio = QComboBox()
        for role, label in LABELS.items():
            radio.addItem(label, role)
        radio.setAccessibleName(f"Socket {i + 1} radio")
        pos = QSpinBox()
        pos.setRange(32, 1248)
        pos.setSuffix(" px")
        pos.setAccessibleName(f"Socket {i + 1} centre")
        if i < len(rows):
            radio.setCurrentIndex(radio.findData(rows[i][0]))
        controls.append((name, radio, pos))
        for col, widget in enumerate(controls[-1]):
            grid.addWidget(widget, i + 1, col)

    side_radio = QComboBox()
    side_radio.setAccessibleName("Left socket radio")
    for role, label in LABELS.items():
        side_radio.addItem(label, role)
    side_pos = QSpinBox()
    side_pos.setRange(80, 136)
    side_pos.setSuffix(" / 480")
    side_pos.setAccessibleName("Left socket centre from top in 480ths of height")
    grid.addWidget(QLabel("Left"), 0, 0)
    grid.addWidget(side_radio, 0, 1)
    grid.addWidget(side_pos, 0, 2)

    def read_left():
        return [side_radio.currentData(), side_pos.value()]

    def write_left(value):
        side_radio.setCurrentIndex(side_radio.findData(value[0]))
        side_pos.setValue(value[1])

    write_left(left if valid_side(left) else ["", 100])

    def read():
        return [[radio.currentData(), pos.value()] for _, radio, pos in controls[:count.currentData()]]

    def write(values):
        for (_, radio, pos), (role, centre) in zip(controls, values):
            radio.setCurrentIndex(radio.findData(role))
            pos.setValue(centre)

    strip = preview_strip(read, write, read_left, write_left)
    side_radio.currentIndexChanged.connect(lambda _: strip.update())
    side_pos.valueChanged.connect(lambda _: strip.update())
    layout.insertWidget(0, strip)
    for _, radio, pos in controls:
        radio.currentIndexChanged.connect(lambda _: strip.update())
        pos.valueChanged.connect(lambda _: strip.update())

    def resize_rows():
        strip.drag = None
        strip.update()
        size = count.currentData()
        for i, widgets in enumerate(controls):
            for widget in widgets:
                widget.setVisible(i < size)
            if i < size:
                widgets[2].setValue(rows[i][1] if size == len(rows) else CENTRES[size][i])
        grid.activate()
        box.resize(box.width(), min(win.height() - 20, 375 + size * 54))

    def save():
        new = read()
        side = read_left()
        if not valid_side(side):
            dialogs.info(box, "Choose a left socket and a centre between 80 and 136.")
            return
        if not valid(new):
            dialogs.info(box, "Set centres from left to right, at least 64 pixels apart.")
            return
        if not data.save_settings(dict(data.load_settings(), edge_glow_top=new, edge_glow_left=side)):
            dialogs.info(box, "Cannot save sockets. Check the settings file.")
            return
        win.settings.update(edge_glow_top=new, edge_glow_left=side)
        if getattr(win, "edge_overlay", None) is not None:
            win.refresh_edge_ports()
        box.accept()

    actions = QHBoxLayout()
    layout.addLayout(actions)
    cancel, apply = QPushButton("Cancel"), QPushButton("Save layout")
    cancel.clicked.connect(box.reject)
    cancel.setDefault(True)
    apply.clicked.connect(save)
    detect = QPushButton("Use suggestion")
    detect.setAutoDefault(False)

    def restore():
        count.setCurrentIndex(count.findData(len(proposal)))
        write(proposal)

    def seven_left():
        count.setCurrentIndex(count.findData(7))
        roles = ("wifi", "gps", "lora", "", "wifi", "wifi", "bt")
        write(list(zip(roles, CENTRES[7])))
        write_left(["sdr", 100])

    preset = QPushButton("7 top + left SDR")
    preset.setAutoDefault(False)
    preset.clicked.connect(seven_left)
    actions.addWidget(preset)
    detect.clicked.connect(restore)
    actions.addWidget(detect)
    actions.addWidget(cancel)
    actions.addWidget(apply)
    box.setFixedWidth(win.width())
    count.currentIndexChanged.connect(resize_rows)
    resize_rows()
    box.exec()
