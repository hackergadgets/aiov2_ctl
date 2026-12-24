"""The Tools tab: things you use, kept apart from the preferences you set in Settings.

Settings builds its pages from one set of widget factories (cards, setting lines, switches). This tab is built
from the same factories, so the two look alike and every tool has one implementation."""
import threading

from . import settings_sections

TAB = "Tools"
UTILITIES, CHECKS, ROOM = "Utilities", "Checks", "Room check"
INDEX = "Tool index"


def sync_index(win, tabs):
    """Add the tool index after the tool groups, or take it away, to match its switch."""
    page = win.pages[INDEX]
    index = tabs.indexOf(page)
    if win.flag("tool_index_on") and index < 0:
        tabs.insertTab(3, page, INDEX)
    elif not win.flag("tool_index_on") and index >= 0:
        tabs.removeTab(index)


def build(win, signals, tabs, page, columns, card, onoff, setting, label, button):
    """Fill `tabs` with the tool groups. Returns {group name: its page}."""
    from PyQt6.QtCore import Qt

    utilities = settings_sections.build_utilities(win, page, columns, card, onoff, setting, label, button)
    tabs.addTab(utilities, UTILITIES)

    checks, lay = page()
    left, right = columns(lay)
    settings_sections.build_self_check(card("Self-check", left), setting, label, button)

    v = card("Offline models", right)
    model_button = button("Check local models")
    v.addWidget(model_button)
    note = label("Check transcription and chat requirements without loading or downloading models.", True)
    note.setTextFormat(Qt.TextFormat.PlainText)
    v.addWidget(note)

    def check_models():
        model_button.setEnabled(False)
        note.setText("Checking local files…")

        def work():
            try:
                from . import model_check
                result = model_check.summary()
            except Exception:
                result = "Could not check local models."
            try:
                signals.text.emit("offline_models", result)
            except RuntimeError:
                pass  # Window closed during the check.

        threading.Thread(target=work, daemon=True).start()

    def on_text(key, value):
        if key == "offline_models":
            model_button.setEnabled(True)
            note.setText(value)

    model_button.clicked.connect(check_models)
    signals.text.connect(on_text)
    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)
    tabs.addTab(checks, CHECKS)

    from . import room_sweep_page
    room, lay = page()
    lay.setContentsMargins(4, 4, 4, 4)
    lay.addWidget(room_sweep_page.build(win))
    tabs.addTab(room, ROOM)
    return {UTILITIES: utilities, CHECKS: checks, ROOM: room}
