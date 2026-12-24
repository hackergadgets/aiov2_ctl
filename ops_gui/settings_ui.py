"""The Settings tab: sub tabs that are always shown, whatever rails are powered."""
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from typing import NamedTuple

from . import dashboard, data, dialogs, features, kit_modes, reports, settings_sections, updates
from .iga import open_link

REFRESH_CHOICES = (5, 10, 30, 60)
UPDATE_OFFER_KEY = "settings:update"     # tags the update offer so it can be withdrawn once none is pending


class PackageReview(NamedTuple):
    details: str
    token: str | None  # blocked previews remain readable but cannot authorise a job
    downloads: tuple[tuple[str, str], ...] = ()     # (feature, question) for each big one, asked one by one


def parse_package_preview(value: str) -> PackageReview | None:
    """Accept only a complete controller v1 review for the supplied transactions."""
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate preview field")
        return fields

    def strings(items: object) -> bool:
        return isinstance(items, list) and all(isinstance(item, str) and item.strip() for item in items)

    try:
        doc = json.loads(value, object_pairs_hook=unique)
        if (not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != 1
                or type(doc.get("risk")) is not bool or not isinstance(doc.get("transactions"), list)
                or not all(strings(doc.get(field)) for field in ("notes", "errors", "unavailable"))
                or not (doc["notes"] or doc["errors"])):
            return None
        for transaction in doc["transactions"]:
            if not isinstance(transaction, dict) or not strings(transaction.get("argv")) or not transaction["argv"]:
                return None
            changes = transaction.get("changes")
            if not isinstance(changes, dict) or not strings(changes.get("remove")):
                return None
            for kind, keys in (("install", ("name", "to")), ("upgrade", ("name", "from", "to"))):
                rows = changes.get(kind)
                if not isinstance(rows, list) or any(
                        not isinstance(row, dict) or not strings([row.get(k) for k in keys]) for row in rows):
                    return None
        # Match package_preview in the standalone controller. It rechecks the plan again before applying.
        payload = json.dumps([doc["transactions"], doc["unavailable"]], sort_keys=True)
        token = hashlib.sha256(payload.encode()).hexdigest()
        if doc.get("token") != token:
            return None
        downloads = doc.get("big_downloads", [])             # absent from a controller older than this app
        if not isinstance(downloads, list) or not all(
                isinstance(item, dict) and strings([item.get("key"), item.get("question")]) for item in downloads):
            return None
        return PackageReview("\n".join(doc["notes"] + doc["errors"]), None if doc["errors"] else token,
                             tuple((item["key"], item["question"]) for item in downloads))
    except (TypeError, ValueError, RecursionError):
        return None


def set_text(widget, text):
    """setText only when the text differs: an identical one still schedules a relayout and repaint."""
    if widget.text() != text:
        widget.setText(text)


def update_offer_action(notice, offered):
    """Decide what to do with the update offer, given the current update notice (falsey when none is pending)
    and the id already offered. Returns 'offer' to show it, 'withdraw' to take back a stale one, or None."""
    if not notice:
        return "withdraw" if offered else None
    if offered == notice["id"]:
        return None
    return "offer"
MESH_ACK_HINT = ("Off unless you switch it on. When on, each message you send asks for an acknowledgement, and the "
                 "mesh retries a message that is not acknowledged, so the radio sends more. Your messages then show "
                 "as acknowledged, failed or not acknowledged. When off, a message only shows as handed to the radio.")


def offer_ops_restart(win, restart):
    """Later, Escape and closing all leave Ops running."""
    if dialogs.confirm(win, "Restart Ops to load the new version. This closes and reopens Ops only. "
                       "Your device stays on. Choose Later if you need to save your work first.",
                       title="Update installed", yes="Restart Ops", no="Later"):
        return restart()
    return False


def run_settings_job(argv, event, emit, *, result_record=None):
    def work():
        try:
            result = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, timeout=3600)
            code, out = result.returncode, result.stdout or ""
        except Exception as error:
            code, out = None, str(error)
        payload = {"code": code, "out": out}
        if result_record is not None:
            payload["record"] = result_record()
        emit(event, json.dumps(payload))

    threading.Thread(target=work, daemon=True).start()


def register_utilities_index():
    """Compatibility hook. The index now registers Utilities when the catalogue is built."""
    from . import tool_index

    return tool_index.ENTRIES


def follow_companion(win, bridge, tabs, panel):
    """Follow the main window's detection result, including unplug while Settings is open."""
    def sync(*_):
        tabs.setTabVisible(tabs.indexOf(panel), bool(getattr(win, "flip_shown", False)))

    sync()
    if hasattr(bridge, "flipper"):
        bridge.flipper.connect(sync)


