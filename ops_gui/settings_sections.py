"""Build self-contained pages for Settings with the host's normal widget factories."""
import os

from . import data, notify


def build_notifications(win, page, columns, card, onoff, setting, label, button):
    scroll, lay = page()
    left, right = columns(lay)
    v = card("What to tell me about", left)
    note_boxes = {}
    for key, name in notify.SOURCES:
        box = onoff(lambda on, k=key: win.set_notification(k, on))
        setting(v, name, "", box)
        note_boxes[key] = box
    left.addStretch(1)
    v = card("How", right)
    for key, name, hint in (("toasts", "Pop-up notices inside the app", "A notice over the corner of the window."),
                            ("system", "Desktop notifications too", "The desktop's own, which show when the app "
                                                                    "is behind another window.")):
        box = onoff(lambda on, k=key: win.set_notification(k, on))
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
        daemon_note.setText("A desktop notification service is running." if win.notifier.daemon_available() else
                            "No desktop notification service found, so only in-app notices will show. "
                            "To get desktop ones install one: sudo apt install dunst")

    return scroll, refresh_notifications


def build_power(win, texts, page, columns, card, onoff, setting, label, button):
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
    left.addStretch(1)
    v = card("Measured rail power", right)
    texts["measured"] = label("")
    v.addWidget(texts["measured"])
    clear_m = button("Clear")

    def do_clear_measurements():
        if win.ask("Forget every saved rail measurement?"):
            try:
                os.remove(data.rail_cache_path())
            except OSError:
                pass
            win.rail_cache = {}
            win.update_rails()
            refresh_measured()

    clear_m.clicked.connect(do_clear_measurements)
    clear_row = setting(v, "Clear measurements", "Forget every saved rail measurement.", clear_m)
    right.addStretch(1)
    lay.addStretch(1)

    def refresh_measured():
        cache = data.load_rail_power()
        lines = [f"{data.RAIL_LABEL.get(n, n)}: {data.rail_power_text(n, cache)}" for n in data.RAILS if n in cache]
        texts["measured"].setText("\n".join(lines) or "Nothing measured yet. Measuring is offered on Home (right-click a rail) when the uConsole runs on battery.")
        clear_row.setVisible(bool(lines))

    return scroll, refresh_measured


def build_lora(win, texts, page, card, onoff, setting, label, ack_hint):
    scroll, lay = page()
    v = card("Meshtastic", lay)
    texts["mesh"] = label("Checking...")
    v.addWidget(texts["mesh"])
    v.addWidget(label("meshtasticd starts when the LoRa rail comes on. To also start it at boot: "
                      "aiov2_ctl --mesh-on-boot (or --mesh-off-boot).", True))
    v = card("Sending", lay)
    ack_box = onoff(lambda on: win.set_flag("mesh_want_ack", bool(on)))
    setting(v, "Ask for acknowledgement", ack_hint, ack_box)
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
        change = iga.setting_to_save(iga_data.load_settings(), key, value, opening)
        if change is None:
            return
        if isinstance(getattr(win, "settings", None), dict):
            win.settings[key] = value
        iga_data.save_settings(dict(iga_data.load_settings(), **{key: value}))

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
        save_iga("iga_search", value, opening)
        for key, b in search_buttons.items():
            b.setChecked(key == value)
        custom.setEnabled(value == "custom")

    search_row, search_buttons = choices(iga.SEARCH_CHOICES, pick_search)
    setting(v, "Search engine", "Text that is not an address goes only to the engine chosen here. With no "
                                "search, it goes nowhere.", search_row)
    v.addWidget(label("Custom search address, with %s where the words go:", True))
    v.addWidget(custom)
    v.addWidget(custom_note)
    custom.editingFinished.connect(lambda: (save_iga("iga_search_custom", custom.text().strip()), note_custom()))
    pick_search(cur["iga_search"], opening=True)          # shows the choice; writes nothing
    note_custom()

    open_links = onoff(lambda on: save_iga("iga_open_links", bool(on)))
    open_links.setChecked(cur["iga_open_links"])
    setting(v, "Open AIO web links in IGA", "Open clicked links in the standalone IGA window.", open_links)

    v = card("Kept on this uConsole", lay)
    def browser_pref(key):
        def changed(on):
            save_iga(key, bool(on))
            win.say("Restart IGA or the Ops app to apply this browser setting.")
        return changed

    keep_sites = onoff(browser_pref("iga_keep_site_data"))
    keep_sites.setChecked(cur["iga_keep_site_data"])
    setting(v, "Keep site logins and data", "Off by default. A private session keeps site data in memory. "
                                           "Restart the browser after changing this.", keep_sites)
    images = onoff(browser_pref("iga_load_images"))
    images.setChecked(cur["iga_load_images"])
    setting(v, "Load page images", "Turn off to use less bandwidth. Restart the browser to apply.", images)
    history_b = onoff(lambda on: save_iga("iga_history", bool(on)))
    history_b.setChecked(cur["iga_history"])
    setting(v, "Remember visited pages", "Off unless you switch it on. Up to 500 pages, kept in "
                                         "~/.local/share/aiov2_ctl/iga and readable only by you.", history_b)
    wipe_b = onoff(browser_pref("iga_clear_on_close"))
    wipe_b.setChecked(cur["iga_clear_on_close"])
    setting(v, "Clear the session on exit", "Uses a private session and clears IGA history on close. "
                                           "Existing saved profiles and bookmarks are kept.", wipe_b)
    def status_switched(on):
        save_iga("iga_status_bar", bool(on))
        if callable(getattr(win, "apply_chrome", None)):
            win.apply_chrome()                  # at once, no restart

    status_b = onoff(status_switched)
    status_b.setChecked(cur["iga_status_bar"])
    setting(v, "Show the app's status bar on the IGA tab", "Keeps the battery, CPU and key-hint line in view, "
                                                           "at the cost of one line of the web page.", status_b)
    forget_b = button("Clear history")
    forget_b.clicked.connect(lambda: (iga.clear_history(iga.user_folder()), win.say("IGA's history is cleared.")))
    setting(v, "Visited pages", "Removes the list of visited pages now.", forget_b)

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


