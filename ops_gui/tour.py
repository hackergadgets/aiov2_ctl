"""A lightweight, modal spotlight over the existing window (no screen capture)."""

from dataclasses import dataclass

from PyQt6 import sip
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QPainter, QPen, QRegion
from PyQt6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit,
                             QTabWidget, QVBoxLayout, QWidget)

from . import ace_controls, data, focusnav, helpview, style
from .tour_keys import close_key, size_tour_keys

SEEN_KEY = "guided_tour_seen"


def should_show(settings):
    return settings.get(SEEN_KEY) is not True


def remember_seen(settings):
    """Merge into the latest settings, as other window preferences do."""
    if data.save_settings(dict(data.load_settings(), **{SEEN_KEY: True})):
        settings[SEEN_KEY] = True
        return True
    return False


@dataclass(frozen=True)
class Step:
    title: str
    text: str
    target: str
    # Widget attribute paths, or a named control within the section.
    controls: tuple[str, ...] = ()


GENERAL = "general"
HOME_STEPS = (
    Step("Power rails", helpview.TAB_PURPOSE["Home"], "rack_panel"),
    Step("Vitals", helpview.TOUR_GUIDANCE["Vitals"], "vitals_panel"),
    Step("Live features", helpview.TOUR_GUIDANCE["Live features"], "tiles"),
    Step("Depth controls", helpview.TOUR_GUIDANCE["Depth controls"], "keys"),
)