def build_settings(win, Bridge_signals):
    """Return (widget, hooks). `win` is the main window; it provides ask(), set_theme_choice()
    and the shared settings. Imports are local so the module loads without PyQt6 in tests."""
    from PyQt6.QtCore import QEvent, QObject, QSignalBlocker, Qt, QTimer, QUrl
    from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout,
                                 QLabel, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QTabWidget,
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

    def label(text="", muted=False, label_type=QLabel):
        lab = label_type(text)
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
    tool_tabs = FolderTabWidget()            # the Tools tab: built here, from the same factories as Settings
    for strip in (sub, tool_tabs):
        strip.setObjectName("subtabs")
        strip.setProperty("roomy", True)     # larger inner tabs than the other pages' sub-tabs (style.py)
        strip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    texts = {}      # key -> label that a background fetch fills in

    # ---- General: two columns of cards; each line is a setting, what it is on the left, its control on the right
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import QFontComboBox
    from . import helpview, startup, style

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

    # The window builds Power with its shared Switch class before Settings.
    Switch = type(win.power_page.auto_switch)

    def onoff(changed):
        """Use the rail switch, keeping its knob in sync with both clicks and refreshes."""
        b = Switch()
        b.toggled.connect(b.show_state)
        b.clicked.connect(changed)
        b.clicked.connect(lambda: b.show_state(b.isChecked()))
        return b

    def switch_checkboxes(root):
        """Present switches for pages built by the existing Dashboard and Map builders."""
        for check in root.findChildren(QCheckBox):
            layout = check.parentWidget().layout()
            # The original control owns its page's callbacks; keep its state and click wiring intact.
            box = onoff(lambda _on, original=check: original.click())
            check.toggled.connect(box.setChecked)
            box.setChecked(check.isChecked())
            row = setting(layout, check.text(), "", box)
            layout.removeWidget(row)
            layout.replaceWidget(check, row)
            check.hide()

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

    # QFontComboBox needs its own signals to synchronise its internal current font.
    # Block only our writer so a rejected family can be selected again.
    refreshing_font = False

    def refresh_font(force=False):
        nonlocal refreshing_font
        family = win.flag("font") or ""
        font_own.setChecked(not family)
        if not force and (font_box.hasFocus() or font_box.view().isVisible()):
            return
        refreshing_font = True
        try:
            if family:
                if font_box.currentFont().family() != QFont(family).family():
                    font_box.setCurrentFont(QFont(family))
            elif font_box.currentIndex() != -1:
                # Clear a rejected choice so selecting the same family again emits a change.
                font_box.setCurrentIndex(-1)
        finally:
            refreshing_font = False

    def choose_font(family):
        if refreshing_font:
            return
        win.set_font_family(family)
        refresh_font(force=True)

    font_box.currentFontChanged.connect(lambda f: choose_font(f.family()))
    font_own.clicked.connect(lambda: choose_font(""))
    font_row.addWidget(font_box)
    font_row.addWidget(font_own)
    setting(v, "Font", "Any font on this computer in place of the app's own. Some screens pick it up the next "
                       "time the app is opened.", font_holder)
    from . import spectral_style
    skin_options = [(None, "Pixel")] + [(look["id"], look["name"]) for look in spectral_style.LOOKS]
    skin_row, skin_buttons = choices(skin_options, lambda c: (win.set_spectral_look(c), refresh_theme()))
    for skin_button in skin_buttons.values():
        skin_button.setProperty("aceCompact", True)
    setting(v, "Skin", "The app's own pixel skin, Spectral looks (design by Stephen Paul). Switches "
                       "straight away, and our tabs keep their place at the top.", skin_row)

    depth_box = onoff(win.set_depth_controls)
    setting(v, "Depth controls", helpview.TOUR_GUIDANCE["Depth controls"], depth_box)

    refresh_edge_glow = settings_sections.build_edge_glow(win, v, onoff, choices, setting)

    from . import sdr_panel

    def save_ramp(name):
        name = sdr_panel.set_waterfall_ramp(name)
        win.settings[sdr_panel.RAMP_KEY] = name
        data.save_settings(dict(data.load_settings(), **{sdr_panel.RAMP_KEY: name}))
        refresh_theme()

    sdr_panel.set_waterfall_ramp(win.settings.get(sdr_panel.RAMP_KEY))
    ramp_row, ramp_buttons = choices(sdr_panel.RAMP_NAMES, save_ramp)
    for ramp_button in ramp_buttons.values():
        ramp_button.setProperty("aceCompact", True)
    setting(v, "Waterfall colours", "The colour ramp of the SDR waterfall, quiet to loud. New lines use it "
                                    "straight away.", ramp_row)

    def refresh_theme():
        refresh_edge_glow()
        size_tour_keys(guided_tour, section_tour)
        depth_box.setChecked(bool(win.flag(style.DEPTH_KEY)))
        for choice, b in theme_buttons.items():
            b.setChecked(choice == win.saved_theme)
        contrast_box.setChecked(bool(win.flag("high_contrast")))
        for choice, b in back_buttons.items():
            b.setChecked(choice == style.background(win.flag("background")))
        for choice, b in skin_buttons.items():
            b.setChecked(choice == style.SPECTRAL)
        for choice, b in ramp_buttons.items():
            b.setChecked(choice == sdr_panel.waterfall_ramp())
        refresh_font()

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
    sitrep_box = onoff(lambda on: win.set_flag("home_sitrep", on))
    setting(v, "SITREP on Home", "Five lights along the top of Home: power, comms, weather, position and trackers. "
                                 "It only shows what the app already knows.", sitrep_box)
    shortcuts_box = onoff(lambda on: (win.set_flag("shortcuts_tab", on), win.rebuild_tabs()))
    setting(v, "Shortcuts tab", "A custom grid of favourite tabs. Choose Edit on Shortcuts to arrange it.", shortcuts_box)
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
    decoders_box = onoff(lambda on: (win.set_flag("decoders_tab", on), win.rebuild_tabs()))
    setting(v, "Decoders tab", "An index of the receive-only decoders - sensors, AIS, ADS-B, weather "
                               "satellites, pagers, HFDL, NAVTEX, DAB and more - showing which are ready "
                               "and which need a tool installed first.", decoders_box)

    from . import home_panel, home_tiles

    def save_value(key, value):
        """Only apply confirmed changes. Refreshing these controls does not trigger a save."""
        if data.save_settings(dict(data.load_settings(), **{key: value})) is False:
            if key == "start_screen":
                refresh_start_screen()
            else:
                refresh_home_tiles()
            win.say("Could not confirm the Home preferences were saved. Please try again.", 10)
            return
        win.settings[key] = value

    start_screen = QComboBox()
    start_screen.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    start_screen.currentIndexChanged.connect(
        lambda i: save_value("start_screen", start_screen.itemData(i)))
    setting(v, "Start screen", "The tab the app opens on. If that tab is switched off or its hardware is "
                               "missing, the app opens on the first tab.", start_screen)

    def refresh_start_screen():
        chosen = win.flag("start_screen")
        items = [("First tab", None)]
        for name in list(getattr(win, "names", ()) or ()) + ([chosen] if isinstance(chosen, str) else []):
            if all(data_ != name for _, data_ in items):
                items.append((name, name))
        have = [(start_screen.itemText(i), start_screen.itemData(i)) for i in range(start_screen.count())]
        start_screen.blockSignals(True)
        if have != items:                       # rebuilding the same list would relayout the combo for nothing
            start_screen.clear()
            for text, value in items:
                start_screen.addItem(text, value)
        start_screen.setCurrentIndex(max(0, start_screen.findData(chosen)))
        start_screen.blockSignals(False)

    def toggle_tile(name, on):
        hidden = win.flag(home_panel.HIDDEN_TILES_KEY)
        hidden = [n for n in (hidden if isinstance(hidden, list) else []) if n != name]
        save_value(home_panel.HIDDEN_TILES_KEY, hidden if on else hidden + [name])

    v = card("Home tiles", right)
    v.addWidget(label("Which live tiles the Home tab's feature view shows. A tile also needs its tab to be open.", True))
    tile_buttons = {}
    for tile_name in home_panel.HOME_TILES:
        b = onoff(lambda on, n=tile_name: toggle_tile(n, on))
        setting(v, tile_name, "", b)
        tile_buttons[tile_name] = b

    def toggle_extra_tile(name, on):
        if name not in home_tiles.CHOSEN:
            toggle_tile(name, on)
            return
        chosen = win.flag(home_tiles.SHOWN_KEY)
        chosen = [n for n in (chosen if isinstance(chosen, list) else []) if n != name]
        save_value(home_tiles.SHOWN_KEY, chosen + [name] if on else chosen)

    extra_buttons = {}
    for tile_name, about in (("Messages", "Unread mesh messages. Opens LoRa."),
                             ("Check-in", "The next check-in time from your comms plan. Never who with."),
                             ("Alerts", "Whether the alert watch is listening, and any alert in force."),
                             ("Sun", "The next sunrise or sunset where you are. Needs a GPS fix."),
                             ("Battery", "Charge and time left. Opens Power."),
                             ("Library", "The book you last had open."),
                             ("World", "The latest world moment the Together tab has shown. Home asks for nothing.")):
        b = onoff(lambda on, n=tile_name: toggle_extra_tile(n, on))
        setting(v, f"{tile_name} tile", about, b)
        extra_buttons[tile_name] = b

    def refresh_home_tiles():
        hidden = win.flag(home_panel.HIDDEN_TILES_KEY)
        hidden = hidden if isinstance(hidden, list) else []
        for name, b in tile_buttons.items():
            b.setChecked(name not in hidden)
        chosen = win.flag(home_tiles.SHOWN_KEY)
        chosen = chosen if isinstance(chosen, list) else []
        for name, b in extra_buttons.items():
            b.setChecked(name in chosen if name in home_tiles.CHOSEN else name not in hidden)

    v = card("Start-up", right)
    from .tour_keys import size_tour_keys

    tours = QWidget()
    tour_row = QHBoxLayout(tours)
    tour_row.setContentsMargins(0, 0, 0, 0)
    tour_row.setSpacing(4)
    tour_row.setProperty("aceCassette", True)
    guided_tour = QPushButton("General tour")
    guided_tour.clicked.connect(lambda: win.start_guided_tour())
    section_tour = QPushButton("Tour this section")
    section_tour.clicked.connect(lambda: win.start_section_tour())
    for key in (guided_tour, section_tour):
        key.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tour_row.addWidget(key, 0, Qt.AlignmentFlag.AlignTop)
    setting(v, "Guided tours", "Explore the general controls or replay the Settings tour. Open Home for the full "
            "Home introduction. Use ? on any enabled section to tour it.", tours)
    size_tour_keys(guided_tour, section_tour)
    for signal in (font_box.currentFontChanged, font_own.clicked, depth_box.clicked):
        signal.connect(lambda: size_tour_keys(guided_tour, section_tour))
    start_note = label("", True)
    start_note.setTextFormat(Qt.TextFormat.PlainText)
    start_note.hide()
    start_diagnostic = label("", True)
    start_diagnostic.setTextFormat(Qt.TextFormat.PlainText)
    start_diagnostic.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

    class PathLabel(QLabel):
        def __init__(self, text=""):
            self.prefix = ""
            self.path = ""
            super().__init__(text)
            self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.setTextFormat(Qt.TextFormat.PlainText)
            self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        def set_path(self, prefix, path):
            self.prefix = prefix
            self.path = path
            home = os.path.expanduser("~")
            if path == home or path.startswith(home + os.sep):
                self.path = "~" + path[len(home):]
            self.setToolTip(prefix + path)
            self._fit()

        def _fit(self):
            metrics = self.fontMetrics()
            width = max(0, self.contentsRect().width() - metrics.horizontalAdvance(self.prefix))
            set_text(self, self.prefix + metrics.elidedText(self.path, Qt.TextElideMode.ElideMiddle, width))

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self._fit()

        def changeEvent(self, event):
            super().changeEvent(event)
            if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
                self._fit()

    desktop_entry = label("", True, PathLabel)
    desktop_entry.setWordWrap(False)
    configured_repo = label("", True, PathLabel)
    configured_repo.setWordWrap(False)

    def refresh_startup():
        initial = getattr(win, "startup_result", None)
        if initial is not None and initial.status != "unchanged" and not start_note.text():
            start_note.setText(initial.detail)
            start_note.show()
        result = startup.diagnostic()
        start_box.setChecked(result.status == "enabled")
        set_text(start_diagnostic, result.detail)
        desktop_entry.set_path("Desktop entry: ", result.path)
        configured_repo.setVisible(bool(result.configured_repo))
        if result.configured_repo:
            configured_repo.set_path("Configured app folder: ", result.configured_repo)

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
    v.addWidget(desktop_entry)
    v.addWidget(configured_repo)
    auto = onoff(lambda on: threading.Thread(
        target=lambda: subprocess.run(["aiov2_ctl", "--autostart" if on else "--no-autostart"],
                                      capture_output=True, timeout=30), daemon=True).start())
    setting(v, "Tray icon at login", "The rails and services menu beside the clock.", auto)

    from . import desktop_saver, screensaver
    v = card("Screensaver", right)

    def refresh_saver():
        saver_box.setChecked(bool(win.flag("saver_on")))
        selected_saver = win.flag("saver_kind")
        if saver_kind.findData(selected_saver) < 0:
            selected_saver = screensaver.DEFAULT_KIND
        for box, value in ((saver_kind, selected_saver),
                           (saver_wait, screensaver.minutes_of(win.flag("saver_minutes"))),
                           (lock_wait, win.flag("saver_lock_minutes") or 0)):
            index = max(0, box.findData(value))
            if box.currentIndex() != index:
                with QSignalBlocker(box):
                    box.setCurrentIndex(index)

    def choose_saver(key, value):
        if win.set_saver(key, value) is False:
            refresh_saver()

    saver_box = onoff(lambda on: choose_saver("saver_on", bool(on)))
    setting(v, "Screensaver", "Uses the desktop idle timer where supported, with an in-app fallback.", saver_box)
    saver_kind = QComboBox()
    saver_kind.setStyleSheet("font-size: 13pt;")
    for key, name in screensaver.KINDS:
        saver_kind.addItem(name, key)
    for key, (name, _) in desktop_saver.installed().items():
        saver_kind.addItem(name + " (installed)", key)
    saver_kind.currentIndexChanged.connect(lambda i: choose_saver("saver_kind", saver_kind.itemData(i)))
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
    saver_wait.currentIndexChanged.connect(lambda i: choose_saver("saver_minutes", saver_wait.itemData(i)))
    setting(v, "When", "How long with nothing touched.", saver_wait)
    lock_wait = QComboBox()
    for minutes in desktop_saver.LOCK_MINUTES:
        lock_wait.addItem(f"After {minutes} min" if minutes else "Off", minutes)
    lock_wait.currentIndexChanged.connect(lambda i: choose_saver("saver_lock_minutes", lock_wait.itemData(i)))
    from ops_gui.desktop_saver import lock_available
    lock_ready, lock_why = lock_available()
    setting(v, "Desktop lock timeout", "Locks with swaylock after this much total desktop idle time. An earlier lock takes priority over the saver."
            + ("" if lock_ready else " Unavailable: " + lock_why), lock_wait)
    lock_wait.setEnabled(lock_ready)
    lock_wait.setToolTip("" if lock_ready else lock_why)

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
    retention.setPlaceholderText("Cleanup paused. Choose again to save.")
    retention_pending = False
    for days in (0, 7, 14, 30, 90):
        retention.addItem(f"{days} days" if days else "Keep indefinitely", days)
    def save_retention(index):
        nonlocal retention_pending
        days = retention.itemData(index)
        if days is None:
            return
        if data.save_settings(dict(data.load_settings(), capture_keep_days=days)):
            retention_pending = False
            win.settings["capture_keep_days"] = days
            return
        # A failed sync may leave either policy on disk. Do not delete files
        # under an unconfirmed policy or write again from the combo signal.
        retention_pending = True
        win.settings["capture_keep_days"] = 0
        blocked = retention.blockSignals(True)
        try:
            retention.setCurrentIndex(-1)
        finally:
            retention.blockSignals(blocked)
        win.say("Retention save unconfirmed. Cleanup paused for this session. Recheck after restart.", 15)
    retention.currentIndexChanged.connect(save_retention)
    setting(v, "Capture retention", "When the next Everything capture starts, remove ordinary sessions, exports and field logs older than this. Bookmarks and recovery files are kept.", retention)

    v = card("Refresh", right)
    combo = QComboBox()
    combo.setStyleSheet("font-size: 13pt;")
    for s_ in REFRESH_CHOICES:
        combo.addItem(f"Every {s_} seconds", s_)

    def choose_refresh(index):
        seconds = combo.itemData(index)
        if seconds is not None and win.set_refresh_seconds(seconds) is False:
            from PyQt6.QtCore import QSignalBlocker
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(win.refresh_seconds))

    combo.currentIndexChanged.connect(choose_refresh)
    setting(v, "Check the hardware", "How often the app looks at the rails and radios.", combo)
    right.addStretch(1)
    lay.addStretch(1)
    sub.addTab(scroll, "General")

    switch_pages = {}       # name -> (page, refresh) for the pages in settings_sections.SWITCH_PAGES

    def add_switch_page(name, build):
        switch_pages[name] = build(win, page, columns, card, onoff, setting, label, button)
        sub.addTab(switch_pages[name][0], name)

    add_switch_page("Tabs", settings_sections.build_tabs)
    modes_page, win.refresh_kit_modes = kit_modes.editor(win, page, card, label, button)
    sub.addTab(modes_page, "Kit modes")

    from . import system_settings
    system_page = system_settings.build(win)

    def system_switch(original, title, current):
        # System controls request an authorised change, then read back the actual OS state.
        def sync():
            box.setChecked(current())
            box.setEnabled(original.isEnabled())

        def request():
            sync()
            original.click()

        box = onoff(request)
        box.setAccessibleName(title)
        system_page.layout().replaceWidget(original, box)
        original.hide()

        class EnabledWatcher(QObject):
            def eventFilter(self, watched, event):
                if event.type() == QEvent.Type.EnabledChange:
                    sync()
                return False

        watcher = EnabledWatcher(original)
        original.installEventFilter(watcher)
        system_page.process.finished.connect(sync)
        system_page.process.errorOccurred.connect(sync)
        sync()

    def ssh_on():
        _, command = system_settings.ssh_plan(system_page.state.get("units", {}))
        return bool(command and command[1] == "disable")

    system_switch(system_page.ssh, "Remote login (SSH)", ssh_on)
    system_switch(system_page.ntp, "Network time", lambda: system_page.state.get("clock", {}).get("NTP") == "yes")
    sub.addTab(system_page, "System")

    accessibility, apply_reading, refresh_accessibility, refresh_trackball = settings_sections.build_accessibility(
        win, sub, reading_layouts, page, columns, card, onoff, setting, choices, extra=(tool_tabs,))
    sub.addTab(accessibility, "Accessibility")

    from . import keyboard_fw

    def open_keyboard_page(url):
        if not open_link(QUrl(url)):
            win.say("Could not open the page. Check your browser settings and try again.")

    keyboard_page, refresh_keyboard = keyboard_fw.build_settings(
        win, page, columns, card, label, button, open_keyboard_page)
    sub.addTab(keyboard_page, "Keyboard")

    notifications, refresh_notifications = settings_sections.build_notifications(
        win, page, columns, card, onoff, setting, label, button)
    sub.addTab(notifications, "Notifications")
    from . import audio_page
    add_switch_page("Audio", audio_page.build)

    dash_page = dashboard.build_page(win)
    switch_checkboxes(dash_page)
    win.dash_refresh = dash_page.refresh
    sub.addTab(dash_page, "Dashboard")

    power, refresh_measured = settings_sections.build_power(
        win, texts, page, columns, card, onoff, setting, label, button, lambda *a, **k: run_text(*a, **k), choices)
    sub.addTab(power, "Power")

    lora, ack_box = settings_sections.build_lora(win, texts, page, card, onoff, setting, label, MESH_ACK_HINT,
                                                 choices, lambda *a, **k: run_text(*a, **k), button)
    sub.addTab(lora, "LoRa")
    add_switch_page("Mesh and GPS", settings_sections.build_mesh_gps)

    wifi = settings_sections.build_wifi(win, texts, page, card, onoff, setting, label)
    sub.addTab(wifi, "Wi-Fi")
    add_switch_page("Network", settings_sections.build_network)

    watch_settings, refresh_watch = settings_sections.build_watchlist(win, page, card, onoff, setting, label, button)
    sub.addTab(watch_settings, "Watch list")

    sdr_settings, refresh_sdr = settings_sections.build_sdr(
        win, page, card, onoff, setting, label, texts, choices, lambda: show_sdr_owner())
    sub.addTab(sdr_settings, "SDR")

    transmit_settings, refresh_transmit = settings_sections.build_transmit(win, page, card, onoff, setting, label)
    sub.addTab(transmit_settings, "Transmit")

    from . import mapview
    map_settings = mapview.build_settings(win)
    switch_checkboxes(map_settings)
    sub.addTab(map_settings, mapview.TAB)

    flipper = settings_sections.build_flipper(texts, page, card, label)
    sub.addTab(flipper, "Flipper")
    follow_companion(win, Bridge_signals, sub, flipper)

    add_switch_page("Phones", settings_sections.build_phones)
    add_switch_page("Steam", settings_sections.build_steam)

    # Tools you use, as opposed to preferences you set, have a tab of their own.
    from . import tools_panel
    tool_pages = tools_panel.build(win, Bridge_signals, tool_tabs, page, columns, card, onoff, setting, label, button)
    win.tools_page = tool_tabs

    class ToolsShown(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.Type.Show:
                apply_reading()             # Tools can be opened before Settings has ever refreshed
            return False

    tool_tabs.installEventFilter(ToolsShown(tool_tabs))
    # The existing index's Go action opens the entry's tab. Select the matching inner page as well.
    index_page = getattr(win, "pages", {}).get("Tool index")
    if index_page is not None:
        from PyQt6.QtWidgets import QListWidget
        tools = next((widget for widget in index_page.findChildren(QListWidget)
                      if widget.accessibleName() == "Tools by category"), None)
        go = next((widget for widget in index_page.findChildren(QPushButton) if widget.text() == "Go"), None)
        if tools is not None and go is not None:
            def open_section():
                item = tools.currentItem()
                entry = item.data(Qt.ItemDataRole.UserRole) if item else None
                if entry and entry["key"] == "pack-utils":
                    tool_tabs.setCurrentWidget(tool_pages[tools_panel.UTILITIES])
                elif entry and entry["key"] == "tools-room":
                    tool_tabs.setCurrentWidget(tool_pages[tools_panel.ROOM])
                elif entry and entry["key"].startswith("tools-"):
                    tool_tabs.setCurrentWidget(tool_pages[tools_panel.CHECKS])
                elif entry and entry["key"].startswith("platform:"):
                    name = settings_sections.PAGE_OF_SWITCH[entry["key"].removeprefix("platform:")]
                    sub.setCurrentWidget(switch_pages[name][0])
                elif entry and entry["key"].startswith("feature:"):
                    sub.setCurrentWidget(feature_page)

            go.clicked.connect(open_section)

    if getattr(win, "iga_on", False):
        iga_settings = settings_sections.build_iga(win, page, card, choices, onoff, setting, label, button)
        sub.addTab(iga_settings, "IGA")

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
    restart_b = button("Restart Ops")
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
    extras_b = button("Open extras")
    extras_b.clicked.connect(lambda: subprocess.Popen(["aiov2_ctl", "--extras", "--window"], start_new_session=True,
                                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    setting(v, "Extras from other people", "Programs this project cannot carry itself, such as Kismet and the Kiwix "
                                           "reader. Nothing is ticked for you, and you see the exact commands first.",
            extras_b)
    lists_b = button("Refresh package lists")
    setting(v, "Package lists", updates.REFRESH_HELP, lists_b)
    v = card("Updates", right)
    update_note = label(features.UNFINISHED)
    update_note.hide()
    v.addWidget(update_note)
    channel_l = label(features.CHANNEL_WAIT)
    channel_l.setStyleSheet("font-size: 13pt; font-weight: bold;")
    v.addWidget(channel_l)
    texts["installed_release"] = label("Checking the local build…", True)
    texts["installed_release"].setTextFormat(Qt.TextFormat.PlainText)
    v.addWidget(texts["installed_release"])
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
    registry = getattr(win, "plugin_registry", None)
    if registry is not None and registry.manifests():
        from . import plugin_panel
        card("Registered tools", right).addWidget(plugin_panel.build(win, registry))
    right.addStretch(1)
    lay.addStretch(1)
    feature_page = scroll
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
        restart_b.setEnabled(not apt_busy())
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
        decoder = getattr(win, "dec_widget", None)
        if hasattr(decoder, "rescan"):
            decoder.rescan()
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
        decision = update_offer_action(n, feat.get("offered"))
        if decision == "withdraw":
            # No update is pending any more: take back a still-showing update offer from the corner.
            w = getattr(win.notifier, "withdraw", None)
            if callable(w):
                w(UPDATE_OFFER_KEY)
            feat["offered"] = None
            return
        if decision is None:
            return

        def update_now():
            # Start first: opening the page looks at the channel again, and that must not run beside the update.
            start_job("update")
            if feat["busy"] is not None:
                win.goto_settings("Features")

        def dismiss():
            win.settings["update_dismissed"] = n["id"]
            data.save_settings(dict(data.load_settings(), update_dismissed=n["id"]))

        if win.notifier.offer("updates", n["title"], n["body"], (("Update now", update_now), ("Dismiss", dismiss)),
                              key=UPDATE_OFFER_KEY):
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
        if apt_busy():
            return
        other = features.other_channel(ch)
        name = other["name"] if what == "switch" and other else ""
        if what == "switch" and not name:
            return
        argv, terminal = features.reviewed_job_argv(what, name, ch, report)
        if terminal:
            # The terminal reviews its own target and can ask for the password.
            subprocess.Popen(argv, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        question = features.job_confirm_text(what, ch, name)
        accepted = dialogs.confirm_update(win, question) if what == "update" else win.ask(question)
        if not accepted or apt_busy():
            return
        if ch != feat["channel"]:
            win.say("The update details have changed. Please review them again.")
            return
        if what == "switch" and name == "beta":
            win.set_flag("crash_reports", True)         # the question just asked says so
        feat["busy"] = (what, name)
        sync_install_button()
        feat["job"] = (what, name)
        for b in (*feat["buttons"], update_b, switch_b):
            b.setEnabled(False)
        feat["restart"] = False
        restart_b.hide()
        feat_note.setText(features.job_start_text(what, name))
        feat_note.show()
        feat_log.hide()
        feat_scroll.verticalScrollBar().setValue(0)
        started = time.time()

        run_settings_job(argv, "job_done", Bridge_signals.text.emit,
                         result_record=lambda: features.read_result_record(started=started))

    def job_done(payload):
        what, name = feat["job"] or ("update", "")
        feat["busy"] = None
        sync_install_button()
        done = json.loads(payload)
        record = done.get("record")
        feat_note.setText(features.job_result_text(what, name, done["code"], record, done["out"]))
        feat_note.show()
        feat_log.setPlainText(features.tail(done["out"]))
        outcome = (done.get("record") or {}).get("outcome")
        show_details = done["code"] != 0 or outcome in ("partial", "failed", "invalid")
        feat_log.setVisible(show_details and bool(done["out"].strip()))
        decoder = getattr(win, "dec_widget", None)
        if hasattr(decoder, "rescan"):
            decoder.rescan()
        feat["restart"] = features.restart_required(done["code"], record)
        restart_b.setVisible(feat["restart"])
        feat_scroll.verticalScrollBar().setValue(0)
        if feat["restart"] and not apt_busy() and offer_ops_restart(win, restart_app):
            return
        refresh_features(keep_note=True)

    def restart_app():
        if apt_busy() or not feat.get("restart"):
            return False
        return win.restart_ops()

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

    def features_view_state():
        """What the feature rows were last built for, and what other code may have changed since."""
        try:
            switches = repr(getattr(win, "optional_switches", lambda: {})())
        except Exception:
            switches = object()
        busy = apt_busy()
        return ((switches, busy, feat["busy"], bool(win.flag("reading_preset")), getattr(win, "theme", None)),
                (feat_note.text(), feat_note.isHidden(), update_note.text(), update_note.isHidden(),
                 tuple(b.isEnabled() for b in feat["buttons"])))

    def show_features(text):
        # Every Settings visit re-reads the report; rebuilding identical rows relayouts the whole page.
        if feat.get("shown") is not None and feat["shown"] == (text, features_view_state()):
            return
        build_features(text)
        feat["shown"] = (text, features_view_state())

    def build_features(text):
        report = features.parse_report(text)
        feat["report"] = report
        feat["buttons"] = []
        feat["targets"] = {}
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
            feat["targets"][row["key"]] = (frame, b if what == "add" else None)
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
        preview = parse_package_preview(value)
        if preview is None:
            feat_note.setText("Package preview unavailable. Check the installed controller and try again.")
            feat_log.setPlainText(value)
            feat_log.show()
            return
        dialog = QDialog(win)
        dialogs.opaque_panel(dialog)
        dialog.setWindowTitle("Package preview • " + row["title"])
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(features.confirm_text(row, features.titles(feat["report"]), "add") if what == "add"
                               else updates.feature_update_confirm(row)))
        view = QPlainTextEdit(preview.details)
        view.setReadOnly(True)
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        if preview.token is not None:
            apply = buttons.addButton("Approve changes", QDialogButtonBox.ButtonRole.AcceptRole)
            apply.setAutoDefault(False)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        layout.addWidget(buttons)
        dialog.resize(min(720, win.width()), min(440, win.height()))
        feat_note.setText("Preview complete." if preview.token is not None else "Installation blocked by readiness checks.")
        if dialog.exec() == QDialog.DialogCode.Accepted and preview.token is not None:
            for _key, question in preview.downloads:        # each big one is asked about by itself
                if not win.ask(question + "\n\nDo you want to download it?"):
                    feat_note.setText("Not downloaded, so nothing was changed.")
                    return
            if what == "update":
                package_job(what, row, preview.token)
            else:
                change_feature(row, what, preview.token, [key for key, _question in preview.downloads])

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

        run_settings_job(argv, "package_done", Bridge_signals.text.emit)

    def package_done(payload):
        what, title = feat["busy"] or ("refresh", "")
        feat["busy"] = None
        sync_install_button()
        lists_b.setEnabled(True)
        done = json.loads(payload)
        decoder = getattr(win, "dec_widget", None)
        if what == "update" and hasattr(decoder, "rescan"):
            decoder.rescan()
        feat_note.setText(updates.feature_update_result(title, done["code"]) if what == "update"
                          else updates.refresh_result(done["code"]))
        feat_note.show()
        feat_log.setPlainText(features.tail(done["out"]))
        feat_log.setVisible(done["code"] != 0 and bool(done["out"].strip()))
        feat_scroll.verticalScrollBar().setValue(0)
        refresh_features(keep_note=True)
        look_at_system()

    lists_b.clicked.connect(lambda: package_job("refresh"))

    def change_feature(row, what, token=None, downloads=()):
        report = feat["report"]
        if apt_busy() or report is None:
            return
        argv = features.change_argv(report["root"], what, row["key"], downloads=downloads)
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
            record = features.read_result_record(started=started, feature=row["key"])
            Bridge_signals.text.emit("features_done",
                                     json.dumps({"code": code, "out": "".join(lines), "record": record}))
        threading.Thread(target=work, daemon=True).start()

    def feature_done(payload):
        what, title = feat["busy"] or ("add", "")
        feat["busy"] = None
        sync_install_button()
        done = json.loads(payload)
        decoder = getattr(win, "dec_widget", None)
        if hasattr(decoder, "rescan"):
            decoder.rescan()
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
        def local_build():
            from . import installed_release
            try:
                text = installed_release.summary(reports.build_info())
                Bridge_signals.text.emit("installed_release", text)
            except RuntimeError:
                pass  # Window closed before the local check finished.

        threading.Thread(target=local_build, daemon=True).start()
        run_text("features_json", features.REPORT_ARGS)
        look_at_channel()

    # The tool index only needs the installer report. Do not run the update check or rebuild Settings.
    win.refresh_tool_index = lambda: run_text("tool_index_features", features.REPORT_ARGS)

    def show_decoder_feature(key):
        """Reveal the matching row. Only an explicit Add can start a package preview."""
        if apt_busy() or "Settings" not in win.names:
            win.say("Feature settings are unavailable or busy.", 6)
            return
        feat["reveal"] = key
        win.goto_settings("Features")

    win.show_decoder_feature = show_decoder_feature

    def reveal_feature():
        key = feat.pop("reveal", None)
        if not key or not feat_scroll.isVisible():
            return
        target = feat.get("targets", {}).get(key)
        if not target:
            win.say("This installer does not offer the selected decoder.", 6)
            return
        frame, add = target
        if add is not None and add.isEnabled():
            add.setFocus()
        # The first report can arrive before the scroll range is updated.
        # Resolve the row again after layout, in case the report was rebuilt.
        def after_layout():
            current = feat.get("targets", {}).get(key)
            if current and feat_scroll.isVisible() and current[0] is frame:
                feat_scroll.ensureWidgetVisible(current[0], 0, 12)

        feat_scroll.ensureWidgetVisible(frame, 0, 12)
        QTimer.singleShot(0, after_layout)

    def on_features(key, value):
        if key in ("features_json", "tool_index_features"):
            win.features_report = features.parse_report(value)
            panel = getattr(win, "pages", {}).get("Tool index")
            if panel is not None and panel.isVisible():
                panel.refresh_index()
        if key == "features_json":
            keep = feat.pop("keep_note", False)
            note = feat_note.text()
            show_features(value)
            if feat.get("reveal"):
                QTimer.singleShot(0, reveal_feature)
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
    v.addWidget(label("Logging defaults to on for beta and off for stable. Your saved choice takes priority. "
                      "Crash reports have their own switch. Logs and reports stay on this uConsole until "
                      "you share them.", True))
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

    from . import kit_test
    v = card("Test the kit", right)
    v.addWidget(label("Press Start, then choose. Do it for me runs every step while you watch. Guide me tells you "
                      "what to press and waits for you. Skip a step or end it whenever you like. The results go in the report you prepare here. It never "
                      "transmits.", True))
    aloud = onoff(lambda _on: None)
    aloud.setAccessibleName("Read the next test aloud")
    aloud.setChecked(bool(win.flag("narration")))
    setting(v, "Read the next test aloud", "Says each check and its result. This is only for tests you start here. The "
                                           "usual choice is in Accessibility.", aloud)

    def run_test(group):
        from ops_agent import narrate
        if aloud.isChecked() and not narrate.tool():
            win.notify_user("kit test", "The voice is not installed", narrate.MISSING, "warning")
        kit_test.start(win, group, speak=aloud.isChecked())

    for group, (title, about, _checks) in kit_test.GROUPS.items():
        run = button("Start")
        run.clicked.connect(lambda _=False, g=group: run_test(g))
        setting(v, title, about, run)

    v = card("Report a problem", right)
    v.addWidget(label("Prepare a report to read it first. It has versions, the status and --doctor output "
                      "and the recent app log. Field logs are excluded. Check the preview for private details "
                      "before copying or sharing it.", True))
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

    win.prepare_report = do_prepare             # the kit test's last key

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
            from ops_agent.persistence import atomic_write_text
            try:
                atomic_write_text(path, preview.toPlainText(), mode=0o600)
            except (OSError, UnicodeError):
                from . import dialogs
                dialogs.info(win, "Could not confirm saving the report. Check the destination and free space.",
                             title="Save report")

    def open_report_link(url):
        if not open_link(QUrl(url)):
            win.say("Could not open the issue page. Check your browser settings and try again.")

    def do_issue():
        do_copy()
        crash = reports.latest_crash()
        url = reports.issue_url(reports.crash_title(crash[1]), ("crash",)) if crash else reports.issue_url()
        open_report_link(url)

    def do_find():
        crash = reports.latest_crash()
        url = reports.find_url(crash[1]) if crash else None
        if url:
            do_copy()
            open_report_link(url)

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
        if win.ask("Delete app and field logs, crash reports, remembered Bluetooth addresses, Flock sightings, the "
                   "encyclopedia's recent entries and all Everything sessions, including bookmarks, recovery files and CSV, GPX and "
                   "GeoJSON exports? Saved encyclopedia entries are kept."):
            n = reports.clear_all()
            texts["crashes"].setText(f"Deleted {n} file(s).")
            preview.clear()

    clear_b.clicked.connect(do_clear)
    setting(v, "Delete local data", "Logs, crash reports, remembered Bluetooth addresses, Flock sightings, recent "
            "encyclopedia entries and Everything sessions with their saved exports. Saved encyclopedia entries are kept.", clear_b)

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
    def wa_toggle():
        # The switch shows the installed state while the privileged change is pending.
        wa_btn.setChecked(wa_present())
        if wa_state["row"] is not None:
            change_feature(wa_state["row"], wa.control_action(wa_present()))
        wa_refresh()

    wa_btn = onoff(wa_toggle)
    wa_btn.setAccessibleName(wa.CONTROL_TITLE)
    wa_cv.addWidget(wa_btn, 0, Qt.AlignmentFlag.AlignLeft)
    wa_card.hide()

    def wa_refresh():
        present = wa_present()
        wa_status.setText(wa.control_status(present))
        wa_btn.setChecked(present)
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
                r = subprocess.run(args() if callable(args) else args, text=True, capture_output=True, timeout=timeout)
                out = (r.stdout or r.stderr).strip()
            except Exception as e:
                out = f"(could not run: {e})"
            formatted = fmt(out)
            try:
                Bridge_signals.text.emit(key, formatted)
            except RuntimeError:
                # The window can close while this command is still running.
                pass
        threading.Thread(target=work, daemon=True).start()

    def show_sdr_owner():
        from . import sdr_owner
        run_text("sdr_owner", ["aiov2_ctl", "--sdr-owner", "status"], sdr_owner.shown)

    def on_text(key, value):
        if key in texts:
            set_text(texts[key], value)

    Bridge_signals.text.connect(on_text)

    def capture_summary():
        from . import everything, fieldlog
        entries = everything.capture_entries()
        totals = everything.storage_totals(entries)
        free = everything.disk_free()
        return (f"{totals['files']} files · {fieldlog.human_bytes(totals['bytes'])} saved · "
                f"{fieldlog.human_bytes(totals['kept_bytes'])} kept"
                + (f" · {fieldlog.human_bytes(free)} free" if free is not None else " · free space unavailable"))

    def scans_text():
        folder = os.path.expanduser("~/aiov2-captures")
        try:
            n = len([f for f in os.listdir(folder) if f.startswith("wifi-scan-")])
            return f"{folder}: {n} saved scan(s)."
        except OSError:
            return "No saved scans yet."

    def refresh_signature():
        """Everything the synchronous part of refresh() reads, as plain values. When it matches what was last
        shown, the page already shows it and refresh() leaves every widget alone (each set call would cost a
        relayout or repaint). Something unreadable makes the signature unique, so the page refreshes."""
        from . import fieldlog

        def safe(read):
            try:
                return repr(read())
            except Exception:
                return object()

        notifier = getattr(win, "notifier", None)
        watch = getattr(win, "watchlist", None)
        return (
            safe(lambda: win.settings), safe(lambda: getattr(win, "dash", None)),
            getattr(win, "theme", None), getattr(win, "saved_theme", None),
            style.SPECTRAL, style.HIGH_CONTRAST, safe(sdr_panel.waterfall_ramp),
            getattr(win, "refresh_seconds", None), getattr(win, "trackball_left_click", None),
            safe(lambda: tuple(getattr(win, "names", ()) or ())),
            safe(lambda: notifier.cfg), safe(lambda: notifier.daemon_available()),
            safe(lambda: watch.rules),
            safe(capture_summary), safe(scans_text), safe(data.load_rail_power),
            os.path.exists(os.path.expanduser("~/.config/autostart/aiov2_ctl.desktop")),
            safe(startup.diagnostic), safe(lambda: getattr(win, "startup_result", None)), start_note.text(),
            safe(lambda: fieldlog.status_text(getattr(win, "fieldlog", None), bool(win.flag("debug_log")))),
            safe(lambda: len(reports.pending_crashes())),
            safe(lambda: (getattr(win, "flip_status", {}) or {}).get("declared_modules")),
        )

    shown = {"sig": None}

    def refresh_probes():
        """The background reads: their answers arrive later through Bridge_signals and fill labels in."""
        run_text("boot", ["aiov2_ctl", "--boot-rails-status"])
        run_text("mesh", ["aiov2_ctl", "--mesh-on-boot", "status"])
        run_text("light_sleep", settings_sections.light_sleep_args("status"), settings_sections.light_sleep_shown)
        run_text("battery_size", settings_sections.battery_args("--battery-size", "status"),
                 settings_sections.battery_shown)
        run_text("battery_calibrate", settings_sections.battery_args("--battery-calibrate", "status"),
                 settings_sections.battery_calibrate_shown)
        run_text("lora_owner", ["aiov2_ctl", "--lora-owner", "status"], settings_sections.lora_owner_shown)
        show_sdr_owner()
        refresh_features()
        look_at_system()
        refresh_keyboard()

    def refresh():
        sig = refresh_signature()
        if sig == shown["sig"]:
            refresh_probes()
            return
        shown["sig"] = sig
        set_text(capture_total, capture_summary())
        days = win.flag("capture_keep_days") or 0
        retention.blockSignals(True)
        if retention.findData(days) < 0:
            retention.addItem(f"{days} days", days)
        retention.setCurrentIndex(-1 if retention_pending else retention.findData(days))
        retention.blockSignals(False)
        refresh_accessibility()
        refresh_theme()
        if art_box is not None:
            art_box.setChecked(bool(win.flag("online_album_art")))
        refresh_trackball()
        dash_page.refresh()
        refresh_notifications()
        home_box.setChecked(win.flag("home_tab") is not False)
        sitrep_box.setChecked(win.flag("home_sitrep") is True)
        shortcuts_box.setChecked(win.flag("shortcuts_tab") is not False)
        power_box.setChecked(win.flag("power_tab") is not False)
        apps_box.setChecked(bool(win.flag("apps_tab") or win.flag("games_tab")))
        decoders_box.setChecked(bool(win.flag("decoders_tab")))
        refresh_start_screen()
        refresh_home_tiles()
        ack_box.setChecked(win.flag("mesh_want_ack") is True)
        refresh_sdr()
        refresh_transmit()
        refresh_watch()
        idx = REFRESH_CHOICES.index(win.refresh_seconds) if win.refresh_seconds in REFRESH_CHOICES else 0
        combo.blockSignals(True)
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)
        auto.setChecked(os.path.exists(os.path.expanduser("~/.config/autostart/aiov2_ctl.desktop")))
        refresh_startup()
        refresh_saver()
        log_box.setChecked(bool(win.flag("debug_log")))
        crash_box.setChecked(bool(win.flag("crash_reports")))
        from . import fieldlog
        note = fieldlog.status_text(getattr(win, "fieldlog", None), bool(win.flag("debug_log")))
        set_text(texts["fieldlog"], note)
        texts["fieldlog"].setVisible(bool(note))
        n = len(reports.pending_crashes())
        set_text(texts["crashes"], f"{n} saved crash report(s) on this device." if n else "No crash reports saved.")
        for _page, refresh_switches in switch_pages.values():
            refresh_switches()
        refresh_measured()
        refresh_probes()
        set_text(texts["captures"], scans_text())
        st = getattr(win, "flip_status", {}) or {}
        mods = st.get("declared_modules") or []
        set_text(texts["flipper"], "Declared add-on boards: " + (", ".join(mods) if mods else "none"))

    # Look for an update shortly after the app starts, then a few times a day, so the notice can offer it.
    QTimer.singleShot(20000, look_at_channel)
    update_timer = QTimer(sub)
    update_timer.timeout.connect(look_at_channel)
    update_timer.start(6 * 3600 * 1000)
    return sub, refresh
