"""Build self-contained pages for Settings with the host's normal widget factories."""
import math
import os
import secrets
import string
import time

from . import data, notify


def _set_text(widget, text):
    """setText only when the text differs: an identical one still schedules a relayout and repaint."""
    if widget.text() != text:
        widget.setText(text)


def _show_note(label, text):
    """A line that takes no room while it is empty."""
    _set_text(label, text)
    if label.isHidden() != (not text):
        label.setVisible(bool(text))


def build_edge_glow(win, layout, onoff, choices, setting):
    """Display controls for the optional port-aligned edge lighting."""
    enabled = onoff(lambda on: win.set_flag("edge_glow", on))
    setting(layout, "Edge glow", "A line shows a connection. Power glows steadily. Traffic pulses, with input above and output below.", enabled)

    def select_mode(use_theme):
        win.set_flag("edge_glow_theme", use_theme)
        refresh()

    row, buttons = choices(((True, "Theme"), (False, "Per port")), select_mode)
    for button in buttons.values():
        button.setProperty("aceCompact", True)
    setting(layout, "Edge glow colours", "Follow the theme or use a colour for each port.", row)

    def choose_board(v2):
        win.set_flag("edge_glow_v2", v2)
        refresh()

    board, boards = choices(((False, "Stock"), (True, "AIO / custom")), choose_board)
    setting(layout, "Port layout", "Choose AIO for v1, v2 or a custom antenna layout. Map only sockets you have.", board)

    def learn(port):
        from . import dialogs, port_activity
        if port is None:
            routes = {}
        else:
            before = port_activity.usb_sockets()
            if before is None:
                dialogs.info(win, "USB socket information is unavailable.")
                return
            if not dialogs.confirm(win, "Plug one device into the empty " + sockets[port].text().rstrip(" ✓") +
                                   " socket now. Wait for it to appear, then confirm.", title="Identify USB socket"):
                return
            previous = win.flag("edge_glow_usb")
            routes = port_activity.map_socket(previous if isinstance(previous, dict) else {}, port,
                                              before, port_activity.usb_sockets())
            if routes is None:
                dialogs.info(win, "Could not identify one new device. No mapping changed.")
                return
        if not data.save_settings(dict(data.load_settings(), edge_glow_usb=routes)):
            dialogs.info(win, "Could not confirm saving USB sockets. Check the settings file.")
            return
        win.settings["edge_glow_usb"] = routes
        if getattr(win, "edge_overlay", None) is not None:
            win.edge_overlay.previous = {}
            win.refresh_edge_ports()
        refresh()

    from PyQt6.QtWidgets import QVBoxLayout, QWidget
    names = {"usb-a": "Right USB-A", "usb-c": "Left USB-C", "internal-usb-c": "Internal USB-C"}
    mapping = QWidget()
    stack = QVBoxLayout(mapping)
    stack.setContentsMargins(0, 0, 0, 0)
    first, sockets = choices(tuple(names.items())[:2], learn)
    second, more = choices((("internal-usb-c", names["internal-usb-c"]), (None, "Clear")), learn)
    stack.addWidget(first)
    stack.addWidget(second)
    sockets.update(more)
    for button in sockets.values():
        button.setCheckable(False)
        button.setProperty("aceCompact", True)
    setting(layout, "Identify USB", "Start unplugged. Centre dash means USB requests. Stripes show storage or network I/O. "
            "Repeat after a board or USB speed change.", mapping)

    def edit_top(_):
        from . import top_ports
        top_ports.edit(win)
        refresh()

    mount, mount_buttons = choices(((True, "Map sockets"),), edit_top)
    mount_buttons[True].setCheckable(False)
    setting(layout, "Antenna mounts", "Map the top and left sockets to your cables. Ops can identify radios but cannot trace the wiring.", mount)

    def refresh():
        mount_buttons[True].setEnabled(win.flag("edge_glow_v2") is not False)
        enabled.setChecked(win.flag("edge_glow") is not False)
        expansion = win.flag("edge_glow_v2") is not False
        for mode, button in boards.items():
            button.setChecked(mode == expansion)
        sockets["usb-c"].setEnabled(expansion)
        sockets["internal-usb-c"].setEnabled(expansion)
        routes = win.flag("edge_glow_usb")
        for port, label in names.items():
            sockets[port].setText(label + (" ✓" if isinstance(routes, dict) and port in routes else ""))
        use_theme = win.flag("edge_glow_theme") is not False
        for mode, button in buttons.items():
            button.setChecked(mode == use_theme)

    refresh()
    return refresh


def build_notifications(win, page, columns, card, onoff, setting, label, button):
    scroll, lay = page()
    left, right = columns(lay)
    v = card("What to tell me about", left)
    note_boxes = {}

    def change(key, on):
        if win.set_notification(key, on) is False:
            note_boxes[key].setChecked(bool(win.notifier.cfg.get(key)))

    for key, name in notify.SOURCES:
        box = onoff(lambda on, k=key: change(k, on))
        setting(v, name, "", box)
        note_boxes[key] = box
    left.addStretch(1)
    from . import alert_watch_view
    refresh_watch = alert_watch_view.add_settings(win, card("Alert watch", right), onoff, setting, button)
    v = card("How", right)
    for key, name, hint in (("toasts", "Pop-up notices inside the app", "A notice over the corner of the window."),
                            ("system", "Desktop notifications too", "The desktop's own, which show when the app "
                                                                    "is behind another window.")):
        box = onoff(lambda on, k=key: change(k, on))
        setting(v, name, hint, box)
        note_boxes[key] = box
    daemon_note = label("", True)
    v.addWidget(daemon_note)
    test_b = button("Send")
    test_b.clicked.connect(lambda: win.notify_user("test", "Test notice", "This is what a notice looks like.", "good"))
    setting(v, "Send a test notice", "To see what one looks like.", test_b)
    v.addWidget(label("Mesh notices need the LoRa rail on. The app keeps its connection to the mesh open for them, "
                      "and never sends anything.", True))
    def show_history():
        from . import notify_history
        notify_history.view(win, win.notifier)

    history = button("Open history")
    history.clicked.connect(show_history)
    setting(v, "Notification history", "Review notices from this session by source or severity.", history)
    right.addStretch(1)
    lay.addStretch(1)
    def refresh_notifications():
        for key, box in note_boxes.items():
            box.setChecked(bool(win.notifier.cfg.get(key)))
        refresh_watch()
        _set_text(daemon_note, "A desktop notification service is running." if win.notifier.daemon_available() else
                            "No desktop notification service found, so only in-app notices will show. "
                            "To get desktop ones install one: sudo apt install dunst")

    return scroll, refresh_notifications


LIGHT_SLEEP_QUESTION = ("Turn the screen off and slow the processor down? Press the power key briefly to wake up. "
                        "A long press still switches the uConsole off. Radios, rails and programs keep running.")


def light_sleep_args(what):
    return ([] if what == "status" else ["sudo", "-n"]) + ["aiov2_ctl", "--light-sleep", what]


def light_sleep_shown(text):
    """The controller's answer for the card. sudo's own refusal is swapped for what to do about it."""
    if "password is required" in text or "not allowed" in text:
        return ("This needs your password, so it cannot run from here. In a terminal, run: "
                "sudo aiov2_ctl --light-sleep on")
    if text.startswith("Usage: aiov2_ctl [command"):
        return "The installed controller is too old for this. Update it first."
    return text


def build_light_sleep(win, texts, v, onoff, setting, label, button, run_text):
    """Off by default. Nothing here starts a sleep except a press on Sleep now. Returns the refresh."""
    from PyQt6.QtCore import Qt

    def changed(on):
        win.set_flag("light_sleep", bool(on))
        refresh()

    switch = onoff(changed)
    setting(v, "Light sleep", "Off by default. Adds Sleep now, which turns the screen off and holds the processor at "
            "its lowest speed. It never starts by itself.", switch)
    sleep_b, wake_b = button("Sleep now"), button("Put back")

    def sleep():
        if win.ask(LIGHT_SLEEP_QUESTION):
            run_text("light_sleep", light_sleep_args("on"), light_sleep_shown, timeout=30)

    sleep_b.clicked.connect(sleep)
    wake_b.clicked.connect(lambda: run_text("light_sleep", light_sleep_args("off"), light_sleep_shown, timeout=30))
    for b in (sleep_b, wake_b):
        b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    setting(v, "Sleep now", "A short press of the power key wakes it.", sleep_b)
    setting(v, "Put everything back", "Only needed if a sleep was cut short. Safe to press at any time.", wake_b)
    texts["light_sleep"] = label("", True)
    v.addWidget(texts["light_sleep"])

    def refresh():
        on = win.flag("light_sleep") is True
        switch.setChecked(on)
        sleep_b.setEnabled(on)

    refresh()
    return refresh


CALIBRATE_QUESTION = (
    "Start calibrating the gauge? Charge the battery to full first and leave the charger in. Then unplug it and use "
    "the uConsole properly until it switches off, and charge it to full again without stopping. Letting it sit idle "
    "has failed for people. It runs until the battery is flat, so save your work. You can press Stop at any time.")


def battery_args(flag, *what):
    return ["aiov2_ctl", flag, *what]


def battery_root_args(ctl, flag, *what):
    """The same command as root. Called off the window's thread, as asking sudo can take a moment."""
    import shutil
    how = ctl.elevation(ctl._run_text(["sudo", "-n", "true"], timeout=10)[0] == 0, shutil.which("pkexec"))
    return ["pkexec", ctl.INSTALLED_PATH, flag, *what] if how == "pkexec" else ["sudo", "-n", "aiov2_ctl", flag, *what]


def _wrappable(text):
    """The config.txt line has no spaces, so give a label somewhere to break it."""
    return text.replace(",charge_", ",\u200bcharge_").replace(",energy_", ",\u200benergy_").replace("_design_", "_design_\u200b")


def battery_shown(text):
    """The controller's answer for the card, with a refused password put plainly."""
    if "password is required" in text or "not allowed" in text or "Not authorized" in text or "dismissed" in text:
        return "Nothing was changed: it needs your password. You can also run aiov2_ctl --battery-size in a terminal."
    if text.startswith("Usage: aiov2_ctl [command") or text == "Use --help":
        return "The installed controller is too old for this. Update it first."
    return _wrappable(text)


def battery_calibrate_shown(text):
    """The first line only: the steps are in the question and on the card."""
    return battery_shown(text).replace("--battery-size", "--battery-calibrate").split("\n\n")[0]