# Each section starts with its Help description. Further steps identify controls
# on that page; unavailable controls (including inactive inner tabs) are omitted.
SECTION_STEPS = {
    "Home": HOME_STEPS,
    "Shortcuts": (
        Step("Tiles", "Press a tile to open its tab. An empty tile lets you choose one.", "controls", ("scroll",)),
        Step("Edit", "Choose Edit to assign, move or clear a tile, add a row or reset the grid.", "controls", ("edit",)),
    ),
    "Everything": (
        Step("Recording", "Start a recording or bookmark a moment in the session.", "controls", ("go", "mark")),
        Step("Export", "Save the recorded readings as a CSV or bundle.", "controls", ("export", "bundle")),
    ),
    "Wi-Fi": (
        Step("Survey views", "Choose between the networks, channels and other survey views.", "subtabs"),
        Step("Survey", "Choose a radio and band, then start a scan.", "controls", ("radio", "band", "scan_b")),
        Step("Networks", "Filter and inspect the survey results.", "controls", ("find", "table")),
    ),
    "Bluetooth": (
        Step("Scan", "Start scanning for nearby devices and save the log.", "controls", ("go", "export")),
    ),
    "Network": (
        Step("Discovery", "Refresh the connection or listen for neighbouring devices.", "controls", ("refresh_b", "listen_b")),
        Step("Neighbours", "Inspect the devices discovered on your network.", "controls", ("table",)),
    ),
    "Power": (
        Step("Power checks", "Review findings and copy the report.", "controls", ("findings", "copy_b")),
    ),
    "GPS": (
        Step("GPS views", "Choose the live GPS view or review your recorded data.", "subtabs"),
        Step("Satellite readings", "Inspect the satellite positions and signal strengths.", "controls", ("live.sky", "live.bars", "sky", "bars")),
        Step("Waypoints", "Copy your coordinates or save a waypoint.", "controls", ("live.copy_b", "live.save_b", "copy_b", "save_b")),
    ),
    "LoRa": (
        Step("Mesh views", "Choose between the mesh, messages and radar views.", "subtabs"),
        Step("Nodes", "Choose a channel and inspect the nodes heard on the mesh.", "controls", ("mesh.channel", "mesh.table", "channel", "table")),
        Step("Messages", "Read the message history and enter a message.", "controls", ("mesh.feed", "mesh.entry", "feed", "entry")),
    ),
    "Occupancy": (
        Step("Sweep", "Choose a range and start a sweep. Stop it before using another receiver.",
             "controls", ("start_btn", "stop_btn")),
        Step("History", "Reopen a saved sweep to compare activity by time and frequency.", "page"),
    ),
    "SDR": (
        Step("Spectrum", "Inspect signals across the tuned band in the spectrum and waterfall.", "controls", ("view",)),
        Step("Tuning", "Choose a band or station and scan for signals.", "controls", ("band", "preset", "scan_btn")),
    ),
    "Radio": (
        Step("Tuner", "Use the dial to tune the receiver and check the current station.", "controls", ("dial", "station")),
        Step("Save station", "Save the tuned station to your favourites.", "controls", ("save",)),
    ),
    "Marauder": (
        Step("Scan", "Choose the scan mode and duration, then start a scan.", "controls", ("mode", "length", "go")),
        Step("Results", "Inspect the scan results and output.", "controls", ("table", "feed")),
    ),
    "Flipper": (
        Step("Companion tools", "Choose a tool in the Flipper's own tab strip.", "subtabs"),
    ),
    "Satellites": (
        Step("Passes", "Select an upcoming pass and tune to it.", "controls", ("list", "tune_b")),
    ),
    "Favourites": (
        Step("Saved entries", "Select an entry to open its saved frequency, channel or place.", "controls", ("list",)),
    ),
    "Comms plan": (
        Step("Sections", "Choose the PACE plan, check-ins, contacts, repeaters or channels.", "controls",
             ("pace_b",)),
        Step("Entries", "Press Enter on a line to change it, or on a channel to listen to it.", "controls",
             ("list",)),
    ),
    "Files": (
        Step("Files and notes", "Choose a folder, select a file and read its contents.", "controls", ("folder", "list", "view")),
    ),
    "Windows": (
        Step("Open windows", "Choose Switch or Close on a window's card.", "page"),
    ),
    "Offline maps": (
        Step("Save an area", "Estimate the tile count before saving an area.", "controls", ("estimate_btn", "download_btn")),
    ),
    "Web access": (
        Step("Phone access", "Choose how long to open the status page.", "controls", ("duration", "toggle")),
    ),
    "Tools": (
        Step("Tool groups", "Choose Utilities, Checks or Room check to find a tool.", "subtabs"),
    ),
    "Settings": (
        Step("Settings categories", "Choose a category to find its settings.", "subtabs"),
    ),
    "Help": (
        Step("Filter Help", "Search the shortcuts, tab descriptions and companion status.", "search"),
    ),
    "Tool index": (
        Step("Search tools", "Enter a tool name or search term to filter the index.", "search"),
    ),
    "Map": (Step("Map controls", "Zoom or switch to the satellite view.", "buttons", ("+", "-", "Satellite")),),
    "Decoders": (Step("Decoder tools", "Start a ready decoder to inspect its output.", "buttons", ("Start",)),),
    "Transmit": (Step("Frame builders", "Preview the frame before sending.", "buttons", ("Preview (dry run)",)),),
    "Apps": (Step("Installed apps", "Choose an app and use Open to launch it.", "buttons", ("Open", "Look again")),),
    "Credits": (Step("Credits roll", "Play or stop the credits roll.", "buttons", ("Play", "Stop")),),
    "Wiki": (Step("Find a guide", "Use Find to search the guide or move between pages.", "buttons", ("Find", "◀ Previous", "Next ▶")),),
    "Library": (Step("Books", "Choose a book and open it, or look for new ones.", "buttons", ("Open", "Look again")),),
    "Ghost hunt": (Step("Sensor tools", "Choose a layout or open the sensor tools.", "buttons", ("LAYOUT", "TOOLS")),),
    "IGA": (Step("Address", "Enter a web address or search term.", "search"),),
    "Media": (Step("Playback", "Play or pause the selected media and move between tracks.", "buttons", ("Play", "Pause", "|<", ">|")),),
    "Together": (Step("Places", "Type a place and press Search, or press Find me.", "buttons", ("Search", "Find me")),),
    "Terminal": (Step("Shell tabs", "Choose an open shell or create another terminal tab.", "subtabs"),),
    "Wi-Fi+": (Step("Stop operations", "Use the hard kill control to stop operations and restore the radio.", "buttons", ("HARD KILL  (stop everything, restore radio)",)),),
}


def build_steps(section, current_page):
    """Build the general introduction or a section's ordered steps."""
    if section == GENERAL:
        steps = [
            Step("Tabs", helpview.DIRECTORY_NOTE + " " + helpview.TOUR_GUIDANCE["Replay"] + " Use ? for a section tour.", "tabs"),
            Step("Status row", "Check board status, system readings and control hints here.", "status"),
        ]
        if current_page == "Home":
            steps.extend(HOME_STEPS)
        return steps
    if section not in SECTION_STEPS:
        return []
    if section == "Home":
        return list(HOME_STEPS)
    return [Step(section, helpview.TAB_PURPOSE[section], "page"), *SECTION_STEPS[section]]


def section_available(win, section):
    if section not in win.names or section not in SECTION_STEPS:
        return False
    index = win.names.index(section)
    return win.tabs.isTabVisible(index) and win.tabs.isTabEnabled(index)


