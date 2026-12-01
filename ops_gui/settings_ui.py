"""The Settings tab: sub tabs that are always shown, whatever rails are powered."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time

from . import dashboard, data, features, notify, reports, updates
from .iga import open_link

REFRESH_CHOICES = (5, 10, 30, 60)
MESH_ACK_HINT = ("Off unless you switch it on. When on, each message you send asks for an acknowledgement, and the "
                 "mesh retries a message that is not acknowledged, so the radio sends more. Your messages then show "
                 "as acknowledged, failed or not acknowledged. When off, a message only shows as handed to the radio.")


def build_settings(win, Bridge_signals):
    """Return (widget, hooks). `win` is the main window; it provides ask(), set_theme_choice()
    and the shared settings. Imports are local so the module loads without PyQt6 in tests."""
    from PyQt6.QtCore import Qt, QTimer, QUrl
    from PyQt6.QtWidgets import (QApplication, QBoxLayout, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout,
                                 QLabel, QPlainTextEdit, QPushButton, QScrollArea, QTabWidget,
                                 QVBoxLayout, QWidget)
    from .foldertabs import FolderTabWidget

    def page():
        inner = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(inner)
        return scroll, QVBoxLayout(inner)

    def card(title, lay):
        box = QFrame()
        box.setObjectName("card")
        v = QVBoxLayout(box)
        head = QLabel(title.upper())
        head.setObjectName("tag")
        v.addWidget(head, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(box)
        return v

    reading_layouts = []

    def label(text="", muted=False):
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setStyleSheet("font-size: 13pt;" + (" color: #9e9e9e;" if muted else ""))
        lab.setProperty("readingLabel", True)
        return lab

    def button(text):
        b = QPushButton(text)
        b.setStyleSheet("font-size: 13pt;")
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return b

    sub = FolderTabWidget()
    sub.setObjectName("subtabs")
    sub.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    texts = {}      # key -> label that a background fetch fills in

    # ---- General: two columns of cards; each line is a setting, what it is on the left, its control on the right
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import QFontComboBox
    from . import startup, style

    def setting(v, title, hint, control):
        line = QFrame()
        line.setObjectName("setting")
        h = QHBoxLayout(line)
        h.setContentsMargins(2, 7, 2, 7)
        h.setSpacing(18)
        words = QVBoxLayout()
        words.setSpacing(1)
        name = QLabel(title)
        name.setStyleSheet("font-size: 13pt;")
        name.setWordWrap(True)
        name.setProperty("readingLabel", True)
        name.setBuddy(control)
        control.setAccessibleName(title)
        control.setAccessibleDescription(hint)
        if control.layout() is not None:
            buttons = control.findChildren(QPushButton)
            if buttons:
                name.setBuddy(buttons[0])
                for child in buttons:
                    child.setAccessibleDescription(title + (". " + hint if hint else ""))
        words.addWidget(name)
        if hint:
            small = QLabel(hint)
            small.setWordWrap(True)
            small.setStyleSheet("font-size: 10pt; color: #9e9e9e;")
            small.setProperty("readingLabel", True)
            words.addWidget(small)
        h.addLayout(words, 1)
        h.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        v.addWidget(line)
        return line

    def onoff(changed):
        """A switch that says what it is: ON or OFF."""
        b = QPushButton("OFF")
        b.setCheckable(True)
        b.setFixedWidth(92)
        b.setStyleSheet("font-size: 13pt;")
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.toggled.connect(lambda on: b.setText("ON" if on else "OFF"))
        b.clicked.connect(changed)
        return b

    def choices(options, chosen):
        """A row of buttons of which one is down. Returns (the row, {value: its button})."""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        made = {}
        for value, name in options:
            b = button(name)
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, v=value: chosen(v))
            row.addWidget(b)
            made[value] = b
        return holder, made

    def columns(lay, wide=1, narrow=1):
        """Two columns of cards side by side on a page. Returns (left, right)."""
        cols = QHBoxLayout()
        reading_layouts.append(cols)
        cols.setSpacing(10)
        left, right = QVBoxLayout(), QVBoxLayout()
        cols.addLayout(left, wide)
        cols.addLayout(right, narrow)
        lay.addLayout(cols)
        return left, right

    scroll, lay = page()
    left, right = columns(lay)

    v = card("Display", left)
    theme_row, theme_buttons = choices(((None, "System"), ("light", "Light"), ("dark", "Dark")),
                                       lambda c: (win.set_theme_choice(c), refresh_theme()))
    setting(v, "Theme", "Light, dark, or whichever the desktop is using.", theme_row)
    contrast_box = onoff(lambda on: win.set_contrast(on))
    setting(v, "High contrast", "Pure black and white with solid edges, nothing see-through and no gradient.", contrast_box)
    back_row, back_buttons = choices((("gradient", "Gradient"), ("plain", "Plain"), ("black", "Black")),
                                     lambda c: (win.set_background(c), refresh_theme()))
    setting(v, "Background", "The dotted gradient behind everything, one flat colour, or solid black.", back_row)
    font_holder = QWidget()
    font_row = QHBoxLayout(font_holder)
    font_row.setContentsMargins(0, 0, 0, 0)
    font_row.setSpacing(4)
    font_box = QFontComboBox()
    font_box.setMaximumWidth(250)
    font_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    font_own = button("App's own")
    font_own.setCheckable(True)
    font_box.currentFontChanged.connect(lambda f: (win.set_font_family(f.family()), refresh_theme()))
    font_own.clicked.connect(lambda: (win.set_font_family(""), refresh_theme()))
    font_row.addWidget(font_box)
    font_row.addWidget(font_own)
    setting(v, "Font", "Any font on this computer in place of the app's own. Some screens pick it up the next "
                       "time the app is opened.", font_holder)

    def refresh_theme():
        for choice, b in theme_buttons.items():
            b.setChecked(choice == win.saved_theme)
        contrast_box.setChecked(bool(win.flag("high_contrast")))
        for choice, b in back_buttons.items():
            b.setChecked(choice == style.background(win.flag("background")))
        family = win.flag("font") or ""
        font_own.setChecked(not family)
        if family:
            font_box.blockSignals(True)
            font_box.setCurrentFont(QFont(family))
            font_box.blockSignals(False)

    v = card("Feature colour", left)
    v.addWidget(label("Used for borders, the open tab, buttons as you press them and highlights, on every screen. "
                      "Drag in the square and the strip, type a hex colour, or pick a preset. It changes as you go "
                      "and is remembered.", True))
    from .colourpicker import ColourPicker
    picker = ColourPicker(win.feature_colour())
    picker.changed.connect(lambda hx: win.set_feature_colour(hx))
    picker.committed.connect(lambda hx: win.set_feature_colour(hx, save=True))
    v.addWidget(picker)
    left.addStretch(1)

    v = card("Tabs", right)
    home_box = onoff(lambda on: (win.set_flag("home_tab", on), win.rebuild_tabs()))
    setting(v, "Home tab", "A pixel art start screen in Debian colours, with soft keys on F1 to F5.", home_box)
    power_box = onoff(lambda on: (win.set_flag("power_tab", on), win.rebuild_tabs()))
    setting(v, "Power tab", "Performance and battery modes, a power report and a short benchmark.", power_box)

    def apps_switched(on):
        win.set_flag("apps_tab", on)
        if not on and win.flag("games_tab"):                # the tab's first name: off means off under both
            win.set_flag("games_tab", False)
        win.rebuild_tabs()

    apps_box = onoff(apps_switched)
    setting(v, "Apps tab", "The programs installed on this computer as tiles, games first, to start them "
                           "from here.", apps_box)

    v = card("Start-up", right)
    start_note = label("", True)
    start_note.setTextFormat(Qt.TextFormat.PlainText)
    start_note.hide()
    start_diagnostic = label("", True)
    start_diagnostic.setTextFormat(Qt.TextFormat.PlainText)
    start_diagnostic.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    def refresh_startup():
        initial = getattr(win, "startup_result", None)
        if initial is not None and initial.status != "unchanged" and not start_note.text():
            start_note.setText(initial.detail)
            start_note.show()
        result = startup.diagnostic()
        start_box.setChecked(result.status == "enabled")
        lines = [result.detail, f"Desktop entry: {result.path}"]
        if result.configured_repo:
            lines.append(f"Configured app folder: {result.configured_repo}")
        start_diagnostic.setText("\n".join(lines))

    def start_switched(on):
        result = startup.set_enabled(on)
        start_note.setText(result.detail)
        start_note.show()
        refresh_startup()

    start_box = onoff(start_switched)
    setting(v, "Open in full screen at login", "The app fills the screen when the desktop starts, like a console's "
            "own menu. No rail is switched on. To leave full screen: F11, Y on the gamepad, or the button at the "
            "top right. To get the taskbar back for a moment, rest the pointer on the bottom edge of the screen.",
            start_box)
    v.addWidget(start_note)
    v.addWidget(start_diagnostic)
    auto = onoff(lambda on: threading.Thread(
        target=lambda: subprocess.run(["aiov2_ctl", "--autostart" if on else "--no-autostart"],
                                      capture_output=True, timeout=30), daemon=True).start())
    setting(v, "Tray icon at login", "The rails and services menu beside the clock.", auto)

    from . import desktop_saver, screensaver
    v = card("Screensaver", right)
    saver_box = onoff(lambda on: win.set_saver("saver_on", bool(on)))
    setting(v, "Screensaver", "Uses the desktop idle timer where supported, with an in-app fallback.", saver_box)
    saver_kind = QComboBox()
    saver_kind.setStyleSheet("font-size: 13pt;")
    for key, name in screensaver.KINDS:
        saver_kind.addItem(name, key)
    for key, (name, _) in desktop_saver.installed().items():
        saver_kind.addItem(name + " (installed)", key)
    saver_kind.currentIndexChanged.connect(lambda i: win.set_saver("saver_kind", saver_kind.itemData(i)))
    setting(v, "Which one", "", saver_kind)
    install_savers = button("Install launchers")

    def install_saver_launchers():
        try:
            desktop_saver.register()
        except OSError as error:
            win.say(f"Could not install screensaver launchers: {error}")
        else:
            win.say("Installed AIO screensaver launchers for this user.")

    install_savers.clicked.connect(install_saver_launchers)
    setting(v, "AIO screensaver launchers", "Register the standalone AIO screensavers with the desktop.", install_savers)
    saver_wait = QComboBox()
    saver_wait.setStyleSheet("font-size: 13pt;")
    for m in screensaver.MINUTES:
        saver_wait.addItem(f"After {m} minute{'s' if m != 1 else ''}", m)
    saver_wait.currentIndexChanged.connect(lambda i: win.set_saver("saver_minutes", saver_wait.itemData(i)))
    setting(v, "When", "How long with nothing touched.", saver_wait)
    lock_wait = QComboBox()
    for minutes in desktop_saver.LOCK_MINUTES:
        lock_wait.addItem(f"After {minutes} min" if minutes else "Off", minutes)
    lock_wait.currentIndexChanged.connect(lambda i: win.set_saver("saver_lock_minutes", lock_wait.itemData(i)))
    setting(v, "Desktop lock timeout", "Locks with swaylock after this much total desktop idle time. An earlier lock takes priority over the saver.", lock_wait)
    lock_wait.setEnabled(bool(os.getenv("WAYLAND_DISPLAY") and shutil.which("swayidle") and shutil.which("swaylock")))

    saver_try = button("Show")
    saver_try.clicked.connect(lambda: QTimer.singleShot(400, lambda: win.saver_start(saver_kind.currentData())))
    setting(v, "Try it now", "Shows the chosen one straight away.", saver_try)

    art_box = None
    if getattr(win, "media_on", False):
        v = card("Media", right)
        art_box = onoff(lambda on: win.set_flag("online_album_art", on))
        art_box.setAccessibleName("Automatically look up missing album artwork")
        setting(v, "Automatically look up missing album artwork",
                "When playing music without a cover, send its tagged artist and album to MusicBrainz. "
                "Save matching Cover Art Archive artwork for offline playback.", art_box)

    v = card("Capture storage", right)
    capture_total = label("Checking capture storage…", True)
    v.addWidget(capture_total)
    retention = QComboBox()
    for days in (0, 7, 14, 30, 90):
        retention.addItem(f"{days} days" if days else "Keep indefinitely", days)
    def save_retention(index):
        days = retention.itemData(index)
        if days is not None:
            win.settings["capture_keep_days"] = days
            data.save_settings(dict(data.load_settings(), capture_keep_days=days))
    retention.currentIndexChanged.connect(save_retention)
    setting(v, "Capture retention", "When the next Everything capture starts, remove ordinary sessions, exports and field logs older than this. Bookmarks and recovery files are kept.", retention)

    v = card("Refresh", right)
    combo = QComboBox()
    combo.setStyleSheet("font-size: 13pt;")
    for s_ in REFRESH_CHOICES:
        combo.addItem(f"Every {s_} seconds", s_)
    combo.currentIndexChanged.connect(lambda i: win.set_refresh_seconds(combo.itemData(i)))
    setting(v, "Check the hardware", "How often the app looks at the rails and radios.", combo)
    right.addStretch(1)
    lay.addStretch(1)
    sub.addTab(scroll, "General")

    from . import system_settings
    sub.addTab(system_settings.build(win), "System")

    # ---- Accessibility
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
    sub.addTab(scroll, "Accessibility")
    # ---- Notifications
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
    sub.addTab(scroll, "Notifications")

    def refresh_notifications():
        for key, box in note_boxes.items():
            box.setChecked(bool(win.notifier.cfg.get(key)))
        daemon_note.setText("A desktop notification service is running." if win.notifier.daemon_available() else
                            "No desktop notification service found, so only in-app notices will show. "
                            "To get desktop ones install one: sudo apt install dunst")

    dash_page = dashboard.build_page(win)
    win.dash_refresh = dash_page.refresh
    sub.addTab(dash_page, "Dashboard")

    # ---- Power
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
    sub.addTab(scroll, "Power")

    def refresh_measured():
        cache = data.load_rail_power()
        lines = [f"{data.RAIL_LABEL.get(n, n)}: {data.rail_power_text(n, cache)}" for n in data.RAILS if n in cache]
        texts["measured"].setText("\n".join(lines) or "Nothing measured yet. Measuring is offered on Home (right-click a rail) when the uConsole runs on battery.")
        clear_row.setVisible(bool(lines))

    # ---- LoRa
    scroll, lay = page()
    v = card("Meshtastic", lay)
    texts["mesh"] = label("Checking...")
    v.addWidget(texts["mesh"])
    v.addWidget(label("meshtasticd starts when the LoRa rail comes on. To also start it at boot: "
                      "aiov2_ctl --mesh-on-boot (or --mesh-off-boot).", True))
    v = card("Sending", lay)
    ack_box = onoff(lambda on: win.set_flag("mesh_want_ack", bool(on)))
    setting(v, "Ask for acknowledgement", MESH_ACK_HINT, ack_box)
    lay.addStretch(1)
    sub.addTab(scroll, "LoRa")

    # ---- Wi-Fi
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
    sub.addTab(scroll, "Wi-Fi")

    # ---- Flipper
    scroll, lay = page()
    v = card("Flipper", lay)
    texts["flipper"] = label("")
    v.addWidget(texts["flipper"])
    v.addWidget(label("Everything Flipper related is optional and only appears when one is plugged in.", True))
    lay.addStretch(1)
    sub.addTab(scroll, "Flipper")

    # ---- IGA, the optional browser: a page only when its feature is installed
    if getattr(win, "iga_on", False):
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

        v = card("What IGA sends", lay)
        v.addWidget(label(iga.SENDS, True))
        lay.addStretch(1)
        sub.addTab(scroll, "IGA")

    # ---- Features: what the installer has put here, and adding or removing one
    scroll, lay = page()
    left, right = columns(lay, 3, 2)
    v = card("Features", left)
    v.addWidget(label("What the installer has set up on this uConsole. Adding or removing one runs the same "
                      "installer as the command line and asks first. Removing never uninstalls a package, "
                      "switches a rail or deletes your saved settings.", True))
    feat_note = label("Checking...")
    v.addWidget(feat_note)
    # Beside the result it belongs to: the Updates card is at the foot of the page, off the screen.
    restart_b = button("Restart the app")
    restart_b.hide()
    v.addWidget(restart_b, 0, Qt.AlignmentFlag.AlignLeft)
    feat_log = QPlainTextEdit()
    feat_log.setReadOnly(True)
    feat_log.setMinimumHeight(160)
    feat_log.setStyleSheet("font-size: 11pt;")
    feat_log.hide()
    v.addWidget(feat_log)
    feat_rows = QVBoxLayout()
    feat_rows.setSpacing(0)
    v.addLayout(feat_rows)
    feat_scroll = scroll
    left.addStretch(1)
    v = card("Installer", right)
    window_b = button("Open")
    window_b.clicked.connect(lambda: subprocess.Popen(["aiov2_ctl", "--installer"], start_new_session=True,
                                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    setting(v, "The installer window", "Does several at once, shows the full plan first, and repairs what is "
                                       "missing.", window_b)
    lists_b = button("Refresh package lists")
    setting(v, "Package lists", updates.REFRESH_HELP, lists_b)
    v = card("Updates", right)
    update_note = label(features.UNFINISHED)
    update_note.hide()
    v.addWidget(update_note)
    channel_l = label(features.CHANNEL_WAIT)
    channel_l.setStyleSheet("font-size: 13pt; font-weight: bold;")
    v.addWidget(channel_l)
    incoming_l = label("", True)
    incoming_l.hide()
    v.addWidget(incoming_l)
    link_l = label("", True)
    link_l.setOpenExternalLinks(True)
    link_l.hide()
    v.addWidget(link_l)
    update_row = QHBoxLayout()
    update_b = button("Update now")
    switch_b = button("Switch channel")
    for b in (update_b, switch_b):
        update_row.addWidget(b)
    update_row.addStretch(1)
    v.addLayout(update_row)
    switch_l = label("", True)
    switch_l.hide()
    v.addWidget(switch_l)
    v.addWidget(label(features.UPDATE_HELP, True))
    right.addStretch(1)
    lay.addStretch(1)
    sub.addTab(scroll, "Features")
    feat = {"report": None, "buttons": [], "busy": None, "channel": None, "job": None, "after": None}

    # ---- Updates: the system's own package updates. Only read until Install is pressed.
    scroll, lay = page()
    v = card("System updates", lay)
    v.addWidget(label(updates.UPDATES_HELP, True))
    sys_summary = label(updates.SYSTEM_WAIT)
    sys_summary.setStyleSheet("font-size: 13pt; font-weight: bold;")
    v.addWidget(sys_summary)
    sys_lists = label("", True)
    v.addWidget(sys_lists)
    sys_restart = label("")
    sys_restart.setStyleSheet("font-size: 12pt; color: #e0a030;")
    sys_battery = label("")
    sys_battery.setStyleSheet("font-size: 12pt; color: #e0a030;")
    sys_list = label("", True)
    sys_list.setStyleSheet("font-size: 11pt; font-family: monospace; color: #9e9e9e;")
    sys_held = label("", True)
    for w in (sys_restart, sys_battery, sys_list, sys_held):
        w.hide()
        v.addWidget(w)
    sys_row = QHBoxLayout()
    sys_install_b = button("Install updates")
    sys_again_b = button("Look again")
    sys_install_b.setEnabled(False)
    for b in (sys_install_b, sys_again_b):
        sys_row.addWidget(b)
    sys_install_reason = label("Checking for updates…", True)
    sys_row.addWidget(sys_install_reason, 1)
    v.addLayout(sys_row)
    sys_result = label("")
    sys_result.hide()
    v.addWidget(sys_result)
    sys_log = QPlainTextEdit()
    sys_log.setReadOnly(True)
    sys_log.setMinimumHeight(220)
    sys_log.setStyleSheet("font-size: 10pt; font-family: monospace;")
    sys_log.hide()
    v.addWidget(sys_log)
    lay.addStretch(1)
    sub.addTab(scroll, "Updates")
    sysu = {"report": None, "busy": False, "root": None}

    def apt_busy():
        """apt takes one job at a time: a feature change, a package job or the system upgrade."""
        return feat["busy"] is not None or sysu["busy"]

    def sync_install_button():
        reason = updates.install_block_reason(sysu["report"], apt_busy(), sysu.get("checked", False))
        sys_install_b.setEnabled(not reason)
        sys_install_reason.setText(reason)
        sys_install_reason.setVisible(bool(reason))

    def show_system(text=None):
        if text is not None:
            sysu["checked"] = True
            sysu["report"] = updates.parse_system(text)
        rep = sysu["report"]
        sys_summary.setText(updates.summary_text(rep) if text is not None or rep else updates.SYSTEM_WAIT)
        sys_lists.setText(updates.lists_text(rep) if rep and rep["available"] else "")
        for w, words in ((sys_restart, updates.restart_warning(rep)), (sys_battery, updates.battery_note(rep)),
                         (sys_list, updates.list_text(rep)), (sys_held, updates.held_back_text(rep))):
            w.setText(words)
            w.setVisible(bool(words))
        sync_install_button()
        sys_again_b.setEnabled(not sysu["busy"])

    def look_at_system():
        if sysu["busy"]:
            return

        def work():
            try:
                r = subprocess.run(updates.SYSTEM_ARGS, text=True, capture_output=True, timeout=400,
                                   stdin=subprocess.DEVNULL)
                out = r.stdout
            except Exception:
                out = ""
            Bridge_signals.text.emit("system_json", out)
        threading.Thread(target=work, daemon=True).start()

    def install_system():
        rep = sysu["report"]
        if not updates.can_install(rep, apt_busy()):
            return
        root = features.job_root(feat["channel"], feat["report"])
        argv = updates.install_argv(root)
        if argv is None:
            sys_result.setText(updates.NO_ROOT + updates.INSTALL_COMMAND)
            sys_result.show()
            return
        if not win.ask(updates.install_confirm(rep)):
            return
        sysu["busy"] = True
        sync_install_button()
        sys_again_b.setEnabled(False)
        for b in feat["buttons"]:
            b.setEnabled(False)
        sys_result.setText("Installing updates... keep the charger plugged in.")
        sys_result.show()
        sys_log.clear()
        sys_log.show()

        def work():
            lines = []
            try:
                proc = subprocess.Popen(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, bufsize=1)
                for line in proc.stdout:
                    lines.append(line)
                    Bridge_signals.text.emit("system_line", line.rstrip("\n"))
                code = proc.wait()
            except Exception as e:
                code = None
                lines.append(str(e))
            Bridge_signals.text.emit("system_done", json.dumps({"code": code, "out": "".join(lines)}))
        threading.Thread(target=work, daemon=True).start()

    def system_done(payload):
        sysu["busy"] = False
        sync_install_button()
        done = json.loads(payload)
        sys_result.setText(updates.install_result(done["code"], done["out"]))
        sys_result.show()
        refresh_features(keep_note=True)
        look_at_system()

    sys_install_b.clicked.connect(install_system)
    sys_again_b.clicked.connect(look_at_system)

    def on_system(key, value):
        if key == "system_json":
            show_system(value)
        elif key == "system_line":
            sys_log.appendPlainText(value)
        elif key == "system_done":
            system_done(value)

    Bridge_signals.text.connect(on_system)

    def show_channel(text=None):
        if text is not None:
            feat["channel"] = features.parse_channel(text)
            feat["channel_seen"] = True
            offer_update()
        ch, report = feat["channel"], feat["report"]
        unfinished = bool(report and report["unfinished"])
        idle = feat["busy"] is None
        if ch is None:
            channel_l.setText(features.CHANNEL_OLD if feat.get("channel_seen") else features.CHANNEL_WAIT)
            incoming_l.hide()
            link_l.hide()
            switch_l.hide()
            switch_b.setText("Switch channel")
            switch_b.setEnabled(False)
            update_b.setEnabled(idle and features.can_update(ch, unfinished, feat.get("channel_seen")))
            return
        channel_l.setText(features.channel_text(ch))
        block = "\n".join(x for x in (features.newest_text(ch), features.incoming_text(ch)) if x)
        incoming_l.setText(block)
        incoming_l.setVisible(bool(block))
        link_l.setText(features.link_html(ch))
        link_l.setVisible(bool(features.link_html(ch)))
        update_b.setEnabled(idle and features.can_update(ch, unfinished))
        other = features.other_channel(ch)
        switch_b.setText(f"Switch to {other['name']}" if other else "Switch channel")
        switch_b.setEnabled(idle and bool(other and other["available"]))
        switch_l.setText(features.switch_note(ch))
        switch_l.setVisible(bool(features.switch_note(ch)))

    def offer_update():
        """A pop-up when an update is waiting: Update now, or Dismiss until something newer arrives."""
        n = features.update_notice(feat["channel"], win.settings.get("update_dismissed"), feat["busy"] is not None)
        if not n or feat.get("offered") == n["id"]:
            return

        def update_now():
            # Start first: opening the page looks at the channel again, and that must not run beside the update.
            start_job("update")
            if feat["busy"] is not None:
                win.goto_settings("Features")

        def dismiss():
            win.settings["update_dismissed"] = n["id"]
            data.save_settings(dict(data.load_settings(), update_dismissed=n["id"]))

        if win.notifier.offer("updates", n["title"], n["body"], (("Update now", update_now), ("Dismiss", dismiss))):
            feat["offered"] = n["id"]

    def look_at_channel():
        if feat["busy"] is not None:
            return                                  # an update or a switch is using the checkout

        def work():
            try:
                r = subprocess.run(features.CHANNEL_ARGS, text=True, capture_output=True, timeout=180,
                                   stdin=subprocess.DEVNULL)
                out = r.stdout
            except Exception:
                out = ""
            Bridge_signals.text.emit("channel_json", out)
        threading.Thread(target=work, daemon=True).start()

    def start_job(what):
        report, ch = feat["report"], feat["channel"]
        if feat["busy"] is not None:
            return
        other = features.other_channel(ch)
        name = other["name"] if what == "switch" and other else ""
        if what == "switch" and not name:
            return
        if features.job_root(ch, report) is None:
            # No way to root from here: a terminal can ask for the password, and it asks its own question.
            subprocess.Popen(features.job_argv(what, name, terminal=True), start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        if not win.ask(features.job_confirm_text(what, ch, name)):
            return
        if what == "switch" and name == "beta":
            win.set_flag("crash_reports", True)         # the question just asked says so
        feat["busy"] = (what, name)
        sync_install_button()
        feat["job"] = (what, name)
        for b in (*feat["buttons"], update_b, switch_b):
            b.setEnabled(False)
        restart_b.hide()
        feat_note.setText(features.job_start_text(what, name))
        feat_note.show()
        feat_log.hide()
        feat_scroll.verticalScrollBar().setValue(0)
        argv = features.job_argv(what, name)
        started = time.time()

        def work():
            try:
                r = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, timeout=3600)
                code, out = r.returncode, r.stdout or ""
            except Exception as e:
                code, out = None, str(e)
            record = features.read_result_record(started=started)
            Bridge_signals.text.emit("job_done", json.dumps({"code": code, "out": out, "record": record}))
        threading.Thread(target=work, daemon=True).start()

    def job_done(payload):
        what, name = feat["job"] or ("update", "")
        feat["busy"] = None
        sync_install_button()
        done = json.loads(payload)
        feat_note.setText(features.job_result_text(what, name, done["code"], done.get("record")))
        feat_note.show()
        feat_log.setPlainText(features.tail(done["out"]))
        feat_log.setVisible(done["code"] != 0 and bool(done["out"].strip()))
        restart_b.setVisible(done["code"] == 0)
        feat_scroll.verticalScrollBar().setValue(0)
        refresh_features(keep_note=True)

    def restart_app():
        root = os.path.dirname(os.path.dirname(os.path.abspath(features.__file__)))
        subprocess.Popen(features.restart_argv(sys.executable), cwd=root, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        win.close()
        QApplication.instance().quit()

    update_b.clicked.connect(lambda: start_job("update"))
    switch_b.clicked.connect(lambda: start_job("switch"))
    restart_b.clicked.connect(restart_app)

    def clear_layout(layout):
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                clear_layout(item.layout())

    def show_features(text):
        report = features.parse_report(text)
        feat["report"] = report
        feat["buttons"] = []
        clear_layout(feat_rows)
        update_note.setText(features.update_note(report["pending"]) if report else "")
        update_note.setVisible(bool(report and report["unfinished"]))
        if report is None:
            feat_note.setText(features.OLD_CLI)
            feat_note.show()
            return
        if feat["busy"] is None:
            feat_note.setVisible(report["root"] is None)
            feat_note.setText("This app cannot get root here, so each button shows the command to type instead.")
        rows = features.visible(features.reconcile(report["features"],
                                                   getattr(win, "optional_switches", lambda: {})()))
        current_tier = None
        for row in features.by_tier(rows):
            tier = features.row_tier(row)                   # required at top, then recommended, then optional
            if tier != current_tier:
                current_tier = tier
                head = QLabel(features.TIER_TITLES[tier].upper())
                head.setObjectName("tag")
                feat_rows.addWidget(head)
                tier_note = label(features.TIER_NOTES[tier], True)
                tier_note.setStyleSheet("font-size: 10pt; color: #9e9e9e;")
                feat_rows.addWidget(tier_note)
            frame = QFrame()                                # one line per feature, as on every other page
            frame.setObjectName("setting")
            line = QHBoxLayout(frame)
            line.setContentsMargins(2, 7, 2, 7)
            line.setSpacing(18)
            words = QVBoxLayout()
            words.setSpacing(1)
            name = label(row["title"])
            name.setStyleSheet("font-size: 13pt; font-weight: bold;")
            words.addWidget(name)
            about = label(row["summary"], True)
            about.setStyleSheet("font-size: 10pt; color: #9e9e9e;")
            words.addWidget(about)
            state = label(features.state_text(row))
            state.setStyleSheet("font-size: 11pt;")
            words.addWidget(state)
            pkg_note = updates.package_note(row)
            if pkg_note:
                pk = label(pkg_note)
                pk.setStyleSheet("font-size: 10pt; color: #e0a030;")
                words.addWidget(pk)
            reason = features.kept_reason(row)
            if reason:
                why = label(reason, True)
                why.setStyleSheet("font-size: 10pt; color: #9e9e9e;")
                words.addWidget(why)
            line.addLayout(words, 1)
            if updates.can_update(row):
                ub = button("Update")
                ub.setFixedWidth(110)
                ub.setEnabled(not apt_busy())
                ub.clicked.connect(lambda _=False, r=row: package_job("update", r))
                feat["buttons"].append(ub)
                line.addWidget(ub, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            what = features.action(row)
            if what:
                b = button("Add" if what == "add" else "Remove")
                b.setFixedWidth(110)
                b.setEnabled(not apt_busy())
                b.clicked.connect(lambda _=False, r=row, w=what: change_feature(r, w))
                feat["buttons"].append(b)
                line.addWidget(b, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            feat_rows.addWidget(frame)
        apply_reading()

    def start_preview(what, row):
        feat["busy"] = ("preview", (what, row))
        sync_install_button()
        feat_note.setText("Checking install readiness and resolving the apt transaction…")
        feat_note.show()
        run_text("package_preview", [updates.PROGRAM, "--features", "preview", what, row["key"]], timeout=180)

    def finish_preview(value):
        from PyQt6.QtWidgets import QDialog, QDialogButtonBox
        _, (what, row) = feat["busy"]
        feat["busy"] = None
        sync_install_button()
        try:
            preview = json.loads(value)
            if preview["version"] != 1 or not preview["token"]:
                raise ValueError()
            details = "\n".join(preview["notes"] + preview["errors"])
        except (KeyError, TypeError, ValueError):
            feat_note.setText("Package preview unavailable. Check the installed controller and try again.")
            feat_log.setPlainText(value)
            feat_log.show()
            return
        dialog = QDialog(win)
        dialog.setWindowTitle("Package preview • " + row["title"])
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(features.confirm_text(row, features.titles(feat["report"]), "add") if what == "add"
                               else updates.feature_update_confirm(row)))
        view = QPlainTextEdit(details)
        view.setReadOnly(True)
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        if not preview["errors"]:
            apply = buttons.addButton("Approve changes", QDialogButtonBox.ButtonRole.AcceptRole)
            apply.setAutoDefault(False)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        layout.addWidget(buttons)
        dialog.resize(min(720, win.width()), min(440, win.height()))
        feat_note.setText("Preview complete." if not preview["errors"] else "Installation blocked by readiness checks.")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            if what == "update":
                package_job(what, row, preview["token"])
            else:
                change_feature(row, what, preview["token"])

    def package_job(what, row=None, token=None):
        """Update one feature's packages, or refresh the package lists, in the same way as add and remove."""
        report = feat["report"]
        if apt_busy() or report is None:
            return
        if what == "update":
            argv = updates.feature_update_argv(report["root"], row["key"])
            command, question = updates.feature_update_command(row["key"]), updates.feature_update_confirm(row)
            title, doing = row["title"], f"Updating the packages of {row['title']}..."
        else:
            argv, command, question = updates.refresh_argv(report["root"]), updates.REFRESH_COMMAND, updates.REFRESH_CONFIRM
            title, doing = "", "Refreshing the package lists..."
        if argv is None:
            feat_note.setText("Run this in a terminal: " + command)
            feat_note.show()
            return
        if what == "update" and not token:
            return start_preview(what, row)
        if token:
            argv.append("--approve-plan=" + token)
        elif not win.ask(question):
            return
        feat["busy"] = (what, title)
        sync_install_button()
        for b in (*feat["buttons"], lists_b):
            b.setEnabled(False)
        feat_note.setText(doing)
        feat_note.show()
        feat_log.hide()
        feat_scroll.verticalScrollBar().setValue(0)

        def work():
            try:
                r = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, timeout=3600)
                code, out = r.returncode, r.stdout or ""
            except Exception as e:
                code, out = None, str(e)
            Bridge_signals.text.emit("package_done", json.dumps({"code": code, "out": out}))
        threading.Thread(target=work, daemon=True).start()

    def package_done(payload):
        what, title = feat["busy"] or ("refresh", "")
        feat["busy"] = None
        sync_install_button()
        lists_b.setEnabled(True)
        done = json.loads(payload)
        feat_note.setText(updates.feature_update_result(title, done["code"]) if what == "update"
                          else updates.refresh_result(done["code"]))
        feat_note.show()
        feat_log.setPlainText(features.tail(done["out"]))
        feat_log.setVisible(done["code"] != 0 and bool(done["out"].strip()))
        feat_scroll.verticalScrollBar().setValue(0)
        refresh_features(keep_note=True)
        look_at_system()

    lists_b.clicked.connect(lambda: package_job("refresh"))

    def change_feature(row, what, token=None):
        report = feat["report"]
        if apt_busy() or report is None:
            return
        argv = features.change_argv(report["root"], what, row["key"])
        if argv is None:
            feat_note.setText("Run this in a terminal: " + features.command_text(what, row["key"]))
            feat_note.show()
            return
        if what == "add" and not token:
            return start_preview(what, row)
        if token:
            argv.append("--approve-plan=" + token)
        elif not win.ask(features.confirm_text(row, features.titles(report), what)):
            return
        feat["busy"] = (what, row["title"])
        sync_install_button()
        for b in (*feat["buttons"], lists_b):
            b.setEnabled(False)
        feat_note.setText(("Adding " if what == "add" else "Removing ") + row["title"]
                          + "... apt downloads and installs below.")
        feat_note.show()
        feat_log.clear()
        feat_log.show()                                     # #157: show the apt download and install as it runs
        feat_scroll.verticalScrollBar().setValue(0)
        started = time.time()

        def work():
            lines = []
            try:
                proc = subprocess.Popen(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, bufsize=1)
                for line in proc.stdout:
                    lines.append(line)
                    Bridge_signals.text.emit("features_line", line.rstrip("\n"))
                code = proc.wait()
            except Exception as e:
                code, lines = None, [*lines, str(e)]
            record = features.read_result_record(started=started)
            Bridge_signals.text.emit("features_done",
                                     json.dumps({"code": code, "out": "".join(lines), "record": record}))
        threading.Thread(target=work, daemon=True).start()

    def feature_done(payload):
        what, title = feat["busy"] or ("add", "")
        feat["busy"] = None
        sync_install_button()
        done = json.loads(payload)
        record = done.get("record")
        left = what == "add" and done["code"] == 0 and record is None and features.left_out(done["out"])
        feat_note.setText(features.result_text(what, title, done["code"], left, record))
        feat_note.show()
        feat_log.setPlainText(features.tail(done["out"]))
        feat_log.setVisible(bool(done["out"].strip()))
        feat_scroll.verticalScrollBar().setValue(0)
        lists_b.setEnabled(True)
        if hasattr(win, "sync_optional_tabs"):              # #156: show or hide the feature's tab now, no restart
            win.sync_optional_tabs()
        refresh_features(keep_note=True)
        if feat.get("after"):                                # let a discreet opt-in control re-read its state
            feat["after"]()

    def refresh_features(keep_note=False):
        if feat["busy"] is not None:
            return
        if not keep_note:
            feat_log.hide()
        feat["keep_note"] = keep_note
        run_text("features_json", features.REPORT_ARGS)
        look_at_channel()

    def on_features(key, value):
        if key == "features_json":
            keep = feat.pop("keep_note", False)
            note = feat_note.text()
            show_features(value)
            if keep and feat["report"] is not None:
                feat_note.setText(note)
                feat_note.show()
            show_channel()
        elif key == "features_line":
            feat_log.appendPlainText(value)
        elif key == "features_done":
            feature_done(value)
        elif key == "wa_all":
            wa_on_report(value)
        elif key == "channel_json":
            show_channel(value)
        elif key == "job_done":
            job_done(value)
        elif key == "package_preview":
            finish_preview(value)
        elif key == "package_done":
            package_done(value)

    Bridge_signals.text.connect(on_features)

    # ---- Debug
    scroll, lay = page()
    left, right = columns(lay)
    v = card("Privacy first", left)
    v.addWidget(label("Nothing is sent anywhere by this app. Logging and crash reports are off until "
                      "you turn them on, they stay on this uConsole, and sharing is always a step you "
                      "take yourself.", True))
    log_box = onoff(lambda on: win.set_flag("debug_log", on))
    crash_box = onoff(lambda on: win.set_flag("crash_reports", on))
    setting(v, "Keep a local log", "What the app does, kept on this uConsole.", log_box)
    setting(v, "Save crash reports", "A local report if the app crashes.", crash_box)
    v.addWidget(label("With the log on, the app also keeps a field log for reading afterwards: every few seconds "
                      "the GPS reading (position, altitude, satellites), and every half minute the rails, battery, "
                      "temperature and what each scan has gathered. It holds positions, so it is never put into a "
                      "report. It is in ~/.local/state/ops_gui and Clear removes it.", True))
    texts["fieldlog"] = label("", True)        # whether lines are really reaching the file, and when one last did
    v.addWidget(texts["fieldlog"])
    texts["crashes"] = label("", True)
    v.addWidget(texts["crashes"])

    v = card("Report a problem", right)
    v.addWidget(label("Prepare a report to read it first. It has versions, the status and --doctor output "
                      "and the recent log, with your username, host name, IP and MAC addresses removed. "
                      "No Wi-Fi scans or captures are included.", True))
    prepare = button("Prepare report")
    v.addWidget(prepare)
    preview = QPlainTextEdit()
    preview.setReadOnly(True)
    preview.setMinimumHeight(180)
    preview.setPlaceholderText("The report appears here.")
    preview.setStyleSheet("font-size: 12pt;")
    v.addWidget(preview)
    acts = QHBoxLayout()
    copy_b, save_b, issue_b = button("Copy"), button("Save to file"), button("Open a GitHub issue")
    find_b = button("Find this crash on GitHub")
    for b in (copy_b, save_b, find_b, issue_b):
        b.setEnabled(False)
        acts.addWidget(b)
    acts.addStretch(1)
    v.addLayout(acts)
    v.addWidget(label("Open a GitHub issue copies the report and opens a blank issue in your browser. "
                      "Paste it in and submit it if you are happy with it. After a crash, the issue's title "
                      "carries a short code for that crash. Find this crash on GitHub searches for the code, "
                      "so you can add to an issue that is already there instead of opening another.", True))

    wait = {"since": 0.0}
    wait_timer = QTimer(prepare)
    wait_timer.setInterval(1000)

    def show_wait():
        waited = time.monotonic() - wait["since"]
        prepare.setText(reports.preparing_text(waited))
        preview.setPlaceholderText(reports.preparing_note(waited))

    wait_timer.timeout.connect(show_wait)

    def do_prepare():
        if not prepare.isEnabled():                 # already being prepared
            return
        prepare.setEnabled(False)
        preview.clear()
        wait["since"] = time.monotonic()
        show_wait()
        wait_timer.start()
        names = list(win.names)

        def work():
            try:
                text = reports.build_report(names)
            except Exception as e:                  # never leave the page waiting for ever
                text = f"The report could not be prepared: {e}"
            Bridge_signals.report.emit(text)

        threading.Thread(target=work, daemon=True).start()

    def got_report(text):
        wait_timer.stop()
        preview.setPlaceholderText("The report appears here.")
        preview.setPlainText(text)
        prepare.setEnabled(True)
        prepare.setText("Prepare report")
        for b in (copy_b, save_b, issue_b):
            b.setEnabled(bool(text))
        crash = reports.latest_crash()
        find_b.setEnabled(bool(text and crash and reports.find_url(crash[1])))

    def do_copy():
        QApplication.clipboard().setText(preview.toPlainText())

    def do_save():
        path, _ = QFileDialog.getSaveFileName(win, "Save report", os.path.expanduser("~/uconsole-report.txt"))
        if path:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(preview.toPlainText())

    def do_issue():
        do_copy()
        crash = reports.latest_crash()
        url = reports.issue_url(reports.crash_title(crash[1]), ("crash",)) if crash else reports.issue_url()
        open_link(QUrl(url))

    def do_find():
        crash = reports.latest_crash()
        url = reports.find_url(crash[1]) if crash else None
        if url:
            do_copy()
            open_link(QUrl(url))

    def offer_crash():
        """A pop-up when a crash report was saved and nobody has looked at it: Report, or Dismiss."""
        n = reports.crash_notice(reports.latest_crash(), win.settings.get("crash_dismissed"))
        if not n:
            return

        def seen():
            win.settings["crash_dismissed"] = n["id"]
            data.save_settings(dict(data.load_settings(), crash_dismissed=n["id"]))

        def report():
            seen()
            win.goto_settings("Debug")
            do_prepare()

        win.notifier.offer("crashes", n["title"], n["body"], (("Report", report), ("Dismiss", seen)), "warn")

    prepare.clicked.connect(do_prepare)
    copy_b.clicked.connect(do_copy)
    save_b.clicked.connect(do_save)
    issue_b.clicked.connect(do_issue)
    find_b.clicked.connect(do_find)
    QTimer.singleShot(9000, offer_crash)
    Bridge_signals.report.connect(got_report)

    v = card("Clear", left)
    clear_b = button("Delete")

    def do_clear():
        if win.ask("Delete the local log and every saved crash report?"):
            n = reports.clear_all()
            texts["crashes"].setText(f"Deleted {n} file(s).")
            preview.clear()

    clear_b.clicked.connect(do_clear)
    setting(v, "Delete the local log and crash reports", "The log, the field log and every saved crash report.",
            clear_b)

    # A deliberately unadvertised operator control for the opt-in Wi-Fi+ feature. It is NOT on the Features
    # list (features.visible keeps it off, on or off) and nothing points at it: it is revealed only by a
    # deliberate click on the muted control below. It reflects the real state (the per-user switch file, the
    # same file the tab and features.reconcile key off) and turns the feature on or off through the very same
    # privileged install path the Features page uses (change_feature), never a copy of it.
    from . import wifi_active as wa
    wa_state = {"row": None}

    def wa_present():
        return bool(wa.wanted())

    wa_card = QFrame()
    wa_card.setObjectName("card")
    wa_cv = QVBoxLayout(wa_card)
    wa_tag = QLabel(wa.CONTROL_TITLE.upper())
    wa_tag.setObjectName("tag")
    wa_cv.addWidget(wa_tag, 0, Qt.AlignmentFlag.AlignLeft)
    wa_cv.addWidget(label(wa.CONTROL_HINT, True))
    wa_status = label("", True)
    wa_cv.addWidget(wa_status)
    wa_btn = button("Enable")
    wa_btn.setFixedWidth(140)
    wa_cv.addWidget(wa_btn, 0, Qt.AlignmentFlag.AlignLeft)
    wa_card.hide()

    def wa_refresh():
        present = wa_present()
        wa_status.setText(wa.control_status(present))
        wa_btn.setText(wa.control_label(present))
        wa_btn.setEnabled(wa_state["row"] is not None and not apt_busy())

    def wa_on_report(value):
        rep = features.parse_report(value)
        wa_state["row"] = (next((r for r in rep["features"] if r["key"] == wa.FEATURE_KEY), None)
                           if rep else None)
        wa_refresh()

    def wa_fetch():
        run_text("wa_all", features.REPORT_ARGS + ["--all"])   # the hidden feature's row, for change_feature

    def wa_after():
        if wa_card.isVisible():
            wa_fetch()
        wa_refresh()
    feat["after"] = wa_after

    def wa_toggle():
        if wa_state["row"] is not None:
            change_feature(wa_state["row"], wa.control_action(wa_present()))

    wa_btn.clicked.connect(wa_toggle)

    def wa_reveal():
        wa_card.setVisible(not wa_card.isVisible())
        if wa_card.isVisible():
            wa_fetch()
            wa_refresh()

    reveal = button("Advanced")
    reveal.setStyleSheet("font-size: 9pt; color: #6a6a6a;")
    reveal.clicked.connect(wa_reveal)
    left.addWidget(reveal, 0, Qt.AlignmentFlag.AlignLeft)
    left.addWidget(wa_card)

    left.addStretch(1)
    right.addStretch(1)
    lay.addStretch(1)
    sub.addTab(scroll, "Debug")

    # ---- refreshing what is shown when the tab opens
    def run_text(key, args, fmt=lambda s: s, timeout=20):
        def work():
            try:
                r = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
                out = (r.stdout or r.stderr).strip()
            except Exception as e:
                out = f"(could not run: {e})"
            Bridge_signals.text.emit(key, fmt(out))
        threading.Thread(target=work, daemon=True).start()

    def on_text(key, value):
        if key in texts:
            texts[key].setText(value)

    Bridge_signals.text.connect(on_text)

    def refresh():
        from . import everything, fieldlog
        entries = everything.capture_entries()
        totals = everything.storage_totals(entries)
        free = everything.disk_free()
        capture_total.setText(
            f"{totals['files']} files · {fieldlog.human_bytes(totals['bytes'])} saved · "
            f"{fieldlog.human_bytes(totals['kept_bytes'])} kept"
            + (f" · {fieldlog.human_bytes(free)} free" if free is not None else " · free space unavailable"))
        days = win.flag("capture_keep_days") or 0
        retention.blockSignals(True)
        if retention.findData(days) < 0:
            retention.addItem(f"{days} days", days)
        retention.setCurrentIndex(retention.findData(days))
        retention.blockSignals(False)
        motion_box.setChecked(bool(win.flag("reduce_motion")))
        reading_box.setChecked(bool(win.flag("reading_preset")))
        duration.blockSignals(True)
        index = duration.findData(win.flag("notice_seconds"))
        duration.setCurrentIndex(index if index >= 0 else duration.findData(7))
        duration.blockSignals(False)
        apply_reading()
        refresh_theme()
        if art_box is not None:
            art_box.setChecked(bool(win.flag("online_album_art")))
        click_box.setChecked(win.trackball_left_click)
        track_box.setChecked(bool(win.flag("trackball_longpress")))
        chosen_ms = int(win.flag("trackball_longpress_ms") or 500)
        for value, b in track_buttons.items():
            b.setChecked(value == chosen_ms)
        dash_page.refresh()
        refresh_notifications()
        home_box.setChecked(win.flag("home_tab") is not False)
        power_box.setChecked(win.flag("power_tab") is not False)
        apps_box.setChecked(bool(win.flag("apps_tab") or win.flag("games_tab")))
        ack_box.setChecked(win.flag("mesh_want_ack") is True)
        idx = REFRESH_CHOICES.index(win.refresh_seconds) if win.refresh_seconds in REFRESH_CHOICES else 0
        combo.blockSignals(True)
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)
        auto.setChecked(os.path.exists(os.path.expanduser("~/.config/autostart/aiov2_ctl.desktop")))
        refresh_startup()
        saver_box.setChecked(bool(win.flag("saver_on")))
        selected_saver = win.flag("saver_kind")
        if saver_kind.findData(selected_saver) < 0:
            selected_saver = screensaver.DEFAULT_KIND
        for box, value in ((saver_kind, selected_saver),
                           (saver_wait, screensaver.minutes_of(win.flag("saver_minutes"))),
                           (lock_wait, win.flag("saver_lock_minutes") or 0)):
            box.blockSignals(True)
            box.setCurrentIndex(max(0, box.findData(value)))
            box.blockSignals(False)
        log_box.setChecked(bool(win.flag("debug_log")))
        crash_box.setChecked(bool(win.flag("crash_reports")))
        from . import fieldlog
        note = fieldlog.status_text(getattr(win, "fieldlog", None), bool(win.flag("debug_log")))
        texts["fieldlog"].setText(note)
        texts["fieldlog"].setVisible(bool(note))
        n = len(reports.pending_crashes())
        texts["crashes"].setText(f"{n} saved crash report(s) on this device." if n else "No crash reports saved.")
        refresh_measured()
        run_text("boot", ["aiov2_ctl", "--boot-rails-status"])
        run_text("mesh", ["aiov2_ctl", "--mesh-on-boot", "status"])
        refresh_features()
        look_at_system()
        folder = os.path.expanduser("~/aiov2-captures")
        try:
            n = len([f for f in os.listdir(folder) if f.startswith("wifi-scan-")])
            texts["captures"].setText(f"{folder}: {n} saved scan(s).")
        except OSError:
            texts["captures"].setText("No saved scans yet.")
        st = getattr(win, "flip_status", {}) or {}
        mods = st.get("declared_modules") or []
        texts["flipper"].setText("Declared add-on boards: " + (", ".join(mods) if mods else "none"))

    # Look for an update shortly after the app starts, then a few times a day, so the notice can offer it.
    QTimer.singleShot(20000, look_at_channel)
    update_timer = QTimer(sub)
    update_timer.timeout.connect(look_at_channel)
    update_timer.start(6 * 3600 * 1000)
    return sub, refresh