def build_battery_size(win, texts, v, setting, label, button, run_text):
    """The size of the cells, and calibrating the gauge. Nothing is written without a yes to the exact line."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QSpinBox

    from . import battery_guard
    ctl = battery_guard.controller()
    texts["battery_size"] = label("Checking...")
    v.addWidget(texts["battery_size"])
    if ctl is None or not hasattr(ctl, "battery_size_line"):
        texts["battery_size"].setText("The controller could not be loaded, so this cannot be changed here.")
        return
    mah, count = QSpinBox(), QSpinBox()
    for box, limits, start, suffix in ((mah, ctl.CELL_MAH, 3500, " mAh"), (count, ctl.CELL_COUNT, 2, "")):
        box.setRange(*limits)
        box.setValue(start)
        box.setSuffix(suffix)
        box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    mah.setSingleStep(50)
    setting(v, "Capacity of one cell", "Printed on the cell. 18650 cells only.", mah)
    setting(v, "How many cells", "The uConsole's own holder takes two.", count)
    line = label("", True)

    def wanted():
        return ctl.battery_size_line(ctl.battery_size(mah.value(), count.value()))

    def show_line(*_):
        _set_text(line, "This is the line for config.txt:\n" + _wrappable(wanted()))

    mah.valueChanged.connect(show_line)
    count.valueChanged.connect(show_line)
    show_line()
    v.addWidget(line)

    def as_root(key, shown, *what):
        run_text(key, lambda: battery_root_args(ctl, *what), shown, timeout=120)

    def write():
        if win.ask(f"Add this line to config.txt? The file is backed up first, and it needs a restart.\n\n{wanted()}"):
            as_root("battery_size", battery_shown, "--battery-size", str(mah.value()), f"x{count.value()}", "--yes")

    def take_out():
        if win.ask("Take the battery line out of config.txt again? It needs a restart."):
            as_root("battery_size", battery_shown, "--battery-size", "normal", "--yes")

    def start():
        if win.ask(CALIBRATE_QUESTION):
            as_root("battery_calibrate", battery_calibrate_shown, "--battery-calibrate", "start", "--yes")

    write_b, out_b, start_b, stop_b = button("Add line"), button("Take out"), button("Start"), button("Stop")
    write_b.clicked.connect(write)
    out_b.clicked.connect(take_out)
    start_b.clicked.connect(start)
    stop_b.clicked.connect(lambda: as_root("battery_calibrate", battery_calibrate_shown, "--battery-calibrate", "stop"))
    for b in (write_b, out_b, start_b, stop_b):
        b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    setting(v, "Use this size", "Changes only what the gauge thinks a full battery holds. Charging stays as it is.", write_b)
    setting(v, "Back to normal", "Removes the line. A line you added yourself is left alone.", out_b)
    texts["battery_calibrate"] = label("Checking...")
    v.addWidget(texts["battery_calibrate"])
    setting(v, "Calibrate the gauge", "Starts with a full battery and runs it flat while in use, then a full charge.", start_b)
    setting(v, "Stop calibrating", "Safe at any time.", stop_b)


def build_power(win, texts, page, columns, card, onoff, setting, label, button, run_text=None, choices=None):
    scroll, lay = page()
    left, right = columns(lay)
    v = card("Rails at boot", left)
    texts["boot"] = label("Checking...")
    v.addWidget(texts["boot"])
    v.addWidget(label("Rails stay off at boot unless you choose otherwise. To change one, run "
                      "sudo aiov2_ctl --boot-rail GPS on (or off).", True))
    v = card("Battery guard", left)

    def safe_changed():
        from . import battery_guard
        ctl = battery_guard.controller()
        if ctl is None or not ctl.write_safe_shutdown(safe_switch.isChecked()):
            safe_switch.setChecked(False)

    safe_switch = onoff(safe_changed)
    try:
        from . import battery_guard
        safe_switch.setChecked(bool(battery_guard.controller() and battery_guard.controller().read_safe_shutdown()))
    except Exception:
        pass
    setting(v, "Shut down safely when the battery is about to cut out",
            "Off by default. When the cell stays under the cut-out voltage and no charger is connected, a short "
            "countdown with Cancel is shown, the card is synced, and the unit powers off. Applied by this app "
            "while it is open and by the tray otherwise; there is no system service. Also: "
            "aiov2_ctl --battery-guard on|off", safe_switch)

    def shed_changed():
        from . import battery_guard
        ctl = battery_guard.controller()
        if ctl is None or not ctl.write_load_shed(shed_switch.isChecked()):
            shed_switch.setChecked(False)

    shed_switch = onoff(shed_changed)
    try:
        from . import battery_guard
        shed_switch.setChecked(bool(battery_guard.controller() and battery_guard.controller().read_load_shed()))
    except Exception:
        pass
    setting(v, "Free power before shutting down",
            "Part of the safe shutdown. As the countdown starts, turn the SDR off, dim the screen and ease the "
            "processor, to buy a little time. It touches only what the app already controls.", shed_switch)
    if run_text is not None:
        build_battery_size(win, texts, card("Battery size", left), setting, label, button, run_text)
    refresh_sleep = (build_light_sleep(win, texts, card("Light sleep", right), onoff, setting, label, button, run_text)
                     if run_text is not None else lambda: None)
    refresh_fan = lambda: None
    if choices is not None:
        from . import fan_settings
        refresh_fan = fan_settings.build(win, card("Fan", right), choices, setting, label)
    left.addStretch(1)
    v = card("Measured rail power", right)
    texts["measured"] = label("")
    v.addWidget(texts["measured"])
    clear_m = button("Clear")
    clear_m.setProperty("aceCompact", True)

    def do_clear_measurements():
        if win.ask("Forget every saved rail measurement?"):
            try:
                os.remove(data.rail_cache_path())
            except OSError:
                pass
            win.rail_cache = {}
            refresh_measured()

    clear_m.clicked.connect(do_clear_measurements)
    clear_row = setting(v, "Clear measurements", "Forget every saved rail measurement.", clear_m)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh_measured():
        cache = data.load_rail_power()
        lines = [f"{data.RAIL_LABEL.get(n, n)}: {data.rail_power_text(n, cache)}" for n in data.RAILS if n in cache]
        _set_text(texts["measured"], "\n".join(lines) or "Nothing measured yet. Measuring is offered on Home (right-click a rail) when the uConsole runs on battery.")
        clear_row.setVisible(bool(lines))
        refresh_sleep()
        refresh_fan()

    return scroll, refresh_measured


LORA_OWNER_CHOICES = (("meshtastic", "Meshtastic"), ("meshcore", "MeshCore"), ("reticulum", "Reticulum"),
                      ("none", "None"))


def lora_owner_question(owner):
    """What is asked before the radio is handed over. Nothing is ever started by the change."""
    if owner == "meshtastic":
        return ("Give the LoRa radio back to Meshtastic? meshtasticd starts the next time the LoRa rail is "
                "switched on. Nothing is started now.")
    title = dict(LORA_OWNER_CHOICES)[owner]
    who = "nothing" if owner == "none" else title
    return (f"Hand the LoRa radio to {who}? meshtasticd is stopped now and stays stopped when the LoRa rail "
            "comes on. Nothing else is started.")


def lora_owner_shown(text):
    """The controller's status for the Settings card, without its closing line about the command."""
    return "\n".join(line for line in (text or "").splitlines() if not line.startswith("Change it with"))


def build_lora(win, texts, page, card, onoff, setting, label, ack_hint, choices=None, run_text=None,
               button=None):
    scroll, lay = page()
    v = card("Radio owner", lay)
    texts["lora_owner"] = label("Checking...")
    v.addWidget(texts["lora_owner"])
    if choices is not None and run_text is not None:
        def choose(owner):
            if win.ask(lora_owner_question(owner)):
                run_text("lora_owner", ["aiov2_ctl", "--lora-owner", owner], timeout=45)

        row, made = choices(LORA_OWNER_CHOICES, choose)
        for b in made.values():
            b.setCheckable(False)        # the words above say who has the radio; a held button could lie
        v.addWidget(row)
    v.addWidget(label("The board has one LoRa radio and one program can drive it. Hand it to MeshCore or "
                      "Reticulum to run your own, and the LoRa rail stops starting meshtasticd.", True))
    v = card("Meshtastic", lay)
    texts["mesh"] = label("Checking...")
    v.addWidget(texts["mesh"])
    v.addWidget(label("meshtasticd starts when the LoRa rail comes on. To also start it at boot: "
                      "aiov2_ctl --mesh-on-boot (or --mesh-off-boot).", True))
    v = card("Sending", lay)
    ack_box = onoff(lambda on: win.set_flag("mesh_want_ack", bool(on)))
    setting(v, "Ask for acknowledgement", ack_hint, ack_box)
    if button is not None:
        from . import quick_replies
        quick_replies.build_settings(win, card("Quick replies", lay), onoff, setting, label, button)
    lay.addStretch(1)
    return scroll, ack_box


def build_wifi(win, texts, page, card, onoff, setting, label):
    scroll, lay = page()
    v = card("Saved scans", lay)
    texts["captures"] = label("")
    v.addWidget(texts["captures"])
    v.addWidget(label("Scans are saved by aiov2_ctl --wifi scan --save and kept private to your account.", True))

    # Opt-in external reasoning for the Defensive drill-down. OFF by default.
    from PyQt6.QtWidgets import QLineEdit as ClaudeLine
    from . import data as claude_data

    v = card("Ask Claude (optional)", lay)

    def save_claude_reasoning(on):
        if isinstance(getattr(win, "settings", None), dict):
            win.settings["claude_reasoning"] = bool(on)
        claude_data.save_settings(dict(claude_data.load_settings(), claude_reasoning=bool(on)))

    claude_toggle = onoff(save_claude_reasoning)
    claude_toggle.setChecked(bool((getattr(win, "settings", None) or claude_data.load_settings())
                                  .get("claude_reasoning")))
    setting(v, "Ask Claude to explain a finding",
            "Sends the finding's details to Anthropic's API using your own API key. Your network data leaves "
            "the device. Off by default.", claude_toggle)
    v.addWidget(label("Anthropic API key (your own). Stored only on this uConsole in a file readable only by "
                      "you; sent only to Anthropic as the request header, never logged.", True))
    key_edit = ClaudeLine(claude_data.load_claude_key())
    key_edit.setEchoMode(ClaudeLine.EchoMode.Password)
    key_edit.setPlaceholderText("sk-ant-...")
    key_edit.setStyleSheet("font-size: 13pt; padding: 6px;")
    v.addWidget(key_edit)
    key_edit.editingFinished.connect(lambda: claude_data.save_claude_key(key_edit.text()))

    # Flock camera watch: scores what the Bluetooth scan and the Survey already hear. OFF by default.
    v = card("Flock camera watch", lay)

    def save_flock(on):
        if isinstance(getattr(win, "settings", None), dict):
            win.settings["flock_watch"] = bool(on)
        claude_data.save_settings(dict(claude_data.load_settings(), flock_watch=bool(on)))

    flock_toggle = onoff(save_flock)
    flock_toggle.setChecked(bool((getattr(win, "settings", None) or claude_data.load_settings()).get("flock_watch")))
    setting(v, "Mark possible Flock cameras",
            "Flags Bluetooth devices and Wi-Fi networks whose names, makers or services match known Flock Safety "
            "camera signs, on the Bluetooth and Survey pages. With a GPS fix, where I heard them is saved for the Map. "
            "A match is a hint, not proof. Receive only. "
            "Off by default.", flock_toggle)

    lay.addStretch(1)
    return scroll