def widget_rect(win, widget):
    if not isinstance(widget, QWidget) or not widget.isVisible():
        return QRect()
    rect = widget.rect().translated(widget.mapTo(win, QPoint()))
    parent = widget.parentWidget()
    while parent is not None and parent is not win:
        rect = rect.intersected(parent.rect().translated(parent.mapTo(win, QPoint())))
        parent = parent.parentWidget()
    return rect.intersected(win.rect())


def resolve_target(win, step):
    """Resolve only visible controls on the selected page."""
    if step.target == "tabs":
        return widget_rect(win, win.tabs.tabBar())
    if step.target == "status":
        return widget_rect(win, win.status_frame)
    if step.target in ("page", "controls", "subtabs", "search", "buttons"):
        page = win.pages.get(win.current_name(), win.tabs.currentWidget())
        if step.target == "page":
            return widget_rect(win, page)
        if step.target == "subtabs":
            tabs = [page] if isinstance(page, QTabWidget) else page.findChildren(QTabWidget)
            widgets = [tab.tabBar() for tab in tabs]
        elif step.target == "search":
            widgets = page.findChildren(QLineEdit)
        elif step.target == "buttons":
            widgets = [button for button in page.findChildren(QAbstractButton) if button.text() in step.controls]
        else:
            widgets = []
            for path in step.controls:
                widget = page
                for attr in path.split("."):
                    widget = getattr(widget, attr, None)
                widgets.append(widget)
        rect = QRect()
        for widget in widgets:
            rect = rect.united(widget_rect(win, widget))
        return rect
    if win.current_name() != "Home":
        return QRect()
    home = win.home
    if step.target == "keys":
        rect = home.cassette_rect()
    elif step.target == "tiles":
        rect = QRect()
        for bounds in home.tile_rects()[:len(home.tiles)]:
            rect = rect.united(QRect(*bounds))
        if rect.isEmpty():
            rect = home.rect_of("rack_panel")
    else:
        rect = home.rect_of(step.target)
    return rect.translated(home.mapTo(win, QPoint())).intersected(win.rect())


class TourCassette(QWidget):
    """Keep the painted keys and their actual hit areas the same width."""

    def __init__(self, parent, left, right):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setProperty("aceCassette", True)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.buttons = (ace_controls.DepthButton(left), ace_controls.DepthButton(right))
        for button, shoulder in zip(self.buttons, ("first", "last")):
            button._ace_shoulder = shoulder
            row.addWidget(button)

    def fit_labels(self):
        size_tour_keys(*self.buttons)
        gap = 0 if style.DEPTH_CONTROLS else 6              # only depth keys join into one strip
        self.layout().setSpacing(gap)
        self.setFixedSize(sum(key.width() for key in self.buttons) + gap, ace_controls.COMPACT_HEIGHT)


