"""A lightweight, modal spotlight over the existing window (no screen capture)."""

from dataclasses import dataclass

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QPainter, QPen, QRegion
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import ace_controls, data, focusnav, helpview, pixel, style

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
    tab: str = ""


def build_steps(names):
    """Keep the introduction useful even with optional hardware or tabs absent."""
    purpose = helpview.TAB_PURPOSE
    extra = helpview.TOUR_GUIDANCE
    steps = [Step("Tabs", helpview.DIRECTORY_NOTE + " " + extra["Replay"], "tabs")]
    if "Home" in names:
        steps.extend([
            Step("Power rails", purpose["Home"], "rack_panel", "Home"),
            Step("Vitals", extra["Vitals"], "vitals_panel", "Home"),
            Step("Live features", extra["Live features"], "tiles", "Home"),
            Step("Depth controls", extra["Depth controls"], "keys", "Home"),
        ])
    directory = dict(helpview.DIRECTORY)
    for name in ("SDR", "Radio", "LoRa", "Map", "Settings"):
        if name == "Settings" and name not in names:
            continue
        text = purpose[name]
        target = "tab"
        if name not in names:
            if name in directory:
                text += " " + directory[name][0].upper() + directory[name][1:] + "."
                if "Home" in names:
                    target = "rail"
            else:
                text += " " + extra["Optional tab"]
        steps.append(Step(name, text, target, name))
    return steps


def tab_target(names, name):
    """Resolve a tab by name, with Settings as the discovery point for absent tabs."""
    return names.index(name) if name in names else names.index("Settings") if "Settings" in names else None


def tab_rect(bar, index):
    """Account for FolderTabBar's shifted drawing and clipped scroll zone."""
    bounds = bar.tabRect(index)
    if hasattr(bar, "zone"):
        left, right = bar.zone()
        bounds.translate(bar.inset(), 0)
        return bounds.intersected(QRect(left, 0, right - left + 1, bar.height()))
    return bounds.intersected(bar.rect())


def resolve_target(win, step):
    """Return the current spotlight rectangle in window coordinates."""
    bar = win.tabs.tabBar()
    widget, rect = bar, bar.rect()
    if step.target == "tab":
        names = [win.tabs.tabText(i) for i in range(win.tabs.count())]
        index = tab_target(names, step.tab)
        if index is not None:
            visible = tab_rect(bar, index)
            if not visible.isEmpty():
                rect = visible
    elif step.target != "tabs" and win.current_name() == "Home":
        widget = win.home
        if step.target == "rail":
            rect = widget.rect_of(("rack", pixel.RACK_NAMES.index(step.tab.upper())))
        elif step.target == "keys":
            rect = widget.cassette_rect()
        elif step.target == "tiles":
            rect = QRect()
            for bounds in widget.tile_rects()[:len(widget.tiles)]:
                rect = rect.united(QRect(*bounds))
            if rect.isEmpty():
                rect = widget.rect_of("rack_panel")
        else:
            rect = widget.rect_of(step.target)
    return rect.translated(widget.mapTo(win, QPoint())).intersected(win.rect())


class TourButton(ace_controls.DepthButton):
    """Use the shared depth face for tour navigation in either skin."""

    def paintEvent(self, event):
        self.paint_depth(self)


class TourNavButton(TourButton):
    """The cassette paints the face while the button handles input and focus."""

    def paintEvent(self, event):
        pass