def build_flipper(texts, page, card, label):
    scroll, lay = page()
    v = card("Flipper", lay)
    texts["flipper"] = label("")
    v.addWidget(texts["flipper"])
    v.addWidget(label("Everything Flipper related is optional and only appears when one is plugged in.", True))
    lay.addStretch(1)
    return scroll


def build_iga(win, page, card, choices, onoff, setting, label, button):
    from PyQt6.QtWidgets import QLineEdit as IgaLine
    from . import data as iga_data, iga
    scroll, lay = page()
    cur = iga.settings_from(getattr(win, "settings", None) or iga_data.load_settings())

    def save_iga(key, value, opening=False):
        """Only what the person changes is written (iga.setting_to_save): never on opening the page."""
        if opening:
            return True
        saved = iga_data.load_settings()
        change = iga.setting_to_save(saved, key, value)
        confirmed = change is None or iga_data.save_settings(dict(saved, **{key: value}))
        if not confirmed:
            # Directory sync can fail after the new value is visible. Re-read without retrying the write.
            value = iga.settings_from(iga_data.load_settings())[key]
            win.say("Could not confirm saving this IGA setting. Check the value before browsing.")
        cur[key] = value
        if isinstance(getattr(win, "settings", None), dict):
            win.settings[key] = value
        return confirmed

    def browser_switch(key, restart=False):
        def changed(on):
            if not save_iga(key, bool(on)):
                switch.setChecked(cur[key])
            elif restart:
                win.say("Restart IGA or the Ops app to apply this browser setting.")
            if key == "iga_status_bar" and callable(getattr(win, "apply_chrome", None)):
                win.apply_chrome()
        switch = onoff(changed)
        switch.setChecked(cur[key])
        return switch

    v = card("Search from the address bar", lay)
    custom = IgaLine(cur["iga_search_custom"])
    custom.setPlaceholderText("https://example.org/search?q=%s")
    custom.setStyleSheet("font-size: 13pt; padding: 6px;")
    custom_note = label("", True)

    def note_custom():
        text = custom.text().strip()
        custom_note.setText("" if not text or iga.good_template(text) else
                            "The address must start with https:// or http:// and have %s where the words go. "
                            "Until it does, nothing is searched.")

    def pick_search(value, opening=False):
        if not save_iga("iga_search", value, opening):
            value = cur["iga_search"]
        for key, b in search_buttons.items():
            b.setChecked(key == value)
        custom.setEnabled(value == "custom")

    search_row, search_buttons = choices(iga.SEARCH_CHOICES, pick_search)
    setting(v, "Search engine", "Text that is not an address goes only to the engine chosen here. With no "
                                "search, it goes nowhere.", search_row)
    v.addWidget(label("Custom search address, with %s where the words go:", True))
    v.addWidget(custom)
    v.addWidget(custom_note)
    def finish_custom():
        if not save_iga("iga_search_custom", custom.text().strip()):
            custom.setText(cur["iga_search_custom"])
        note_custom()

    custom.editingFinished.connect(finish_custom)
    pick_search(cur["iga_search"], opening=True)          # shows the choice; writes nothing
    note_custom()

    open_links = browser_switch("iga_open_links")
    setting(v, "Open AIO web links in IGA", "Open clicked links in the standalone IGA window.", open_links)

    v = card("Kept on this uConsole", lay)
    keep_sites = browser_switch("iga_keep_site_data", restart=True)
    setting(v, "Keep site logins and data", "Off by default. A private session keeps site data in memory. "
                                           "Restart the browser after changing this.", keep_sites)
    images = browser_switch("iga_load_images", restart=True)
    setting(v, "Load page images", "Turn off to use less bandwidth. Restart the browser to apply.", images)
    history_b = browser_switch("iga_history")
    setting(v, "Remember visited pages", "Off unless you switch it on. Up to 500 pages, kept in "
                                         "~/.local/share/aiov2_ctl/iga and readable only by you.", history_b)
    wipe_b = browser_switch("iga_clear_on_close", restart=True)
    setting(v, "Clear the session on exit", "Uses a private session and clears IGA history on close. "
                                           "Existing saved profiles and bookmarks are kept.", wipe_b)
    status_b = browser_switch("iga_status_bar")
    setting(v, "Show the app's status bar on the IGA tab", "Keeps the battery, CPU and key-hint line in view, "
                                                           "at the cost of one line of the web page.", status_b)

    def forget_history(standalone, title):
        try:
            iga.clear_saved_history(standalone=standalone)
        except OSError:
            win.say(f"Could not clear {title} history. Check the IGA folder permissions.")
        else:
            win.say(f"Cleared {title} history. Bookmarks are unchanged.")

    for standalone, title in ((False, "IGA tab"), (True, "Standalone IGA")):
        forget = button("Clear history")
        forget.setAccessibleName(f"Clear {title} history")
        forget.clicked.connect(lambda _=False, app=standalone, name=title: forget_history(app, name))
        setting(v, f"{title} history",
                "Clears only this browser's visited pages. Bookmarks and site data are kept.", forget)

    v = card("Tor Browser", lay)
    from vendor.iga.iga_browser import tor_browser

    tor = button("Open address")
    tor.clicked.connect(lambda: tor_browser.open_from_ui(win, enter_address=True))
    setting(v, "Open an address in Tor Browser",
            "Use the separate Tor Browser installation. IGA leaves the address out of its own tabs.", tor)

    v = card("What IGA sends", lay)
    v.addWidget(label(iga.SENDS, True))
    lay.addStretch(1)
    return scroll


