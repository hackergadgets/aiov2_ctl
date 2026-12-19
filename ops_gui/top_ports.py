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


def edit(win):
    from PyQt6.QtWidgets import (QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel,
                                 QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)
    from . import data, dialogs

    stored = win.settings.get("edge_glow_top", DEFAULT)
    rows = stored if valid(stored) else []
    box = QDialog(win)
    box.setWindowTitle("Top antenna sockets")
    dialogs.opaque_panel(box)
    layout = QVBoxLayout(box)
    layout.setSpacing(5)
    note = QLabel("Match your cables from left to right. Positions are pixels on a 1280 px screen. "
                  "Lights show radio activity, not antenna attachment. Wi-Fi traffic is shared.")
    note.setWordWrap(True)
    layout.addWidget(note)
    count = QComboBox()
    count.setAccessibleName("Mount size")
    for n in (0, 4, 7):
        count.addItem(f"{n} sockets" if n else "Hidden", n)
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
            grid.addWidget(widget, i, col)

    def resize_rows():
        size = count.currentData()
        for i, widgets in enumerate(controls):
            for widget in widgets:
                widget.setVisible(i < size)
            if i < size:
                widgets[2].setValue(rows[i][1] if size == len(rows) else CENTRES[size][i])
        scroll.setVisible(bool(size))
        grid.activate()
        box.resize(box.width(), min(win.height() - 20, 195 + size * 54))

    def save():
        new = [[radio.currentData(), pos.value()] for _, radio, pos in controls[:count.currentData()]]
        if not valid(new):
            dialogs.info(box, "Set centres from left to right, at least 64 pixels apart.")
            return
        if not data.save_settings(dict(data.load_settings(), edge_glow_top=new)):
            dialogs.info(box, "Cannot save top sockets. Check the settings file.")
            return
        win.settings["edge_glow_top"] = new
        if getattr(win, "edge_overlay", None) is not None:
            win.refresh_edge_ports()
        box.accept()

    actions = QHBoxLayout()
    layout.addLayout(actions)
    cancel, apply = QPushButton("Cancel"), QPushButton("Save layout")
    cancel.clicked.connect(box.reject)
    cancel.setDefault(True)
    apply.clicked.connect(save)
    actions.addWidget(cancel)
    actions.addWidget(apply)
    box.setFixedWidth(min(600, win.width() - 24))
    count.currentIndexChanged.connect(resize_rows)
    resize_rows()
    box.exec()