class TourCassette(QWidget):
    """Keep native hit areas over a single painted navigation keyway."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedHeight(ace_controls.COMPACT_HEIGHT)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.buttons = tuple(TourNavButton(label) for label in ("Back", "Next"))
        for button in self.buttons:
            button.setProperty("aceCompact", True)
            button.setFixedHeight(ace_controls.COMPACT_HEIGHT)
            row.addWidget(button, 1)
            button.installEventFilter(self)
            button.pressed.connect(self.update)
            button.released.connect(self.update)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.FocusIn,
                            QEvent.Type.FocusOut, QEvent.Type.EnabledChange):
            self.update()
        return super().eventFilter(obj, event)

    def paintEvent(self, event):
        _, _, travel, hover = ace_controls.depth_metrics(self.height())
        items = [(button.text(), button.isDown(), button.isEnabled(),
                  button.depth_shift(button, travel, hover, self.update))
                 for button in self.buttons]
        focused = next((i for i, button in enumerate(self.buttons) if button.hasFocus()), None)
        painter = QPainter(self)
        ace_controls.paint_cassette(painter, self.rect(), items,
                                    font=self.buttons[0].font(), focused=focused)
        painter.end()


class TourOverlay(QWidget):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.steps = build_steps(win.names)
        self.index = 0
        self.original_tab = win.current_name()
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
        self.skip_button = TourButton("Skip")
        self.skip_button.setProperty("aceCompact", True)
        self.skip_button.setFixedSize(72, ace_controls.COMPACT_HEIGHT)
        self.skip_button.setToolTip("Dismiss and remember that the tour has been seen")
        head.addWidget(self.skip_button)
        self.dismiss_button = TourButton("X")
        self.dismiss_button.setAccessibleName("Dismiss guided tour")
        self.dismiss_button.setObjectName("iconbtn")
        self.dismiss_button.setFixedSize(ace_controls.CIRCLE_SIZE, ace_controls.CIRCLE_SIZE)
        head.addWidget(self.dismiss_button)
        layout.addLayout(head)
        self.description = QLabel()
        self.description.setWordWrap(True)
        layout.addWidget(self.description)
        self.nav = TourCassette(self.card)
        self.back_button, self.next_button = self.nav.buttons
        layout.addWidget(self.nav)
        self.buttons = (self.skip_button, self.dismiss_button, self.back_button, self.next_button)
        for button in self.buttons:
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.back_button.clicked.connect(lambda: self.move(-1))
        self.next_button.clicked.connect(lambda: self.move(1))
        self.skip_button.clicked.connect(self.dismiss)
        self.dismiss_button.clicked.connect(self.dismiss)
        self.spotlight = QRect()

    def start(self):
        self.show()
        self.show_step()
        self.next_button.setFocus()

    def reveal_tab(self, name):
        """Scroll the strip without opening a radio or starting its page lifecycle."""
        bar = self.win.tabs.tabBar()
        names = [self.win.tabs.tabText(i) for i in range(self.win.tabs.count())]
        index = tab_target(names, name)
        if index is None or not hasattr(bar, "scrollers"):
            return
        for _ in range(bar.count() + 1):
            bounds = bar.tabRect(index).translated(bar.inset(), 0)
            lo, hi = bar.zone()
            if lo <= bounds.left() and bounds.right() <= hi:
                break
            left, right = bar.scrollers()
            arrow = left if bounds.left() < lo else right
            if arrow is None or not arrow.isEnabled():
                break
            arrow.click()

    def show_step(self):
        step = self.steps[self.index]
        home = self.win.home
        if step.target not in ("tabs", "tab") and "Home" in self.win.names:
            self.win.goto(self.win.names.index("Home"))
            if home.tiles_view != (step.target == "tiles"):
                home.activate(("view", 0))
        if step.target == "tab":
            self.reveal_tab(step.tab)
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
        for widget in (self.description, self.title, *self.buttons):
            widget.setFont(QApplication.font() if style.spectral_on() else style.pixel_font(16))
        title_font = QApplication.font() if style.spectral_on() else style.pixel_font(24)
        title_font.setPixelSize(24)
        title_font.setBold(True)
        self.title.setFont(title_font)
        self.title.setStyleSheet("font-size: 24px; font-weight: bold;")
        self.nav.update()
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

    def dismiss(self):
        self.hide()
        self.win.tour_overlay = None
        if self.win.home.tiles_view != self.original_tiles:
            self.win.home.activate(("view", 0))
        if self.original_tab in self.win.names:
            self.win.goto(self.win.names.index(self.original_tab))
        remember_seen(self.win.settings)
        if self.original_focus is not None and not sip.isdeleted(self.original_focus) and self.original_focus.isVisible():
            self.original_focus.setFocus()
        else:
            self.win.setFocus()
        self.deleteLater()