def build_accessibility(win, sub, reading_layouts, page, columns, card, onoff, setting, choices, extra=()):
    """`extra` holds other roots built from the same factories (the Tools tab), so the reading preset
    reaches their labels too."""
    from PyQt6.QtCore import QSignalBlocker, Qt, QTimer
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import QBoxLayout, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSlider, QWidget
    from . import style

    scroll, lay = page()
    left, right = columns(lay)
    from ops_agent import narrate
    v = card("Narration", left)
    voice_box = onoff(lambda on: (win.set_flag("narration", on), try_voice() if on else None))
    voice_box.setAccessibleName("Read kit tests aloud")
    setting(v, "Read kit tests aloud", "A robotic voice says what each check is doing and how it went, so you can "
                                       "listen instead of watching. You can still choose for each test in Debug.", voice_box)
    voice_note = QLabel("")
    voice_note.setWordWrap(True)
    v.addWidget(voice_note)
    voices = []

    def show_voice_note():
        note = "" if narrate.tool() else narrate.MISSING
        if voice_note.text() != note:
            voice_note.setText(note)
        if voice_note.isHidden() != (not note):
            voice_note.setVisible(bool(note))

    def try_voice():
        show_voice_note()
        if narrate.tool():
            voices[:] = voices or [narrate.Narrator()]
            voices[0].say("Narration is on.")

    from ops_agent import voice

    from ops_agent import voices as speakers

    from . import squelch_dance, squelch_view, voices_ui
    v = card("Squelch", right)
    squelch_box = onoff(lambda on: win.set_flag(squelch_view.ON, on))
    squelch_box.setAccessibleName("Show Squelch")
    setting(v, "Show Squelch", "A small face beside the corner keys. Press it to talk or type to the uConsole. The "
                               "microphone is on only after you press Talk, the microphone or Conversation.", squelch_box)
    reply_box = onoff(lambda on: win.set_flag(squelch_view.VOICE, on))
    reply_box.setAccessibleName("Squelch speaks its replies")
    setting(v, "Speak replies", "Says short answers out loud as well as showing them.", reply_box)
    radio_box = QComboBox()
    radio_box.setAccessibleName("Radio under the conversation")
    for value, name in squelch_view.RADIO_CHOICES:
        radio_box.addItem(name, value)
    radio_box.currentIndexChanged.connect(lambda _index: squelch_view.save(win, squelch_view.RADIO, radio_box.currentData()))
    setting(v, "Radio under the conversation", "How loud a radio, music or a film stays while you talk with Squelch. It drops "
                                               "while either of you speaks, then comes back.", radio_box)
    dance_box = onoff(lambda on: win.set_flag(squelch_dance.SETTING, on))
    dance_box.setAccessibleName("Squelch dances to music")
    setting(v, "Squelch dances to music", "He moves to the beat while a station or your music plays and nothing else needs him. "
                                          "Reduce motion keeps him still.", dance_box)
    agent_box = QComboBox()
    agent_box.setAccessibleName("Assistant Squelch asks")
    for value, name in squelch_view.CHOICES:
        agent_box.addItem(name, value)
    agent_box.currentIndexChanged.connect(lambda _index: squelch_view.save(win, squelch_view.AGENT, agent_box.currentData()))
    setting(v, "Assistant", "Simple requests always work offline. Automatic then tries Local AI on this device, "
                            "then Claude or Codex, whichever is signed in. Those two need the internet.", agent_box)
    from . import mcp_links_ui
    links_key = QPushButton("Choose")
    links_key.clicked.connect(lambda: mcp_links_ui.manage(win, refresh_links))
    links_said = QLabel()
    links_said.setWordWrap(True)
    setting(v, "Your own MCP servers", "Give Claude and Codex a server of your own to use through Squelch. You are asked "
                                       "on the screen before anything there is changed.", links_key)
    v.addWidget(links_said)
    from . import data_sources_ui
    sources_key = QPushButton("Choose")
    sources_key.clicked.connect(lambda: data_sources_ui.manage(win, refresh_sources))
    sources_said = QLabel()
    sources_said.setWordWrap(True)
    setting(v, "What the assistants can read", "Each source has a switch for Local AI and one for Claude and Codex. Anything "
                                               "private is off until you turn it on or say yes on the screen.", sources_key)
    v.addWidget(sources_said)
    from ops_agent import encyclopedia
    recent_key = QPushButton("Clear recent")
    recent_key.clicked.connect(lambda: clear_recent())
    ency_said = QLabel()
    ency_said.setWordWrap(True)
    setting(v, "Encyclopedia", "What you opened in Together, and what you saved. Clear recent keeps the saved entries.", recent_key)
    v.addWidget(ency_said)

    def refresh_encyclopedia():
        _set_text(ency_said, encyclopedia.summary())

    def clear_recent():
        gone = encyclopedia.clear_recent()
        refresh_encyclopedia()
        win.say(f"Cleared {gone} recent {'entry' if gone == 1 else 'entries'}. Saved entries are kept.")

    def refresh_sources():
        _set_text(sources_said, data_sources_ui.summary(getattr(win, "settings", None)))

    def refresh_links():
        _set_text(links_said, mcp_links_ui.summary())

    def dress_sliders():
        """A chunky key on a slot, in the theme's colours, so it can be grabbed with the trackball."""
        t = style.TOKENS[style.theme()]
        for slider in sliders.values():
            slider.setStyleSheet(
                f"QSlider {{ min-height: 34px; background: transparent; }}"
                f"QSlider::groove:horizontal {{ height: 8px; background: {t['field']}; border: 2px solid {t['border']}; border-radius: 0px; }}"
                f"QSlider::sub-page:horizontal {{ background: {t['accent']}; border: 2px solid {t['border']}; border-radius: 0px; }}"
                f"QSlider::handle:horizontal {{ width: 18px; margin: -11px 0; background: {t['btn']}; border: 2px solid {t['muted']}; "
                f"border-radius: 0px; }}"
                f"QSlider::sub-page:horizontal:disabled {{ background: {t['border']}; }}"
                f"QSlider::handle:horizontal:disabled {{ background: {t['field']}; border-color: {t['border']}; }}"
                f"QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus {{ border-color: {t['accent']}; background: {t['text']}; }}")

    guide_box = QLineEdit()
    guide_box.setMaxLength(300)
    guide_box.setPlaceholderText("Keep it short")
    guide_box.editingFinished.connect(lambda: squelch_view.save(win, squelch_view.GUIDANCE, guide_box.text().strip()))
    setting(v, "Guidance for Squelch", "How he should treat you, and anything he should know. It goes with each question, "
                                       "so Claude or Codex get it too if you ask them.", guide_box)
    who_box = QComboBox()
    who_box.setAccessibleName("Squelch's voice")
    who_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    who_box.setMinimumContentsLength(18)
    who_box.currentIndexChanged.connect(lambda _index: choose_voice())
    setting(v, "Voice", "Who speaks for him. The usual voice is always here, and speaks if another cannot.", who_box)
    more_key = QPushButton("Get more voices")
    more_key.clicked.connect(lambda: voices_ui.manage(win, refresh_voice))
    setting(v, "More voices", "Clearer voices to download, your own speech server, and online ones. Each asks first.", more_key)
    who_said = QLabel()
    who_said.setWordWrap(True)
    v.addWidget(who_said)
    sliders, slider_hints = {}, {}
    for name, title, hint in (
            ("volume", "Voice volume", "Louder or quieter than everything else on the uConsole."),
            ("pitch", "Voice pitch", "Lower on the left, higher on the right."),
            ("speed", "Voice speed", "Slower on the left, quicker on the right."),
            ("tone", "Voice tone", "Warmer on the left, brighter on the right."),
            ("expression", "Voice expression", "Even and calm on the left, livelier on the right.")):
        slider = sliders[name] = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setSingleStep(5)
        slider.setPageStep(10)
        slider.setMinimumWidth(180)
        slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        slider.setAccessibleName(title)
        slider.valueChanged.connect(lambda _value: save_voice.start())
        setting(v, title, hint, slider)
        holder = slider.parentWidget()                             # no label to reword when a caller lays the row out itself
        slider_hints[name] = next((label for label in (holder.findChildren(QLabel) if holder else ()) if label.text() == hint), None), hint
    voice_keys = QWidget()
    voice_row = QHBoxLayout(voice_keys)
    voice_row.setContentsMargins(0, 0, 0, 0)
    heard = []

    def keep_voice():
        save_voice.stop()
        for name, slider in sliders.items():
            if slider.value() != win.settings.get("squelch_" + name, voice.SLIDERS[name]):
                squelch_view.save(win, "squelch_" + name, slider.value())

    def hear_voice():
        keep_voice()
        heard[:] = heard or [voice.squelch(lambda: win.settings)]
        heard[0].hush()
        speakers.worked(speakers.VOICES[speakers.saved_id(win.settings)])       # a new try, even just after a failure
        heard[0].say("Hello, I am Squelch. This is how I sound.")
        watch_voice.start()

    def heard_voice():
        """While Listen is speaking, show at once if the voice failed."""
        _show_note(who_said, voices_ui.summary(win.settings))
        if not heard or not getattr(heard[0], "busy", bool)():
            watch_voice.stop()

    def choose_voice():
        squelch_view.save(win, speakers.SETTING, who_box.currentData())
        speakers.KEEPER.end()                               # the last one's program is not kept for nothing
        refresh_voice()

    def refresh_voice():
        saved = getattr(win, "settings", None) or {}
        with QSignalBlocker(who_box):
            who_box.clear()
            for value, words in voices_ui.choices(saved):
                who_box.addItem(words, value)
            who_box.setCurrentIndex(who_box.findData(speakers.saved_id(saved)))
        _show_note(who_said, voices_ui.summary(saved))
        now = speakers.chosen(saved) or speakers.VOICES[speakers.USUAL]
        for name, slider in sliders.items():
            slider.setEnabled(name in now.sliders)
            if slider_hints[name][0] is not None:
                _set_text(slider_hints[name][0], slider_hints[name][1] if name in now.sliders else f"{now.name} has no {name} control.")

    def usual_voice():
        for name, slider in sliders.items():
            slider.setValue(voice.SLIDERS[name])
        hear_voice()

    save_voice = QTimer(voice_keys)
    save_voice.setSingleShot(True)
    save_voice.setInterval(400)
    save_voice.timeout.connect(keep_voice)
    watch_voice = QTimer(voice_keys)
    watch_voice.setInterval(500)
    watch_voice.timeout.connect(heard_voice)
    for text, press in (("Listen", hear_voice), ("Reset", usual_voice)):
        made = QPushButton(text)
        made.clicked.connect(lambda _=False, press=press: press())
        voice_row.addWidget(made)
    setting(v, "Try the voice", "Reset goes back to the usual calm voice.", voice_keys)

    def refresh_squelch():
        dress_sliders()
        refresh_links()
        refresh_sources()
        refresh_encyclopedia()
        refresh_voice()
        saved = getattr(win, "settings", None) or {}
        guide_box.setText(str(saved.get(squelch_view.GUIDANCE) or ""))
        for name, slider in sliders.items():
            with QSignalBlocker(slider):
                slider.setValue(voice.settings(saved).get(name, voice.SLIDERS[name]))
        squelch_box.setChecked(bool(win.flag(squelch_view.ON)))
        reply_box.setChecked(squelch_view.speaks(getattr(win, "settings", None)))
        with QSignalBlocker(radio_box):
            radio_box.setCurrentIndex(radio_box.findData(squelch_view.saved_radio(saved)))
        dance_box.setChecked(squelch_dance.wanted(win))
        with QSignalBlocker(agent_box):
            agent_box.setCurrentIndex(agent_box.findData(squelch_view.saved_agent(getattr(win, "settings", None))))

    refresh_squelch()

    v = card("Trackball click", left)
    click_box = onoff(lambda on: win.set_flag("trackball_left_click", on))
    click_box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    click_box.setAccessibleName("Trackball press acts as left click")
    setting(v, "Trackball press acts as left click",
            "Press the ball once to select or activate what is under the pointer. Turn this off for the "
            "usual middle-button action. On by default on the uConsole.", click_box)
    track_box = onoff(lambda on: win.set_flag("trackball_longpress", on))
    setting(v, "Long-press the trackball for right-click",
            "When a press acts as a left click, hold for a context menu where available. Holding over a blank area "
            "does nothing. Press Esc or B to go back. A quick press still selects. Off by default.", track_box)

    def choose_delay(ms):
        win.set_trackball_ms(ms)
        refresh_trackball()

    track_row, track_buttons = choices(((300, "300 ms"), (500, "500 ms"), (800, "800 ms")), choose_delay)
    setting(v, "How long is a long press", "How long to hold before it counts as a right-click. Tune to the "
                                           "feel of your own trackball.", track_row)
    left.addStretch(1)
    v = card("Motion and reading", right)
    motion_box = onoff(lambda on: win.set_flag("reduce_motion", on))
    setting(v, "Reduce motion", "Open drawers and notices immediately and move switches without animation.", motion_box)
    duration = QComboBox()
    for seconds in (3, 5, 7, 10, 15, 20, 30):
        duration.addItem(f"{seconds} seconds", seconds)

    def refresh_duration():
        seconds = win.flag("notice_seconds")
        if type(seconds) is not int or not 3 <= seconds <= 30:
            seconds = 7
        with QSignalBlocker(duration):
            # A valid saved interval need not be one of the standard choices.
            if duration.findData(seconds) < 0:
                index = next(i for i in range(duration.count()) if duration.itemData(i) > seconds)
                duration.insertItem(index, f"{seconds} seconds", seconds)
            duration.setCurrentIndex(duration.findData(seconds))

    def set_notice_duration(index):
        seconds = duration.itemData(index)
        if seconds is None:
            refresh_duration()
            return
        with QSignalBlocker(duration):
            try:
                saved = data.save_settings(dict(data.load_settings(), notice_seconds=seconds))
            except (OSError, TypeError, ValueError, RecursionError):
                saved = False
            if saved:
                win.settings["notice_seconds"] = seconds
            refresh_duration()
        if not saved:
            win.say(f"Could not confirm saving the notice duration. Still using {duration.currentText()}. Try again.")

    refresh_duration()
    duration.currentIndexChanged.connect(set_notice_duration)
    setting(v, "Notice duration", "Applies to new pop-up notices. Notices with actions stay open.", duration)

    def apply_reading():
        reading = bool(win.flag("reading_preset"))
        for layout in reading_layouts:
            layout.setDirection(QBoxLayout.Direction.TopToBottom if reading else QBoxLayout.Direction.LeftToRight)
        for widget in (found for root in (sub, *extra) for found in root.findChildren(QLabel)):
            if not widget.property("readingLabel"):
                continue
            original = widget.property("readingOriginal")
            if original is None:
                original = widget.styleSheet()
                widget.setProperty("readingOriginal", original)
            if reading:
                sheet = style.muted_sheet(original, win.theme) + ' font-family: "Spleen 12x24"; font-size: 24px;'
                if widget.property("readingActive") and widget.styleSheet() == sheet:
                    continue                   # already in the preset: setFont and setStyleSheet would relayout
                widget.setProperty("readingActive", True)
                font = widget.font()
                font.setFamily("Spleen 12x24")
                font.setPixelSize(24)
                font.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
                widget.setFont(font)
                widget.setStyleSheet(sheet)
            else:
                if widget.property("readingActive"):
                    widget.setProperty("readingActive", False)
                    widget.setFont(sub.font())
                    widget.setStyleSheet(style.muted_sheet(original, win.theme))

    def set_reading(on):
        win.set_flag("reading_preset", on)
        apply_reading()

    reading_box = onoff(set_reading)
    setting(v, "Reading preset", "Use larger Spleen text and stack setting cards in one column.", reading_box)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh_accessibility():
        refresh_squelch()
        voice_box.setChecked(bool(win.flag("narration")))
        show_voice_note()
        motion_box.setChecked(bool(win.flag("reduce_motion")))
        reading_box.setChecked(bool(win.flag("reading_preset")))
        refresh_duration()
        apply_reading()

    def refresh_trackball():
        click_box.setChecked(win.trackball_left_click)
        track_box.setChecked(bool(win.flag("trackball_longpress")))
        chosen_ms = int(win.flag("trackball_longpress_ms") or 500)
        for value, b in track_buttons.items():
            b.setChecked(value == chosen_ms)

    return scroll, apply_reading, refresh_accessibility, refresh_trackball


