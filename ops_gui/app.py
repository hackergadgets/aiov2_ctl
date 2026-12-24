"""
Native uConsole app (PyQt6). Read only and passive: battery, rails, Wi-Fi scan,
Flipper display and companions. Tabs for hardware only appear when it is there.
Every action is a key, as the uConsole has no touchscreen.

    python3 -m ops_gui
"""
import logging
import os
import shutil
import sys
import tempfile
import threading
import time

from ops_agent import handoff

from . import scratch
from . import fieldlog
from . import startup
from . import runtime, old_qt
from . import focusnav, navring
from . import screensaver
from . import (dither, helpview, controls, clicks, dashboard, data, drawer, flipper_panel, gps_panel, home_panel, lora_panel, marauder_panel, registry,
                    kit_modes, mesh_hub, net_panel, notify, panel_widgets, pixel, reports, sdr_panel, settings_ui, skin, spectral_style,
                    statusbar, steamlink_hint, style, wifi_panel)

REFRESH_MS = 5000
LIVE_MS = 1000
COLOURS = {"ok": "#43a047", "warn": "#e65100", "none": "#757575", "on": "#2e7d32", "off": "#616161"}
BIG = "font-size: 16pt;"


class FollowUp:
    """One remembered request. A refresh asked for because a rail was switched elsewhere used to be dropped when
    a refresh was already running, and that one may have read the rails before the switch. Now it is remembered
    and run when the current one ends. Asked from the window and taken from the worker, hence the lock."""

    def __init__(self):
        self.lock, self.wanted = threading.Lock(), False

    def remember(self):
        with self.lock:
            self.wanted = True

    def take(self):
        """True, once, if a request was remembered."""
        with self.lock:
            wanted, self.wanted = self.wanted, False
        return wanted


START_SCREEN_KEY = "start_screen"      # settings: the tab the app opens on; unset means the first tab


def edge_power(win):
    """Only display power from a recent successful snapshot."""
    age = time.monotonic() - getattr(win, "_edge_snapshot_time", -float("inf"))
    if 0 <= age <= win.refresh_seconds * 2:
        return (win.snap or {}).get("power") or {}
    return None


def start_screen_index(names, chosen):
    """Where the app opens: the chosen tab's position, or None (stay on the first tab, the default) when
    nothing is chosen or the chosen tab is not shown (switched off, its hardware absent)."""
    names = list(names or ())
    chosen = data.MERGED_TABS.get(chosen, chosen) if isinstance(chosen, str) else None
    return names.index(chosen) if chosen in names else None


def closing_listeners(win):
    """The pages that are listening when the window closes, so each can be stopped properly: Bluetooth, Survey
    and Sense save what they hold and put their radio back in their own stop(). Closing used to skip that."""
    wifi = getattr(win, "wifi_panel", None)
    pages = [getattr(win, "pages", {}).get("Bluetooth"), getattr(wifi, "survey", None), getattr(wifi, "sense", None)]
    out = []
    for page in pages:
        if page is None:
            continue
        timer = getattr(page, "timer", None)
        busy = bool(getattr(page, "feed", None)) or bool(getattr(page, "waiting", 0)) or \
            bool(timer is not None and timer.isActive())
        if busy:
            out.append(page)
    if getattr(win, "ghost_on", False):            # the optional Ghost hunt tab: its stop() ends a recording
        from . import ghost
        page = getattr(win, "pages", {}).get(ghost.TAB)
        if page is not None and callable(getattr(page, "stop", None)):
            out.append(page)
    if getattr(win, "iga_on", False):              # the optional IGA browser: its stop() clears data if asked to
        page = getattr(win, "pages", {}).get("IGA")
        if page is not None and callable(getattr(page, "stop", None)):
            out.append(page)
    if getattr(win, "media_on", False):            # the optional media player: its stop() halts playback
        from . import media
        page = getattr(win, "pages", {}).get(media.TAB)
        if page is not None and callable(getattr(page, "stop", None)):
            out.append(page)
    if getattr(win, "terminal_on", False):         # the optional terminal: its stop() closes the pty cleanly
        from . import terminal
        page = getattr(win, "pages", {}).get(terminal.TAB)
        if page is not None and callable(getattr(page, "stop", None)):
            out.append(page)
    for tab in ("AI Console", "Local AI", "Together"):
        page = getattr(win, "pages", {}).get(tab)
        if callable(getattr(page, "stop", None)):
            out.append(page)
    if getattr(win, "wifi_active_on", False):      # the opt-in active radio tab: its stop() hard-kills and restores
        from . import wifi_active
        page = getattr(win, "pages", {}).get(wifi_active.TAB)
        if page is not None and callable(getattr(page, "stop", None)):
            out.append(page)
    return out


def _refresh_emit(bridge, signal, *args):
    """The window can close during a slow device probe."""
    try:
        getattr(bridge, signal).emit(*args)
    except RuntimeError:
        from PyQt6 import sip
        if not sip.isdeleted(bridge):
            raise
        return False
    return True


