"""
Which firmware the uConsole's own keyboard is running, read from the USB listing in /sys (#550).

It only reads. Nothing here writes to the keyboard, and nothing from any firmware is included: the ids and
the key names are facts, each with the page it came from. Anything that does not match is "unknown".

Credit: j1n6 (beams on the ClockworkPi forum) for the QMK firmware and its guide, and Lockranore for the
recovery steps in the forum topic below.
"""
import time
from pathlib import Path

USB_DEVICES = "/sys/bus/usb/devices"
PROJECT_URL = "https://github.com/j1n6/qmk-uconsole"
RECOVERY_URL = PROJECT_URL + "#-recovery-unbricking-your-keyboard"
FORUM_URL = "https://forum.clockworkpi.com/t/new-qmk-firmware-trackball-guide-and-keyboard-diffuser/21521/19"

# 1eaf:0024 with the product "uConsole": https://forum.clockworkpi.com/t/qmk-firmware-for-uconsole-keyboard/14410/122
# The product name is set in ClockworkPi's own source, and the DevTerm shares the id with a different name:
# https://github.com/clockworkpi/uConsole/blob/master/Code/uconsole_keyboard/uconsole_keyboard.ino
STOCK = ("1eaf", "0024", "uConsole")
# https://github.com/j1n6/qmk-uconsole/blob/main/clockworkpi/uconsole/keyboard.json
# feed:0000 is a placeholder other home-made keyboards use too, so the name has to match as well.
QMK = ("feed", "0000", "uConsole Keyboard")
# The bootloader: https://forum.clockworkpi.com/t/keyboard-stuck-in-bootloader-mode/8830/3 and FORUM_URL.
UPDATE = ("1eaf", "0003")
SETTLE_S = 4            # QMK passes through update mode for 2 to 3 seconds as it restarts (PROJECT_URL)

TITLES = {
    "stock": "Stock ClockworkPi firmware",
    "qmk": "QMK firmware",
    "update": "Stuck in update mode",
    "unknown": "Not recognised",
}

# The same on both: the Fn layer in ClockworkPi's keymaps.ino and in the QMK keymap.c.
# https://github.com/clockworkpi/uConsole/blob/master/Code/uconsole_keyboard/keymaps.ino
# https://github.com/j1n6/qmk-uconsole/blob/main/clockworkpi/uconsole/keymaps/default/keymap.c
_SHARED = (
    ("Fn + 1 to 0, - and =", "F1 to F12"),
    ("Fn + D-pad", "Page Up, Page Down, Home and End"),
    ("Fn + Backspace", "Delete"),
    ("Fn + I", "Insert"),
    ("Fn + Tab", "Caps Lock"),
    ("Fn + Select, Fn + Start", "Print Screen, Pause"),
    ("Shift + Volume", "louder (Volume alone is quieter)"),
    ("Fn + Volume", "mute"),
    ("Fn + comma or full stop", "screen darker or brighter"),
    ("Fn + Space", "keyboard light"),
    ("Fn + Esc", "lock or unlock the keyboard"),
)
GUIDES = {
    # The wheel came to the stock source in August 2024, so an older keyboard may not have it:
    # https://github.com/clockworkpi/uConsole/commits/master/Code/uconsole_keyboard/trackball.ino
    "stock": (
        ("Hold Select + roll the ball", "scroll up and down (firmware from August 2024 on)"),
        ("Switch 2 on the back", "A, B, X, Y and Start as gamepad buttons or as keys"),
    ) + _SHARED,
    # https://github.com/j1n6/qmk-uconsole#-special-key-behaviors
    "qmk": (
        ("Hold Select + roll the ball", "scroll in any direction"),
        ("Hold Select + press the ball", "precision mode on or off"),
        ("Fn + G", "gamepad mode on or off"),
        ("Hold Y or B + D-pad", "move the pointer, outside gamepad mode"),
        ("Fn + T + H", "tap and hold for capitals, on or off (not in every build)"),
        ("Left Alt + Right Alt + Start", "update mode, for changing the firmware"),
    ) + _SHARED,
}
QMK_NOTE = "These are the keys of j1n6's current version. An older or different QMK build may not have them all."

# In order, from RECOVERY_URL (waiting, restarting, S1) and FORUM_URL (switch 2).
RECOVERY = (
    "Wait ten seconds and check again. QMK passes through update mode for a moment each time it restarts.",
    "Restart the uConsole. Use a USB keyboard or SSH until the built-in one is back.",
    "If it is still stuck, its firmware has to be written again. Open the recovery guide first, and power off before "
    "you open the case.",
    "The guide's way: with the keyboard out and joined to the uConsole by a micro USB cable, bridge the S1 "
    "contacts on its board so the green light flashes, then run ClockworkPi's own flash program. It can take "
    "several tries.",
    "Lockranore's way, if that fails: set switch 2 on the back of the keyboard to on, so its light flashes "
    "steadily, write the firmware, then power off and set the switch back to off.",
)
UPDATE_NOTE = ("Another Maple or STM32 board plugged in over USB can look the same. If your keyboard works, "
               "it is that board and not the keyboard.")