SDR_RDS_HINT = "Show the station name, RadioText and programme type on broadcast FM. Uses a little more CPU."
SDR_VOR_HINT = ("In AM on 108 to 117.95 MHz, show the radial from the aviation beacon and its Morse ident. "
                "Turn Listen on and widen the filter to 25 kHz. For experimentation only.")
SDR_FOX_HINT = ("Show signal above noise, peak, trend and GPS movement heading over the waterfall. "
                "Works with Listen off.")
SDR_RIGCTL_HINT = ("Let Gqrx-style programs and loggers tune the SDR over the rigctl protocol, on this uConsole "
                   "only (127.0.0.1). It runs while the SDR tab has the radio. Receive only: it cannot transmit.")
SDR_RADIO_HINT = ("Add a retro FM tuner tab beside SDR: a dial, presets and a signal meter that share the one "
                  "SDR dongle. It appears whenever the SDR rail is on. Receive only.")


RECEIVERS_HINT = ("Each receiver keeps its own calibration and converter, so a Ham It Up can sit on the AIO's SDR port or "
                  "on a USB dongle. The Ham It Up and Plus are powered over USB, and Bias-T is held off for them.")
CONVERTERS = (("None", 0.0, False), ("Ham It Up", 125.0, False), ("Ham It Up Nano", 125.0, True))


def build_receivers(win, v, setting, label):
    """Which RTL-SDR to use, and what is on each one's antenna lead. Returns the refresh."""
    from PyQt6.QtWidgets import QComboBox, QVBoxLayout, QWidget
    from ops_agent import dongles

    v.addWidget(label(RECEIVERS_HINT, True))
    chosen = QComboBox()
    setting(v, "Receiver to use", "Automatic takes the on-board one first. A receiver you choose is never swapped "
                                  "for another when it is missing.", chosen)
    holder = QWidget()
    rows = QVBoxLayout(holder)
    rows.setContentsMargins(0, 0, 0, 0)
    v.addWidget(holder)
    state = {"known": None}

    def panel():
        return (getattr(win, "pages", None) or {}).get("SDR")

    def choose(index):
        key = chosen.itemData(index)
        page = panel()
        if hasattr(page, "change_receiver"):
            if not page.change_receiver(key):
                win.say("The SDR is busy. Try again in a moment.")
        else:
            dongles.save_choice(key)
        refresh()

    def converter(key, index):
        engine = getattr(panel(), "sdr", None)
        name, mhz, bias_ok = CONVERTERS[index] if index < len(CONVERTERS) else (None, None, None)
        if name is None:
            return
        if engine is not None and getattr(engine, "receiver_key", None) == key:
            engine.set_upconverter(mhz, bias_ok=bias_ok)
            panel().fill_bands(engine)
            panel().sync_upconverter(engine)
        else:
            dongles.save_profile(key, upconverter_mhz=mhz, bias_ok=bias_ok)

    def refresh():
        known, choice = dongles.known(), dongles.load_choice()
        if (known, choice) != state["known"]:
            state["known"] = (known, choice)
            chosen.blockSignals(True)
            chosen.clear()
            chosen.addItem("Automatic", None)
            for key, name, here in known:
                chosen.addItem(name if here else name + " (not found)", key)
            chosen.setCurrentIndex(max(0, chosen.findData(choice)) if choice else 0)
            chosen.blockSignals(False)
            while rows.count():
                rows.takeAt(0).widget().deleteLater()
            state["boxes"] = {}
            for key, name, _here in known:
                box = QComboBox()
                for text, _mhz, _bias in CONVERTERS:
                    box.addItem(text)
                box.activated.connect(lambda i, k=key: converter(k, i))
                rows.addWidget(setting(v, name, "What is on its antenna lead.", box))
                state["boxes"][key] = box
        every = dongles.profiles()
        from ops_agent import sdr
        for key, box in state["boxes"].items():
            mhz = dongles.upconverter(key)
            mhz = sdr.saved_upconverter_mhz() if mhz is None else mhz
            while box.count() > len(CONVERTERS):
                box.removeItem(box.count() - 1)
            if mhz not in (0.0, 125.0):
                box.addItem(f"Custom +{mhz:g} MHz")
            box.setCurrentIndex(0 if not mhz else len(CONVERTERS) if mhz != 125.0
                                else 2 if every.get(key, {}).get("bias_ok") else 1)

    chosen.activated.connect(choose)
    refresh()
    return refresh


def build_sdr(win, page, card, onoff, setting, label, texts=None, choices=None, show_owner=None):
    """The SDR settings: Decode RDS (#453) and the rigctl server with its port (#457)."""
    from PyQt6.QtWidgets import QSpinBox
    from . import data, sdr_extras

    scroll, lay = page()
    from PyQt6.QtWidgets import QPushButton
    from . import bandplan

    def edit_plan():
        panel = win.pages.get("SDR")
        bandplan.edit_dialog(scroll, panel.plan_strip.set_plan if hasattr(panel, "plan_strip") else None)

    edit = QPushButton("Edit band plan")
    edit.clicked.connect(edit_plan)
    setting(card("Waterfall", lay), "Band plan", "Edit the allocations shown under the waterfall in Hz.", edit)
    if show_owner is not None:
        from PyQt6.QtCore import Qt
        from . import sdr_owner
        v = card("Who has the dongle", lay)
        texts["sdr_owner"] = label("Checking...")
        v.addWidget(texts["sdr_owner"])
        row, made = choices(sdr_owner.CHOICES, lambda owner: sdr_owner.choose(win, owner, show_owner))
        for b in made.values():
            b.setCheckable(False)        # the words above say who has it; a held button could lie
            b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        v.addWidget(row)
        v.addWidget(label("One program can use the dongle at a time. Choosing one asks first, stops what has it, "
                          "switches the SDR rail on if needed and starts the one you chose.", True))
    refresh_receivers = build_receivers(win, card("Receivers", lay), setting, label)
    v = card("Decoding", lay)

    def changed(key):
        def apply(on):
            win.set_flag(key, bool(on))
            getattr(win, "sdr_apply_settings", lambda: None)()
        return apply

    rds_box = onoff(changed("sdr_rds"))
    setting(v, "Decode RDS", SDR_RDS_HINT, rds_box)
    vor_box = onoff(changed("sdr_vor"))
    setting(v, "VOR bearing", SDR_VOR_HINT, vor_box)
    fox_box = onoff(changed("sdr_foxhunt"))
    setting(v, "Fox hunt", SDR_FOX_HINT, fox_box)
    v = card("rigctl server", lay)
    rig_box = onoff(changed("sdr_rigctl"))
    setting(v, "rigctl server", SDR_RIGCTL_HINT, rig_box)
    port = QSpinBox()
    port.setRange(sdr_extras.RIGCTL_PORT_MIN, sdr_extras.RIGCTL_PORT_MAX)
    port.setStyleSheet("font-size: 13pt;")

    def port_changed():
        value = int(port.value())
        win.settings["sdr_rigctl_port"] = value
        data.save_settings(dict(data.load_settings(), sdr_rigctl_port=value))
        getattr(win, "sdr_apply_settings", lambda: None)()

    port.editingFinished.connect(port_changed)
    setting(v, "Port", f"The TCP port clients connect to. Hamlib's usual one is {sdr_extras.RIGCTL_PORT_DEFAULT}.",
            port)

    v = card("Retro radio", lay)

    def radio_changed(on):
        win.settings["radio_tab"] = bool(on)
        data.save_settings(dict(data.load_settings(), radio_tab=bool(on)))
        if hasattr(win, "sync_optional_tabs"):
            win.sync_optional_tabs()

    radio_box = onoff(radio_changed)
    setting(v, "Radio tab", SDR_RADIO_HINT, radio_box)
    lay.addStretch(1)

    def refresh():
        refresh_receivers()
        rds_box.setChecked(win.flag("sdr_rds") is True)
        vor_box.setChecked(win.flag("sdr_vor") is True)
        fox_box.setChecked(win.flag("sdr_foxhunt") is True)
        rig_box.setChecked(win.flag("sdr_rigctl") is True)
        radio_box.setChecked(bool(win.settings.get("radio_tab")))
        port.blockSignals(True)
        port.setValue(sdr_extras.rigctl_port(win.settings.get("sdr_rigctl_port")))
        port.blockSignals(False)

    return scroll, refresh


TX_TAB_HINT = ("A screen over the gated builders - APRS, selective call, DTMF, POCSAG, remotes and RDS - where "
               "every send goes through the one transmit guard. There is no transmit-capable radio fitted yet, "
               "so it previews and builds frames and logs the intent; it never transmits.")
TX_CALL_HINT = ("Your station callsign, one to six letters or digits (a trailing SSID like M0ABC-7 is allowed). "
                "The amateur modes refuse to build a frame until this is set; the ISM-band modes do not need it.")