def build_window(plugin_registry=None):
    from PyQt6.QtCore import QTimer, pyqtSignal, pyqtProperty, QObject, Qt, QSize, QRectF, QPointF, QPropertyAnimation, QEasingCurve, QEvent, QEventLoop, QSocketNotifier
    from PyQt6.QtGui import QShortcut, QKeySequence, QPixmap, QIcon, QImage, QPainter, QPen, QPolygonF, QFont, QKeyEvent
    from PyQt6.QtWidgets import (QFrame, QLabel, QVBoxLayout, QHBoxLayout, QWidget, QTabWidget,
                                 QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
                                 QScrollArea, QPushButton, QApplication, QAbstractButton, QGridLayout,
                                 QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSizePolicy, QToolButton, QMessageBox, QDialog)
    from .foldertabs import FolderTabWidget
    from PyQt6.QtGui import QPalette, QColor
    from . import audio_devices, push_to_talk

    class Bridge(QObject):
        got = pyqtSignal(object)
        scan = pyqtSignal(dict)
        flipper = pyqtSignal(dict)
        comps = pyqtSignal(dict)
        radios = pyqtSignal(dict)
        gpsmode = pyqtSignal(int)
        railop = pyqtSignal(str)
        again = pyqtSignal()
        report = pyqtSignal(str)
        text = pyqtSignal(str, str)
        frame = pyqtSignal(str)
        bits = pyqtSignal()

    def card(title):
        box = QFrame()
        box.setObjectName("card")
        lay = QVBoxLayout(box)
        if title:
            head = QLabel(title.upper())
            head.setObjectName("tag")
            lay.addWidget(head, 0, Qt.AlignmentFlag.AlignLeft)
        return box, lay

    def scrolled(inner):
        """Put a tall page in a scroll area, so it never makes the whole window taller than the screen."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(inner)
        return area

    def text_label():
        lab = QLabel("")
        lab.setStyleSheet("font-size: 13pt;")
        lab.setWordWrap(True)
        return lab

    BOLT = ["....###", "...###.", "..###..", ".###...", "######.", ".######", "...###.", "..###..", ".###...", "##....."]

    class BatteryGauge(QWidget):
        """A chunky pixel battery with corners cut like the icons. While it charges a bright
        sweep runs along the lit blocks and the next block pulses."""

        U = 5                       # screen pixels per icon pixel, drawn without smoothing

        def __init__(self):
            super().__init__()
            self.setFixedSize(50 * self.U + 8, 20 * self.U + 8)
            self.percent = 0
            self.charging = False
            self.colour = QColor("#757575")
            self.phase = 0
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.step)

        def set_state(self, percent, charging, colour):
            self.percent, self.charging, self.colour = percent, charging, QColor(colour)
            if charging and not self.timer.isActive():
                self.timer.start(140)
            elif not charging and self.timer.isActive():
                self.timer.stop()
                self.phase = 0
            self.update()

        def step(self):
            self.phase += 1
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            u = self.U
            ink = self.palette().color(QPalette.ColorRole.WindowText)
            empty = self.palette().color(QPalette.ColorRole.Mid)

            def px(x, y, w=1, h=1, colour=ink):
                p.fillRect(4 + x * u, 4 + y * u, w * u, h * u, colour)

            # A 47 wide body with a two pixel wall, ten bars 3 wide and 1 apart, and two clear pixels all round them.
            px(1, 0, 45, 2)
            px(1, 18, 45, 2)
            px(0, 1, 2, 18)
            px(45, 1, 2, 18)
            px(47, 6, 2, 8)
            px(49, 7, 1, 6)
            blocks = 10
            lit = 0 if self.percent <= 0 else min(blocks, -(-int(self.percent) // 10))
            for i in range(blocks):
                colour = self.colour if i < lit else empty
                if self.charging and i < lit and (i - self.phase) % (lit + 3) == 0:
                    colour = self.colour.lighter(165)
                if self.charging and i == lit and i < blocks and (self.phase // 3) % 2 == 0:
                    colour = QColor(self.colour.red(), self.colour.green(), self.colour.blue(), 130)
                px(4 + i * 4, 4, 3, 12, colour)
            if self.charging:
                # white bolt with a one pixel near black stroke all round it: it reads on green, amber, red and empty bars
                cells = {(x, y) for y, row in enumerate(BOLT) for x, c in enumerate(row) if c == "#"}
                stroke = {(x + dx, y + dy) for x, y in cells for dx in (-1, 0, 1) for dy in (-1, 0, 1)} - cells
                for x, y in stroke:
                    px(20 + x, 5 + y, 1, 1, QColor("#0f1114"))
                for x, y in cells:
                    px(20 + x, 5 + y, 1, 1, QColor("#ffffff"))
            p.end()

    class Switch(QAbstractButton):
        """An I/O slide switch. It shows the real rail state; a click only asks for a change."""

        def __init__(self):
            super().__init__()
            self.setCheckable(True)
            from . import slideswitch
            self.setFixedSize(slideswitch.WIDTH, slideswitch.HEIGHT)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self._pos = 0.0
            self.anim = QPropertyAnimation(self, b"knob", self)
            self.anim.setDuration(120)
            self.anim.setEasingCurve(QEasingCurve.Type.Linear)

        def get_knob(self):
            return self._pos

        def set_knob(self, v):
            self._pos = v
            self.update()

        knob = pyqtProperty(float, get_knob, set_knob)

        def show_state(self, on):
            """Move to the given state without emitting clicks."""
            self.blockSignals(True)
            self.setChecked(on)
            self.blockSignals(False)
            self.anim.stop()
            if getattr(self.window(), "settings", {}).get("reduce_motion"):
                self.set_knob(1.0 if on else 0.0)
                return
            self.anim.setStartValue(self._pos)
            self.anim.setEndValue(1.0 if on else 0.0)
            self.anim.start()

        def paintEvent(self, _):
            """The shared pixel slide switch (slideswitch.py), with the knob wherever the animation has it."""
            from . import slideswitch
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            u = slideswitch.UNIT
            alpha = 110 if not self.isEnabled() else 255
            for x, y, w, h, colour in slideswitch.cells(self.isChecked(), self._pos, self.isDown(), self.isEnabled()):
                c = QColor(colour)
                c.setAlpha(alpha)
                p.fillRect(x * u, y * u, w * u, h * u, c)
            if self.isDown():
                p.setPen(QPen(QColor("#e95420"), 1))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(slideswitch.knob_x(self._pos) * u, slideswitch.KNOB_TOP * u, 12 * u - 1, 12 * u - 1)
            p.end()

    def theme_icon(kind, colour):
        """The sun or moon bitmap in `colour`, scaled by a whole number with no smoothing."""
        rows = {"sun": data.SUN, "moon": data.MOON, "terminal": data.TERMINAL,
                "fullscreen": data.FULLSCREEN}[kind]
        from . import pixelicon
        return pixelicon.bitmap_icon(rows, colour, 2)            # the same renderer IGA's row icons use

    def pixelise_titles(root):
        """Put headings, big numbers and short captions in the pixel font. Body text is left as it is."""
        for lab in root.findChildren(QLabel):
            sheet = lab.styleSheet()
            new = style.pixelise_sheet(sheet, force=style.is_caption(sheet, lab.text()))
            if new != sheet:
                lab.setStyleSheet(new)

    def tab_icon(name):
        icon = QIcon()
        for size in (32, 64):
            path = data.tab_icon_path("Terminal" if name in ("AI Console", "Local AI") else name, size)
            if path:
                icon.addFile(path)
        return icon

    def system_is_dark():
        try:
            return old_qt.system_is_dark(QApplication.instance())
        except Exception:
            return False

    skin_paths = {}

    def pixel_skin(mode):
        """The pixel corner images for this theme, written once per run. None if they cannot be made."""
        # Built images are kept per theme and colours, so a switch back to a theme does not redraw and rewrite
        # them (still rebuilt if the files have since been cleared away).
        key = (mode, style.HIGH_CONTRAST, style.spectral_on(), tuple(sorted(style.TOKENS[mode].items())))
        built = skin_paths.get(key)
        if built and all(os.path.exists(p) for p in built.values()):
            skin_paths.pop(key)
            skin_paths[key] = built
            return built
        try:
            solid = style.HIGH_CONTRAST                      # high contrast: nothing see-through
            built = skin.build(mode, style.TOKENS[mode], skin.cache_dir(),
                               alpha=255 if solid else None, variant="-hc" if solid else "")
        except Exception:
            built = None
        skin_paths.pop(key, None)
        if built:
            skin_paths[key] = built
            while len(skin_paths) > 8:
                skin_paths.pop(next(iter(skin_paths)))
        return built

    def make_palette(mode, skin_switch=False):
        app = QApplication.instance()
        if not skin_switch and not app.property("opsFusionStyle"):
            # Setting the style restyles every widget, so it is done once: nothing else changes the style.
            with style.restyling():
                app.setStyle("Fusion")
            app.setProperty("opsFusionStyle", True)
        font = QFont()
        font.setFamilies(style.families())
        font.setPointSize(style.BASE_POINT_SIZE)
        if app.font() != font:
            with style.restyling():
                app.setFont(font)
        style.apply_app_sheet(app, style.stylesheet(mode, pixel_skin(mode)))
        pal = QPalette(app.style().standardPalette())
        spectral_pal = style.spectral_palette()           # Spectral's own roles when its skin is on, else None
        if spectral_pal:
            for role, colour in spectral_pal.items():
                pal.setColor(getattr(QPalette.ColorRole, role), QColor(colour))
        elif mode == "dark":
            for role, colour in ((QPalette.ColorRole.Window, "#1e1e1e"), (QPalette.ColorRole.WindowText, "#e0e0e0"),
                                 (QPalette.ColorRole.Base, "#252525"), (QPalette.ColorRole.AlternateBase, "#2c2c2c"),
                                 (QPalette.ColorRole.Text, "#e0e0e0"), (QPalette.ColorRole.Button, "#333333"),
                                 (QPalette.ColorRole.ButtonText, "#e0e0e0"), (QPalette.ColorRole.Highlight, "#3d7ab8"),
                                 (QPalette.ColorRole.HighlightedText, "#ffffff"), (QPalette.ColorRole.ToolTipBase, "#333333"),
                                 (QPalette.ColorRole.ToolTipText, "#e0e0e0")):
                pal.setColor(role, QColor(colour))
        # The hint inside an empty box ("Filter by name or address"). Qt takes its colour from the palette, not
        # the style sheet, and the stock one could not be seen on the dark themes.
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(style.TOKENS[mode]["muted"]))
        with style.restyling():
            app.setPalette(pal)
        return pal

    class Window(QWidget):
        def __init__(self):
            super().__init__()
            self.plugin_registry = plugin_registry
            self.throttle_monitor = statusbar.ThrottledMonitor()
            self.presentation_suspended = True         # nothing is presented before the window is shown
            self._closing = False
            self.setWindowTitle("uConsole AIO")
            self.setObjectName("window")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.bridge = Bridge()
            self.settings = data.load_settings()
            self.tour_overlay = None
            self._tour_offered = False
            self.trackball_left_click = self.settings.get("trackball_left_click")
            if self.trackball_left_click is None:
                self.trackball_left_click = clicks.uconsole_trackball_present()
            self._tb_press, self._tb_replay = None, False   # trackball long-press timing (Accessibility)
            self.apply_feature(self.settings.get("accent"))
            style.set_contrast(self.settings.get("high_contrast"))
            pixel.set_contrast(self.settings.get("high_contrast"))
            style.set_font(self.settings.get("font"))
            # Spectral skin: restore the saved look before the first palette/sheet is built, so the app opens in
            # whichever skin was last chosen (the pixel skin when nothing is saved). set_spectral alone sets the
            # module state make_palette and style.stylesheet() read; style.switch() is what the live toggle calls.
            style.set_spectral(self.settings.get(style.SPECTRAL_KEY))
            pixel.set_spectral(style.SPECTRAL)
            # The startup palette builds the saved look directly, without spectral_style.apply().
            spectral_style._state.update(on=bool(style.SPECTRAL), look=style.SPECTRAL or spectral_style.DEFAULT_LOOK,
                                         saved_sheet=None, saved_palette=None, saved_font=None)
            if self.settings.get(style.SPECTRAL_KEY) == "ace_controls":
                self.settings.pop(style.SPECTRAL_KEY)
                style.save_spectral(None)
            style.set_depth_controls(self.settings.get(style.DEPTH_KEY, False))
            # The field/debug log defaults ON for the beta channel and OFF for stable, until the person chooses.
            # A choice already made (the key is present) always wins; this only fills the in-memory default and
            # is never written to disk on its own, so stable stays off and the person's own toggle persists.
            if "debug_log" not in self.settings:
                self.settings["debug_log"] = fieldlog.on_beta_channel()
            self.refresh_seconds = int(self.settings.get("refresh_s", REFRESH_MS // 1000))
            reports.install_crash_hook(lambda: bool(self.settings.get("crash_reports")))
            self.bridge.got.connect(self.show_snapshot)
            self.bridge.scan.connect(self.show_scan)
            self.bridge.flipper.connect(self.show_flipper)
            self.bridge.comps.connect(self.show_comps)
            self.bridge.radios.connect(self.show_radios)
            self.bridge.gpsmode.connect(self.got_gps_mode)
            self.bridge.railop.connect(self.rail_done)
            self.rail_busy = False
            self.auto_rails = set()        # rails the app switched on itself (not user-locked)
            self.ghost_declined = set()    # "sdr"/"gps": Ghost asked to switch the rail on and was told no
            self.res_held = {}             # resource -> consumer currently holding its engine
            self.pending_ghost_station = None
            self.radio_result = {}
            self.rail_cache = data.load_rail_power()
            self.bridge.frame.connect(self.show_frame)
            self.bridge.bits.connect(self.show_bits)
            self.live_stream = flipper_panel.LiveStream()
            self.latest_bits = None
            self.bits_queued = False
            self.flip_probed = 0.0
            self.busy = self.scanning = self.frame_busy = False
            self.follow_up = FollowUp()
            self.bridge.again.connect(self.refresh_marked)
            self.live = False
            self.activity = drawer.ActivityLog()
            self.activity.add("app started")
            self.notifier = notify.build(self, self.settings)
            from . import device_check
            self.device_offers = device_check.build_offers(self)
            from . import welcome                             # the kit page after a first install, the card after an update
            self.welcome = welcome.build(self)
            self.fieldlog = fieldlog.attach(self)             # writes only while Settings > Debug logging is on
            self.warn_watch, self.gps_watch, self.prev_rails = notify.WarningWatcher(), notify.GpsWatcher(), None
            self.ethernet_watch = notify.EthernetWatcher()
            self.batt_guard = None                           # the battery guard, made on the first reading
            self.mesh_hub = mesh_hub.build_hub(self)
            self.bssid_registry = registry.Registry()
            self.bssid_registry.load()
            self.message = ""
            self.snap = {}
            self.last_good_snapshot = None
            self.runtime = runtime.Estimator.from_file()     # time left on the battery, fed each snapshot
            scratch.sweep()
            self.tmpdir = tempfile.mkdtemp(prefix=scratch.prefix("ops-flipper-"))
            root = QVBoxLayout(self)
            root.setContentsMargins(8, 6, 8, 0)
            root.setSpacing(4)
            self.tabs = FolderTabWidget()
            self.tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.tabs.setIconSize(QSize(24, 24))
            self.tabs.setUsesScrollButtons(True)
            self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
            self.tabs.tabBar().setExpanding(False)
            self.tabs.setMovable(True)          # #158: drag the top tabs to reorder; the order is remembered
            self.tabs.tabBar().tabMoved.connect(lambda *_: self.tab_dragged())
            self.tabs.tabBar().enable_reorder(True)   # #158: also reorder the top tabs by right-dragging
            from . import alert_watch_view                      # alerts from any decoder, off by default (#538)
            self.alert_watch = alert_watch_view.AlertWatch(self)
            root.addWidget(self.alert_watch.build_strip())
            root.addWidget(self.tabs, 1)
            self.tabs.currentChanged.connect(self.alert_watch.tab_changed)   # first: it frees the receiver

            self.dash = dashboard.normalize(data.load_settings().get("dashboard"))
            self.flipper_found = False
            self.wifi = self.build_wifi()
            self.flip = self.build_flipper()
            self.help = self.build_help()
            self.ant_text = {}
            self.home = home_panel.build_panel(self)
            self.pages = {"Home": self.home, "Network": net_panel.build_panel(self), "Wi-Fi": self.wifi, "Flipper": self.flip,
                          "Help": self.help}
            from . import (ai_console, apps, ghost, iga, library_panel, local_chat, media, power_tools, terminal,
                           together_panel, wiki, wifi_active)
            self.pages[power_tools.TAB] = power_tools.build_panel(self, Switch)
            self.optional_tabs = (
                ("wiki_on", wiki.enabled, "Wiki", wiki.build),
                ("ghost_on", ghost.wanted, ghost.TAB, ghost.build),
                ("iga_on", iga.wanted, iga.TAB, iga.build),
                ("media_on", media.wanted, media.TAB, media.build),
                ("terminal_on", terminal.wanted, terminal.TAB, terminal.build),
                ("local_chat_on", local_chat.wanted, local_chat.TAB, local_chat.build),
                ("ai_console_on", ai_console.wanted, ai_console.TAB, ai_console.build),
                ("together_on", together_panel.wanted, together_panel.TAB, together_panel.build),
                ("wifi_active_on", wifi_active.wanted, wifi_active.TAB, wifi_active.build),
                ("library_tab", lambda: library_panel.wanted(self.settings), library_panel.TAB, library_panel.build),
            )
            from . import comms_plan_page, mapview, shortcuts_panel
            self.page_factories = {"Shortcuts": shortcuts_panel.build_panel,
                                   "Apps": apps.build, mapview.TAB: mapview.build,
                                   comms_plan_page.TAB: comms_plan_page.build,
                                   **{tab: build for _, _, tab, build in self.optional_tabs}}
            self.page_hosts = {}
            self._needs_recolour = set()
            self._switching_skin = False
            self._skin_overlay = QLabel("Switching skin...", self)
            self._skin_overlay.setObjectName("skinSwitchOverlay")
            self._skin_overlay.setStyleSheet("background: #222; color: white; border: 1px solid #aaa; padding: 12px;")
            self._skin_overlay.hide()
            self.lazy_pages_ready = False
            self.read_optional_tabs()
            self.tabs.currentChanged.connect(self.open_selected_page)
            from . import bt_panel
            self.bt_available = bt_panel.adapter_available
            self.pages["Bluetooth"] = bt_panel.build_page(self)
            from . import everything
            self.pages["Everything"] = everything.build_page(self)   # drives the two pages above; owns no radio
            for name, _ in data.ANTENNA_RAILS:
                if name not in ("SDR", "GPS", "LoRa"):
                    self.pages[name] = self.build_antenna(name)
            self.gps_widget, self.gps_on, self.gps_off = gps_panel.build_panel(self, Switch)
            self.pages["GPS"] = self.gps_widget
            self.gps = None                 # the one shared GPS engine, mirrored from the GPS panel for the Satellites tab
            lora_widget, self.lora_on, self.lora_off = lora_panel.build_panel(self, Switch)
            self.pages["LoRa"] = lora_widget
            panel, self.sdr_on, self.sdr_off = sdr_panel.build_panel(self, Switch)
            self.pages["SDR"] = panel
            self.sdr_apply_settings = getattr(panel, "apply_settings", lambda: None)
            from . import radio_tuner                              # the retro FM tuner shares the one SDR engine (win.sdr)
            radio_widget, self.radio_on, self.radio_off = radio_tuner.build_panel(self, Switch)
            self.pages["Radio"] = radio_widget
            self._radio_active = False
            from . import decoders_panel                        # the Decoders area: a thin index over the ops_agent backends
            self.dec_widget, self.dec_on, self.dec_off = decoders_panel.build_panel(self, Switch)
            self.pages[decoders_panel.TAB] = self.dec_widget
            self._dec_active = False
            from . import transmit_panel                        # the Transmit area: the gated builders, every send via txguard
            self.tx_widget, self.transmit_on, self.transmit_off = transmit_panel.build_panel(self, Switch)
            self.pages[transmit_panel.TAB] = self.tx_widget
            self._transmit_active = False
            from . import satpass_panel                         # satellite passes; shares the one SDR engine, reads the GPS fix
            satpass_widget, self.satpass_on, self.satpass_off = satpass_panel.build_panel(self, Switch)
            self.pages["Satellites"] = satpass_widget
            self.pages["Occupancy"] = self.build_occupancy()     # long-term spectrum occupancy (#489), opt in
            self._satpass_active = False
            from . import credits_panel
            credits_widget, self.credits_on, self.credits_off = credits_panel.build_panel(self, Switch)
            self.pages["Credits"] = credits_widget
            self._credits_active = False
            from . import favourites_panel                      # saved frequencies, channels and places
            fav_widget, self.favourites_on, self.favourites_off = favourites_panel.build_panel(self, Switch)
            self.pages[favourites_panel.TAB] = fav_widget
            self._favourites_active = False
            from . import files_panel                           # saved files and quick notes
            files_widget, self.files_on, self.files_off = files_panel.build_panel(self, Switch)
            self.pages[files_panel.TAB] = files_widget
            self._files_active = False
            from . import windows_panel                         # open windows; looks only while it is showing
            self.pages[windows_panel.TAB] = windows_panel.WindowsPanel(self)
            from . import webaccess_panel                       # the status page a paired phone can reach
            webaccess_widget, self.webaccess_on, self.webaccess_off = webaccess_panel.build_panel(self, Switch)
            self.pages["Web access"] = webaccess_widget
            self._webaccess_active = False
            from . import tool_index_page                       # the searchable index of every tool, a page of the Tools tab
            toolindex_widget, self.toolindex_on, self.toolindex_off = tool_index_page.build_panel(self, Switch)
            self.pages["Tool index"] = toolindex_widget
            self._toolindex_active = False
            self.marauder_shown = False
            marauder_widget, self.marauder_on, self.marauder_off = marauder_panel.build_panel(self)
            self.marauder_busy = lambda: marauder_widget.proc is not None
            self.pages["Marauder"] = marauder_widget
            self.flip_shown = False
            self.flip_status = {}
            settings_page, self.settings_refresh = settings_ui.build_settings(self, self.bridge)
            self.pages["Settings"] = settings_page
            self.pages["Tools"] = self.tools_page         # built with Settings, from the same widget factories
            from . import sectools_panel
            sectools_panel.sync(self, self.tools_page)
            from . import tools_panel
            tools_panel.sync_index(self, self.tools_page)
            self.tools_page.currentChanged.connect(lambda _=0: self.toolindex_sync())
            for page in self.pages.values():      # pages are not attached to the window yet, so go page by page
                panel_widgets.dress_cards(page)
                pixelise_titles(page)
                style.crisp_fonts(page)
            pixelise_titles(self)
            self.rebuild_tabs()
            style.crisp_fonts(self)
            self.build_theme_button()
            self.start_gamepad()
            self.drawer = drawer.build_drawer(self)
            self.gps_busy = False
            self.gps_timer = QTimer(self)
            self.gps_timer.timeout.connect(self.watch_gps)
            self.gps_timer.start(10000)
            self.tabs.currentChanged.connect(lambda _=0: self.current_name() == "Settings" and self.settings_refresh())
            self.tabs.currentChanged.connect(lambda _=0: self.sdr_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.radio_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.decoders_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.transmit_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.satpass_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.credits_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.favourites_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.files_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.webaccess_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.toolindex_sync())
            self.tabs.currentChanged.connect(lambda _=0: self.tiles_sync())

            bar = QFrame()
            bar.setObjectName("statusbar")
            bl = QHBoxLayout(bar)
            bl.setContentsMargins(6, 0, 6, 0)
            bar.setFixedHeight(24)
            self.foot = QLabel("")
            self.foot.setObjectName("statusFoot")
            self.stats_label = QLabel("")
            self.stats_label.setTextFormat(Qt.TextFormat.RichText)
            self.stats_label.setObjectName("statusStats")
            self.stats_label.linkActivated.connect(
                lambda link: self.goto_settings("General") if link == statusbar.SETTINGS_LINK else None)
            self.stats_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            # Neither label may force the window wider than the screen: they share the bar and clip if they must.
            for lab in (self.foot, self.stats_label):
                lab.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            bl.addWidget(self.foot, 1)
            self.radio_activity = statusbar.radio_ticker(bar)
            bl.addWidget(self.radio_activity, 1)
            self.snapshot_button = QToolButton()
            self.snapshot_button.setObjectName("statusSnapshot")
            self.snapshot_button.setAutoRaise(True)
            self.snapshot_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.snapshot_button.setAccessibleName("Board status")
            self.snapshot_button.setText("Board waiting")
            self.snapshot_button.setToolTip("Board status · Waiting for first refresh")
            self.snapshot_button.setAccessibleDescription(self.snapshot_button.toolTip())
            self.snapshot_button.clicked.connect(self.show_snapshot_details)
            bl.addWidget(self.snapshot_button)
            bl.addWidget(self.stats_label, 3)
            root.addWidget(bar)
            self.status_frame = bar
            self.access_badge = webaccess_panel.AccessBadge(webaccess_widget)
            root.addWidget(self.access_badge)  # remains visible even with the normal status bar hidden
            self.cpu_sample, self.throttled = None, None
            self._steamlink_checked_at = None
            self.stat_timer = QTimer(self)
            self.stat_timer.timeout.connect(self.update_stats)
            self.stat_timer.timeout.connect(self.check_steamlink)
            self.stat_timer.start(2000)
            self.update_stats()
            self.update_footer()
            self.tabs.currentChanged.connect(self.update_footer)
            self.tabs.currentChanged.connect(lambda _: self.refresh_tour_geometry())
            QApplication.instance().focusChanged.connect(self.update_footer)
            from .nowplaying import NowPlayingDrawer
            self.nowplaying = NowPlayingDrawer(self)
            self.mini_timer = QTimer(self)
            self.mini_timer.timeout.connect(self.sync_mini_player)
            self.mini_timer.setInterval(500)
            self.tabs.currentChanged.connect(self.sync_mini_player)
            self.sync_mini_player()

            for a in data.ACTIONS:                      # one catalogue, so keys and Help cannot drift (data.ACTIONS)
                self.bind_action(a)
            self.tabs.currentChanged.connect(lambda _=0: self.iga_tab_left())
            self.tabs.currentChanged.connect(lambda _=0: self.iga_arrived())

            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.watch_rails_mark()
            self.timer.start(self.refresh_seconds * 1000)
            self.live_timer = QTimer(self)
            self.live_timer.timeout.connect(self.grab_frame)
            self.open_start_screen()
            self.lazy_pages_ready = True
            self.open_selected_page()
            if self.settings.get(START_SCREEN_KEY) in data.MERGED_TABS:
                self.open_tab(self.settings[START_SCREEN_KEY])  # the start screen is a part of the tab just opened
            self.sync_edge_glow()
            self.sync_squelch()
            self.refresh()

        # ---- tab construction

        def build_occupancy(self):
            """The Occupancy tab. It reads the shared GPS engine (win.gps) at each pass, as it comes and goes."""
            from . import occupancy_view
            return occupancy_view.OccupancyPanel(gps=lambda: getattr(self, "gps", None),
                                                 power=lambda: self.offer_rail("Occupancy", "SDR"))

        def build_antenna(self, name):
            page = QWidget()
            root = QVBoxLayout(page)
            box, lay = card(name)
            label = text_label()
            lay.addWidget(label)
            root.addWidget(box)
            root.addStretch(1)
            self.ant_text[name] = label
            return page

        def build_theme_button(self):
            class CornerKeys(QWidget):
                def showEvent(corner, event):
                    super().showEvent(event)
                    # The depth skin registers its circular keys on Show.
                    corner.layout().setSpacing(6 if style.DEPTH_CONTROLS else 12)

            corner = CornerKeys()
            row = QHBoxLayout(corner)
            row.setContentsMargins(2, 0, 0, 0)
            row.setSpacing(12)
            self.term_btn = QPushButton("")
            self.term_btn.setObjectName("iconbtn")
            self.term_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.term_btn.setIconSize(QSize(32, 32))
            self.term_btn.setFixedSize(42, 44)
            self.term_btn.clicked.connect(self.toggle_drawer)
            self.full_btn = QPushButton("")
            self.full_btn.setObjectName("iconbtn")
            self.full_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.full_btn.setIconSize(QSize(32, 32))
            self.full_btn.setFixedSize(42, 44)
            self.full_btn.clicked.connect(self.toggle_fullscreen)
            self.theme_btn = QPushButton("")
            self.theme_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.theme_btn.setIconSize(QSize(32, 32))
            self.theme_btn.setFixedSize(42, 44)
            self.theme_btn.setObjectName("iconbtn")
            self.theme_btn.clicked.connect(self.toggle_theme)
            guide = QPushButton("?")
            guide.setAccessibleName("Help for the current tab")
            guide.setToolTip("Purpose, shortcuts and tours for the current section")
            guide.clicked.connect(self.show_tab_guidance)
            guide.setFixedSize(36, 44)
            row.addWidget(guide)
            row.addWidget(self.term_btn)
            row.addWidget(self.full_btn)
            row.addWidget(self.theme_btn)
            self.tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
            self.saved_theme = data.load_settings().get("theme")
            try:
                old_qt.when_system_theme_changes(QApplication.instance(), self.set_theme)
            except Exception:
                pass
            self.set_theme()

        def apply_page_palette(self, root, palette):
            # Widgets with their own sheets need the palette and theme-specific helper text explicitly.
            root.setPalette(palette)
            for child in root.findChildren(QWidget):
                child.setPalette(palette)
                sheet = child.styleSheet()
                if sheet:
                    themed = style.muted_sheet(sheet, self.theme)
                    if themed != sheet:
                        child.setStyleSheet(themed)

        @staticmethod
        def skin_for_theme(mode):
            """The pixel corner images for `mode` under the colours now in force (built once, then kept)."""
            return pixel_skin(mode)

        def theme_signature(self):
            """Everything a call to set_theme turns into colours, fonts and sheets. The same signature twice
            means the second call would change nothing."""
            mode = "dark" if self.theme == "dark" else "light"
            return (self.theme, style.SPECTRAL, style.DEPTH_CONTROLS, style.HIGH_CONTRAST, style.FONT_OVERRIDE,
                    tuple(sorted(style.TOKENS[mode].items())), len(self.pages))

        def theme_unchanged(self, signature):
            """True when the last set_theme applied this signature and the app still has the sheet it put on
            (another window, or a test, may have changed the one app-wide sheet since)."""
            applied = getattr(self, "_theme_applied", None)
            return applied is not None and applied[0] == signature and \
                QApplication.instance().styleSheet() == applied[1]

        def recolour_theme_pages(self):
            """The pages that carry their own colours, after a light/dark change. Only the showing one is
            recoloured now; the others when next selected (open_selected_page), which is the same work."""
            current = self.current_name() if getattr(self, "names", None) else ""
            for name in ("Wiki", "IGA", "Decoders", "Transmit", "AI Console"):
                if name == "IGA" and not getattr(self, "iga_on", False):
                    continue
                page = self.pages.get(name)
                if page is None or not hasattr(page, "recolour"):
                    continue
                if name == current or not getattr(self, "lazy_pages_ready", False) or page.isVisible():
                    page.recolour()
                else:
                    self._needs_recolour.add(name)

        def set_theme(self, skin_switch=False):
            self.theme = data.resolve_theme(self.saved_theme, system_is_dark())
            signature = self.theme_signature()
            if self.theme_unchanged(signature):
                return                                  # nothing would change: skip the whole restyle
            restyling, self._restyling = getattr(self, "_restyling", False), True
            try:
                pal = make_palette(self.theme, skin_switch)
                self.apply_page_palette(self, pal)
                for page in self.pages.values():
                    if not self.isAncestorOf(page):
                        self.apply_page_palette(page, pal)
            finally:
                self._restyling = restyling
            if not skin_switch:
                # These pages carry their own colours, including when the light/dark theme changes.
                self.recolour_theme_pages()
            self._theme_applied = (signature, QApplication.instance().styleSheet())
            glow = getattr(self, "edge_overlay", None)
            if glow is not None and self.settings.get("edge_glow_theme", True):
                glow.update()
            tabs = getattr(self, "tabs", None)
            corner = tabs.cornerWidget(Qt.Corner.TopRightCorner) if tabs is not None else None
            if corner is not None:
                corner.layout().setSpacing(6 if style.DEPTH_CONTROLS else 12)
            can = handoff.has_display() and handoff.terminal_argv(handoff.install_dir()) is not None
            self.term_btn.setVisible(True)
            self.term_btn.setIcon(theme_icon("terminal", pal.color(QPalette.ColorRole.ButtonText)))
            self.term_btn.setToolTip("Activity drawer (x): what the app has been doing, without leaving the app")
            self.full_btn.setIcon(theme_icon("fullscreen", pal.color(QPalette.ColorRole.ButtonText)))
            self.full_btn.setToolTip("Full screen on or off (f or F11)")
            going = "light" if self.theme == "dark" else "dark"
            self.theme_btn.setIcon(theme_icon("sun" if going == "light" else "moon",
                                              pal.color(QPalette.ColorRole.ButtonText)))
            self.theme_btn.setToolTip(f"Switch to {going} mode (t)")
            self.theme_btn.setAccessibleName(f"Switch to {going} mode")
            if self.tour_overlay is not None:
                QTimer.singleShot(0, self.refresh_tour_geometry)

        def console_available(self):
            return not getattr(self, "_handoff_pending", False) and bool(
                handoff.has_display() and handoff.terminal_argv(handoff.install_dir()))

        def open_terminal(self):
            """Keep this window until a console owns the released radios and confirms its UI is ready."""
            if getattr(self, "_handoff_pending", False):
                return
            if not (handoff.has_display() and handoff.terminal_argv(handoff.install_dir())):
                self.say("No terminal is available for the ops console.", 10)
                return
            try:
                self._handoff = handoff.SourceTransfer(
                    "console", lambda env: handoff.terminal_argv(handoff.install_dir(), handoff_env=env),
                    self.release_for_handoff).start()
            except Exception as exc:
                self.say(f"Could not start console handoff: {exc}", 15)
                return
            self._handoff_pending = True
            self.setEnabled(False)
            self.say("Opening the console; waiting for it to take over...", 25)
            self._handoff_timer = QTimer(self)
            self._handoff_timer.timeout.connect(self.poll_handoff)
            self._handoff_timer.start(100)

        def release_for_handoff(self):
            # Reuse the existing release paths. No rail or service command is run here.
            self.gps_off()
            self.lora_off()
            self.mesh_hub.stop()
            self.res_held = {}
            self.pending_ghost_station = None
            self.sdr_off()
            self.alert_watch.release("The receiver was freed for another app.")
            return lambda: self.busy or self.gps_busy

        def poll_handoff(self):
            state = self._handoff.poll()
            if state not in ("done", "failed"):
                return
            self._handoff_timer.stop()
            if state == "done":
                self.close()
                return
            self._handoff_pending = False
            self.setEnabled(True)
            self.say("Handoff failed: " + self._handoff.error, 20)
            if self._handoff.recovered:
                self.sdr_sync()
                self.mesh_hub.sync()
                self.refresh()

        def toggle_theme(self):
            self.set_theme_choice("light" if self.theme == "dark" else "dark")

        def build_wifi(self):
            self.wifi_panel = wifi_panel.build_panel(self, Switch)
            return self.wifi_panel

        def build_flipper(self):
            self.flip_panel = flipper_panel.build_panel(self, Switch)
            self.flip_img = self.flip_panel.img
            self.flip_text = self.flip_panel.text
            return scrolled(self.flip_panel)

        def build_help(self):
            page, self.help_refresh = helpview.build(self, card)
            self.pad_label = QLabel("")                       # the gamepad status, read by the Help companions rows
            self.pad_label.hide()
            return page

        def sync_squelch(self):
            if self.settings.get("squelch_on") or getattr(self, "squelch", None) is not None or \
                    getattr(self, "squelch_face", None) is not None:
                from . import squelch_view
                squelch_view.corner(self)

        def squelch_open(self):
            """The full Squelch view while it has the screen, else None."""
            view = getattr(self, "squelch", None)
            return view if view is not None and view.isVisible() else None

        def dictate(self):
            if self.squelch_open() is not None:
                self.squelch.talk()
                return
            from . import dictate_panel
            dictate_panel.toggle(self)

        def show_tab_guidance(self):
            from .tour_keys import guidance_choice
            name = self.current_name()
            if name in helpview.TAB_PURPOSE:
                section = guidance_choice(self, name, self.tabs.currentIndex())
                if section is not None:
                    self.start_guided_tour(section)

        def rebuild_tabs(self):
            """Home, Wi-Fi, a tab per powered antenna, Flipper (only if detected), Help.

            Only the tabs that appeared or went away are touched, with repainting held off, so
            switching a rail on or off does not make the whole bar flash."""
            from . import mapview
            names = data.tab_names(self.display_snapshot(), self.flip_shown, self.marauder_shown,
                                  self.settings.get("home_tab") is not False, data.has_ethernet() or data.has_modem(),
                                  self.bt_available(), everything=True, tools=True,
                                  shortcuts=self.settings.get("shortcuts_tab") is not False,
                                  wiki=getattr(self, "wiki_on", False), library=getattr(self, "library_tab", False),
                                  ghost=getattr(self, "ghost_on", False),
                                  iga=getattr(self, "iga_on", False),
                                  media=getattr(self, "media_on", False),
                                  terminal=getattr(self, "terminal_on", False),
                                  together=getattr(self, "together_on", False),
                                  wifi_active=getattr(self, "wifi_active_on", False),
                                  radio=bool(self.settings.get("radio_tab")),
                                  decoders=bool(self.settings.get("decoders_tab")),
                                  transmit=bool(self.settings.get("transmit_tab")),
                                  power=self.settings.get("power_tab") is not False,
                                  map_tab=mapview.wanted(self.settings),
                                  apps=bool(self.settings.get("apps_tab") or self.settings.get("games_tab")),
                                  satellites=bool(self.flag("satpass_on")),
                                  favourites=bool(self.flag("favourites_on")),
                                  files=bool(self.flag("files_notes_on")),
                                  webaccess=bool(self.flag("webaccess_enabled")),
                                  occupancy=bool(self.flag("occupancy_on")),
                                  comms_plan=bool(self.flag("comms_plan_on")),
                                  open_windows=bool(self.flag("open_windows_on")))
            if getattr(self, "ai_console_on", False) and "AI Console" not in names:
                anchor = "Terminal" if "Terminal" in names else "Media"
                names = list(names)
                names.insert(names.index(anchor) + 1 if anchor in names else names.index("Settings"), "AI Console")
            if getattr(self, "local_chat_on", False) and "Local AI" not in names:
                names = list(names)
                anchor = "AI Console" if "AI Console" in names else "Terminal"
                names.insert(names.index(anchor) + 1 if anchor in names else names.index("Settings"), "Local AI")
            names = data.apply_order(names, self.settings.get("tab_order"))   # #158: the remembered order
            mode, saved = kit_modes.current_layout()
            names = kit_modes.layout(names, mode, saved)
            if getattr(self, "kit_layout", None) != (mode, saved):
                self.kit_layout = (mode, saved)
                self.kit_mode = mode
                self.tabs.setMovable(mode == kit_modes.OFF)
                self.tabs.tabBar().enable_reorder(mode == kit_modes.OFF)
                self.refresh_kit_modes(self.kit_layout)
            if getattr(self, "names", None) == names:
                self.refresh_help()
                return
            current = self.current_name() if self.tabs.count() else names[0]    # first run: the first tab, Home
            self.tabs.setUpdatesEnabled(False)
            self.tabs.blockSignals(True)
            try:
                for i in range(self.tabs.count() - 1, -1, -1):
                    if self.tabs.tabText(i) not in names:
                        self.tabs.removeTab(i)
                for pos, name in enumerate(names):
                    if pos < self.tabs.count() and self.tabs.tabText(pos) == name:
                        continue
                    old = next((i for i in range(pos + 1, self.tabs.count()) if self.tabs.tabText(i) == name), None)
                    if old is None:
                        self.tabs.insertTab(pos, self.tab_widget(name), tab_icon(name), name)
                    else:
                        self.tabs.tabBar().moveTab(old, pos)
                self.names = names
                self.tabs.setCurrentIndex(names.index(current) if current in names else 0)
            finally:
                self.tabs.blockSignals(False)
                self.tabs.setUpdatesEnabled(True)
            self.open_selected_page()
            self.refresh_help()
            # A rebuild can drop the selected optional tab without a currentChanged signal (signals are
            # blocked above), so drive every panel's lifecycle synchroniser, not only the SDR one, to stop
            # a removed tab's timer/audio/download. Each sync is transition-only, so moving between unrelated
            # tabs never tears down the shared SDR.
            self.sdr_sync()
            self.radio_sync()
            self.decoders_sync()
            self.transmit_sync()
            self.satpass_sync()
            self.credits_sync()
            self.favourites_sync()
            self.files_sync()
            self.webaccess_sync()
            self.toolindex_sync()
            self.tiles_sync()
            self.resume_pending_tab()
            if self.tour_overlay is not None:
                QTimer.singleShot(0, self.refresh_tour_geometry)

        def open_tab(self, name, then=None):
            """Go to a tab by name, for links from other pages (Shortcuts, the Tool index, Favourites). A tab
            hidden only because its rail is off is offered through the usual rail question (rail_links). A tab
            that is now part of another one (data.MERGED_TABS) opens that one, at its part."""
            from . import rail_links
            tab = data.MERGED_TABS.get(name, name)
            if tab != name and not rail_links.section_here(self, name):
                return False

            def arrive():
                self.show_section(tab, name)
                if then is not None:
                    then()
            return rail_links.open_tab(self, tab, arrive, later=QTimer.singleShot,
                                       note=lambda rail: data.rail_warning(rail, True, self.snap))

        def show_section(self, tab, name):
            """Bring forward the part of `tab` that `name` opens. The Map's own name goes back to the map."""
            page = self.pages.get(tab)
            if tab == "Map" and page is not None:
                page.show_offline(name != tab)
            elif name == "Tool index":
                page.setCurrentWidget(self.pages[name])
                self.pages[name].search.setFocus()

        def resume_pending_tab(self):
            from . import rail_links
            return rail_links.resume_pending_tab(self, later=QTimer.singleShot)

        def offer_rail(self, consumer, rail, required=True):
            """Ask for a rail from an action that needs it (an Occupancy recording, a decoder Start): '' to carry
            on, otherwise the words to show in place of starting. Never switched without a yes. A unit marked
            affected by the USB brown-out has that caution in the same question, as a hand toggle would."""
            from . import rail_links
            note = data.rail_warning(rail, True, self.snap) if rail == "USB" else ""
            return rail_links.offer_rail(self, consumer, rail, required, note=note)

        def tab_widget(self, name):
            if name not in self.page_factories:
                return self.pages[name]
            if name not in self.page_hosts:
                host = QWidget()
                layout = QVBoxLayout(host)
                layout.setContentsMargins(0, 0, 0, 0)
                self.page_hosts[name] = host
            return self.page_hosts[name]

        def open_selected_page(self, _index=None):
            if not self.lazy_pages_ready:
                return
            name = self.current_name()
            if name in self._needs_recolour:
                self.recolour_page(name)
            if name == "Shortcuts" and name in self.pages:
                self.pages[name].refresh()
            if name not in self.page_factories or name in self.pages:
                return
            host = self.page_hosts[name]
            layout = host.layout()
            while layout.count():
                item = layout.takeAt(0)
                if item.widget() is not None:
                    item.widget().hide()
                    item.widget().deleteLater()
            try:
                page = self.page_factories[name](self)
            except Exception:
                import traceback
                traceback.print_exc()
                layout.addWidget(QLabel(f"{name} could not open."))
                retry = QPushButton("Retry")
                retry.clicked.connect(self.open_selected_page)
                layout.addWidget(retry)
                layout.addStretch(1)
                return
            pixelise_titles(page)
            style.crisp_fonts(page)
            self.apply_page_palette(page, self.palette())
            self.pages[name] = page
            # Let tall action stacks scroll on short screens instead of allowing
            # Qt to overlap minimum-height buttons. Keep the page's own API.
            from .ace_controls import layouts
            tall = any(isinstance(row, QVBoxLayout) and sum(
                isinstance(row.itemAt(i).widget(), QPushButton) for i in range(row.count())
            ) >= 5 for row in layouts(page.layout()))
            layout.addWidget(scrolled(page) if tall and not isinstance(page, QScrollArea) else page)
            page.show()
            if name == "Apps":
                signals = getattr(getattr(page, "store", None), "signals", None)
                package_done = getattr(self, "apps_package_done", None)
                if signals is not None and package_done is not None:
                    signals.result.connect(package_done)

        def apps_package_done(self, tag, _result, _error):
            if tag in ("install", "remove"):
                decoder = getattr(self, "dec_widget", None)
                if hasattr(decoder, "rescan"):
                    decoder.rescan()

        def read_optional_tabs(self):
            for flag, want, _, _ in self.optional_tabs:
                setattr(self, flag, bool(want()))

        def sync_optional_tabs(self):
            """Re-read feature switches and reconcile the tab strip without building unopened pages."""
            self.read_optional_tabs()
            for flag, tab in (("ai_console_on", "AI Console"), ("local_chat_on", "Local AI"),
                              ("together_on", "Together")):
                if getattr(self, flag, False):
                    continue
                page = getattr(self, "pages", {}).get(tab)
                if callable(getattr(page, "stop", None)):
                    page.stop()
            self.rebuild_tabs()
            self.sync_mini_player()

        def disable_ghost(self):
            """Turn the whole Ghost hunt feature off from inside the Ghost tab, without going to Settings.
            Confirm first (it removes the tab), then disable it the way the Features page does - remove this
            user's switch file - and reconcile the tab row, so the Ghost tab disappears and the app lands on
            Home. It re-enables cleanly from Settings > Features afterwards."""
            from . import ghost
            if not self.ask("Turn Ghost hunt off?\n\nYou can switch it back on in Settings > Features."):
                return
            ghost.disable()
            self.sync_optional_tabs()
            if "Home" in getattr(self, "names", []):
                self.goto(self.names.index("Home"))

        def optional_switches(self):
            """{feature key: switch present} for the features whose tab the app gates on its own switch file,
            so the Features list can be reconciled to what the tab actually follows (features.reconcile)."""
            from . import wiki, ghost, iga, media, terminal, together_panel, wifi_active
            return {"wiki": bool(wiki.enabled()), "ghost": bool(ghost.wanted()),
                    "browser": bool(iga.wanted()), "media": bool(media.wanted()),
                    "terminal": bool(terminal.wanted()), "together": bool(together_panel.wanted()),
                    "wifi-active": bool(wifi_active.wanted())}

        def tab_dragged(self):
            """#158: the person has just dragged a tab to a new place. Take the row's order as it now reads,
            remember it with the settings, and keep self.names in step so the number keys and current_name()
            still line up with what is on the screen."""
            if self.tabs.signalsBlocked():
                return  # rebuilding the bar is not a user drag
            order = [self.tabs.tabText(i) for i in range(self.tabs.count())]
            if order == getattr(self, "names", None):
                return
            self.names = order
            if getattr(self, "kit_mode", "off") != "off":
                # Keep the usual order intact. The selected layout is edited in Settings.
                QTimer.singleShot(0, self.rebuild_tabs)
                return
            values = data.load_settings()
            remembered = data.remember_order(order, values.get("tab_order"))
            self.settings["tab_order"] = remembered
            if data.save_settings(dict(values, tab_order=remembered)) is False:
                self.say("Could not confirm the tab order was saved. The new order is active for this session.", 10)
            self.refresh_help()

        def ghost_hardware_needs(self):
            """The radios the Ghost tab's active tools need KEPT running - but only while the Ghost tab is
            the one showing (leaving it stops the recording and gives the dongle back). A rail that is
            CURRENTLY ON is kept alive. Ghost never switches a radio on by itself, so a rail that is off is
            only offered: sdr_sync asks its usual rail question once, and a tool whose rail stays off shows
            its own calm prompt. Empty otherwise."""
            if not getattr(self, "ghost_on", False):
                return set()
            from . import ghost, ghost_tools
            if self.current_name() != ghost.TAB:
                return set()
            page = (self.pages or {}).get(ghost.TAB)
            try:
                active = (page.ghost_state() or {}).get("active") or ()
            except Exception:
                return set()
            rails = self.radio_rails()                          # same read as sdr_sync: keys "SDR"/"GPS"
            rail_on = {"sdr": rails.get("SDR") == "on", "gps": rails.get("GPS") == "on"}
            # A rail that is off is offered once, through the usual rail question in sdr_sync. A refusal is
            # remembered until the rail comes on or the tools change, so the question is not repeated.
            known = {r: on for r, on in rail_on.items() if {"sdr": "SDR", "gps": "GPS"}.get(r) in rails}
            self.ghost_declined &= {r for r, on in known.items() if not on}
            return (ghost_tools.needs_running(active, rail_on)
                    | ghost_tools.offered_needs(active, known, self.ghost_declined))

        def radio_rails(self):
            """The rails as the radio pages see them: an extra USB receiver does not need the SDR rail."""
            from ops_agent import dongles
            return dongles.rails_for_radio((self.snap or {}).get("rails"))

        def ghost_station_context(self):
            """Current receiver state, rechecked after any confirmation's nested event loop."""
            page = self.pages.get("Ghost hunt")
            panel = self.pages["SDR"]
            rail = self.radio_rails().get("SDR")
            return (rail, self.res_held.get("sdr"), panel.sdr, panel.bias_busy, panel.tuning_activity(),
                    bool(page and page.ghost_sweeping()))

        def tune_ghost_station(self, mhz):
            """Handle a deliberate station selection. Never retune before an accepted handoff."""
            from . import ghost_tools, resources
            if (type(mhz) not in (int, float) or not ghost_tools.FM_LOW <= mhz <= ghost_tools.FM_HIGH
                    or self.current_name() != "Ghost hunt" or getattr(self, "_handoff_pending", False)
                    or self.pending_ghost_station is not None):
                return False
            before = self.ghost_station_context()
            rail, holder, _engine, bias_busy, activity, sweeping = before
            if rail not in ("on", "off") or bias_busy or (rail == "off" and self.rail_busy):
                self.say("SDR power or receiver state is unavailable. Try again when it is ready.")
                return False
            if sweeping:
                holder = "Ghost sweep"
            elif holder in (None, "SDR") and any(activity):
                holder = "SDR activity"
            plan = resources.plan("SDR", {"sdr"}, {"sdr": holder} if holder else {}, set(),
                                  {"SDR": rail == "on"}, set(), exclusive={"sdr"})
            for prompt in plan.prompts:
                if not self.ask(prompt["text"]):
                    return False
                if (self.current_name() != "Ghost hunt" or getattr(self, "_handoff_pending", False)
                        or self.ghost_station_context() != before or (rail == "off" and self.rail_busy)):
                    self.say("SDR state changed during confirmation. Select the station again.")
                    return False
            if rail == "off":
                request = (mhz,)
                self.pending_ghost_station = request
                self.arbitrate_rail("SDR", True)

                def expire():
                    if self.pending_ghost_station is request:
                        self.pending_ghost_station = None
                        self.say("SDR power did not become ready. Select the station again.")
                QTimer.singleShot(45000, expire)
                return True
            if "SDR" not in self.names:
                self.say("The SDR tab is unavailable. Try again after it appears.")
                return False
            page = self.pages["Ghost hunt"]
            page.ghost_release_sweep()             # restore its audio and stop its timer before queuing the new tune
            self.goto(self.names.index("SDR"))      # ordinary tab arbitration starts or keeps the shared engine
            if (self.current_name() == "SDR" and self.radio_rails().get("SDR") == "on"
                    and "sdr" in self.res_held and self.res_held["sdr"] in ("SDR", before[1])
                    and not getattr(self, "_handoff_pending", False) and self.pages["SDR"].tune_ghost_fm(mhz)):
                self.res_held["sdr"] = "SDR"         # the explicit tune was confirmed above
                return True
            self.say("SDR was not ready to tune. Select the station again when it is available.")
            return False

        def resume_ghost_station(self):
            """Finish a confirmed rail-on only after a current board snapshot and tab availability agree."""
            request = self.pending_ghost_station
            if request is None:
                return
            if self.current_name() != "Ghost hunt" or getattr(self, "_handoff_pending", False):
                self.pending_ghost_station = None
            elif "SDR" in self.names and self.radio_rails().get("SDR") == "on":
                self.pending_ghost_station = None
                self.tune_ghost_station(*request)

        def wifi_monitor_owners(self):
            survey = getattr(self.wifi_panel, "survey", None)
            marauder = self.pages.get("Marauder")
            return {name: process for name, process in (
                ("Wi-Fi", getattr(survey, "feed", None)), ("Marauder", getattr(marauder, "proc", None)),
            ) if process is not None}

        def sync_wifi_monitor(self):
            owners = self.wifi_monitor_owners()
            if len(owners) == 1:
                self.res_held["wifi_monitor"] = next(iter(owners))
            else:
                self.res_held.pop("wifi_monitor", None)

        def request_wifi_monitor(self, name):
            from . import resources
            if self._closing or getattr(self, "_monitor_confirming", False) or getattr(self, "_handoff_pending", False):
                return False
            tab = self.current_name()

            def confirm(text):
                return self.ask(text) and not self._closing and self.current_name() == tab

            def stop(holder):
                if holder == "Wi-Fi":
                    self.wifi_panel.survey.stop()
                else:
                    self.marauder_off()

            self._monitor_confirming = True
            try:
                reason = resources.release_monitor_for(name, self.wifi_monitor_owners, confirm, stop)
            finally:
                self._monitor_confirming = False
                self.sync_wifi_monitor()
            if reason:
                self.say(reason)
            return not reason and not self._closing

        def radio_sync(self):
            """Keep FM listening across tabs, releasing it when the feature is removed."""
            name = self.current_name()
            enabled = "Radio" in getattr(self, "names", [])
            active = getattr(self, "_radio_active", False)
            showing = enabled and name == "Radio"
            entered = showing and not getattr(self, "_radio_tab_showing", False)
            self._radio_tab_showing = showing
            if showing and (entered or not active):
                self._radio_active = True
                self.radio_on()
            elif active and not enabled:
                self._radio_active = False
                self.radio_off()

        def decoders_sync(self):
            """Drive the Decoders index from the tab selection, the same transition-only way radio_sync does.
            Entering the tab re-reads which decoder tools are installed and repaints; leaving it is a no-op.
            The index holds no radio: a decoder claims the shared SDR dongle only when it is actually run."""
            active = self.current_name() == "Decoders" and "Decoders" in getattr(self, "names", [])
            if active == getattr(self, "_dec_active", False):
                return
            self._dec_active = active
            (self.dec_on if active else self.dec_off)()

        def transmit_sync(self):
            """Drive the Transmit screen from the tab selection, the same transition-only way decoders_sync does.
            Entering the tab re-reads the callsign Setting, recomputes the gating and refreshes the audit log;
            leaving it is a no-op. The screen holds no radio: every send routes through ops_agent.txguard."""
            active = self.current_name() == "Transmit" and "Transmit" in getattr(self, "names", [])
            if active == getattr(self, "_transmit_active", False):
                return
            self._transmit_active = active
            (self.transmit_on if active else self.transmit_off)()

        def satpass_sync(self):
            """Only a direct move to SDR may keep an explicitly started follow alive."""
            target = self.current_name()
            enabled = "Satellites" in getattr(self, "names", [])
            active = enabled and target == "Satellites"
            monitor = enabled and target == "SDR" and "SDR" in self.names
            if active and not self._satpass_active:
                self.satpass_on()
            elif self._satpass_active and monitor:
                self.pages["Satellites"].monitor_sdr()
            elif not active and not monitor and (self._satpass_active or getattr(self, "_satpass_monitor", False)):
                self.satpass_off()
            self._satpass_active = active
            self._satpass_monitor = monitor

        def credits_sync(self):
            """Drive the Credits tab from the selection, stopping the roll and tune on leaving."""
            active = self.current_name() == "Credits" and "Credits" in getattr(self, "names", [])
            if active == getattr(self, "_credits_active", False):
                return
            self._credits_active = active
            (self.credits_on if active else self.credits_off)()

        def favourites_sync(self):
            """Drive the Favourites tab from the tab selection, the same transition-only way radio_sync does."""
            active = self.current_name() == "Favourites" and "Favourites" in getattr(self, "names", [])
            if active == getattr(self, "_favourites_active", False):
                return
            self._favourites_active = active
            (self.favourites_on if active else self.favourites_off)()

        def files_sync(self):
            """Drive the Files tab from the tab selection, the same transition-only way radio_sync does."""
            active = self.current_name() == "Files" and "Files" in getattr(self, "names", [])
            if active == getattr(self, "_files_active", False):
                return
            self._files_active = active
            (self.files_on if active else self.files_off)()

        def webaccess_sync(self):
            """Drive the Web access tab from the tab selection. Entering it starts the 1s refresh; leaving it
            stops the timer (idempotent) but leaves any open access window to self-close when its time is up."""
            active = self.current_name() == "Web access" and "Web access" in getattr(self, "names", [])
            if active == getattr(self, "_webaccess_active", False):
                return
            self._webaccess_active = active
            (self.webaccess_on if active else self.webaccess_off)()

        def toolindex_sync(self):
            """Drive the Tool index page of the Tools tab from the tab selection. Entering it re-reads the features
            report and repaints; leaving it is a no-op. The index holds no radio."""
            active = self.current_name() == "Tools" and self.tools_page.currentWidget() is self.pages["Tool index"]
            if active == getattr(self, "_toolindex_active", False):
                return
            self._toolindex_active = active
            (self.toolindex_on if active else self.toolindex_off)()

        def tiles_sync(self):
            """Leaving the Map tab closes its Offline maps part, which stops a running download."""
            if self.current_name() != "Map":
                self.tiles_off()

        def tiles_off(self):
            page = self.pages.get("Map")            # not there until the tab is first opened
            if page is not None:
                page.show_offline(False)

        def sdr_sync(self):
            """Share the exclusive radios across tabs through resources.plan(): keep a
            background-capable engine (the SDR audio) running when moving to a passive tab instead
            of tearing it down, and ask - one friendly modal each - before any hand-over or rail
            change, aborting the move if the user declines a take-over or a rail-on. The pure module
            makes the decision; this method only drives engines and rails. Verify the modals on the
            device."""
            if self.current_name() != "Ghost hunt":
                self.pending_ghost_station = None
            if getattr(self, "_handoff_pending", False):
                return
            if not self.snap:
                return
            from . import ghost, resources
            target = self.current_name()
            if target == ghost.TAB:
                name, needs = "Ghost", self.ghost_hardware_needs()
            else:
                name, needs = target, resources.needs_for(target)

            # Passive monitor ownership is acquired only from an explicit Start action.
            needs.discard("wifi_monitor")
            held = {key: owner for key, owner in self.res_held.items() if key != "wifi_monitor"}
            background_users = {res for res, holder in held.items()
                                if resources.is_background_capable(holder)}
            rails = self.radio_rails()
            rail_key = {"SDR": "SDR", "GPS": "GPS", "LoRa": "LORA"}     # resources name -> data rail
            rail_state = {rn: rails.get(dk) == "on" for rn, dk in rail_key.items()}
            user_locked = {rn for rn, on in rail_state.items()
                           if on and rail_key[rn] not in self.auto_rails}

            p = resources.plan(name, needs, held, background_users, rail_state, user_locked)

            declined_off = set()
            for prompt in p.prompts:
                if self.ask(prompt["text"]):
                    continue
                if prompt["kind"] == "rail_off":
                    declined_off.add(prompt["rail"])   # leave that rail on, carry on with the move
                elif name == "Ghost" and prompt["kind"] == "rail_on" and prompt["rail"] in ("SDR", "GPS"):
                    # Ghost only offers: a no leaves the tool on its calm prompt and is not asked again.
                    self.ghost_declined.add(prompt["rail"].lower())
                    return self.sdr_sync()
                else:
                    return                             # abort: do not start the new consumer

            # A confirmation dialog runs a nested event loop and can receive a failed or changed refresh.
            if not self.snap or self.snap.get("rails") != rails:
                return
            engines = {"sdr": (self.sdr_on, self.sdr_off),
                       "gps": (self.gps_on, self.gps_off),
                       "lora": (self.lora_on, self.lora_off)}
            for res, (on, off) in engines.items():
                if res in p.keep or res in p.start:
                    on()
                elif res in p.stop:
                    off()
            # Share the live GPS engine with the Satellites tab (win.gps), mirroring how the SDR
            # panel sets win.sdr. The engine only exists while GPS is up, so this is None otherwise.
            self.gps = getattr(getattr(self.gps_widget, "live", None), "gps", None)

            if name not in ("Marauder", "Wi-Fi"):
                self.marauder_off()
            for rn in p.rails_on:
                self.arbitrate_rail(rail_key[rn], True)
            for rn in p.rails_off:
                if rn not in declined_off:
                    self.arbitrate_rail(rail_key[rn], False)

            self.res_held = resources.after_plan(p, held, name)
            self.sync_wifi_monitor()

        @staticmethod
        def set_style(widget, sheet):
            """Only restyle when the style really changed: restyling every refresh makes widgets flicker."""
            sheet = style.pixelise_sheet(sheet)
            if widget.styleSheet() != sheet:
                widget.setStyleSheet(sheet)
                style.crisp_fonts(widget)

        def say(self, text, seconds=6):
            """A short message in the status bar, in place of the key hints, so nothing in the page moves."""
            self.activity.add(text)
            self.message = text
            self.update_footer()
            QTimer.singleShot(seconds * 1000, lambda: self.clear_say(text))

        def clear_say(self, text):
            if self.message == text:
                self.message = ""
                self.update_footer()

        def refresh_help(self):
            self.help_refresh(self.names, getattr(self, "comp_result", {}), self.display_snapshot(), self.pad_label.text())
            self.update_footer()

        # ---- keys
        # ---- the uConsole's own buttons (see controls.py)
        def set_contrast(self, on):
            """High contrast on or off, now and for next time."""
            self.set_flag("high_contrast", on)
            style.set_contrast(on)
            pixel.set_contrast(on)                                  # the hand-drawn screens have their own colours
            self.set_theme()
            front = self.pages.get("Home")
            if front is not None and hasattr(front, "refresh_palette"):
                front.refresh_palette()
            for page in self.pages.values():
                page.update()
            self.update()

        def set_depth_controls(self, on):
            self.set_flag(style.DEPTH_KEY, on)
            style.set_depth_controls(on)
            self.set_theme(skin_switch=True)

        def set_background(self, choice):
            """The window's background: the dotted gradient, one flat colour or solid black."""
            background = style.background(choice)
            if data.save_settings(dict(data.load_settings(), background=background)) is False:
                self.say("Could not confirm the background was saved. Keeping the current background.", 10)
                return
            self.settings["background"] = background
            self.update()

        def set_font_family(self, family):
            """A font from this computer in place of the app's own; an empty name goes back to the app's own."""
            # Match style.set_font without changing the application-wide override before the save.
            font = (family or "").replace('"', "").replace(";", "").strip()
            if data.save_settings(dict(data.load_settings(), font=font)) is False:
                self.say("Could not confirm the font was saved. Keeping the current font.", 10)
                return
            self.settings["font"] = style.set_font(font) or ""
            self.set_theme()
            style.crisp_fonts(self)

        def recolour_page(self, name):
            for part, tab in data.MERGED_TABS.items():
                if tab == name and part in self._needs_recolour:
                    self.recolour_page(part)
            self._needs_recolour.discard(name)
            page = self.pages.get(name)
            if page is None:
                return
            try:
                panel_widgets.dress_cards(page)         # Orbiter's corner brackets on cards built since
                if hasattr(page, "refresh_palette"):
                    page.refresh_palette()
                if hasattr(page, "recolour"):
                    page.recolour()
                style.crisp_fonts(page)
                page.update()
            except Exception:
                logging.getLogger(__name__).exception("Could not recolour page %s", name)

        def skin_unchanged(self, look_id):
            """True when `look_id` is the look already showing (None: the pixel skin), so there is nothing to do."""
            from . import spectral_style
            want = style.spectral_choice(look_id)
            return want == style.SPECTRAL and spectral_style.current_look() == want and \
                self.settings.get(style.SPECTRAL_KEY, "") == (want or "") and \
                self.theme_unchanged(self.theme_signature())

        def set_spectral_look(self, look_id):
            """Switch the skin live, refreshing hidden pages when they are next selected."""
            if self._switching_skin or self.skin_unchanged(look_id):
                return
            self._switching_skin = True
            overlay = self._skin_overlay
            try:
                overlay.adjustSize()
                overlay.move(self.rect().center() - overlay.rect().center())
                overlay.show()
                overlay.raise_()
                QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

                app = QApplication.instance()
                self._restyling = True                  # eventFilter: nothing to look at while every widget restyles
                try:
                    # pixel_skin is passed uncalled: built before the switch it would use the old look's tokens,
                    # giving a sheet that set_theme then had to replace (a second restyle of every widget).
                    style.switch(app, look_id, self.theme, pixel_skin)
                finally:
                    self._restyling = False
                self.settings[style.SPECTRAL_KEY] = style.SPECTRAL or ""
                self.set_theme(skin_switch=True)
                self._needs_recolour = set(self.pages)
                self.recolour_page(self.current_name())
                style.crisp_fonts(self)
                self.update()
            finally:
                overlay.hide()
                self._switching_skin = False

        def peek_tick(self):
            """In full screen the taskbar is covered: resting the pointer on the bottom edge steps out of full
            screen so it shows, and moving back up into the app steps back in (startup.peek_step)."""
            from PyQt6.QtGui import QCursor
            if not self.isVisible() or not (self.isFullScreen() or self.peek["peeking"]):
                self.peek["count"] = 0
                return
            pos = self.mapFromGlobal(QCursor.pos())
            self.peek, action = startup.peek_step(self.peek, pos.y(), self.height(), self.rect().contains(pos))
            if action == "peek":
                self.showMaximized()
            elif action == "return":
                self.showFullScreen()

        def fullscreen_key(self, key):
            """f and F11. On the IGA tab F11 steps back out of IGA's full-screen states (iga.f11_action)."""
            if key == "F11" and self.iga_showing():
                from . import iga
                self.iga_fullscreen(iga.f11_action(getattr(self, "iga_fs", 0)))
            else:
                self.toggle_fullscreen()

        def iga_showing(self):
            return bool(getattr(self, "iga_on", False) and self.tabs.count() and self.current_name() == "IGA")

        def iga_fullscreen(self, action):
            """The IGA tab's three full-screen states (iga.next_fullscreen): normal, the browser full screen with
            the app's tabs and status bar hidden, and the page alone."""
            from . import iga
            old = getattr(self, "iga_fs", 0)
            if action == "page_on" and old != 2:
                self.iga_fs_before = old
            self.apply_iga_fs(iga.next_fullscreen(old, action, getattr(self, "iga_fs_before", 0)))

        def apply_iga_fs(self, state, keep_window=False):
            from . import iga
            view = iga.chrome_view(True, state)
            old = getattr(self, "iga_fs", 0)
            if old == 0 and state > 0:
                self.iga_was_full = self.isFullScreen()
            self.iga_fs = state
            self.apply_chrome()
            self.peek = {"peeking": False, "count": 0}
            if view["window_full"] and not self.isFullScreen():
                self.showFullScreen()
            elif not view["window_full"] and not keep_window and old > 0 and self.isFullScreen() and \
                    not getattr(self, "iga_was_full", False):
                self.showMaximized()

        def iga_arrived(self):
            """The IGA tab has just become the showing tab: the keyboard goes inside it (iga.arrival_focus)."""
            if self.iga_showing():
                page = self.pages.get("IGA")
                if page is not None and hasattr(page, "arrive"):
                    QTimer.singleShot(0, page.arrive)

        def iga_tab_left(self):
            """Another tab was chosen: from one of IGA's full-screen states the app's tabs and status bar come back
            (the window stays as it is); and the chrome is set for whichever tab now shows."""
            if getattr(self, "iga_fs", 0) and not self.iga_showing():
                self.apply_iga_fs(0, keep_window=True)
            else:
                self.apply_chrome()

        def apply_chrome(self):
            """The app's chrome for the showing tab and IGA's state (iga.chrome_view): its row of tabs, the status
            bar, the window's side margins and the pane frame. Nothing changes while IGA is not installed."""
            if not getattr(self, "iga_on", False):
                return
            from . import iga
            v = iga.chrome_view(self.iga_showing(), getattr(self, "iga_fs", 0),
                                iga.settings_from(getattr(self, "settings", None))["iga_status_bar"])
            self.tabs.tabBar().setVisible(v["app_tabs"])
            corner = self.tabs.cornerWidget(Qt.Corner.TopRightCorner)
            if corner is not None:
                corner.setVisible(v["app_tabs"])
            if getattr(self, "status_frame", None) is not None:
                self.status_frame.setVisible(v["status_bar"])
            page = self.pages.get("IGA")
            if page is not None and hasattr(page, "set_row_hidden") and self.iga_showing():
                page.set_row_hidden(not v["iga_row"])
            if self.layout() is not None:
                self.layout().setContentsMargins(*((0, 6 if v["app_tabs"] else 0, 0, 0) if v["edge_to_edge"]
                                                   else (8, 6, 8, 0)))
            if bool(self.tabs.property("bare")) != v["edge_to_edge"]:
                self.tabs.setProperty("bare", v["edge_to_edge"])      # style.py: no pane frame on the IGA tab
                self.tabs.style().unpolish(self.tabs)
                self.tabs.style().polish(self.tabs)
                self.tabs.update()

        def copy_text(self, text, said):
            """Put `text` on the clipboard and say so in the status bar. The one place the "Copy ..." context
            menu items go through, so every copy reads the same and lands in the same clipboard."""
            QApplication.clipboard().setText(str(text or ""))
            self.say(said)

        def toggle_fullscreen(self):
            if self.iga_showing():                              # on the IGA tab the control cycles its states
                self.iga_fullscreen("toggle")
                return
            self.peek = {"peeking": False, "count": 0}          # asked for by hand: no stepping back in
            if self.isFullScreen():
                self.showMaximized()
            else:
                self.showFullScreen()

        def notify_user(self, source, title, body="", level="info"):
            """Raise a notification: a toast, the activity log, and the desktop if you turned that on."""
            return self.notifier.add(source, title, body, level)

        def run_battery_guard(self, snap):
            """Battery warnings and the optional safe shutdown while the app is open (the tray hands over)."""
            import time as _time
            from . import battery_guard
            ctl = battery_guard.controller()
            if ctl is None:
                return
            if self.batt_guard is None:
                self.batt_guard = ctl.BatteryGuard()
            uv = ctl.read_undervoltage()
            events = self.batt_guard.step((snap or {}).get("power"), _time.monotonic(), ctl.uptime_seconds(),
                                          ctl.read_safe_shutdown(), uv, ctl.read_load_shed())
            t = self.batt_guard.last
            if t and self.batt_guard.active() != "ok" and t.get("discharging"):
                ctl.blackbox_record(ctl.blackbox_entry(t, self.batt_guard.active(), uv))
            elif self.batt_guard.active() == "ok":
                ctl.blackbox_clear()
            for event in events:
                self.battery_event(battery_guard.plan(event), ctl)
            # Take back a still-showing "Turn on safe shutdown?" offer once it no longer matters: the pack has
            # recovered above the threshold (for example a charger lifted it) or safe shutdown is now on.
            percent = (t or {}).get("percent") if t else None
            if battery_guard.should_withdraw_safe_offer(percent, ctl.read_safe_shutdown()):
                self.notifier.withdraw(battery_guard.OFFER_SAFE_KEY)

        def battery_event(self, planned, ctl):
            import subprocess as _sp
            import time as _time
            from . import battery_guard
            action, details = planned
            if action == "sync":
                threading.Thread(target=os.sync, daemon=True).start()   # default, no sudo: flush the card
            elif action == "shed":
                self.notify_user("warnings", details[0], details[1], "hot")
                threading.Thread(target=lambda: self.shed_load(ctl), daemon=True).start()
            elif action == "notify":
                self.notify_user("warnings", *details)
            elif action == "notify_good":
                self.notify_user("warnings", details[0], details[1], "good")
            elif action == "offer_safe":
                # Nag only when it matters: at or below the threshold, discharging, and safe shutdown still off.
                # Above the threshold the offer (and its warn toast) is noise, so it is not raised. The percent
                # comes from the same reading the guard just used; unknown falls back to the guard's decision.
                last = getattr(self.batt_guard, "last", None) or {}
                if battery_guard.should_offer_safe(last.get("percent"), ctl.read_safe_shutdown(),
                                                   last.get("discharging", True)):
                    self.notify_user("warnings", details[0], details[1], "warn")
                    self.notifier.offer("warnings", "Turn on safe shutdown?", details[1],
                                        (("Turn on safe shutdown", lambda: ctl.write_safe_shutdown(True)),
                                         ("Not now", lambda: None)), "warn", key=battery_guard.OFFER_SAFE_KEY)
            elif action == "countdown":
                self.notifier.offer("warnings", details[0], details[1],
                                    (("Cancel", lambda: self.notify_user(
                                        "warnings", *[self.batt_guard.cancel(_time.monotonic())[k]
                                                      for k in ("title", "body", "level")])),), "hot")
            elif action == "shutdown":
                threading.Thread(target=lambda: _sp.run(battery_guard.SHUTDOWN_COMMAND, capture_output=True,
                                                        timeout=90), daemon=True).start()

        def shed_load(self, ctl):
            """The opt-in load-shed, using only what the app already drives: SDR off, screen dim, governor."""
            def sdr_off():
                pin = ctl.GPIO_MAP.get("SDR")
                if pin is not None:
                    ctl.GpioController.set_gpio(pin, False)
            ctl.shed_load(sdr_off=sdr_off, dim=lambda: ctl.set_backlight_percent(1),
                          governor=lambda: ctl.set_cpu_governor("powersave"))

        def set_notification(self, key, value):
            # Merge only this switch into the latest saved preferences. Do not
            # activate other switches read back after an unconfirmed write.
            values = data.load_settings()
            values["notifications"] = dict(values.get("notifications") or {}, **{key: bool(value)})
            if data.save_settings(values) is False:
                self.say("Could not confirm the notification setting. Keeping the previous choice. Try again.", 10)
                return False
            self.settings["notifications"] = dict(self.settings.get("notifications") or {}, **{key: bool(value)})
            self.notifier.cfg = notify.config(self.settings)
            self.mesh_hub.sync()
            return True

        def watch_gps(self):
            """Every ten seconds, while the GPS rail is on and you want to hear about it, ask gpsd for the fix."""
            rails = (self.snap or {}).get("rails") or {}
            if getattr(self, "_handoff_pending", False):
                return
            if self.gps_busy or rails.get("GPS") != "on" or not self.notifier.cfg.get("gps"):
                if rails.get("GPS") != "on":
                    self.gps_watch.had = None
                return
            self.gps_busy = True

            def work():
                try:
                    from . import pixel, position
                    mode, _sats = pixel.parse_gpsd(position.gpsd_lines())
                    self.bridge.gpsmode.emit(-1 if mode is None else mode)
                finally:
                    self.gps_busy = False

            threading.Thread(target=work, daemon=True).start()

        def got_gps_mode(self, mode):
            event = self.gps_watch.update(None if mode < 0 else mode)
            if event:
                self.notify_user("gps", *event)

        def toggle_drawer(self):
            self.drawer.toggle()

        def typing(self):
            """True while a text box has the keyboard, so single-letter shortcuts leave it alone."""
            w = QApplication.focusWidget()
            return isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)) or self.in_typing_zone(w)

        def in_typing_zone(self, w=None):
            """True when `w` (or the widget with the keyboard) is inside a widget marked as a place where the person
            types, such as a web page: the property typing_zone set on it or on one of its parents."""
            w = QApplication.focusWidget() if w is None else w
            while w is not None and hasattr(w, "property"):
                if w.property("typing_zone"):
                    return True
                w = w.parentWidget() if hasattr(w, "parentWidget") else None
            return False

        def guide_has_keys(self):
            """A guide takes every key and click, except while it waits for the person to do something in the app."""
            overlay = getattr(self, "tour_overlay", None)
            return overlay is not None and not getattr(overlay, "hands_on", False)

        def shortcuts_live(self):
            """Whether the app should act on its shortcuts and the uConsole buttons right now
            (controls.shortcuts_live). False while a launched app is in front: the app is then not the active
            window, or is minimised, so every shortcut and button is left for that app."""
            if self.guide_has_keys():
                return False
            return controls.shortcuts_live(
                QApplication.activeWindow() is self,
                self.isMinimized() or not self.isVisible(),
                self.typing(), self.saver_blocks(), getattr(self, "nav_sending", False))

        def guard(self, fn):
            """A single-letter shortcut does nothing while a box is being typed in, while the screensaver is
            showing, in the moment after the key that took it away, or while a launched app is in front."""
            return lambda *a: fn() if self.shortcuts_live() else None

        # ---- the action catalogue (data.ACTIONS): one description drives the keys, Help and the palette
        def bind_action(self, a):
            """Wire one catalogue action to its key sequences. This reproduces the old hand-written bindings:
            a guarded single-letter key pauses while a box is typed in or an app is in front, full screen is
            told f from F11 by the sequence that fired, and the rail keys carry their rail as a fixed argument."""
            for seq in a.seqs:
                if a.seq_as_arg:
                    cb = lambda s=seq: getattr(self, a.handler)(s)
                elif a.arg is not None:
                    cb = lambda: getattr(self, a.handler)(a.arg)
                else:
                    cb = lambda: getattr(self, a.handler)()
                # Home's function keys have always remained usable while editing.
                guarded = a.guarded and not seq.startswith("F")
                QShortcut(QKeySequence(seq), self, activated=self.guard(cb) if guarded else cb)

        def run_action(self, a):
            """Run a catalogue action now, the way the palette does. No guard: the person chose it on purpose,
            and the gated actions keep their own confirmations in the handlers they call."""
            if not a.is_available(self.action_context()):
                return
            if a.seq_as_arg:
                getattr(self, a.handler)(a.seqs[0])
            elif a.arg is not None:
                getattr(self, a.handler)(a.arg)
            else:
                getattr(self, a.handler)()

        def action_context(self):
            """The pure view of the app the availability predicates read (data.action_context)."""
            return data.action_context(getattr(self, "names", ()), getattr(self, "flip_shown", False),
                                       (self.snap or {}).get("rails"), self.console_available())

        def open_palette(self):
            """A small searchable overlay of the actions you can run now (data.palette_items). It wears the same
            pixel look as the confirm dialog: a #card frame, the Spleen title and crisp fonts. Filtering is pure;
            picking a row runs the action, which keeps its own confirmation if it is gated."""
            from PyQt6.QtWidgets import (QDialog, QFrame, QVBoxLayout, QLineEdit, QListWidget,
                                         QListWidgetItem, QLabel)
            from . import style
            if getattr(self, "palette_open", False):
                return
            dlg = QDialog(self)
            dlg.setModal(True)
            dlg.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
            dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            outer = QVBoxLayout(dlg)
            outer.setContentsMargins(0, 0, 0, 0)
            card = QFrame(dlg)
            card.setObjectName("card")
            outer.addWidget(card)
            lay = QVBoxLayout(card)
            lay.setContentsMargins(20, 18, 20, 16)
            lay.setSpacing(12)
            head = QLabel("Command palette", card)
            head.setObjectName("title")
            lay.addWidget(head)
            box = QLineEdit(card)
            box.setProperty("typing_zone", True)
            box.setPlaceholderText("Filter by name or key")
            lay.addWidget(box)
            lst = QListWidget(card)
            lst.setMinimumSize(340, 240)
            lay.addWidget(lst)

            def fill():
                lst.clear()
                ctx = self.action_context()
                for a in data.palette_items(ctx, box.text()):
                    keys = " / ".join(dict.fromkeys(key.upper() if len(key) == 1 else key for key in a.seqs))
                    label = a.display_label(ctx)
                    if a.gated:
                        label += f" · {a.gated} check"
                    item = QListWidgetItem(f"{label}    {keys}".rstrip())
                    tab = ctx.names[a.arg] if a.group == "tab" else None
                    item.setData(Qt.ItemDataRole.UserRole, (a.id, tab))
                    lst.addItem(item)
                if lst.count():
                    lst.setCurrentRow(0)

            def run_current():
                item = lst.currentItem()
                if item is None:
                    return
                action_id, tab = item.data(Qt.ItemDataRole.UserRole)
                dlg.accept()
                picked = data.palette_target(self.action_context(), action_id, tab)
                if picked is not None:
                    self.run_action(picked)

            box.textChanged.connect(lambda _=0: fill())
            box.returnPressed.connect(run_current)
            lst.itemActivated.connect(lambda _item: run_current())
            fill()
            try:
                style.crisp_fonts(dlg)
            except Exception:
                pass
            box.setFocus()
            self.palette_open = True
            try:
                dlg.exec()
            finally:
                self.palette_open = False

        # ---- presentation only: acquisition, recording and safety timers stay live
        def sync_presentation(self):
            hidden = self.isMinimized() or not self.isVisible() or getattr(self, "_closing", False)
            saver = getattr(self, "saver", None)
            covered = saver is not None and getattr(saver, "running", False)
            suspended = hidden or covered
            changed = suspended != self.presentation_suspended
            self.presentation_suspended = suspended
            if hasattr(self, "radio_activity"):
                self.radio_activity.set_motion(not suspended and not self.settings.get("reduce_motion"))
            for page in (getattr(self, "home", None), getattr(getattr(self, "wifi", None), "sense", None)):
                if page is not None:
                    page.set_presentation_suspended(suspended)
            if saver is not None:
                saver.set_presentation_suspended(hidden)
            mini = getattr(self, "mini_timer", None)
            if mini is not None:
                if suspended:
                    mini.stop()
                elif changed:
                    self.sync_mini_player()
            peek_timer = getattr(self, "peek_timer", None)
            if peek_timer is not None:
                if not suspended and (self.isFullScreen() or self.peek["peeking"]):
                    if not peek_timer.isActive():
                        peek_timer.start()
                else:
                    peek_timer.stop()
                    self.peek["count"] = 0
            if changed and not suspended and hasattr(self, "stat_timer"):
                self.update_stats()

        def start_guided_tour(self, section="general"):
            from .tour import GENERAL, TourOverlay, section_available
            if section != GENERAL and (section != self.current_name() or not section_available(self, section)):
                return
            if self.tour_overlay is None and self.isVisible() and not self._closing:
                if section == GENERAL:
                    self._tour_offered = True
                self.nav_drop()
                self.tour_overlay = TourOverlay(self, section)
                self.tour_overlay.start()

        def start_section_tour(self):
            self.start_guided_tour(self.current_name())

        def showEvent(self, event):
            super().showEvent(event)
            self.sync_presentation()
            from .tour import should_show
            if not self._tour_offered and should_show(self.settings):
                QTimer.singleShot(0, self.start_guided_tour)

        def hideEvent(self, event):
            super().hideEvent(event)
            self.sync_presentation()

        def changeEvent(self, event):
            super().changeEvent(event)
            if event.type() == QEvent.Type.WindowStateChange:
                self.sync_presentation()

        # ---- the screensaver (screensaver.py)
        def saver_showing(self):
            saver = getattr(self, "saver", None)
            return saver is not None and saver.isVisible()

        def saver_blocks(self):
            return self.saver_showing() or time.monotonic() - getattr(self, "saver_woke", 0.0) < 0.4

        def saver_start(self, kind=None):
            """Cover the window with the selected screensaver, or preview a desktop saver."""
            from . import desktop_saver
            selected = kind or self.settings.get("saver_kind") or screensaver.DEFAULT_KIND
            if selected.startswith("desktop:"):
                self.last_input = time.monotonic()
                if getattr(self, "desktop_preview", None) is not None and self.desktop_preview.poll() is None:
                    return
                try:
                    self.desktop_preview = desktop_saver.preview(selected)
                    if self.desktop_preview is None:
                        self.say("The installed screensaver is no longer available.")
                except OSError as error:
                    self.say(f"Screensaver could not start: {error}")
                return
            self.nav_drop()
            self.saver.start(kind or self.settings.get("saver_kind"))

        def saver_stop(self):
            if self.saver_showing():
                self.saver.stop()
                self.saver_woke = time.monotonic()
            self.last_input = time.monotonic()

        def saver_wake(self):
            """Someone touched something. True when that took the screensaver away, so the touch is used up."""
            if self.saver_showing():
                self.saver_stop()
                return True
            self.last_input = time.monotonic()
            return False

        def idle_tick(self):
            """Every few seconds: has the pointer moved, and has nothing been touched for long enough?"""
            media_page = getattr(self, "media_page", lambda: None)()
            if media_page is not None and getattr(media_page, "fullscreen_active", lambda: False)():
                return
            from PyQt6.QtGui import QCursor
            pos = QCursor.pos()
            here = (pos.x(), pos.y())
            if here != getattr(self, "idle_pos", None):
                self.idle_pos = here
                if not self.saver_showing():
                    self.last_input = time.monotonic()
            if self.tour_overlay is not None or self.saver_showing() or not self.isVisible() or self.isMinimized() or \
                    QApplication.activeWindow() is not self or QApplication.activeModalWidget() is not None or \
                    QApplication.activePopupWidget() is not None:
                return
            if getattr(self, "desktop_idle_available", lambda: False)():
                return
            if screensaver.due(time.monotonic() - self.last_input, self.settings.get("saver_on"),
                               self.settings.get("saver_minutes")):
                self.saver_start()

        def set_saver(self, key, value):
            """Apply screensaver and desktop lock changes only after a confirmed save."""
            if not data.save_settings(dict(data.load_settings(), **{key: value})):
                self.say("Could not confirm the idle setting was saved. Current timers unchanged. Check storage and try again.", 10)
                return False
            self.settings[key] = value
            self.last_input = time.monotonic()
            self.desktop_idle_sync()
            return True

        def set_trackball_ms(self, ms):
            """How long the trackball must be held for a right-click (Accessibility)."""
            ms = int(ms)
            if not data.save_settings(dict(data.load_settings(), trackball_longpress_ms=ms)):
                self.say("Could not confirm the trackball delay was saved. Keeping the current delay. Check storage and try again.", 10)
                return False
            self.settings["trackball_longpress_ms"] = ms
            return True

        def back(self):
            """One level back at a time (the order is focusnav.back_step): close the terminal drawer, leave a
            wiki page for its list, leave the page for the row of tabs, leave full screen, go to the first tab."""
            iga_page = self.pages.get("IGA") if getattr(self, "iga_on", False) else None
            web = iga_page.escape_plan() if iga_page is not None and self.current_name() == "IGA" else None
            step = focusnav.back_step(self.drawer.isVisible(),
                                      self.current_name() == "Wiki" and "Wiki" in self.pages and self.pages["Wiki"].page.hasFocus(),
                                      self.nav_on and self.nav_in_page(), self.isFullScreen(),
                                      not self.names or self.current_name() == self.names[0], web=web)
            if step == "drawer":
                self.drawer.close_drawer()
            elif getattr(getattr(self, "nowplaying", None), "moving", False):
                self.nowplaying.end_move()
            elif getattr(self, "nowplaying", None) and self.nowplaying.isVisible() and self.nowplaying.expanded:
                self.nowplaying.toggle()
                if self.nav_on:
                    self.nav_to(self.nowplaying.tab)
            elif step == "web":                     # one IGA step; IGA never changes which tab is selected
                iga_page.escape_do(web)
                if web == "tabs":
                    self.nav_to(self.tabs.tabBar())
            elif step == "reading":
                self.pages["Wiki"].back()
            elif step == "tabs":
                self.nav_to(self.tabs.tabBar())
            elif step == "window":
                self.showMaximized()
            elif step == "first":
                self.goto(0)

        def primary(self):
            """The main action of the current tab, for the A button."""
            name = self.current_name()
            if name == "Wi-Fi":
                self.start_scan()
            elif name == "Marauder":
                self.pages["Marauder"].toggle()
            elif name == "Flipper":
                self.toggle_live()
            elif name == "Wiki" and name in self.pages:
                self.pages[name].main_action()        # to the page to read it, or back to the list
            elif name == "Apps" and name in self.pages:
                self.pages[name].main_action()        # open the chosen program
            elif name == "Media" and name in self.pages:
                self.pages[name].main_action()       # play the file the highlight is on
            elif name == "GPS":
                live = self.pages["GPS"].live
                if live.save_b.isEnabled():
                    live.save()
            else:
                self.refresh()

        # ---- moving round the whole app with the D-pad or the arrow keys (the rules are in focusnav.py)
        def nav_widgets(self):
            """Every control the highlight can land on now: the row of tabs, the buttons beside it and what is
            showing on this tab, or the terminal drawer while that is open. A control's own inner parts (the
            rows of a list, the box inside a drop-down, the arrows of a row of tabs) are not separate stops."""
            from PyQt6.QtWidgets import QAbstractSlider, QAbstractSpinBox, QScrollBar, QTabBar
            if self.drawer.isVisible():
                roots = [self.drawer]
            else:
                roots = [self.tabs.tabBar(), self.tabs.cornerWidget(Qt.Corner.TopRightCorner),
                         self.pages.get(self.current_name()), getattr(self, "nowplaying", None)]
            kinds = (QAbstractButton, QComboBox, QLineEdit, QAbstractItemView, QAbstractSlider, QAbstractSpinBox,
                     QTextEdit, QPlainTextEdit, QTabBar)
            whole = (QAbstractItemView, QComboBox, QAbstractSpinBox, QTabBar, QTextEdit, QPlainTextEdit)
            found = []
            for root in roots:
                if root is None or not root.isVisible():
                    continue
                for w in [root] + root.findChildren(QWidget):
                    if not w.isVisible() or not w.isEnabled() or w.width() < 6 or w.height() < 6 or \
                            isinstance(w, QScrollBar):
                        continue
                    if not (isinstance(w, kinds) or hasattr(w, "nav_move") or focusnav.custom_clickable(type(w))):
                        continue
                    inside, p = False, w.parentWidget()
                    while p is not None and p is not self:
                        if isinstance(p, whole) or hasattr(p, "nav_move"):
                            inside = True
                            break
                        p = p.parentWidget()
                    if not inside:
                        found.append(w)
            return found

        def nav_rect(self, w):
            """A control's rectangle in the window's coordinates. A hand-drawn control says which part of
            itself is highlighted."""
            inner = w.nav_rect() if hasattr(w, "nav_rect") else None
            r = inner if inner is not None else w.rect()
            a, b = w.mapToGlobal(r.topLeft()), self.mapToGlobal(self.rect().topLeft())
            return (a.x() - b.x(), a.y() - b.y(), r.width(), r.height())

        def nav_focus(self, widgets=None):
            """(the control that has the highlight, or None; every control it could move to)."""
            widgets = self.nav_widgets() if widgets is None else widgets
            f = QApplication.focusWidget()
            while f is not None and f not in widgets:
                f = f.parentWidget()
            return f, widgets

        def nav_kind(self, w):
            """(what sort of control this is to an arrow key, whether it is at its first row, at its last)."""
            from PyQt6.QtWidgets import QAbstractSlider, QAbstractSpinBox, QTabBar, QTreeWidget
            if hasattr(w, "nav_move"):                         # it moves its own highlight; at its edge, on we go
                return "other", True, True
            if isinstance(w, QTreeWidget):
                def more(step):
                    item = step(w.currentItem()) if w.currentItem() is not None else None
                    while item is not None:
                        if item.flags() & Qt.ItemFlag.ItemIsSelectable:
                            return True
                        item = step(item)
                    return False
                return "list", not more(w.itemAbove), not more(w.itemBelow)
            if isinstance(w, QAbstractItemView):
                model, index = w.model(), w.currentIndex()
                rows = model.rowCount(w.rootIndex()) if model is not None else 0
                row = index.row() if index.isValid() else -1
                return "list", row <= 0, row >= rows - 1
            if isinstance(w, (QTextEdit, QPlainTextEdit)):
                bar = w.verticalScrollBar()
                return "text", bar.value() <= bar.minimum(), bar.value() >= bar.maximum()
            if isinstance(w, QLineEdit):
                return ("history" if hasattr(w, "history") else "line"), True, True
            if isinstance(w, QAbstractSlider):
                return "slider", True, True
            if isinstance(w, QAbstractSpinBox):
                return "spin", True, True
            if isinstance(w, QTabBar):
                return "tabs", w.currentIndex() <= 0, w.currentIndex() >= w.count() - 1
            return "other", True, True

        def nav_into_page(self, widgets):
            """Where down from the row of tabs lands: where the highlight last was on this tab, or the first
            control a person would read."""
            page = self.pages.get(self.current_name())
            mine = [w for w in widgets if page is not None and (w is page or page.isAncestorOf(w))]
            last = self.nav_last.get(self.current_name())
            if last in mine:
                return last
            return focusnav.first_in_reading_order([(w, self.nav_rect(w)) for w in mine])

        def nav_to(self, w):
            """Give a control the highlight, and bring it into view if it is in a list that scrolls."""
            from PyQt6.QtWidgets import QScrollArea
            if w.focusPolicy() == Qt.FocusPolicy.NoFocus:      # made so that letter shortcuts kept working
                self.nav_promoted[w] = Qt.FocusPolicy.NoFocus  # nav_drop puts it back
                w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            w.setFocus(Qt.FocusReason.TabFocusReason)
            if hasattr(w, "nav_enter"):
                w.nav_enter()
            area = w.parentWidget()
            while area is not None and not isinstance(area, QScrollArea):
                area = area.parentWidget()
            if area is not None:
                area.ensureWidgetVisible(w, 30, 40)
            page = self.pages.get(self.current_name())
            if page is not None and (w is page or page.isAncestorOf(w)):
                self.nav_last[self.current_name()] = w
            self.nav_on = True
            self.ring.follow()
            self.update_footer()

        def nav_drop(self):
            """The pointer is in use: the highlight goes, and with it everything that let A, Enter or Space
            reach a control. A control that only took the keyboard for the highlight's sake stops taking it,
            and gives it up if it has it, so nothing can be pressed that is not shown as highlighted."""
            self.nav_on = False
            self.ring.drop()
            focus = QApplication.focusWidget()
            promoted, self.nav_promoted = self.nav_promoted, {}
            for w, policy in promoted.items():
                try:
                    w.setFocusPolicy(policy)
                except RuntimeError:
                    continue                                   # the control has been deleted since
                if w is focus:
                    self.setFocus()
            self.update_footer()

        def nav_tab_changed(self, *_):
            """Another tab was opened by a shortcut while the highlight was on a control of the old tab. Qt
            would hand the keyboard to whatever comes next; the highlight goes to the row of tabs instead."""
            if self.nav_on and QApplication.focusWidget() is not self.tabs.tabBar():
                self.nav_to(self.tabs.tabBar())

        def nav(self, direction, from_keyboard=False):
            """Move the highlight one step. True when the arrow was used up here; False when the highlighted
            control should have the key itself (only asked for a real key press, which Qt then delivers)."""
            f, widgets = self.nav_focus()
            bar = self.tabs.tabBar()
            if f is None:                                      # nothing highlighted yet: start somewhere sensible
                if self.drawer.isVisible():                    # the row of tabs is behind the drawer
                    target = focusnav.first_in_reading_order([(w, self.nav_rect(w)) for w in widgets])
                else:
                    target = self.nav_into_page(widgets) if direction == "down" else None
                self.nav_to(target if target is not None else bar)
                return True
            self.nav_on = True
            if hasattr(f, "nav_move") and f.nav_move(direction):
                self.ring.follow()
                return True
            kind, at_start, at_end = self.nav_kind(f)
            if kind in ("line", "history"):
                if focusnav.typing_keeps(kind, direction, from_keyboard, f.text()):
                    return False                               # the box has the key: see typing_keeps
                kind = "line"
            if focusnav.passes_through(kind, direction, at_start, at_end):
                self.ring.follow()
                if from_keyboard:
                    return False
                key = {"up": Qt.Key.Key_Up, "down": Qt.Key.Key_Down, "left": Qt.Key.Key_Left,
                       "right": Qt.Key.Key_Right}[direction]
                self.nav_sending = True
                try:
                    for press in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                        QApplication.sendEvent(f, QKeyEvent(press, key, Qt.KeyboardModifier.NoModifier))
                finally:
                    self.nav_sending = False
                return True
            edge = getattr(getattr(self, "nowplaying", None), "tab", None)
            if f is bar and direction == "left" and at_start and edge in widgets:
                target = edge
            elif f is bar and direction == "down":
                target = self.nav_into_page(widgets)
            else:
                here = self.nav_rect(f)
                target = focusnav.next_in_direction(here, [(w, self.nav_rect(w)) for w in widgets if w is not f],
                                                    direction)
            if target is not None:
                self.nav_to(target)
            return True

        def nav_press(self, from_keyboard=False):
            """A, or Enter: press what is highlighted. True when that was done here; False when the control
            should have the key itself (a list row, a box being typed in), or there is nothing highlighted."""
            from PyQt6.QtCore import QPointF
            from PyQt6.QtGui import QMouseEvent
            from PyQt6.QtWidgets import QTabBar
            if not self.nav_on:                                # no highlight showing: nothing here to press
                return False
            f, _ = self.nav_focus()
            if f is None:
                return False
            if hasattr(f, "nav_activate"):
                f.nav_activate()
                self.ring.follow()
                return True
            if isinstance(f, QAbstractButton):
                f.click()
                return True
            if isinstance(f, QComboBox):
                f.showPopup()
                return True
            if isinstance(f, (QTabBar, QAbstractItemView, QTextEdit, QPlainTextEdit, QLineEdit)):
                return False                                   # on the row of tabs A is still the tab's main action
            if focusnav.custom_clickable(type(f)):                 # a hand-drawn control: the same as a click on it
                at = QPointF(f.rect().center())
                self.nav_sending = True                            # not the pointer: the highlight stays
                try:
                    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
                        QApplication.sendEvent(f, QMouseEvent(kind, at, f.mapToGlobal(at),
                                                              Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                                              Qt.KeyboardModifier.NoModifier))
                finally:
                    self.nav_sending = False
                return True
            return False

        def nav_ring_rect(self):
            """The highlighted control's rectangle for the frame, or None when the frame should not show."""
            if not self.nav_on or QApplication.activeWindow() is not self:
                return None
            f, _ = self.nav_focus()
            return self.nav_rect(f) if f is not None and f.isVisible() else None

        def nav_in_page(self):
            f, _ = self.nav_focus()
            page = self.pages.get(self.current_name())
            return f is not None and page is not None and (f is page or page.isAncestorOf(f))

        def dpad(self, direction):
            self.nav(direction)

        def pad_to_dialog(self, action):
            """While a question is on the screen the gamepad answers it: the D-pad moves between its buttons,
            A presses the one that is highlighted and B is Esc."""
            box = QApplication.activeModalWidget() or QApplication.activePopupWidget()
            if box is None:
                return False
            key = {"up": Qt.Key.Key_Up, "down": Qt.Key.Key_Down, "left": Qt.Key.Key_Left, "right": Qt.Key.Key_Right,
                   "a": Qt.Key.Key_Return, "b": Qt.Key.Key_Escape}.get(action)
            if key is not None:
                target = QApplication.focusWidget() or box
                self.nav_sending = True
                try:
                    for press in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                        QApplication.sendEvent(target, QKeyEvent(press, key, Qt.KeyboardModifier.NoModifier))
                finally:
                    self.nav_sending = False
            return True

        def act(self, action):
            if self.saver_wake():                       # the button that wakes the app does nothing else
                return
            if self.pad_to_dialog(action):
                return
            if self.guide_has_keys() and QApplication.activeWindow() is self:
                self.tour_overlay.act(action)
                return
            if self.squelch_open() is not None and QApplication.activeWindow() is self:
                self.squelch.act(action)
                return
            # WebEngine and the address field suppress Ops shortcuts, including
            # normal focus navigation. Send gamepad input to IGA itself first.
            if self.iga_showing() and not self.saver_blocks() and not self.nav_sending:
                from . import iga
                if iga.pad_action(self.pages["IGA"], action, self.back, self.toggle_fullscreen):
                    return
            if not self.shortcuts_live():               # a launched app is in front: the buttons are its own
                return
            media_page = getattr(self, "media_page", lambda: None)()
            if media_page is not None and getattr(media_page, "fullscreen_active", lambda: False)():
                media_page.fullscreen_action(action)
                return
            if action in ("left", "right", "up", "down"):
                self.dpad(action)
            elif action == "a":
                if not self.nav_press():                # nothing to press here: the tab's own main action
                    self.primary()
            elif action == "b":
                self.back()
            elif action == "x":
                self.refresh()
            elif action == "y":
                self.toggle_fullscreen()

        def open_context_menu(self, global_pos, receiver=None):
            """Right-click: ask the widget under the cursor (or an ancestor) for context-menu items and, when
            it offers some, show a themed menu and carry out the chosen one. True when a menu was shown (even
            if dismissed). Leave native menus to Qt and keep the current page on empty space.

            An interactive surface advertises a menu two ways, both optional and tried in this order:
              `menu_target_at(local_pos)` -> (kind, state) | None   for a painted panel that hit-tests itself
              `menu_target()`             -> (kind, state) | None   for a plain card/row widget
            and carries the choice out with `menu_do(item_id)`. The decision of WHICH items belongs to the
            pure clicks.context_menu_items; the widget only names its kind, its live state and the doing.
            Every hook is wrapped so a panel's own error never breaks right-click; it just means no menu."""
            from PyQt6.QtWidgets import QAbstractSpinBox, QTextEdit
            w = QApplication.widgetAt(global_pos)
            if w is None and receiver is not None:
                # A compositor need not expose a global hit test. Use the actual event
                # receiver only while the pointer is still inside its bounds.
                if receiver.rect().contains(receiver.mapFromGlobal(global_pos)):
                    w = receiver
            while w is not None and w.window() is self:
                if (w.contextMenuPolicy() != Qt.ContextMenuPolicy.DefaultContextMenu
                        or isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QAbstractSpinBox))):
                    return False
                spec = None
                try:
                    if hasattr(w, "menu_target_at"):
                        spec = w.menu_target_at(w.mapFromGlobal(global_pos))
                    if spec is None and hasattr(w, "menu_target"):
                        spec = w.menu_target()
                except Exception:
                    spec = None
                if spec is not None and hasattr(w, "menu_do"):
                    kind, state = spec
                    items = clicks.context_menu_items(kind, state)
                    if items:
                        return self._show_context_menu(w, global_pos, items)
                w = w.parentWidget()
            return False

        def _show_context_menu(self, widget, global_pos, items):
            """Build the themed QMenu for `items` (each an (id, label)), run it at the cursor and hand the
            chosen id back to the widget. Always True: a menu was offered, so right-click is spent here."""
            from ops_gui.context_popup import ContextMenu
            menu = ContextMenu(self)
            menu.setFont(style.pixel_font(16))
            actions = {}
            for item_id, label in items:
                actions[menu.addAction(label)] = item_id
            picked = menu.exec(global_pos)
            menu.deleteLater()
            if picked is not None and picked in actions:
                try:
                    widget.menu_do(actions[picked])
                except Exception:
                    pass
            return True

        def rail_menu_do(self, name, item_id):
            """Carry out a rail/antenna card's context-menu choice. `name` is a rail in data.RAILS. Every
            action is one the app already has: toggle the rail, open its tab, or show its read-only info."""
            if item_id == "toggle":
                self.toggle_rail(name)
            elif item_id == "measure":
                self.measure_rail(name)
            elif item_id == "open":
                tab = {rail: tab for tab, rail in data.ANTENNA_RAILS}.get(name)
                if tab and tab in getattr(self, "names", ()):
                    self.goto(self.names.index(tab))
            elif item_id == "info":
                label, _icon, blurb = data.RAIL_INFO.get(name, (name, None, ""))
                state = (self.snap or {}).get("rails", {}).get(name, "unknown")
                from . import dialogs
                dialogs.alert(self, f"{blurb}\n\nPower rail: {state}", label)

        def rail_menu_state(self, name):
            """The (kind, state) a rail card hands the context menu: its live on/off and whether it has a tab."""
            on = (self.snap or {}).get("rails", {}).get(name) == "on"
            has_tab = name in {rail for _tab, rail in data.ANTENNA_RAILS}
            # Measuring draw is offered only where it can work: the rail is present and the uConsole is on battery.
            can_measure = name in ((self.snap or {}).get("rails") or {}) and data.on_battery(self.snap)
            return ("rail", {"on": on, "has_tab": has_tab, "can_measure": can_measure})

        def eventFilter(self, obj, event):
            """The arrow keys move the highlight and Enter presses it (see nav); the trackball's right button
            opens a context menu and pressing the uConsole ball is a primary click."""
            if getattr(self, "_restyling", False):
                # A theme or skin change sends every widget style, palette and font events, millions in all;
                # none is input (user input is held off meanwhile), so none needs looking at here.
                return False
            kind = event.type()
            held = getattr(self, "ptt", None)               # not there until the window is nearly built
            if held is not None and kind in held.kinds and held.seen(kind, event):
                return True
            overlay = getattr(self, "tour_overlay", None)
            if overlay is not None and getattr(overlay, "hands_on", False):
                if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape and obj.isWidgetType() and \
                        obj.window() is self:
                    overlay.act("b")                        # Escape always ends the test
                    return True
            elif overlay is not None and obj.isWidgetType() and obj.window() is self:
                if kind == QEvent.Type.ShortcutOverride:
                    event.accept()
                    return True
                if kind == QEvent.Type.KeyPress:
                    action = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down",
                              Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right",
                              Qt.Key.Key_Return: "a", Qt.Key.Key_Enter: "a", Qt.Key.Key_Space: "a",
                              Qt.Key.Key_Escape: "b", Qt.Key.Key_Tab: "tab", Qt.Key.Key_Backtab: "backtab",
                              Qt.Key.Key_J: "a", Qt.Key.Key_K: "b"}.get(event.key())
                    if action and not (event.isAutoRepeat() and action in ("a", "b")):
                        overlay.act(action)
                    self.last_input = time.monotonic()
                    return True
                if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                            QEvent.Type.MouseButtonDblClick, QEvent.Type.Wheel):
                    self.last_input = time.monotonic()
                    return not (obj is overlay or overlay.isAncestorOf(obj))
            if hasattr(self, "foot") and kind in (QEvent.Type.Show, QEvent.Type.Hide) and obj.isWidgetType() and (
                    isinstance(obj, QDialog) or obj.windowType() == Qt.WindowType.Popup):
                QTimer.singleShot(0, self.update_footer)
            # Normalise before fullscreen, popups, text fields and the optional long-press handler.
            # On Wayland all mice share a seat, so the device check is made once at window startup.
            if getattr(self, "trackball_left_click", False) and kind in (
                    QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                    QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseMove):
                if clicks.dispatch_trackball_left(obj, event):
                    return True
            media_page = getattr(self, "media_page", lambda: None)()
            if media_page is not None and getattr(media_page, "fullscreen_active", lambda: False)():
                return media_page.fullscreen_event(obj, event)
            if kind in (QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel,
                        QEvent.Type.TouchBegin, QEvent.Type.ShortcutOverride):
                if self.saver_showing():
                    # The touch that takes the screensaver away does nothing else. A shortcut is claimed here
                    # so that it arrives as an ordinary key press, which is then used up the same way.
                    if kind == QEvent.Type.ShortcutOverride:
                        event.accept()
                    else:
                        self.saver_stop()
                    return True
                self.last_input = time.monotonic()
            if kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and self.squelch_open() is not None and \
                    QApplication.activeModalWidget() is None and QApplication.activePopupWidget() is None:
                return self.squelch.key_event(obj, event)
            if kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and getattr(self, "iga_on", False) and \
                    self.iga_showing() and QApplication.activeWindow() is self and \
                    QApplication.activeModalWidget() is None:
                # IGA's own keys (Ctrl+L, Ctrl+T, Ctrl+Tab...) are IGA's whenever its tab shows, wherever the
                # keyboard is in the window: the row of tabs, a corner button, IGA itself (iga.key_owner).
                from . import iga
                focus = QApplication.focusWidget()
                page = self.pages.get("IGA")
                where = "app_tabs" if focus is self.tabs.tabBar() else \
                    ("page" if self.in_typing_zone() else
                     ("iga" if focus is not None and page is not None and page.isAncestorOf(focus) else "corner"))
                mods = event.modifiers()
                owner = iga.key_owner(True, where, iga.key_name(event.key(), Qt.Key),
                                      bool(mods & Qt.KeyboardModifier.ControlModifier),
                                      bool(mods & Qt.KeyboardModifier.ShiftModifier),
                                      bool(mods & Qt.KeyboardModifier.AltModifier))
                if owner and owner != "page":
                    event.accept()
                    if kind == QEvent.Type.KeyPress:
                        page = self.pages.get("IGA")
                        if page is not None and hasattr(page, "key_act"):
                            page.key_act(owner)
                    return True
            if kind == QEvent.Type.ShortcutOverride and getattr(self, "iga_on", False) and self.in_typing_zone():
                # A web page has the keyboard: letters, numbers and Tab are the page's, so claim them from the app's
                # shortcuts and they arrive as ordinary key presses. Escape, F-keys and Ctrl or Alt keys still work.
                from . import iga
                k, mods = int(event.key()), event.modifiers()
                if iga.page_keeps(k == int(Qt.Key.Key_Escape), int(Qt.Key.Key_F1) <= k <= int(Qt.Key.Key_F35),
                                  bool(mods & Qt.KeyboardModifier.ControlModifier),
                                  bool(mods & Qt.KeyboardModifier.AltModifier),
                                  bool(mods & Qt.KeyboardModifier.MetaModifier)):
                    event.accept()
                    return True
            if kind == QEvent.Type.KeyPress and self.shortcuts_live() and \
                    QApplication.activePopupWidget() is None and QApplication.activeModalWidget() is None and \
                    obj is (QApplication.focusWidget() or self) and \
                    event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
                direction = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left",
                             Qt.Key.Key_Right: "right"}.get(event.key())
                if direction is not None:
                    # A focused spectrum uses physical arrows to tune. Tab still leaves the plot.
                    if getattr(obj, "owns_tuning_arrows", lambda: False)():
                        return False
                    if self.nav(direction, from_keyboard=True):
                        return True
                elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.nav_on and \
                        not event.isAutoRepeat() and self.nav_press(from_keyboard=True):
                    return True                         # a held key presses once, as a button does
            elif kind == QEvent.Type.MouseButtonPress and self.nav_on and not self.nav_sending and \
                    ((obj.isWidgetType() and obj.window() is self) or obj is self.windowHandle()):
                self.nav_drop()                         # seen at the window first, before Qt moves the keyboard
            if event.type() == QEvent.Type.MouseButtonRelease and obj.isWidgetType() and \
                    obj.window() is self and not isinstance(obj, (QLineEdit, QPlainTextEdit, QComboBox)) and \
                    not self.in_typing_zone(obj):
                if event.button() == Qt.MouseButton.RightButton:
                    bar = self.tabs.tabBar()                 # a right-drag on the top tabs reorders them (#158)
                    if hasattr(bar, "end_right_drag") and bar.end_right_drag(event.globalPosition().toPoint()):
                        return True
                    # Qt supplies its own context event for native controls. Never
                    # navigate on release, even when a menu has just been dismissed.
                    return self.open_context_menu(event.globalPosition().toPoint(), obj)
                if event.button() == Qt.MouseButton.MiddleButton:
                    self.refresh()
                    return True
            if self._trackball_event(obj, event, kind):
                return True
            return False

        def _trackball_event(self, obj, event, kind):
            """Accessibility 'Trackball click': with it on, a LEFT button held past the threshold becomes a
            context click, a quick click stays a normal left click, and a small drag stays a left drag.
            Off by default, so nothing changes until it is turned on. True when the event has been handled."""
            if not self.settings.get("trackball_longpress") or getattr(self, "_tb_replay", False):
                return False
            if not (obj.isWidgetType() and obj.window() is self) or \
                    isinstance(obj, (QLineEdit, QPlainTextEdit, QComboBox)) or self.in_typing_zone(obj):
                return False
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._tb_press = time.monotonic()            # held back; replayed on a quick release
                self._tb_target, self._tb_pos, self._tb_global = obj, event.position(), event.globalPosition()
                return True
            if kind == QEvent.Type.MouseMove and getattr(self, "_tb_press", None) is not None:
                g = event.globalPosition()
                if clicks.is_trackball_drag(g.x() - self._tb_global.x(), g.y() - self._tb_global.y()):
                    tgt, pos, glob = self._tb_target, self._tb_pos, self._tb_global
                    self._tb_press = None                    # a drag: start a real left drag and let it run
                    self._tb_send(tgt, (QEvent.Type.MouseButtonPress,), pos, glob)
                return False
            if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton and \
                    getattr(self, "_tb_press", None) is not None:
                held_ms = (time.monotonic() - self._tb_press) * 1000.0
                self._tb_press = None
                long_ms = int(self.settings.get("trackball_longpress_ms", 500) or 500)
                if clicks.classify_click(held_ms, long_ms, True) == "right":
                    from PyQt6.QtGui import QContextMenuEvent
                    target = self._tb_target
                    point = self._tb_global.toPoint()
                    from PyQt6 import sip
                    if not sip.isdeleted(target) and target.isVisible() and target.window() is self:
                        # A synthetic hold has no platform-generated context event.
                        if not self.open_context_menu(point, target):
                            QApplication.sendEvent(target, QContextMenuEvent(
                                QContextMenuEvent.Reason.Mouse, target.mapFromGlobal(point), point))
                    return True
                # A quick click is a normal left click on what was pressed. The real press was held back, so the
                # control never entered its pressed state; a blind synthetic replay was being dropped by buttons,
                # tabs and list rows (so the Apps/games Open button and tiles never fired). Activate the control
                # the way the keyboard nav does instead, and keep raw events only for hand-drawn controls.
                self._tb_click(self._tb_target, self._tb_pos, self._tb_global)
                return True
            return False

        def _tb_click(self, obj, pos, glob):
            """Deliver a plain left click to whatever was pressed, the way nav_press does: drive a standard
            control directly (button, combo, tab, list row) so it is never swallowed, and fall back to raw
            mouse events only for a hand-drawn control. `pos` is in `obj`'s coordinates (the press point)."""
            from PyQt6.QtWidgets import QAbstractButton, QComboBox, QTabBar, QAbstractItemView
            local = pos.toPoint()
            w = obj
            while w is not None and w.isWidgetType() and w.window() is self:
                if isinstance(w, QAbstractButton):
                    w.click()
                    return
                if isinstance(w, QComboBox):
                    w.showPopup()
                    return
                if isinstance(w, QTabBar):
                    idx = w.tabAt(w.mapFrom(obj, local))
                    if idx >= 0:
                        w.setCurrentIndex(idx)
                    return
                if isinstance(w, QAbstractItemView):
                    # Let the view handle its own click signals, check boxes and tree disclosure arrows.
                    self._tb_send(obj, (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease), pos, glob)
                    return
                w = w.parentWidget()
            self._tb_send(obj, (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease), pos, glob)

        def _tb_send(self, obj, types, pos, glob):
            """Send the held-back left press/release to `obj` so it acts as an ordinary click or starts a drag.
            _tb_replay keeps our own filter out of the way while these go through."""
            from PyQt6.QtGui import QMouseEvent
            self._tb_replay = True
            try:
                for etype in types:
                    buttons = Qt.MouseButton.LeftButton if etype == QEvent.Type.MouseButtonPress \
                        else Qt.MouseButton.NoButton
                    QApplication.sendEvent(obj, QMouseEvent(etype, pos, glob, Qt.MouseButton.LeftButton,
                                                            buttons, Qt.KeyboardModifier.NoModifier))
            finally:
                self._tb_replay = False

        def start_gamepad(self):
            controls.initialise_radio_key()
            self.pad_fd, self.pad_left, self.pad_dir = controls.open_device(), b"", None
            self.pad_timer = QTimer(self)
            self.pad_timer.timeout.connect(self.pad_repeat)
            if self.pad_fd is not None:
                self.pad_notifier = QSocketNotifier(self.pad_fd, QSocketNotifier.Type.Read, self)
                self.pad_notifier.activated.connect(self.pad_read)
            self.pad_text = "Gamepad: none found." if self.pad_fd is None else "Gamepad: waiting for a button."
            self.pad_label.setText(self.pad_text)
            self.nav_on, self.nav_sending, self.nav_last, self.nav_promoted = False, False, {}, {}
            # The window is the size the desktop gives it and no bigger. Left to itself it grows to fit whatever
            # its pages ask for, and with a taller font that was 30 pixels more than the screen: the status row
            # went under the taskbar.
            from PyQt6.QtWidgets import QLayout
            if self.layout() is not None:
                self.layout().setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
            self.saver = screensaver.build(self)
            self.last_input, self.saver_woke, self.idle_pos = time.monotonic(), 0.0, None
            from . import desktop_saver
            self.desktop_idle_sync, self.desktop_idle_available = desktop_saver.build(self)
            self.desktop_idle_sync()
            self.idle_timer = QTimer(self)
            self.idle_timer.timeout.connect(self.idle_tick)
            self.idle_timer.start(5000)
            self.peek = {"peeking": False, "count": 0}
            self.peek_timer = QTimer(self)
            self.peek_timer.timeout.connect(self.peek_tick)
            self.peek_timer.setInterval(250)
            self.tabs.currentChanged.connect(lambda *_: QTimer.singleShot(0, self.nav_tab_changed))
            self.ring = navring.make(self, self.nav_ring_rect,
                                     lambda: style.TOKENS["dark" if self.theme == "dark" else "light"]["accent2"])
            self.ptt = push_to_talk.PushToTalk(self)
            audio_devices.keeper(self).start()
            QApplication.instance().installEventFilter(self)

        def pad_read(self, *_):
            events, self.pad_left = controls.read_events(self.pad_fd, self.pad_left)
            if events is None:
                self.pad_notifier.setEnabled(False)
                self.pad_timer.stop()
                self.pad_dir = None
                self.pad_label.setText("Gamepad: disconnected.")
                self.ptt.lost()
                return
            for ev in events:
                self.pad_label.setText("Gamepad: " + controls.describe(ev))
                action, pressed = controls.action_for(ev)
                if ev["kind"] == "button" and self.ptt.pad(controls.button_name(ev["number"]), bool(ev["value"])):
                    continue
                if ev["kind"] == "axis":
                    self.pad_dir = action
                    self.pad_timer.stop()
                    if action:
                        self.act(action)
                        self.pad_timer.start(controls.REPEAT_FIRST_MS)
                elif action and pressed:
                    self.act(action)

        def pad_repeat(self):
            if self.pad_dir:
                self.pad_timer.setInterval(controls.REPEAT_MS)
                self.act(self.pad_dir)
            else:
                self.pad_timer.stop()

        def yield_to_app(self, proc=None):
            """An app launched from the Apps tab is taking the screen: step aside so the compositor gives it
            the keyboard and the uConsole buttons. We minimise and drop focus; the shortcut guard then makes
            every shortcut and button a no-op until we are the active window again. When we can watch the
            launched process we come back to the front once it exits; otherwise we rely on the compositor
            refocusing us, and the guard keeps us quiet until it does."""
            self.nav_drop()
            self.clearFocus()
            self.showMinimized()
            if proc is not None and hasattr(proc, "poll"):
                self._launched = proc
                timer = getattr(self, "_launch_timer", None)
                if timer is None:
                    timer = self._launch_timer = QTimer(self)
                    timer.timeout.connect(self._launched_tick)
                timer.start(1000)

        def _launched_tick(self):
            proc = getattr(self, "_launched", None)
            if proc is None or controls.launched_exited(proc.poll()):
                if getattr(self, "_launch_timer", None) is not None:
                    self._launch_timer.stop()
                self._launched = None
                self.restore_from_app()

        def restore_from_app(self):
            """Come back to the front after a launched app has gone."""
            self.showNormal()
            self.raise_()
            self.activateWindow()

        def home_key(self, i):
            """The Home screen's soft keys: scan, rails, terminal, theme, full screen, record everything."""
            if i == 0 and "Wi-Fi" in self.names:
                self.goto(self.names.index("Wi-Fi"))
                self.start_scan()
            elif i == 1 and "Home" in self.names:
                self.home.open_rails()
            elif i == 2:
                self.toggle_drawer()
            elif i == 3:
                self.toggle_theme()
            elif i == 4:
                self.toggle_fullscreen()
            elif i == 5 and "Everything" in self.names:
                self.goto(self.names.index("Everything"))
                self.pages["Everything"].start()         # does nothing while a session is running or starting

        def goto_settings(self, sub_name):
            if "Settings" not in self.names:
                return
            self.goto(self.names.index("Settings"))
            sub = self.pages["Settings"]
            for i in range(sub.count()):
                if sub.tabText(i) == sub_name:
                    sub.setCurrentIndex(i)

        def goto(self, i):
            if 0 <= i < self.tabs.count():
                self.tabs.setCurrentIndex(i)

        def step(self, d):
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + d) % self.tabs.count())

        def open_start_screen(self):
            """Select the start screen chosen in Settings, once at launch; the first tab when it is unset
            or not shown."""
            index = start_screen_index(getattr(self, "names", ()), self.settings.get(START_SCREEN_KEY))
            if index is not None and index < self.tabs.count():
                self.tabs.setCurrentIndex(index)

        def current_name(self):
            return self.names[self.tabs.currentIndex()] if self.tabs.count() else ""

        def update_stats(self):
            if getattr(self, "names", None) and self.current_name() == "Help":
                self.refresh_help()
            """CPU, memory and friends in the bottom bar. Reads /proc, so it is cheap."""
            if hasattr(self, "update_radio_activity"):
                self.update_radio_activity()
            if hasattr(self, "dec_widget"):
                event = notify.same_event(self.dec_widget.same_alerts())
                watch = getattr(self, "alert_watch", None)
                if event and not (watch is not None and watch.enabled()):   # the watch has already announced these
                    self.notify_user("same", *event)
                if watch is not None:
                    watch.tick()
            ethernet_watch = getattr(self, "ethernet_watch", None)
            if ethernet_watch is not None:
                for event in ethernet_watch.update(notify.ethernet_carriers()):
                    self.notify_user("warnings", *event)
            if getattr(self, "edge_overlay", None) is not None:
                self.refresh_edge_ports()
            self.throttle_monitor.request()
            throttle = self.throttle_monitor.snapshot()
            self.throttled = throttle["value"]
            stats = statusbar.read_stats(self.cpu_sample, self.throttled)
            stats["throttle_last_known"] = throttle["last_known"]
            self.cpu_sample = stats["sample"]
            extra = []
            power = (self.snap or {}).get("power") or {}
            if power.get("capacity") is not None:
                state = str(power.get("status", "")).lower()
                extra.append((f"Battery {data.percent_text(power['capacity'], data.battery_estimated(self.snap))}"
                              + (" charging" if data.is_charging(power) else ""),
                              "good" if power["capacity"] >= 30 else "warn" if power["capacity"] >= 15 else "hot"))
            hidden = self.dash["status_hidden"]
            extra = [] if "battery" in hidden else extra
            if hasattr(self, "header_extra"):        # the now line and kit chips
                extra = self.header_extra(extra)
            ground = style.TOKENS["dark" if self.theme == "dark" else "light"]["bg"]
            if not getattr(self, "presentation_suspended", False):
                html = statusbar.chips_html(statusbar.chips(stats, hidden, self.theme == "dark"), extra, ground)
                if html != self.stats_label.text():      # an identical string still costs a relayout and repaint
                    self.stats_label.setText(html)
            if hasattr(self, "warn_watch"):
                state = str(power.get("status", "")).lower()
                for event in self.warn_watch.update(None, "charg" in state and "disch" not in state,   # battery: the guard
                                                    stats.get("temp"), statusbar.throttle_warning(throttle)):
                    self.notify_user("warnings", *event)

        def header_extra(self, extra):
            """Append kit chips without repeating the separate radio ticker."""
            from . import radio_snapshot
            tokens = style.TOKENS["dark" if self.theme == "dark" else "light"]
            extra = list(extra)
            if getattr(self, "alert_watch", None) is not None:
                extra.extend(self.alert_watch.chips(tokens))
            try:
                extra.extend(statusbar.kit_extra(radio_snapshot.kit_state(self), tokens))
            except Exception:
                logging.getLogger(__name__).debug("kit chips unavailable", exc_info=True)
            return extra

        def check_steamlink(self):
            now = time.monotonic()
            if self._steamlink_checked_at is None or now - self._steamlink_checked_at >= 8:
                self._steamlink_checked_at = now
                usb = ((self.snap or {}).get("rails") or {}).get("USB")
                steamlink_hint.check(self, strong_card_present=self.settings.get("steamlink_card_seen", False),
                                     rail_on=usb != "off", open_rails=lambda: self.home_key(1))

        def update_footer(self, *_):
            if not hasattr(self, "foot"):
                return
            dialog = QApplication.activeModalWidget() or QApplication.activePopupWidget()
            hint = focusnav.control_hint("", dialog=True) if dialog is not None else ""
            if dialog is None:
                from PyQt6.QtWidgets import QAbstractSpinBox
                w = QApplication.focusWidget()
                while w is not None and w is not self and not hint:
                    if w.window() is not self or not w.isVisible() or not w.isEnabled():
                        break
                    if isinstance(w, QAbstractButton):
                        kind = "toggle" if w.isCheckable() else "button"
                    elif isinstance(w, QComboBox):
                        kind = "combo"
                    elif isinstance(w, QLineEdit) and isinstance(w.parentWidget(), QAbstractSpinBox):
                        kind = "spin"
                    else:
                        kind, _, _ = self.nav_kind(w)
                        if kind == "other" and self.nav_on and (
                                hasattr(w, "nav_activate") or focusnav.custom_clickable(type(w))):
                            kind = "custom"
                    hint = focusnav.control_hint(kind, navigating=self.nav_on)
                    w = w.parentWidget()
            text = self.message or hint or data.footer_for(self.current_name(), self.tabs.count(), self.live)
            if self.foot.text() != text:
                self.foot.setText(text)
                self.foot.setToolTip(text)
            self.status_frame.layout().setStretchFactor(self.foot, 2 if hint else 1)

        def update_radio_activity(self):
            """Read only the held receiver and decoder state on the existing status tick."""
            from . import radio_snapshot
            if self.presentation_suspended:
                return
            try:
                state = radio_snapshot.now_state(self)
            except Exception:
                logging.getLogger(__name__).debug("radio status unavailable", exc_info=True)
                state = {}
            self.radio_activity.set_state(state)

        # ---- global playback drawer
        def media_page(self):
            """The Media tab's widget when the feature is on, else None. It carries the playback seam (#370)."""
            if not getattr(self, "media_on", False):
                return None
            from . import media
            return getattr(self, "pages", {}).get(media.TAB)

        def sync_mini_player(self, *_):
            drawer = getattr(self, "nowplaying", None)
            if drawer is None:
                return
            if self.presentation_suspended:
                self.mini_timer.stop()
                return
            if not self.mini_timer.isActive():
                self.mini_timer.start()
            page = self.media_page()
            pages = getattr(self, "pages", {})
            drawer.sync(page, pages.get("Radio"), self.current_name(), pages.get("SDR"))
            # Reuse the drawer snapshot, including paused/stopped ownership of the SDR.
            self.radio_activity.set_motion(not self.settings.get("reduce_motion"))
            self.radio_activity.set_playback(drawer.sources.get("Radio", (None, None))[1])

        # ---- background work
        def bg(self, fn, signal):
            threading.Thread(target=lambda: signal.emit(fn()), daemon=True).start()

        def watch_rails_mark(self):
            """Refresh at once when a rail is switched somewhere else (the tray, the command line). aiov2_ctl
            replaces a small file each time; a replaced file drops out of the watcher, so it is put back."""
            from PyQt6.QtCore import QFileSystemWatcher
            path = data.rails_stamp_path()
            self.rails_watcher = QFileSystemWatcher(self)
            self.rails_kick = QTimer(self)
            self.rails_kick.setSingleShot(True)
            self.rails_kick.setInterval(300)                        # one refresh for a burst of switches
            self.rails_kick.timeout.connect(self.refresh_marked)

            def arm():
                if not os.path.exists(path):
                    try:
                        open(path, "a").close()
                    except OSError:
                        return
                if path not in self.rails_watcher.files():
                    self.rails_watcher.addPath(path)

            def changed(_path):
                QTimer.singleShot(200, arm)
                self.rails_kick.start()

            self.rails_watcher.fileChanged.connect(changed)
            arm()

        def refresh_marked(self):
            """A rail was switched elsewhere. If a refresh is running it may already have read the old state, so
            one more is remembered and runs as soon as that one ends."""
            if self.busy:
                self.follow_up.remember()
                if self.busy or not self.follow_up.take():    # it ended this instant: its worker may have taken it
                    return
            self.refresh()

        def refresh(self):
            if getattr(self, "_handoff_pending", False):
                return
            name = self.current_name() if getattr(self, "names", None) else None
            if name in ("Apps", "Media") and name in self.pages:
                self.pages[name].refresh()
            if self.busy:
                return
            self.busy = True
            self.follow_up.take()                              # one starting now reads the board after the switch

            def work():
                try:
                    snap = data.fetch_snapshot()
                    if not _refresh_emit(self.bridge, "got", snap):
                        return
                    companions = data.fetch_companions(snap.status)
                    # While the live display holds the port the Flipper is only asked for its status now and
                    # then, so this refresh does not sit waiting for the port every time.
                    streaming = getattr(self.live_stream, "proc", None) is not None
                    probe = flipper_panel.probe_now(streaming, self.flip_probed, time.monotonic())
                    if probe:
                        self.flip_probed = time.monotonic()
                        if streaming:
                            self.pause_stream()
                    if not _refresh_emit(self.bridge, "flipper", data.companion_status(companions, probe)):
                        return
                    if not _refresh_emit(self.bridge, "comps", companions):
                        return
                    _refresh_emit(self.bridge, "radios", data.fetch_radios())
                finally:
                    self.busy = False
                    if self.follow_up.take():                  # a rail was switched meanwhile: look again
                        _refresh_emit(self.bridge, "again")

            threading.Thread(target=work, daemon=True).start()

        def start_scan(self):
            self.wifi_panel.scan()

        def toggle_live(self):
            if not self.flip_shown:
                return
            self.live = not self.live
            if self.live:
                self.live_timer.start(LIVE_MS)
                self.grab_frame()
            else:
                self.live_timer.stop()
                self.pause_stream()
            self.flip_panel.sync_live(self.live)
            self.update_footer()

        def grab_frame(self):
            """Keep the live display fed. One `screen --stream` run shows every changed frame as it arrives;
            the timer starts the next run when one ends. While the Flipper tab is running a command no run is
            started, so the command gets the port. An aiov2_ctl too old to stream falls back to one PNG a tick."""
            if self.frame_busy or getattr(self.flip_panel, "busy", False):
                return
            self.frame_busy = True
            stream = self.live_stream

            def work():
                try:
                    if not stream.unsupported:
                        count = stream.run(self.post_bits)
                        if not stream.unsupported:
                            if not count and not stream.stopped:
                                self.bridge.frame.emit("")
                            return
                    path = data.fetch_flipper_png(self.tmpdir)
                    self.bridge.frame.emit(path or "")
                finally:
                    self.frame_busy = False

            threading.Thread(target=work, daemon=True).start()

        def pause_stream(self):
            """End the running live display stream now, so another Flipper command can have the port."""
            self.live_stream.stop()

        def post_bits(self, bits):
            """From the stream's thread: hand the newest frame to the window. Frames that arrive faster than
            the window draws them are dropped, so only the newest is ever drawn."""
            self.latest_bits = bits
            if not self.bits_queued:
                self.bits_queued = True
                self.bridge.bits.emit()

        # ---- display
        def show_bits(self):
            self.bits_queued = False
            bits = self.latest_bits
            if self.live and bits:
                pix = QPixmap.fromImage(flipper_panel.frame_image(bits))
                w, h = data.fit_frame(pix.width(), pix.height(), self.flip_img.width(), self.flip_img.height())
                self.flip_img.setPixmap(pix.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                   Qt.TransformationMode.FastTransformation))

        def show_frame(self, path):
            if not path and not self.live:
                return                                  # the display was switched off while a run was ending
            pix = QPixmap(path) if path else QPixmap()
            if pix.isNull():
                self.flip_img.setText("No frame from the Flipper.")
            else:
                w, h = data.fit_frame(pix.width(), pix.height(), self.flip_img.width(), self.flip_img.height())
                self.flip_img.setPixmap(pix.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                   Qt.TransformationMode.FastTransformation))

        def show_scan(self, scan):
            self.wifi_panel.show_scan(scan)
            self.activity.add(f"Wi-Fi scan finished: {len((scan or {}).get('networks') or [])} networks")

        def flag(self, key):
            return self.settings.get(key)

        def refresh_edge_ports(self):
            self.edge_overlay.refresh_ports(self.settings, edge_power(self))

        def sync_edge_glow(self):
            from . import edge_glow

            enabled = bool(self.settings.get("edge_glow", True))
            use_theme = bool(self.settings.get("edge_glow_theme", True))
            overlay = getattr(self, "edge_overlay", None)
            if overlay is not None and enabled and getattr(self, "_edge_glow_theme", None) == use_theme:
                return
            if overlay is not None:
                overlay.hide()
                overlay.deleteLater()
                self.edge_overlay = None
            if enabled:
                self.edge_overlay = edge_glow.build(self, use_theme=use_theme)
                self._edge_glow_theme = use_theme
                self.refresh_edge_ports()

        def set_flag(self, key, value):
            self.settings[key] = bool(value)
            saved = data.save_settings(dict(data.load_settings(), **{key: bool(value)}))
            if key == "online_album_art":
                media = self.media_page()
                if hasattr(media, "update_artwork"):
                    media.update_artwork()
            if key == "trackball_left_click":
                self.trackball_left_click = bool(value)
            if key == "debug_log":
                reports.write_log("logging turned " + ("on" if value else "off"), True)
            if key == "occupancy_on" and not value:
                self.pages["Occupancy"].stop()
            if key == "mqtt_bridge" and not value and getattr(self, "mqtt_bridge", None) is not None:
                self.mqtt_bridge.stop()
            if key == "webaccess_enabled" and not value:
                # Fail closed: when the gate goes off, shut the running listener itself, not just the
                # refresh timer. Leaving the tab only stops the timer, so the server could stay up.
                from . import webaccess_panel
                page = self.pages.get("Web access")
                wa = getattr(page, "wa", None)
                if wa is not None:
                    webaccess_panel.stop(wa)
                self.webaccess_off()
            if key in ("satpass_on", "occupancy_on", "favourites_on", "files_notes_on", "webaccess_enabled", "offline_tiles",
                       "radio_tab", "decoders_tab", "transmit_tab", "map_tab", "comms_plan_on", "open_windows_on"):
                self.rebuild_tabs()                             # an eager opt-in tab appears or goes on its toggle
            if key == "security_tools":
                from . import sectools_panel
                sectools_panel.sync(self, self.tools_page)
            if key == "tool_index_on":
                from . import tools_panel
                tools_panel.sync_index(self, self.tools_page)
            if key == "squelch_on":
                self.sync_squelch()
            if key == "edge_glow_v2" and getattr(self, "edge_overlay", None) is not None:
                self.refresh_edge_ports()
            if key in ("edge_glow", "edge_glow_theme"):
                sync = getattr(self, "sync_edge_glow", None)
                if sync is not None:
                    sync()
            if key == "library_on":
                self.sync_optional_tabs()                       # a lazy tab, re-read then reconcile

            # Do not undo live changes such as revoking web access on a failed save.
            if saved is False:
                self.say("Setting changed, but save unconfirmed. Recheck after restart.", 12)

        def set_refresh_seconds(self, seconds):
            interval = int(seconds)
            if data.save_settings(dict(data.load_settings(), refresh_s=interval)) is False:
                self.say("Could not confirm the refresh interval. Keeping the current timer. Try again.", 10)
                return False
            self.refresh_seconds = interval
            self.settings["refresh_s"] = interval
            self.timer.start(interval * 1000)
            return True

        def apply_feature(self, hex_colour):
            """Switch the feature colour in the tokens and on the Home screen. Returns the colour used."""
            hx = style.set_feature(hex_colour)
            pixel.set_accent(hx, style.TOKENS["dark"]["accent2"])
            self.feature = hx
            return hx

        def feature_colour(self):
            return getattr(self, "feature", style.TOKENS["dark"]["accent"])

        def set_feature_colour(self, hex_colour, save=False):
            """Change the feature colour live. The restyle is held back a moment so a drag stays smooth."""
            self.apply_feature(hex_colour)
            if save:
                values = data.load_settings()
                values["accent"] = self.feature
                if data.save_settings(values) is False:
                    self.say("Colour applied for this session. Save unconfirmed. Choose it again to retry.", 10)
                else:
                    self.settings["accent"] = self.feature
            timer = getattr(self, "feature_timer", None)
            if timer is None:
                timer = self.feature_timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(self.restyle)
            timer.start(0 if save else 120)

        def restyle(self):
            self.set_theme()
            style.crisp_fonts(self)
            home = self.pages.get("Home")
            if home is not None:
                home.refresh_palette()
            self.update()

        def set_theme_choice(self, choice):
            values = data.load_settings()
            if choice is None:
                values.pop("theme", None)
            else:
                values["theme"] = choice
            if data.save_settings(values) is False:
                self.say("Could not confirm the theme was saved. Keeping the current theme.", 10)
                return
            self.saved_theme = choice
            self.set_theme()

        def show_flipper(self, status):
            if status and status.get("absent"):                 # unplugged: its tab and its details go
                self.flip_status = {}
                self.flipper_found = False
                if self.flip_shown:
                    self.flip_shown = False
                    data.invalidate_radios()   # Flipper gone: its Marauder board may have gone with it; re-read radios
                    if self.live:
                        self.toggle_live_off()
                    self.rebuild_tabs()
                return
            self.flip_status = status or self.flip_status
            if not status:
                return      # the probe failed (port busy, timeout) but it is still plugged in: keep what we showed
            lines = data.flipper_lines(status)
            note = flipper_panel.mode_note(status)             # what mode it is in and why there is not more detail
            found = bool(lines) or bool(note) or bool(status.get("mode"))
            self.flip_panel.update_status(status, lines)
            self.flipper_found = found
            if found != self.flip_shown:
                self.flip_shown = found
                if not found and self.live:
                    self.toggle_live_off()
                data.invalidate_radios()       # Flipper appeared or went: re-read radios so the Marauder tab tracks it
                self.rebuild_tabs()

        def toggle_live_off(self):
            self.live = False
            self.live_timer.stop()
            self.pause_stream()
            self.flip_panel.sync_live(False)

        def set_dashboard(self, cfg):
            self.dash = dashboard.normalize(cfg)
            data.save_settings(dict(data.load_settings(), dashboard=self.dash))
            self.update_stats()          # the status bar reflects a changed status_hidden straight away
            self.dash_refresh()

        def paintEvent(self, event):
            p = QPainter(self)
            dark = self.theme == "dark"
            tok = style.TOKENS["dark" if dark else "light"]
            flat = style.background_fill(self.settings.get("background"), self.theme)
            # Only the dirty part: a button's animation frame or hover repaints a small strip, not the window.
            # Qt already clips to the update region; this also skips the tiles and pixels outside it.
            x, y, w, h = self._paint_box(event)
            if flat:
                p.fillRect(x, y, w, h, QColor(flat))
            else:
                self._paint_tiled(p, x, y, w, h, dither.gradient_tile(self.height(), tok["bg"], skin.mix(tok["bg"], tok["accent"], 0.65 if dark else 0.7)))
            if style.spectral_on() and not style.HIGH_CONTRAST and spectral_style.look_has("stars", style.SPECTRAL):
                # Orbiter's still starfield: drawn once per window size into a cached pixmap, then one blit
                self._paint_part(p, x, y, w, h, spectral_style.starfield_pixmap(self.width(), self.height(), tok["text"]))
            p.end()

        def _paint_box(self, event):
            """(x, y, w, h) of the event's dirty rect inside the window; the whole window when there is none."""
            whole = self.rect()
            rect_of = getattr(event, "rect", None)
            r = rect_of().intersected(whole) if callable(rect_of) else whole
            if r.isEmpty():
                r = whole
            return r.x(), r.y(), r.width(), r.height()

        @staticmethod
        def _paint_tiled(p, x, y, w, h, tile):
            """drawTiledPixmap over (x, y, w, h) with the tile phase anchored at the window origin, as a
            full-window tiling would have it."""
            tw, th = tile.width(), tile.height()
            if tile.devicePixelRatio() != 1 or tw <= 0 or th <= 0:
                p.save()
                p.setClipRect(x, y, w, h)
                p.drawTiledPixmap(0, 0, x + w, y + h, tile)
                p.restore()
                return
            p.drawTiledPixmap(x, y, w, h, tile, x % tw, y % th)

        @staticmethod
        def _paint_part(p, x, y, w, h, pixmap):
            """The (x, y, w, h) part of a window-sized pixmap drawn at the origin."""
            if pixmap.devicePixelRatio() != 1:
                p.save()
                p.setClipRect(x, y, w, h)
                p.drawPixmap(0, 0, pixmap)
                p.restore()
                return
            w = min(w, pixmap.width() - x)
            h = min(h, pixmap.height() - y)
            if w > 0 and h > 0:
                p.drawPixmap(x, y, pixmap, x, y, w, h)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            if self.saver_showing():
                self.saver.setGeometry(self.rect())
            if hasattr(self, "drawer"):
                self.drawer.reposition()
            drawer = getattr(self, "nowplaying", None)
            if drawer is not None:
                drawer.reposition()
            if getattr(self, "tour_overlay", None) is not None:
                QTimer.singleShot(0, self.refresh_tour_geometry)

        def refresh_tour_geometry(self):
            if self.tour_overlay is not None:
                from .tour import GENERAL, section_available
                overlay = self.tour_overlay
                if not overlay.follows_tabs and (overlay.original_tab != self.current_name() or (
                        overlay.section != GENERAL and not section_available(self, overlay.section))):
                    overlay.dismiss()
                else:
                    overlay.refresh_geometry()

        def ask(self, text):
            from . import dialogs
            return dialogs.confirm(self, text)

        def ask_which(self, text, title, options):
            from . import dialogs
            return dialogs.which(self, text, title, options)

        def arbitrate_rail(self, name, on):
            """Switch a rail for the tab arbitration without re-prompting (sdr_sync already asked).
            The periodic battery guard still governs the board, and a rail-on still defers on low
            battery exactly as a manual toggle would. Remembers rails the app turned on itself so a
            user-locked rail is never auto-turned-off later."""
            if self.rail_busy or name not in ((self.snap or {}).get("rails") or {}):
                return
            if (self.snap["rails"][name] == "on") == bool(on):
                return
            if on:
                self.auto_rails.add(name)
            else:
                self.auto_rails.discard(name)
            self.run_rail_job(f"Turning {data.RAIL_LABEL[name]} {'on' if on else 'off'}...",
                              lambda: data.set_rail(name, bool(on))[1])

        def toggle_rail(self, name, *, agreed=False):
            """`agreed` when the caller has already asked, with the same warning in its question."""
            if self.rail_busy or name not in ((self.snap or {}).get("rails") or {}):
                return
            turning_on = self.snap["rails"][name] != "on"
            self.auto_rails.discard(name)          # a hand toggle means the user owns this rail now
            warn = data.rail_warning(name, turning_on, self.snap, self.radio_result, self.flip_shown)
            if warn and not agreed and not self.ask(warn + " Continue?"):
                return
            if self.rail_busy or (self.snap.get("rails") or {}).get(name) != ("off" if turning_on else "on"):
                return
            if name == "SDR" and not turning_on:
                # Cancel even an in-flight SDR start and forget the background owner before
                # the rail changes and the tab strip is rebuilt.
                self.pending_ghost_station = None
                getattr(self, "res_held", {}).pop("sdr", None)
                self.sdr_off()
            self.run_rail_job(f"Turning {data.RAIL_LABEL[name]} {'on' if turning_on else 'off'}...",
                              lambda: data.set_rail(name, turning_on)[1])

        def measure_rail(self, name):
            if self.rail_busy or name not in ((self.snap or {}).get("rails") or {}):
                return
            if not self.ask(data.measure_warning(name) + " Continue?"):
                return

            if name not in (self.snap.get("rails") or {}):
                return

            def job():
                import time as _t
                result = data.measure_rail(name)
                if not result:
                    return f"Measuring {data.RAIL_LABEL[name]} failed. The rail was left as aiov2_ctl found it."
                when = _t.strftime("%d %b %H:%M")
                data.save_rail_power(name, result, when)
                self.rail_cache = data.load_rail_power()
                return f"{data.RAIL_LABEL[name]}: {result['delta']:+.2f} W ({result['off']:.2f} to {result['on']:.2f} W)."

            self.run_rail_job(f"Measuring {data.RAIL_LABEL[name]} (about 10 seconds)...", job)

        def run_rail_job(self, message, fn):
            self.rail_busy = True
            self.say(message, 30)

            def work():
                try:
                    note = fn()
                finally:
                    self.rail_busy = False
                self.bridge.railop.emit(note)

            threading.Thread(target=work, daemon=True).start()

        def rail_done(self, note):
            self.say(note, 8)
            data.invalidate_radios()       # a rail just switched: re-read the radios on the refresh below, not from cache
            self.refresh_marked()

        def show_radios(self, result):
            self.radio_result = result                      # the Home radio cards read this
            steamlink_hint.remember_card(self, result)
            self.update_marauder(result)

        def update_marauder(self, result):
            """Show the Marauder tab only while the Flipper's board is listed. A scan holds the
            port, so a poll that cannot see the board during a scan must not hide the tab."""
            if data.marauder_present(result):
                shown = True
            elif not (result or {}).get("radios") or self.marauder_busy():
                return
            else:
                shown = False
            if shown != self.marauder_shown:
                self.marauder_shown = shown
                self.rebuild_tabs()
                late = getattr(self, "late_tab", "")
                if late in self.names:
                    self.late_tab = ""
                    self.tabs.setCurrentIndex(self.names.index(late))

        def show_comps(self, result):
            if result != getattr(self, "comp_result", None):
                self.comp_result = result
                self.rebuild_tabs()

        def display_snapshot(self):
            """For presentation only. Hardware decisions read self.snap, which clears on failure."""
            return self.last_good_snapshot.status if self.last_good_snapshot is not None else {}

        def show_snapshot_details(self):
            box = QMessageBox(self)
            box.setWindowTitle("Board status")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(self.snapshot_button.accessibleDescription())
            box.exec()

        def show_snapshot(self, result):
            from . import position
            if position.gps_rail_on(self.snap) and not position.gps_rail_on(result.status):
                # The last position consumer may be hidden throughout an off/on cycle.
                position.shared(self).forget()
            first_current = not self.snap and bool(result.status)
            snap = self.snap = result.status
            self._edge_snapshot_time = -float("inf") if result.error else time.monotonic()
            if not result.error:
                self.last_good_snapshot = result
            details = result.label(self.last_good_snapshot)
            self.snapshot_button.setText(result.compact_label(self.last_good_snapshot))
            self.snapshot_button.setToolTip(details)
            self.snapshot_button.setAccessibleDescription(details)
            self.run_battery_guard(snap)
            size = data.known_wh_per_percent(snap)             # the pack's size, when the kernel reports it:
            if size and not self.runtime.known:                # it beats anything learned by watching, always
                self.runtime.use_known_size(size)
            self.runtime.feed((snap or {}).get("power"))
            want = getattr(self, "pending_tab", "")
            if want and isinstance(want, str):     # --tab; a tuple is a link waiting for its rail (rail_links)
                self.pending_tab = ""
                self.rebuild_tabs()
                top, _, subname = want.partition("/")
                if top in data.MERGED_TABS and self.open_tab(top):
                    top = data.MERGED_TABS[top]
                if top not in self.names:
                    self.late_tab = top  # a tab that appears once the radios are known
                if top in self.names:
                    self.tabs.setCurrentIndex(self.names.index(top))
                    inner = self.pages.get(top)
                    if subname and hasattr(inner, "count"):
                        for i in range(inner.count()):
                            if inner.tabText(i) == subname:
                                inner.setCurrentIndex(i)
            for name, label in self.ant_text.items():               # the standalone antenna tabs
                label.setText("\n".join(data.antenna_lines(name, self.display_snapshot())))
            previous_names = self.names
            self.rebuild_tabs()
            if first_current and self.names == previous_names:
                self.sdr_sync()
            self.resume_ghost_station()
            if not snap:
                return
            rails_now = (snap or {}).get("rails") or {}
            if self.prev_rails is not None:
                for name, state_ in rails_now.items():
                    if self.prev_rails.get(name) not in (None, state_):
                        self.notify_user("rails", f"{data.RAIL_LABEL.get(name, name)} {state_}", "", "info")
            self.prev_rails = dict(rails_now)
            self.mesh_hub.sync()

        def restart_ops(self):
            from . import relaunch
            return relaunch.request(self, QApplication.instance())

        def closeEvent(self, event):
            files = self.pages.get("Files")
            if files is not None and not files.lock_for_exit():
                event.ignore()
                return
            if self.tour_overlay is not None:
                self.tour_overlay.window_closing()
            self._closing = True
            self.ptt.let_go(False)
            if getattr(self, "squelch", None) is not None:
                self.squelch.shutdown()              # the microphone, the voice and any question
            # Qt can retain a closed window while another one is already handling input.
            # Only detach after the Files page has accepted the exit.
            QApplication.instance().removeEventFilter(self)
            for name in ("timer", "idle_timer", "peek_timer", "_launch_timer", "feature_timer"):
                timer = getattr(self, name, None)
                if timer is not None:
                    timer.stop()
            if getattr(self, "mqtt_bridge", None) is not None:
                self.mqtt_bridge.stop()
            self.sync_presentation()
            transfer = getattr(self, "_handoff", None)
            if transfer is not None:
                transfer.cancel()
            self.pages["Web access"].shutdown()
            self.stat_timer.stop()
            self.throttle_monitor.close()
            if getattr(self, "saver", None) is not None:
                self.saver.stop()
            self.pages["Occupancy"].stop()
            self.pages["Everything"].shutdown()               # a running session gets its last line written
            for listener in closing_listeners(self):            # each stop saves its log and frees its radio
                try:
                    listener.stop()
                except Exception:
                    pass                                        # one that fails to stop must not block the rest
            self.radio_off()
            for stop in (self.satpass_off, self.credits_off, self.favourites_off, self.files_off,
                         self.webaccess_off, self.toolindex_off, self.tiles_off,
                         getattr(getattr(self, "alert_watch", None), "close", None)):
                if stop is not None:
                    try:
                        stop()                                  # each deactivate is idempotent and frees its timer
                    except Exception:
                        pass
            self.sdr_off()
            self.gps_off()
            self.lora_off()
            self.marauder_off()
            self.drawer.shutdown()
            self.mesh_hub.stop()
            self.live_timer.stop()
            self.pause_stream()
            self.pad_timer.stop()
            if self.pad_fd is not None:
                self.pad_notifier.setEnabled(False)             # first, or Qt warns that its socket has gone
                os.close(self.pad_fd)
                self.pad_fd = None
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            super().closeEvent(event)

    return Window()


