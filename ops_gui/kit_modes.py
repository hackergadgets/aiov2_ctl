"""Per-user layouts. Hardware setup is a separate, confirmed action every time."""
from contextlib import contextmanager
import json
import os
import stat
from pathlib import Path

from ops_agent.persistence import atomic_write_text
from .data import merged_order, settings_path
from . import kit_setup


MODES = {
    "aircraft": ("Aircraft", ("Map", "SDR")),
    "mesh-only": ("Mesh only", ("LoRa", "Power")),
    "walk-survey": ("Walk survey", ("GPS", "Map")),
    "low-power": ("Low power", ("Power", "Home")),
}
TABS = ("Home", "Shortcuts", "Tools", "Everything", "Map", "Power", "GPS", "LoRa", "SDR", "Files", "Favourites")
OFF = "off"
_MISSING = object()


def _path(key):
    if key not in MODES and key != "active":
        raise ValueError("Unknown kit mode")
    return Path(settings_path()).parent / "kit-modes" / (key + ".json")


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate layout field")
    return fields


def _open_layout(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _read_file(path):
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with open(path, "rb", opener=_open_layout) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            raw = stream.read(2049)
        return json.loads(raw, object_pairs_hook=_unique_fields) if len(raw) <= 2048 else None
    except FileNotFoundError:
        return _MISSING
    except (ValueError, RecursionError, OSError):
        return None


def _read(key):
    return _read_file(_path(key))


def _write_checked(key, value):
    path = _path(key)
    atomic_write_text(path, json.dumps(value), mode=0o600)
    # Read the actual file. Defaults may look identical to a failed save.
    if _read_file(path) != value:
        raise OSError("Could not verify the saved kit layout. Review Settings.")


def active():
    key = _read("active")
    return key if isinstance(key, str) and key in MODES else OFF


@contextmanager
def _layout_lock(key):
    import fcntl
    from ops_agent.persistence import ensure_directory

    # Atomic replacement changes the file inode. Hold its stable parent across
    # the comparison and publication without blocking a second editor's UI.
    parent = _path(key).parent
    ensure_directory(parent)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise OSError("Another kit layout change is being saved. Please try again.") from exc
        yield
    finally:
        os.close(directory)


def select(key):
    if key not in MODES and key != OFF:
        raise ValueError("Unknown kit mode")
    with _layout_lock("active"):
        _write_checked("active", key)


def _valid(tabs):
    return (isinstance(tabs, list) and 0 < len(tabs) <= len(TABS)
            and all(tab in TABS for tab in tabs) and len(set(tabs)) == len(tabs))


def save(key, tabs, setup=None, *, expected=None):
    """Publish one layout, returning the conflicting settings if the editor is stale."""
    if key not in MODES or not _valid(tabs):
        raise ValueError("Choose one or more different tabs from the list.")
    if setup is None:
        setup = kit_setup.OPTIONS[key][0]
    if setup not in (*kit_setup.OPTIONS[key], OFF):
        raise ValueError("Choose a listed setup.")
    with _layout_lock(key):
        if expected is not None:
            latest = _layout_settings(key)
            if latest != expected:
                return latest
        _write_checked(key, {"tabs": tabs, "setup": setup})


def _layout_settings(key):
    """Read tabs and hardware choice from the same revision of the layout."""
    choices = kit_setup.OPTIONS[key]
    defaults = MODES[key][1]
    doc = _read(key)
    if doc is _MISSING:
        return defaults, choices[0]
    if isinstance(doc, dict) and isinstance(doc.get("tabs"), list):
        doc["tabs"] = merged_order(doc["tabs"])                 # a layout saved when Offline maps was a tab
    if not isinstance(doc, dict) or not _valid(doc.get("tabs")):
        return defaults, OFF
    # Layout files from before hardware support only ever described tabs.
    value = doc.get("setup", OFF)
    return tuple(doc["tabs"]), value if value in choices else OFF


def setup_choice(key):
    return _layout_settings(key)[1]


def proposal(key):
    if key not in MODES:
        raise ValueError("Select a named kit mode.")
    tabs, setup = _layout_settings(key)
    if setup == OFF:
        raise ValueError("Hardware setup unavailable. Review the layout in Settings.")
    return (key, setup, tabs, active())


def question(plan):
    key, setup, tabs, _ = plan
    return (f"{MODES[key][0]} · {', '.join(tabs)}\n{kit_setup.DESCRIPTIONS[setup]}\n"
            "Other services and rails stay unchanged. Changes may remain if a later step fails. Apply now?")


def execute(plan):
    key, setup, _, _ = plan
    try:
        if proposal(key) != plan:
            return False, "The layout changed. Review it again."
        kit_setup.apply(setup)
        # Only serialise the final check and publication, never the hardware work.
        with _layout_lock("active"):
            if proposal(key) != plan:
                return False, "Setup applied but the layout changed during setup. Check Settings."
            _write_checked("active", key)
            if _layout_settings(key) != (plan[2], setup):
                return False, "Setup applied but the layout changed during selection. Check Settings."
    except (OSError, RuntimeError, ValueError) as exc:
        return False, f"Setup incomplete. {exc} Check Power and Services before retrying."
    return True, MODES[key][0] + " setup and layout applied."


def request_setup(parent, key, notify, busy=lambda: False):
    """Prompt on the Qt thread and run the confirmed controller work in a worker."""
    import threading
    from PyQt6.QtCore import QObject, pyqtSignal
    from . import dialogs

    class Completion(QObject):
        finished = pyqtSignal(str)

    if getattr(parent, "_setup_job", None) or busy():
        notify("Kit is busy. Finish the current operation first.")
        return
    try:
        plan = proposal(key)
    except (OSError, ValueError) as exc:
        notify(str(exc))
        return
    if dialogs.confirm(parent, question(plan), "Apply kit setup", yes="Apply now", default="no") is not True:
        return
    if getattr(parent, "_setup_job", None) or busy():
        notify("Kit state changed. Review the setup again.")
        return
    job = Completion(parent)
    parent._setup_job = job

    def finished(message):
        parent._setup_job = None
        job.deleteLater()
        notify(message)

    def work():
        try:
            _, message = execute(plan)
        except Exception:
            message = "Setup interrupted. Check Power and Services."
        try:
            job.finished.emit(message)
        except RuntimeError:
            pass  # the window has closed

    job.finished.connect(finished)
    try:
        threading.Thread(target=work, daemon=True).start()
    except RuntimeError:
        finished("Could not start setup.")


def priority(key):
    return _layout_settings(key)[0]


def current_layout():
    """Include edits to the selected layout even if its name has not changed."""
    key = active()
    return key, _layout_settings(key) if key != OFF else None


def layout(names, key, saved=None):
    """Keep the normal landing tab and every availability gate."""
    if key == OFF or not names:
        return names
    tabs = saved[0] if saved is not None else priority(key)
    first = [names[0]] + [tab for tab in tabs if tab in names[1:]]
    return first + [tab for tab in names if tab not in first]


def describe(key, saved=None):
    if key == OFF:
        return "Usual tab order"
    title = MODES[key][0]
    tabs, setup = saved if saved is not None else _layout_settings(key)
    note = "Optional setup: " + kit_setup.DESCRIPTIONS.get(setup, "Tabs only.")
    return f"{title} • {', '.join(tabs)}. {note}"


def main(args):
    if not args or args == ["list"]:
        print("Active layout:", active())
        print("Add --apply to review the saved setup. No hardware changes without confirmation.")
        for key in (*MODES, OFF):
            print(key, describe(key))
        return 0
    apply_setup = args[-1] == "--apply"
    key = "-".join(" ".join(args[:-1] if apply_setup else args).lower().split())
    if apply_setup:
        try:
            plan = proposal(key)
            print(question(plan))
            if input("Type APPLY to continue: ").strip() != "APPLY":
                print("Cancelled.")
                return 1
        except (EOFError, KeyboardInterrupt, OSError, ValueError) as exc:
            print(f"Setup cancelled. {exc}")
            return 1
        ok, message = execute(plan)
        print(message)
        return 0 if ok else 1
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
    menu = parent.addMenu("Kit modes")
    group = QActionGroup(menu)
    actions = {}
    setup_actions = {}

    def choose(key):
        try:
            select(key)
            notify(describe(key))
        except OSError as exc:
            notify(f"Could not save layout: {exc}")
        sync()

    def sync():
        actions[active()].setChecked(True)
        for key, item in setup_actions.items():
            item.setEnabled(setup_choice(key) != OFF)

    for key in (*MODES, OFF):
        if key == OFF:
            setup_menu = menu.addMenu("Apply setup and layout…")
            for name, (title, _) in MODES.items():
                item = setup_menu.addAction(title)
                setup_actions[name] = item
                item.triggered.connect(lambda checked=False, name=name: request_setup(menu, name, notify))
        action = menu.addAction(MODES[key][0] if key in MODES else "Usual tab order")
        action.setCheckable(True)
        group.addAction(action)
        action.triggered.connect(lambda checked=False, key=key: choose(key))
        actions[key] = action
    sync()
    menu.aboutToShow.connect(sync)
    return menu


def editor(win, page, card, label, button):
    from PyQt6.QtWidgets import QComboBox, QLineEdit, QGridLayout, QHBoxLayout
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
    setup = QComboBox()
    setup.setAccessibleName("Optional hardware setup")
    setup.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    edit.addWidget(label("Optional setup. Save your choice, then use Apply setup and layout to review it."))
    edit.addWidget(setup)
    save_button = button("Save layout")
    edit.addWidget(save_button)
    run_button = button("Apply setup and layout…")
    edit.addWidget(run_button)
    edit.addWidget(message)
    review = label("")
    review.setWordWrap(True)
    edit.addWidget(review)
    actions = QHBoxLayout()
    keep = button("Keep draft")
    reload_saved = button("Discard draft and reload")
    actions.addWidget(keep)
    actions.addWidget(reload_saved)
    edit.addLayout(actions)
    body.addStretch(1)

    loaded = conflict = loaded_index = None
    previous = None

    def has_draft():
        return loaded is not None and (field.text() != ", ".join(loaded[0]) or setup.currentData() != loaded[1])

    def sync(snapshot=None):
        nonlocal previous
        key, saved = snapshot if snapshot is not None else current_layout()
        summary.setText("Current layout: " + describe(key, saved))
        changed = previous != key
        previous = key
        # External changes must not discard unsaved tab or setup edits.
        if key == OFF or loaded is None or (not changed and choice.currentData() != key):
            return
        if conflict is not None or has_draft():
            return
        if choice.currentData() != key:
            choice.setCurrentIndex(choice.findData(key))
        elif saved != loaded:
            load()

    def show_conflict(saved):
        nonlocal conflict
        conflict = saved
        for widget in (review, keep, reload_saved):
            widget.setVisible(saved is not None)
        choice.setEnabled(saved is None)
        save_button.setEnabled(saved is None)
        setup_changed()
        if saved is not None:
            tabs, action = saved
            plan = kit_setup.DESCRIPTIONS.get(action, "Tabs only.")
            review.setText(f"{choice.currentText()} changed elsewhere. Latest tabs: {', '.join(tabs)}. "
                           f"Latest setup: {plan} Your draft is still in the editor.")

    def keep_draft():
        nonlocal loaded
        latest = _layout_settings(choice.currentData())
        if latest != conflict:
            show_conflict(latest)
            message.setText("Changed again. Review the new version first.")
            return
        # Acknowledge only the version shown. Saving is still a separate action.
        loaded = latest
        show_conflict(None)
        message.setText("Draft kept. Save layout will replace the reviewed version.")

    def load():
        nonlocal loaded, loaded_index
        loaded_index = choice.currentIndex()
        key = choice.currentData()
        loaded = _layout_settings(key)
        field.setText(", ".join(loaded[0]))
        setup.clear()
        setup.addItem("Tabs only", OFF)
        for action in kit_setup.OPTIONS[key]:
            setup.addItem(kit_setup.DESCRIPTIONS[action], action)
        setup.setCurrentIndex(setup.findData(loaded[1]))
        show_conflict(None)
        message.clear()

    def change_layout(index):
        if has_draft():
            from PyQt6.QtCore import QSignalBlocker
            from . import dialogs

            # Keep the draft attached to its original layout throughout the modal event loop.
            with QSignalBlocker(choice):
                choice.setCurrentIndex(loaded_index)
                text = (f"Discard unsaved changes to {choice.currentText()} "
                        f"and edit {choice.itemText(index)} instead?")
                if dialogs.confirm(scroll, text, "Discard layout changes?", yes="Discard draft",
                                   no="Keep editing", default="no") is not True:
                    return
                choice.setCurrentIndex(index)
        load()

    def discard():
        load()
        message.setText("Latest layout reloaded. Draft discarded.")

    def apply(key):
        try:
            select(key)
        except OSError as exc:
            message.setText(f"Could not save layout: {exc}")
            return
        if conflict is not None or has_draft():
            message.setText(f"Tab order changed. Your edits to {choice.currentText()} are still unsaved.")
        else:
            choice.setCurrentIndex(max(0, choice.findData(key)))
            message.clear()
        sync()
        win.rebuild_tabs()

    def commit():
        try:
            latest = save(choice.currentData(), [tab.strip() for tab in field.text().split(",")],
                          setup.currentData(), expected=loaded)
            if latest is not None:
                message.clear()
                show_conflict(latest)
                return
        except (ValueError, OSError) as exc:
            message.setText(str(exc))
            return
        load()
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
    choice.currentIndexChanged.connect(change_layout)
    def run():
        key = choice.currentData()
        tabs, saved_setup = _layout_settings(key)
        if setup.currentData() != saved_setup or field.text() != ", ".join(tabs):
            message.setText("Save the edited layout first.")
            return

        def finished(note):
            sync()
            win.rebuild_tabs()
            message.setText(note)

        def busy():
            held = getattr(win, "res_held", {})
            radio = {"aircraft": "sdr", "low-power": "sdr", "mesh-only": "lora", "walk-survey": "gps"}[key]
            return (getattr(win, "rail_busy", False) is True or getattr(win, "_closing", False) is True
                    or (isinstance(held, dict) and radio in held))

        request_setup(scroll, key, finished, busy)

    def setup_changed():
        enabled = conflict is None and setup.currentData() not in (None, OFF)
        run_button.setEnabled(enabled)
        if conflict is not None:
            run_button.setToolTip("Review the changed layout first.")
        else:
            run_button.setToolTip("" if enabled else "Use the layout buttons above to change tabs only.")

    setup.currentIndexChanged.connect(setup_changed)
    keep.clicked.connect(keep_draft)
    reload_saved.clicked.connect(discard)
    save_button.clicked.connect(commit)
    run_button.clicked.connect(run)
    load()
    sync()
    return scroll, sync