def build_accessibility(win, sub, reading_layouts, page, columns, card, onoff, setting, choices):
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import QBoxLayout, QComboBox, QLabel
    from . import style

    scroll, lay = page()
    left, right = columns(lay)
    v = card("Trackball click", left)
    click_box = onoff(lambda on: win.set_flag("trackball_left_click", on))
    click_box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    click_box.setAccessibleName("Trackball press acts as left click")
    setting(v, "Trackball press acts as left click",
            "Press the ball once to select or activate what is under the pointer. Turn this off for the "
            "usual middle-button action. On by default on the uConsole.", click_box)
    track_box = onoff(lambda on: win.set_flag("trackball_longpress", on))
    setting(v, "Long-press the trackball for right-click",
            "When a press acts as a left click, hold it for the context menu (Back on empty space). A quick press still selects the "
            "item under the pointer. Off by default.", track_box)
    track_row, track_buttons = choices(((300, "300 ms"), (500, "500 ms"), (800, "800 ms")),
                                       lambda c: win.set_trackball_ms(c))
    setting(v, "How long is a long press", "How long to hold before it counts as a right-click. Tune to the "
                                           "feel of your own trackball.", track_row)
    left.addStretch(1)
    v = card("Motion and reading", right)
    motion_box = onoff(lambda on: win.set_flag("reduce_motion", on))
    setting(v, "Reduce motion", "Open drawers and notices immediately and move switches without animation.", motion_box)
    duration = QComboBox()
    for seconds in (3, 5, 7, 10, 15, 20, 30):
        duration.addItem(f"{seconds} seconds", seconds)

    def set_notice_duration(index):
        seconds = duration.itemData(index)
        if seconds is not None:
            win.settings["notice_seconds"] = seconds
            data.save_settings(dict(data.load_settings(), notice_seconds=seconds))

    duration.currentIndexChanged.connect(set_notice_duration)
    setting(v, "Notice duration", "Applies to new pop-up notices. Notices with actions stay open.", duration)

    def apply_reading():
        reading = bool(win.flag("reading_preset"))
        for layout in reading_layouts:
            layout.setDirection(QBoxLayout.Direction.TopToBottom if reading else QBoxLayout.Direction.LeftToRight)
        for widget in sub.findChildren(QLabel):
            if not widget.property("readingLabel"):
                continue
            original = widget.property("readingOriginal")
            if original is None:
                original = widget.styleSheet()
                widget.setProperty("readingOriginal", original)
            if reading:
                widget.setProperty("readingActive", True)
                font = widget.font()
                font.setFamily("Spleen 12x24")
                font.setPixelSize(24)
                font.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
                widget.setFont(font)
                widget.setStyleSheet(style.muted_sheet(original, win.theme) +
                                     ' font-family: "Spleen 12x24"; font-size: 24px;')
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
        motion_box.setChecked(bool(win.flag("reduce_motion")))
        reading_box.setChecked(bool(win.flag("reading_preset")))
        duration.blockSignals(True)
        index = duration.findData(win.flag("notice_seconds"))
        duration.setCurrentIndex(index if index >= 0 else duration.findData(7))
        duration.blockSignals(False)
        apply_reading()

    def refresh_trackball():
        click_box.setChecked(win.trackball_left_click)
        track_box.setChecked(bool(win.flag("trackball_longpress")))
        chosen_ms = int(win.flag("trackball_longpress_ms") or 500)
        for value, b in track_buttons.items():
            b.setChecked(value == chosen_ms)

    return scroll, apply_reading, refresh_accessibility, refresh_trackball