class TourOverlay(QWidget):
    follows_tabs = False            # True for a guide that changes tabs itself, so a change must not end it

    def __init__(self, win, section=GENERAL):
        super().__init__(win)
        self.win = win
        self.section = section
        self.original_tab = win.current_name()
        self.steps = [step for step in build_steps(section, self.original_tab)
                      if step.target in ("rack_panel", "vitals_panel", "tiles", "keys")
                      or not resolve_target(win, step).isEmpty()]
        self.index = 0
        self.original_tiles = win.home.tiles_view
        self.original_focus = QApplication.focusWidget()
        self.setObjectName("guidedTour")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setGeometry(win.rect())
        self.card = QFrame(self)
        self.card.setObjectName("tourCard")
        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        head = QHBoxLayout()
        self.title = QLabel()
        self.title.setWordWrap(True)
        head.addWidget(self.title, 1)
        self.skip_button = ace_controls.DepthButton("Skip", self.card)
        self.dismiss_button = close_key(self.card)
        self.skip_button.setToolTip("Dismiss this tour")
        self.dismiss_button.setAccessibleName("Dismiss guided tour")
        head.addWidget(self.skip_button)
        head.addSpacing(12)
        head.addWidget(self.dismiss_button)
        layout.addLayout(head)
        self.description = QLabel()
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        self.nav = TourCassette(self.card, "Back", "Next")
        self.back_button, self.next_button = self.nav.buttons
        layout.addWidget(self.nav, alignment=Qt.AlignmentFlag.AlignRight)
        self.buttons = (self.skip_button, self.dismiss_button, self.back_button, self.next_button)
        for button in self.buttons:
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.back_button.clicked.connect(lambda: self.move(-1))
        self.next_button.clicked.connect(lambda: self.move(1))
        self.skip_button.clicked.connect(self.dismiss)
        self.dismiss_button.clicked.connect(self.dismiss)
        self.spotlight = QRect()

    def start(self):
        if not self.steps:
            self.dismiss()
            return
        self.show()
        self.show_step()
        self.next_button.setFocus()

    def show_step(self):
        step = self.steps[self.index]
        home = self.win.home
        if self.original_tab == "Home" and step.target in ("rack_panel", "vitals_panel", "tiles", "keys"):
            if home.tiles_view != (step.target == "tiles"):
                home.activate(("view", 0))
        self.title.setText(f"{self.index + 1}/{len(self.steps)}  {step.title}")
        self.description.setText(step.text)
        self.back_button.setEnabled(self.index > 0)
        self.next_button.setText("Finish" if self.index == len(self.steps) - 1 else "Next")
        self.refresh_geometry()
        self.next_button.setFocus()

    def refresh_geometry(self):
        self.setGeometry(self.win.rect())
        t = style.TOKENS[style.theme()]
        self.card.setStyleSheet(
            f"QFrame#tourCard {{ background: {t['card']}; border: 2px solid {t['accent']}; }}"
            f"QLabel {{ color: {t['text']}; background: transparent; border: none; }}")
        self.description.setFont(QApplication.font() if style.spectral_on() else style.pixel_font(16))
        title_font = QApplication.font() if style.spectral_on() else style.pixel_font(24)
        title_font.setPixelSize(24)
        title_font.setBold(True)
        self.title.setFont(title_font)
        self.title.setStyleSheet("font-size: 24px; font-weight: bold;")
        size_tour_keys(self.skip_button)
        self.nav.fit_labels()
        self.spotlight = resolve_target(self.win, self.steps[self.index]).adjusted(-4, -4, 4, 4)
        self.spotlight = self.spotlight.intersected(self.rect())
        self.card.setFixedWidth(min(470, max(280, self.width() - 24)))
        self.card.adjustSize()
        w, h = self.card.width(), self.card.height()
        s = self.spotlight
        candidates = [
            QPoint(s.right() + 10, s.top()),
            QPoint(s.left() - w - 10, s.top()),
            QPoint(s.center().x() - w // 2, s.bottom() + 10),
            QPoint(s.center().x() - w // 2, s.top() - h - 10),
        ]
        area = self.rect().adjusted(8, 8, -8, -8)
        positions = [QPoint(max(area.left(), min(p.x(), area.right() - w + 1)),
                            max(area.top(), min(p.y(), area.bottom() - h + 1))) for p in candidates]

        def overlap(pos):
            common = QRect(pos, self.card.size()).intersected(s)
            return common.width() * common.height()

        self.card.move(min(positions, key=overlap))
        self.raise_()
        self.update()

    def paintEvent(self, event):
        tokens = style.TOKENS[style.theme()]
        scrim = QColor(tokens["bg"])
        scrim.setAlpha(188 if scrim.lightness() < 128 else 165)
        painter = QPainter(self)
        painter.setClipRegion(QRegion(self.rect()).subtracted(QRegion(self.spotlight)))
        painter.fillRect(self.rect(), scrim)
        painter.setClipping(False)
        if not self.spotlight.isEmpty():
            painter.setPen(QPen(QColor(tokens["accent"]), 2))
            painter.drawRect(self.spotlight.adjusted(0, 0, -1, -1))
        painter.end()

    def move(self, delta):
        index = self.index + delta
        if index == len(self.steps):
            self.dismiss()
        elif 0 <= index < len(self.steps):
            self.index = index
            self.show_step()

    def act(self, action):
        buttons = [b for b in self.buttons if b.isEnabled()]
        current = QApplication.focusWidget()
        if action in focusnav.DIRECTIONS:
            candidates = [(b, (b.mapTo(self.card, QPoint()).x(), b.mapTo(self.card, QPoint()).y(),
                               b.width(), b.height())) for b in buttons]
            target = focusnav.dialog_target(current, candidates, action)
            if target is not None:
                target.setFocus()
        elif action == "a":
            (current if current in buttons else self.next_button).click()
        elif action == "b":
            self.dismiss()
        elif action in ("tab", "backtab"):
            index = buttons.index(current) if current in buttons else 0
            buttons[(index + (1 if action == "tab" else -1)) % len(buttons)].setFocus()

    def window_closing(self):
        self.dismiss()

    def dismiss(self):
        self.hide()
        self.win.tour_overlay = None
        if self.original_tab == "Home" and self.win.home.tiles_view != self.original_tiles:
            self.win.home.activate(("view", 0))
        if self.section == GENERAL:
            remember_seen(self.win.settings)
        if self.original_focus is not None and not sip.isdeleted(self.original_focus) and self.original_focus.isVisible():
            self.original_focus.setFocus()
        else:
            self.win.setFocus()
        self.deleteLater()