def build_transmit(win, page, card, onoff, setting, label):
    """The Transmit settings: the station callsign (required for the ham modes) and the Transmit tab toggle. The
    callsign is read live by the Transmit screen, so a ham send is gated on it before any button enables."""
    from PyQt6.QtWidgets import QLineEdit
    from . import data

    scroll, lay = page()
    v = card("Station", lay)

    call_edit = QLineEdit()
    call_edit.setMaxLength(12)
    call_edit.setStyleSheet("font-size: 13pt;")

    def call_changed():
        value = str(call_edit.text() or "").strip().upper()
        win.settings["tx_callsign"] = value
        data.save_settings(dict(data.load_settings(), tx_callsign=value))
        if getattr(win, "current_name", lambda: "")() == "Transmit" and hasattr(win, "transmit_on"):
            win.transmit_on()

    call_edit.editingFinished.connect(call_changed)
    setting(v, "Station callsign", TX_CALL_HINT, call_edit)

    v = card("Tab", lay)

    def tx_tab_changed(on):
        win.settings["transmit_tab"] = bool(on)
        data.save_settings(dict(data.load_settings(), transmit_tab=bool(on)))
        if hasattr(win, "rebuild_tabs"):
            win.rebuild_tabs()

    tx_box = onoff(tx_tab_changed)
    setting(v, "Transmit tab", TX_TAB_HINT, tx_box)
    lay.addStretch(1)

    def refresh():
        call_edit.blockSignals(True)
        call_edit.setText(str(win.settings.get("tx_callsign") or ""))
        call_edit.blockSignals(False)
        tx_box.setChecked(bool(win.settings.get("transmit_tab")))

    return scroll, refresh


WATCHLIST_INTRO = ("Tell me when a chosen word, callsign, aircraft, ship, pager address or mesh node turns up in a "
                   "decoder. A match becomes a notification under the Watch list source. It only reads what was "
                   "already received and never sends anything. The list is kept private to your account.")
WATCHLIST_FEED = ("Matching runs against decoder output as it arrives. A decoder that is not open feeds nothing, "
                  "so leave the list in place and it will catch anything the moment that decoder is listening.")