def finish(code, streams=None, leave=os._exit):
    """End the program once the window has gone. Everything the app saves or stops, it saves and stops in the
    window's closeEvent, which has run by now. What would follow is Qt and Python each taking the same objects
    apart from their own side, in an order neither controls, and on the uConsole that ended in a segmentation
    fault more often than not: after the window had closed, so nothing was lost, but it is still a crash. There
    is nothing left that is worth it, so what has been printed is flushed and the program leaves at once.
    The jobs registered to run as Python ends are deliberately not run: PyQt's own is one of them, and running
    them here brought the crash straight back (4 of 6 exits on the uConsole). The vault locks in closeEvent. Another hook is the
    radio's, which stops its helper programs; closeEvent has already done that through sdr_off, and those
    helpers are started so that they end with this program in any case."""
    for stream in (sys.stdout, sys.stderr) if streams is None else streams:
        try:
            stream.flush()
        except Exception:
            pass                                    # a closed or broken pipe must not stop the program leaving
    leave(int(code or 0))


def main(plugin_registry=None):
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import QTimer
    from . import ace_sounds, iga, single_instance, splash, startup
    if iga.wanted():                                      # only with the IGA browser installed; loads nothing
        iga.prepare_app()
        from pathlib import Path
        from . import launchers
        try:
            launchers.refresh_iga(Path(__file__).resolve().parent.parent)
        except (OSError, ValueError) as exc:
            print(f"Could not refresh the IGA launcher: {exc}", file=sys.stderr)
    app = QApplication(sys.argv)
    # Single instance: the QApplication exists now, so a second launch can leave cleanly. If a copy is already
    # running, ask it to come to the front and exit WITHOUT building a window (no dongle fight, no second core
    # pegged). Otherwise take the lock for this process's lifetime; the server is kept on `app` so it is not
    # garbage-collected and is torn down with the app.
    lock_name = single_instance.server_name()
    if single_instance.signal_existing(lock_name):
        print("uConsole Ops is already running; bringing it to the front.", file=sys.stderr)
        return 0
    try:
        handoff.enter_mode("app")
    except Exception as exc:
        print(f"Could not acquire GPS/LoRa ownership: {exc}", file=sys.stderr)
        return 1
    holder = {"win": None}
    app._single_instance_server = single_instance.start_server(lock_name)
    from . import kit_test, squelch_control
    single_instance.serve_raise_requests(app._single_instance_server, lambda: holder["win"],
                                         lambda text: (squelch_control.request(holder["win"], text)
                                                       or kit_test.request(holder["win"], text)))
    startup_result = startup.repair()                    # an older version wrote a file the desktop refuses
    full = startup.wants_fullscreen(sys.argv)            # opened at login in full screen (Settings > General)
    # Building the window takes most of a second: put the loading screen up first, so something shows at once.
    loading = splash.show(app, full) if splash.wanted(sys.argv) else None
    try:
        win = build_window() if plugin_registry is None else build_window(plugin_registry=plugin_registry)
    except Exception as exc:
        handoff.destination_failed(exc)
        raise
    ace_sounds.install(win)
    win.startup_result = startup_result
    holder["win"] = win                                  # the running window a later launch is told to raise
    win.resize(720, 640)
    if "--tab" in sys.argv:
        win.pending_tab = sys.argv[sys.argv.index("--tab") + 1] if len(sys.argv) > sys.argv.index("--tab") + 1 else ""
    if full:
        win.showFullScreen()
    else:
        win.showMaximized()
    def ready():
        try:
            handoff.destination_ready()
        except handoff.HandoffError as exc:
            print(f"Handoff cancelled: {exc}", file=sys.stderr)
            win.close()
            app.exit(1)
    QTimer.singleShot(0, ready)
    if loading is not None:
        QTimer.singleShot(250, loading.close)             # once the window has had time to draw over it
    from . import relaunch
    code = app.exec()
    finish(relaunch.after_loop(win, app, code))


if __name__ == "__main__":
    sys.exit(main())