def read_devices(root=USB_DEVICES):
    """Every USB device as (vendor, product id, product name). Interfaces have no idVendor and drop out."""
    found = []
    try:
        entries = sorted(Path(root).iterdir())
    except OSError:
        return found
    for entry in entries:
        values = []
        for name in ("idVendor", "idProduct", "product"):
            try:
                values.append((entry / name).read_text(encoding="utf-8", errors="replace").strip())
            except OSError:
                values.append("")
        if values[0] and values[1]:
            found.append((values[0].lower(), values[1].lower(), values[2]))
    return found


def identify(devices):
    """stock, qmk, update or unknown. A working keyboard wins: update mode is then some other board."""
    devices = list(devices)
    working = [kind for kind, known in (("stock", STOCK), ("qmk", QMK)) if known in devices]
    if working:
        return working[0] if len(working) == 1 else "unknown"
    return "update" if any(d[:2] == UPDATE for d in devices) else "unknown"


def detect(root=USB_DEVICES):
    return identify(read_devices(root))


def detect_settled(root=USB_DEVICES, sleep=time.sleep):
    """Look twice before saying it is stuck, as a restarting keyboard is in update mode for a moment."""
    kind = detect(root)
    if kind == "update":
        sleep(SETTLE_S)
        kind = detect(root)
    return kind


def summary(kind):
    return {
        "stock": "The built-in keyboard has the stock ClockworkPi firmware.",
        "qmk": "The built-in keyboard has QMK firmware.",
        "update": "The built-in keyboard looks stuck in update mode, so its keys and trackball do nothing.",
    }.get(kind, "I cannot tell which firmware the built-in keyboard has.")


def doctor(kind):
    """The --doctor lines. The steps are printed in full, as a stuck keyboard is often read about over SSH."""
    if kind == "update":
        steps = " ".join(f"{n}. {step}" for n, step in enumerate(RECOVERY, 1))
        return [("warn", f"Keyboard: {summary(kind)} {UPDATE_NOTE} {steps} Guide: {RECOVERY_URL}")]
    where = " Keys: Settings, Keyboard in the app." if kind in GUIDES else ""
    return [("ok" if kind in GUIDES else "info", f"Keyboard: {summary(kind)}{where}")]


def build_settings(win, page, columns, card, label, button, open_url, detector=None):
    """The Keyboard page in Settings. Returns (page, refresh)."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

    detector = detector or detect
    scroll, lay = page()
    left, right = columns(lay)

    def scroll_step(direction):
        """The keys are only words, so the D-pad scrolls them from the buttons. At the bottom it
        stays put; at the top it is False, so the highlight can leave."""
        bar = scroll.verticalScrollBar()
        was = bar.value()
        if direction in ("up", "down"):
            step = max(40, scroll.viewport().height() // 2)
            bar.setValue(was + (step if direction == "down" else -step))
        return bar.value() != was or (direction == "down" and bar.maximum() > 0)

    def link(text, url):
        b = button(text)
        b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        b.clicked.connect(lambda: open_url(url))
        return b

    v = card("Keyboard firmware", left)
    title = label("")
    says = label("", True)
    v.addWidget(title)
    v.addWidget(says)
    again = button("Check again")
    again.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    project = link("QMK firmware page", PROJECT_URL)
    again.nav_move = project.nav_move = scroll_step
    row = QHBoxLayout()
    row.addWidget(again)
    row.addWidget(project)
    row.addStretch(1)
    v.addLayout(row)
    v.addWidget(label("The QMK firmware is by j1n6. It is a separate project and I only link to it. This app "
                      "never writes firmware to your keyboard.", True))
    left.addStretch(1)

    v = card("Keys and help", right)
    parts = {}
    for kind, rows in GUIDES.items():
        parts[kind] = QWidget()
        grid = QGridLayout(parts[kind])
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setColumnStretch(0, 2)
        grid.setColumnStretch(1, 3)
        for n, (keys, does) in enumerate(rows):
            grid.addWidget(label(keys), n, 0)
            grid.addWidget(label(does, True), n, 1)
        if kind == "qmk":
            grid.addWidget(label(QMK_NOTE, True), len(rows), 0, 1, 2)
    parts["update"] = QWidget()
    steps = QVBoxLayout(parts["update"])
    steps.setContentsMargins(0, 0, 0, 0)
    for n, step in enumerate(RECOVERY, 1):
        steps.addWidget(label(f"{n}. {step}"))
    steps.addWidget(label(UPDATE_NOTE, True))
    row = QHBoxLayout()
    row.addWidget(link("Recovery guide", RECOVERY_URL))
    row.addWidget(link("Lockranore's steps", FORUM_URL))
    row.addStretch(1)
    steps.addLayout(row)
    parts["unknown"] = label("The keys are shown here once I recognise the keyboard.", True)
    for part in parts.values():
        part.hide()
        v.addWidget(part)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh():
        kind = detector()
        for lab, text in ((title, TITLES[kind]), (says, summary(kind))):
            if lab.text() != text:
                lab.setText(text)
        for name, part in parts.items():
            part.setVisible(name == kind)

    again.clicked.connect(refresh)
    return scroll, refresh
