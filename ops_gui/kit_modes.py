"""Per-user kit layouts. Hardware suggestions are display text only."""
import json
from pathlib import Path

from ops_agent.persistence import atomic_write_text
from .data import settings_path


MODES = {
    "aircraft": ("Aircraft", ("Map", "SDR"), "Suggested setup: SDR on, readsb running."),
    "mesh-only": ("Mesh only", ("LoRa", "Power"), "Suggested setup: LoRa on, mesh service running."),
    "walk-survey": ("Walk survey", ("GPS", "Map", "Offline maps"), "Suggested setup: GPS on, offline map ready."),
    "low-power": ("Low power", ("Power", "Home"), "Review unused rails and services in Power."),
}
TABS = ("Home", "Everything", "Map", "Offline maps", "Power", "GPS", "LoRa", "SDR", "Files", "Favourites")
OFF = "off"


def _path(key):
    if key not in MODES and key != "active":
        raise ValueError("Unknown kit mode")
    return Path(settings_path()).parent / "kit-modes" / (key + ".json")


def _read(key):
    try:
        with _path(key).open("rb") as stream:
            raw = stream.read(2049)
        return json.loads(raw) if len(raw) <= 2048 else None
    except (ValueError, RecursionError, OSError):
        return None


def active():
    key = _read("active")
    return key if isinstance(key, str) and key in MODES else OFF


def select(key):
    if key not in MODES and key != OFF:
        raise ValueError("Unknown kit mode")
    atomic_write_text(_path("active"), json.dumps(key), mode=0o600)


def _valid(tabs):
    return (isinstance(tabs, list) and 0 < len(tabs) <= len(TABS)
            and all(tab in TABS for tab in tabs) and len(set(tabs)) == len(tabs))


def save(key, tabs):
    if key not in MODES or not _valid(tabs):
        raise ValueError("Choose one or more different tabs from the list.")
    atomic_write_text(_path(key), json.dumps({"tabs": tabs}), mode=0o600)


def priority(key):
    doc = _read(key)
    tabs = doc.get("tabs") if isinstance(doc, dict) else None
    return tuple(tabs) if _valid(tabs) else MODES[key][1]


def layout(names, key):
    """Keep the normal landing tab and every availability gate."""
    if key == OFF or not names:
        return names
    first = [names[0]] + [tab for tab in priority(key) if tab in names[1:]]
    return first + [tab for tab in names if tab not in first]


def describe(key):
    if key == OFF:
        return "Usual tab order"
    title, _, note = MODES[key]
    return f"{title} • {', '.join(priority(key))}. {note}"


def main(args):
    if not args or args == ["list"]:
        print("Active layout:", active())
        for key in (*MODES, OFF):
            print(key, describe(key))
        return 0
    key = "-".join(" ".join(args).lower().split())
    try:
        select(key)
    except (ValueError, OSError) as exc:
        print(f"Could not select layout ({exc}). Use --mode list to see names.")
        return 1
    print(describe(key))
    print("Layout only. Rails and services are unchanged.")
    return 0


def tray_menu(parent, notify):
    from PyQt6.QtGui import QActionGroup
    menu = parent.addMenu("Kit modes (tabs only)")
    group = QActionGroup(menu)
    actions = {}

    def choose(key):
        try:
            select(key)
            notify(describe(key))
        except OSError as exc:
            notify(f"Could not save layout: {exc}")
        sync()

    def sync():
        actions[active()].setChecked(True)

    for key in (*MODES, OFF):
        action = menu.addAction(MODES[key][0] if key in MODES else "Usual tab order")
        action.setCheckable(True)
        group.addAction(action)
        action.triggered.connect(lambda checked=False, key=key: choose(key))
        actions[key] = action
    menu.aboutToShow.connect(sync)
    return menu


def editor(win, page, card, label, button):
    from PyQt6.QtWidgets import QComboBox, QLineEdit, QGridLayout
    scroll, body = page()
    controls = card("Kit modes", body)
    controls.addWidget(label("Move available tabs just after the first tab. Rails and services stay unchanged."))
    summary = label("")
    controls.addWidget(summary)
    grid = QGridLayout()
    controls.addLayout(grid)
    edit = card("Edit a layout", body)
    choice = QComboBox()
    field = QLineEdit()
    field.setAccessibleName("Priority tabs")
    field.setMaxLength(180)
    message = label("")
    edit.addWidget(choice)
    edit.addWidget(label("Enter tab names separated by commas. Choices include " + ", ".join(TABS) + "."))
    edit.addWidget(field)
    save_button = button("Save layout")
    edit.addWidget(save_button)
    edit.addWidget(message)
    body.addStretch(1)

    def sync():
        summary.setText("Current layout: " + describe(active()))

    def load():
        field.setText(", ".join(priority(choice.currentData())))
        message.clear()

    def apply(key):
        try:
            select(key)
        except OSError as exc:
            message.setText(f"Could not save layout: {exc}")
            return
        choice.setCurrentIndex(max(0, choice.findData(key)))
        message.clear()
        sync()
        win.rebuild_tabs()

    def commit():
        try:
            save(choice.currentData(), [tab.strip() for tab in field.text().split(",")])
        except (ValueError, OSError) as exc:
            message.setText(str(exc))
            return
        message.setText("Layout saved.")
        sync()
        win.rebuild_tabs()

    for i, key in enumerate((*MODES, OFF)):
        title = MODES[key][0] if key in MODES else "Usual tab order"
        if key in MODES:
            choice.addItem(title, key)
        pick = button(title)
        pick.clicked.connect(lambda checked=False, key=key: apply(key))
        grid.addWidget(pick, i // 2, i % 2)
    choice.setCurrentIndex(max(0, choice.findData(active())))
    choice.currentIndexChanged.connect(load)
    save_button.clicked.connect(commit)
    load()
    sync()
    return scroll, sync