def build_watchlist(win, page, card, onoff, setting, label, button):
    """#483 Watch list: manage the saved rules that the pure matcher in ops_gui/watchlist checks each decoder
    event against. The rules persist to disk; win.watchlist is the one list the live adapters feed."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QWidget
    from . import watchlist as wl

    if getattr(win, "watchlist", None) is None:
        win.watchlist = wl.WatchList()
        win.watchlist.load()

    scroll, lay = page()
    v = card("Watch list", lay)
    v.addWidget(label(WATCHLIST_INTRO, True))

    type_box = QComboBox()
    for key, (name, _fields) in wl.TYPES.items():
        type_box.addItem(name, key)
    type_box.setStyleSheet("font-size: 13pt;")
    value_edit = QLineEdit()
    value_edit.setStyleSheet("font-size: 13pt;")
    note_edit = QLineEdit()
    note_edit.setStyleSheet("font-size: 13pt;")
    note_edit.setPlaceholderText("Optional note")
    add_b = button("Add")
    warn = label("", True)
    listw = QListWidget()
    listw.setStyleSheet("font-size: 13pt;")
    remove_b = button("Remove")

    def hint_for(kind):
        examples = {"word": "any text, for example petrol", "callsign": "for example M0ABC or BA123",
                    "icao": "a six-digit hex, for example 4CA2D1", "mmsi": "a nine-digit number",
                    "pager": "a numeric address", "node": "a mesh node id, for example !a1b2c3d4"}
        value_edit.setPlaceholderText(examples.get(kind, ""))

    hint_for(type_box.currentData())
    type_box.currentIndexChanged.connect(lambda _=0: hint_for(type_box.currentData()))

    def refill():
        previous = selected()
        listw.clear()
        for r in win.watchlist.rules:
            kind = wl.TYPES.get(r.get("type"), (r.get("type"), ()))[0]
            state = "" if r.get("enabled", True) else "  (off)"
            item = QListWidgetItem("%s: %s%s" % (kind, r.get("note") or r.get("value"), state))
            item.setData(Qt.ItemDataRole.UserRole, (r.get("type"), r.get("value")))
            listw.addItem(item)
            if item.data(Qt.ItemDataRole.UserRole) == previous:
                listw.setCurrentItem(item)
        refresh_toggle()

    def selected():
        item = listw.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def do_add():
        kind = type_box.currentData()
        rule = win.watchlist.add(kind, value_edit.text(), note_edit.text())
        if rule is None:
            warn.setText("That is not a valid %s, or it is already on the list." % wl.TYPES[kind][0].lower())
            return
        warn.setText("")
        value_edit.clear()
        note_edit.clear()
        win.watchlist.save()
        refill()

    def do_remove():
        sel = selected()
        if sel and win.watchlist.remove(*sel):
            win.watchlist.save()
            refill()

    def refresh_toggle():
        sel = selected()
        rule = next((r for r in win.watchlist.rules if (r.get("type"), r.get("value")) == sel), None)
        toggle_b.setEnabled(rule is not None)
        toggle_b.setChecked(rule is not None and rule.get("enabled", True))

    def do_toggle(on):
        sel = selected()
        if not sel:
            return
        for r in win.watchlist.rules:
            if (r.get("type"), r.get("value")) == sel:
                r["enabled"] = on
        win.watchlist.save()
        refill()

    add_b.clicked.connect(do_add)
    value_edit.returnPressed.connect(do_add)
    remove_b.clicked.connect(do_remove)
    toggle_b = onoff(do_toggle)
    toggle_b.setAccessibleName("Selected watch rule enabled")
    listw.currentItemChanged.connect(refresh_toggle)

    add_holder = QWidget()
    add_row = QHBoxLayout(add_holder)
    add_row.setContentsMargins(0, 0, 0, 0)
    add_row.setSpacing(4)
    add_row.addWidget(type_box)
    add_row.addWidget(value_edit, 1)
    add_row.addWidget(note_edit, 1)
    add_row.addWidget(add_b)
    setting(v, "Add a rule", "Pick what to watch for, type it, and add it. A word is looked for in any text; the "
                             "other types are compared only with the matching field.", add_holder)
    v.addWidget(warn)
    v.addWidget(label("Watching now:", True))
    v.addWidget(listw)
    btn_holder = QWidget()
    btn_row = QHBoxLayout(btn_holder)
    btn_row.setContentsMargins(0, 0, 0, 0)
    btn_row.setSpacing(4)
    btn_row.addStretch(1)
    btn_row.addWidget(QLabel("Enabled"))
    btn_row.addWidget(toggle_b)
    btn_row.addWidget(remove_b)
    v.addWidget(btn_holder)
    v.addWidget(label(WATCHLIST_FEED, True))
    lay.addStretch(1)
    refill()
    return scroll, refill


# ---- Tabs, Mesh and GPS, Network, Phones, Sounds and Steam: off-by-default features, a page for each subject.
#
# Every control here is a persisted flag read through win.flag()/win.set_flag(). All default OFF, so
# with nothing switched on the app behaves exactly as before. The backends (ops_agent.meshcore_engine,
# phone_charge, phone_link, gpstime, tiles, mqtt_bridge, alert_tones, favourites, selfcheck, satpass,
# files_store, webaccess) read these same flags to decide whether to act. Styling comes entirely from
# the shared setting()/onoff()/card() helpers, so the pages repaint with either skin.

# (flag key, title, hint). SWITCH_PAGES below says which page shows each one, and in what order.
PLATFORM_TOGGLES = (
    ("meshcore_engine", "MeshCore as an engine",
     "Offer MeshCore as a choice of mesh engine in the LoRa tab alongside Meshtastic. Off keeps Meshtastic only."),
    ("meshcore_send", "Allow sending on MeshCore",
     "Let the MeshCore engine transmit. Off is listen only, so the mesh is read but nothing is sent."),
    ("webaccess_enabled", "Phone web access",
     "Lets me open a status page for a paired phone on the local network. Off means nothing listens."),
    ("offline_tiles", "Keep offline map tiles",
     "Cache map tiles so the map works with no network. Off clears nothing but stops new caching."),
    ("mqtt_bridge", "MQTT and Home Assistant",
     "Show broker and source settings. Publishing requires a separate Start each session."),
    ("gpstime_apply", "GPS time discipline",
     "Show GPS time and NTP setup in GPS. Turning this off hides the controls without undoing applied settings."),
    ("iphone_charge_control", "iPhone charge control",
     "Manage charging of a tethered iPhone through the USB port. Off leaves the port at its normal power."),
    ("tether_keeper", "Phone tether keeper",
     "Keep the Bluetooth tether to your phone (iPhone or Android) alive and rejoin it if it drops. "
     "Needs aiov2-phone-link.service running. Off never touches the link."),
    ("favourites_on", "Favourites",
     "Keep a list of favourite frequencies and tune to them quickly. Off hides the list."),
    ("files_notes_on", "Files and notes",
     "A screen for browsing saved files and keeping short notes. Off keeps it out of the way."),
    ("open_windows_on", "Windows",
     "A tab with a card for each open window, to switch to or close from the D-pad. Off hides the tab."),
    ("satpass_on", "Satellite passes",
     "List upcoming amateur and weather satellite passes and tune to one. Off hides the list."),
    ("occupancy_on", "Spectrum occupancy",
     "Leave the SDR sweeping a band for hours and see what was busy, when and where. Off hides the tab."),
    ("comms_plan_on", "Comms plan",
     "Keep your PACE plan, check-in times, contacts and repeaters in a private file here, with a list of channels "
     "to listen to. Off hides the tab and keeps the plan."),
    ("library_on", "Offline library",
     "Read PDF, EPUB, text, Markdown and Kiwix books with no network. Off hides the tab and leaves your files alone."),
    ("alert_tones", "Alert tones",
     "Play a short tone when a watch-list or Flock hit comes in. Off stays silent."),
    ("quiet_mode", "Quiet mode",
     "Silences the alert tones above and nothing else. Notices still show, and button sounds, speech and media "
     "still play."),
    ("ui_sounds", "Button and toggle sounds",
     "Play a soft click when you press a button or flip a toggle. Off is silent."),
    ("tool_index_on", "Tool index",
     "A searchable index of every tool in the app, reachable from Help. Off keeps Help as it is."),
    ("security_tools", "Security tools",
     "A Security page in the Tools tab: the security tools on this kit, their help, and commands typed for you to "
     "read first. For systems you own or may test. Off hides the page."),
    ("traffic_monitor", "Passive traffic monitor",
     "Listen to traffic on your own private wired subnet from the Network tab. Off means nothing listens."),
    ("steamlink_gamepad", "uConsole gamepad for Steam",
     "Map the D-pad and A, B, X, Y for Steam Link, Steam and Proton games opened from Apps. Use gamepad mode."),
    ("steamlink_prefer_uconsole", "Prefer uConsole buttons in Steam Link",
     "With the gamepad option on, use the Apps layout over conflicting saved face buttons in native Steam Link. The saved file stays unchanged."),
    ("steamlink_hint", "Steam Link Wi-Fi hint",
     "When Steam Link is streaming, offer to power the stronger Wi-Fi for a smoother picture. Off never prompts."),
)

# (Settings page, the switches it shows). Everything that names the page of a switch reads it from here.
SWITCH_PAGES = (
    ("Tabs", ("satpass_on", "occupancy_on", "offline_tiles", "comms_plan_on",
              "favourites_on", "files_notes_on", "library_on", "open_windows_on", "tool_index_on", "security_tools")),
    ("Mesh and GPS", ("meshcore_engine", "meshcore_send", "gpstime_apply")),
    ("Network", ("mqtt_bridge", "traffic_monitor")),
    ("Phones", ("webaccess_enabled", "iphone_charge_control", "tether_keeper")),
    ("Sounds", ("alert_tones", "quiet_mode", "ui_sounds")),
    ("Steam", ("steamlink_gamepad", "steamlink_prefer_uconsole", "steamlink_hint")),
)
PAGE_OF_SWITCH = {key: name for name, keys in SWITCH_PAGES for key in keys}


def antenna_calculation(frequency):
    """Lengths in metres for a positive, finite frequency in MHz, using the SDR antenna aid."""
    from .sdr_panel import antenna_lengths

    try:
        mhz = float(frequency)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(mhz) or mhz <= 0:
        return None
    lengths = antenna_lengths(mhz)
    return lengths if all(math.isfinite(length) for length in lengths.values()) else None


def generate_password(length=20, symbols=True):
    """Generate a password with every selected character group using system randomness."""
    groups = [string.ascii_lowercase, string.ascii_uppercase, string.digits]
    if symbols:
        groups.append(string.punctuation)
    if not isinstance(length, int) or not len(groups) <= length <= 128:
        raise ValueError("Invalid password length")
    alphabet = "".join(groups)
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(length))
        if all(any(char in group for char in password) for group in groups):
            return password


def self_check_summary(items):
    """Use the existing decoder report counts, retaining skipped and failed check details."""
    from ops_agent import selfcheck

    report = selfcheck.report_section(items)["selfcheck"]
    counts = report["counts"]
    summary = f"{counts['pass']} passed / {counts['fail']} FAILED"
    if counts["skipped"]:
        summary += f" / {counts['skipped']} skipped"
    if counts["fail"] or counts["skipped"]:
        summary += "\n" + report["summary"]
    return summary


def build_self_check(v, setting, label, button):
    """Fill the card layout `v` with the decoder self-check: a button and its result."""
    from ops_agent import selfcheck

    result = label("")
    check_b = button("Run self-check")

    def run_check():
        result.setText("Running...")
        try:
            result.setText(self_check_summary(selfcheck.run_all()))
        except Exception as exc:                       # a self-check must never take the app down
            result.setText("Self-check could not run: %s" % exc)

    check_b.clicked.connect(run_check)
    setting(v, "Run the built-in self-check", "Exercise the decoders against known fixtures and report what passed.",
            check_b)
    v.addWidget(result)


def build_utilities(win, page, columns, card, onoff, setting, label, button):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import (QApplication, QHBoxLayout, QLineEdit,
                                 QPlainTextEdit, QSpinBox, QWidget)
    from .sdr_panel import length_text

    scroll, lay = page()
    left, right = columns(lay)
    v = card("Stopwatch", left)
    clock = label("00:00:00.00")
    clock.setAccessibleName("Elapsed time")
    v.addWidget(clock)
    controls = QWidget()
    row = QHBoxLayout(controls)
    row.setContentsMargins(0, 0, 0, 0)
    start, lap, reset = (button(text) for text in ("Start", "Lap", "Reset"))
    for control in (start, lap, reset):
        row.addWidget(control)
    v.addWidget(controls)
    laps = QPlainTextEdit()
    laps.setReadOnly(True)
    laps.setAccessibleName("Lap times")
    laps.setPlaceholderText("Lap times appear here.")
    laps.setMaximumHeight(160)
    v.addWidget(laps)
    timer = QTimer(scroll)
    timer.setInterval(30)
    started, elapsed, last_lap, lap_number = None, 0.0, 0.0, 0

    def current_elapsed():
        return elapsed + (time.monotonic() - started if started is not None else 0.0)

    def format_time(seconds):
        ticks = int(seconds * 100)
        minutes, seconds = divmod(ticks // 100, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{ticks % 100:02d}"

    def refresh_clock():
        clock.setText(format_time(current_elapsed()))
        lap.setEnabled(started is not None)

    def toggle_clock():
        nonlocal started, elapsed
        if started is None:
            started = time.monotonic()
            timer.start()
            start.setText("Pause")
        else:
            elapsed = current_elapsed()
            started = None
            timer.stop()
            start.setText("Resume")
        refresh_clock()

    def record_lap():
        nonlocal last_lap, lap_number
        total = current_elapsed()
        lap_number += 1
        laps.appendPlainText(f"Lap {lap_number}: {format_time(total - last_lap)} (total {format_time(total)})")
        last_lap = total

    def reset_clock():
        nonlocal started, elapsed, last_lap, lap_number
        timer.stop()
        started, elapsed, last_lap, lap_number = None, 0.0, 0.0, 0
        start.setText("Start")
        laps.clear()
        refresh_clock()

    timer.timeout.connect(refresh_clock)
    start.clicked.connect(toggle_clock)
    lap.clicked.connect(record_lap)
    reset.clicked.connect(reset_clock)
    refresh_clock()

    v = card("Antenna length calculator", right)
    frequency = QLineEdit("100")
    frequency.setMaximumWidth(150)
    setting(v, "Frequency (MHz)", "Velocity factor 0.95.", frequency)
    lengths_label = label("")
    v.addWidget(lengths_label)

    def calculate():
        lengths = antenna_calculation(frequency.text())
        if lengths is None:
            lengths_label.setText("Enter a positive frequency in MHz.")
        else:
            lengths_label.setText("\n".join(f"{name}: {length_text(lengths[key])}" for key, name in
                                            (("quarter", "Quarter wave"), ("half", "Half wave"),
                                             ("five_eighths", "Five-eighths wave"))))

    frequency.textChanged.connect(calculate)
    calculate()

    v = card("Password generator", right)
    length = QSpinBox()
    length.setRange(8, 128)
    length.setValue(20)
    setting(v, "Password length", "Characters", length)
    symbols = onoff(lambda: None)
    symbols.setChecked(True)
    setting(v, "Include symbols", "", symbols)
    password = QLineEdit()
    password.setReadOnly(True)
    password.setAccessibleName("Generated password")
    v.addWidget(password)
    controls = QWidget()
    row = QHBoxLayout(controls)
    row.setContentsMargins(0, 0, 0, 0)
    generate, copy = button("Generate"), button("Copy")
    row.addWidget(generate)
    row.addWidget(copy)
    v.addWidget(controls)

    def regenerate():
        password.setText(generate_password(length.value(), symbols.isChecked()))
        copy.setEnabled(True)

    def copy_password():
        QApplication.clipboard().setText(password.text())
        win.say("Password copied.")

    def clear_password():
        password.clear()
        copy.setEnabled(False)

    generate.clicked.connect(regenerate)
    copy.clicked.connect(copy_password)
    length.valueChanged.connect(clear_password)
    symbols.toggled.connect(clear_password)
    clear_password()
    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)
    return scroll


def feature_switches(win, v, keys, onoff, setting, changed=None):
    """Add the switches for these PLATFORM_TOGGLES keys to the card layout `v`. Returns {key: switch}."""
    boxes = {}
    for key in keys:
        title, hint = next((t, h) for k, t, h in PLATFORM_TOGGLES if k == key)
        box = onoff(lambda on, k=key: (changed or win.set_flag)(k, bool(on)))
        setting(v, title, hint, box)
        boxes[key] = box
    return boxes


def show_flags(win, boxes):
    """Set each switch to its saved flag."""
    for key, box in boxes.items():
        box.setChecked(bool(win.flag(key)))


def build_tabs(win, page, columns, card, onoff, setting, label, button):
    """The Tabs Settings page: the optional tabs and pages. Returns (scroll, refresh)."""
    from . import library_panel

    scroll, lay = page()
    left, right = columns(lay)
    v = card("Radio and map", left)
    boxes = feature_switches(win, v, ("satpass_on", "occupancy_on", "offline_tiles", "comms_plan_on"), onoff, setting)
    v = card("Other tabs", left)
    v.addWidget(label("Home, Shortcuts, Power, Apps and Decoders are in Settings > General. Radio is in Settings > SDR. "
                      "Transmit and Map have pages of their own, and Web access is in Settings > Phones.", True))
    v = card("Files and tools", right)
    boxes.update(feature_switches(win, v, ("favourites_on", "files_notes_on", "library_on"), onoff, setting))
    library_panel.build_folder_rows(v, setting, label, button)
    boxes.update(feature_switches(win, v, ("open_windows_on", "tool_index_on", "security_tools"), onoff, setting))
    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh():
        show_flags(win, boxes)

    refresh()
    return scroll, refresh


def build_mesh_gps(win, page, columns, card, onoff, setting, label, button):
    """The Mesh and GPS Settings page. Returns (scroll, refresh)."""
    scroll, lay = page()
    left, right = columns(lay)
    boxes = feature_switches(win, card("MeshCore", left), ("meshcore_engine", "meshcore_send"), onoff, setting)
    boxes.update(feature_switches(win, card("GPS", right), ("gpstime_apply",), onoff, setting))
    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh():
        show_flags(win, boxes)

    refresh()
    return scroll, refresh


def build_phones(win, page, columns, card, onoff, setting, label, button):
    """The Phones Settings page. Returns (scroll, refresh)."""
    from . import power_tools

    def changed(key, on):
        win.set_flag(key, on)
        if on and key in power_tools.PHONE_SERVICES:
            power_tools.offer_phone_service(win, key)

    scroll, lay = page()
    left, right = columns(lay)
    boxes = feature_switches(win, card("Charging and tethering", left), ("iphone_charge_control", "tether_keeper"),
                             onoff, setting, changed)
    boxes.update(feature_switches(win, card("Web access", right), ("webaccess_enabled",), onoff, setting, changed))
    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh():
        show_flags(win, boxes)

    refresh()
    return scroll, refresh


def build_sounds(win, page, columns, card, onoff, setting, label, button):
    """The Sounds Settings page. Returns (scroll, refresh)."""
    from PyQt6.QtWidgets import QSpinBox
    from ops_agent import alert_tones

    scroll, lay = page()
    left, right = columns(lay)
    v = card("Alerts", left)
    boxes = feature_switches(win, v, ("alert_tones",), onoff, setting)
    volume = QSpinBox()
    volume.setRange(0, 100)
    volume.setSuffix("%")
    volume.setStyleSheet("font-size: 13pt;")

    def volume_changed(value):
        win.settings["alert_volume"] = value
        data.save_settings(dict(data.load_settings(), alert_volume=value))

    volume.valueChanged.connect(volume_changed)
    setting(v, "Alert volume", "Volume of notification alert tones. 0% is silent.", volume)
    boxes.update(feature_switches(win, v, ("quiet_mode",), onoff, setting))
    boxes.update(feature_switches(win, card("Buttons", right), ("ui_sounds",), onoff, setting))
    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh():
        show_flags(win, boxes)
        volume.blockSignals(True)
        volume.setValue(alert_tones.volume_percent(win.settings.get("alert_volume")))
        volume.blockSignals(False)

    refresh()
    return scroll, refresh


def build_steam(win, page, columns, card, onoff, setting, label, button):
    """The Steam Settings page. Returns (scroll, refresh)."""
    scroll, lay = page()
    left, right = columns(lay)
    boxes = feature_switches(win, card("Gamepad", left), ("steamlink_gamepad", "steamlink_prefer_uconsole"),
                             onoff, setting)
    boxes.update(feature_switches(win, card("Streaming", right), ("steamlink_hint",), onoff, setting))
    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh():
        show_flags(win, boxes)

    refresh()
    return scroll, refresh


def build_network(win, page, columns, card, onoff, setting, label, button):
    """The Network Settings page: the MQTT bridge and the traffic monitor. Returns (scroll, refresh)."""
    scroll, lay = page()
    left, right = columns(lay)
    boxes = feature_switches(win, card("Home Assistant", left), ("mqtt_bridge",), onoff, setting)
    boxes.update(feature_switches(win, card("Traffic", left), ("traffic_monitor",), onoff, setting))

    # MQTT broker config (#465): host, port, topic and credentials for ops_agent.mqtt_bridge, which keeps its
    # own store (mqtt_bridge.json). The fields are live only when the mqtt_bridge gate is on.
    from PyQt6.QtWidgets import QLineEdit
    from ops_agent import mqtt_bridge

    mqtt_card = card("MQTT broker", right)
    mqtt_fields = {}
    mqtt_loaded = mqtt_bridge.load_settings()

    def mqtt_line(key, placeholder, secret=False):
        value = mqtt_loaded.get(key, "")
        e = QLineEdit("" if value is None else str(value))
        e.setPlaceholderText(placeholder)
        if secret:
            e.setEchoMode(QLineEdit.EchoMode.Password)
        mqtt_fields[key] = e
        return e

    setting(mqtt_card, "Host", "The broker's address.", mqtt_line("host", "localhost"))
    setting(mqtt_card, "Port", "Usually 1883.", mqtt_line("port", "1883"))
    setting(mqtt_card, "Base topic", "Topic prefix for everything published.", mqtt_line("base_topic", "aiov2"))
    setting(mqtt_card, "Username", "Blank for an open broker.", mqtt_line("username", ""))
    setting(mqtt_card, "Password", "Held in the bridge store, never shown elsewhere.",
            mqtt_line("password", "", secret=True))
    from PyQt6.QtCore import QTimer
    from ops_agent import cli_link
    from . import mqtt_telemetry

    choices = {}
    for key, title, hint in (
        ("battery", "Publish battery", "Charge, voltage, current and charging state."),
        ("rails", "Publish rails", "Known power switch states."),
        ("gps", "Publish GPS fix", "Fix availability and satellite count."),
        ("position", "Share my GPS position", "Also publish this kit's live latitude, longitude and altitude."),
        ("sensors433", "Publish 433 MHz sensors", "Recent measurements from the Sensors decoder."),
        ("mesh", "Publish mesh readings", "Recent signal and battery readings. No names, messages or node positions."),
    ):
        box = onoff(lambda _on: None)
        box.setChecked(mqtt_loaded.get("position") is True if key == "position"
                       else mqtt_loaded.get("allow", {}).get(key) is True)
        choices[key] = box
        setting(mqtt_card, title, hint, box)

    mqtt_save = button("Save broker settings")
    mqtt_run = button("Start bridge")
    mqtt_note = label(mqtt_loaded.get("recovery_warning", ""), True)
    mqtt_note.setWordWrap(True)
    setting(mqtt_card, "Save", "Save the broker and source choices without connecting.", mqtt_save)
    setting(mqtt_card, "Publish", "Use a trusted local broker. MQTT here is unencrypted. "
            "Start saves these choices and publishes only readings already held by Ops.", mqtt_run)
    mqtt_card.addWidget(mqtt_note)
    timer = QTimer(scroll)
    timer.setInterval(1000)
    next_sample = 0.0

    def reload_mqtt(saved):
        nonlocal mqtt_loaded
        mqtt_loaded = saved
        for key, field in mqtt_fields.items():
            value = saved.get(key, "")
            field.setText("" if value is None else str(value))
        for key in mqtt_bridge.SOURCES:
            choices[key].setChecked(saved.get("allow", {}).get(key) is True)
        choices["position"].setChecked(saved.get("position") is True)
        gate_mqtt()
        mqtt_note.setText(saved.get("recovery_warning") or
                          "Broker settings changed elsewhere. Review the updated settings before continuing.")

    def save_mqtt(*, starting=False):
        nonlocal mqtt_loaded
        if win.flag("mqtt_bridge") is not True:
            return None
        try:
            mqtt_bridge.parse_port(mqtt_fields["port"].text())
        except ValueError:
            mqtt_note.setText(mqtt_bridge.PORT_ERROR)
            mqtt_fields["port"].setFocus()
            return None
        if starting and not any(choices[key].isChecked() for key in mqtt_bridge.SOURCES):
            mqtt_note.setText("Choose at least one source before starting.")
            return None
        try:
            with cli_link._session("--mqtt") as session:
                if not session.acquire():
                    mqtt_note.setText("Stop the other MQTT session before changing settings.")
                    return None
                saved = mqtt_bridge.load_settings()
                if saved != mqtt_loaded:
                    reload_mqtt(saved)
                    return None
                if saved.get("recovery_warning") and (starting or not mqtt_fields["host"].text().strip()):
                    mqtt_note.setText(saved["recovery_warning"])
                    return None
                merged = mqtt_bridge.update_fields(saved, **{key: field.text() for key, field in mqtt_fields.items()})
                if (merged["host"], merged["port"]) != (saved.get("host"), saved.get("port")):
                    merged["alias_seed"] = ""
                merged["allow"] = {key: choices[key].isChecked() for key in mqtt_bridge.SOURCES}
                merged["position"] = merged["allow"]["gps"] and choices["position"].isChecked()
                merged["enabled"] = False
                if not merged.get("alias_seed"):
                    merged["alias_seed"] = secrets.token_hex(32)
                mqtt_bridge.save_settings(merged)
        except (OSError, ValueError):
            mqtt_note.setText("Could not save broker settings. The bridge has not started.")
            return None
        if merged.pop("recovery_warning", None):
            mqtt_note.setText("Settings saved. Original kept in mqtt_bridge.json.corrupt. Check sources before starting.")
        else:
            mqtt_note.setText("Broker and source settings saved.")
        mqtt_loaded = merged
        return merged

    def gate_mqtt():
        on = win.flag("mqtt_bridge") is True
        active = getattr(win, "mqtt_bridge", None)
        busy = active is not None and active.thread.is_alive()
        for control in (*mqtt_fields.values(), *choices.values(), mqtt_save):
            control.setEnabled(on and not busy)
        if not choices["gps"].isChecked():
            choices["position"].setChecked(False)
            choices["position"].setEnabled(False)
        mqtt_run.setEnabled(on and (not busy or not active.done.is_set()))
        mqtt_run.setText("Stop bridge" if busy else "Start bridge")

    def poll_mqtt():
        nonlocal next_sample
        active = getattr(win, "mqtt_bridge", None)
        if active is None or not active.thread.is_alive():
            timer.stop()
            mqtt_note.setText(getattr(active, "last_error", "") or "Bridge stopped.")
            win.mqtt_bridge = None
            gate_mqtt()
            return
        if win.flag("mqtt_bridge") is not True:
            active.stop()
        elif not active.done.is_set() and active.online and time.monotonic() >= next_sample:
            next_sample = time.monotonic() + 5
            active.sample(win)
        if active.done.is_set():
            mqtt_note.setText("Stopping bridge...")
        elif active.online:
            mqtt_note.setText(f"Connected. {active.sent} messages sent.")
        gate_mqtt()

    def toggle_mqtt():
        nonlocal next_sample
        active = getattr(win, "mqtt_bridge", None)
        if active is not None and active.thread.is_alive():
            active.stop()
            poll_mqtt()
            return
        settings = save_mqtt(starting=True)
        if settings is not None:
            next_sample = 0.0
            win.mqtt_bridge = mqtt_telemetry.DesktopSession(settings)
            mqtt_note.setText("Connecting to the broker...")
            win.mqtt_bridge.thread.start()
            timer.start()
            gate_mqtt()

    def stop_changed_session():
        active = getattr(win, "mqtt_bridge", None)
        if active is not None and active.thread.is_alive() and not active.done.is_set():
            active.stop()
            poll_mqtt()

    def changed_broker():
        stop_changed_session()
        # Do not carry credentials or an old location consent across brokers.
        for key in ("username", "password"):
            mqtt_fields[key].clear()
        for box in choices.values():
            box.setChecked(False)
        mqtt_note.setText("Broker changed. Choose sources again and enter any credentials.")
        gate_mqtt()

    def gps_changed(checked):
        if not checked:
            stop_changed_session()
        gate_mqtt()

    for key in ("host", "port"):
        mqtt_fields[key].textChanged.connect(changed_broker)
    mqtt_run.clicked.connect(toggle_mqtt)
    mqtt_save.clicked.connect(lambda _=False: save_mqtt())
    choices["gps"].toggled.connect(gps_changed)
    choices["position"].toggled.connect(gps_changed)
    boxes["mqtt_bridge"].clicked.connect(lambda _=False: gate_mqtt())

    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh_network():
        show_flags(win, boxes)
        gate_mqtt()

    refresh_network()
    return scroll, refresh_network
