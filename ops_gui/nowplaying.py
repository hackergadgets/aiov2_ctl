"""The mini player: a small tab against an edge of the window that opens into a player for whatever the app is playing.

It drives the Media tab, the FM radio and the SDR's sound, and holds the uConsole's volume. It can be dragged to any edge,
or moved with the arrows, and never sits on a glowing port mark, the tabs or the status bar (see mini_place)."""
from PyQt6.QtCore import QEasingCurve, QEvent, QPoint, QRect, QSize, Qt, QTimer, QVariantAnimation
from PyQt6.QtGui import QColor, QPainter, QPixmap, QRegion
from PyQt6.QtWidgets import QAbstractButton, QAbstractSlider, QApplication, QHBoxLayout, QLabel, QWidget

from . import ace_controls, data, media, mini_place, style, volume_ui

PLACE = "mini_player_place"                                 # settings: {"edge": name, "at": 0 to 1}
DWELL_MS, FOCUS_MS, IDLE_MS = 300, 700, 5000                # before it opens by itself, and before it closes by itself
DRAG = 10                                                   # pixels a press must travel before it is a drag
LEVELS = (6, 10, 16, 10, 4, 8, 14, 8)
PREVIOUS = ("##....##", "##...###", "##..####", "##.#####", "##.#####", "##..####", "##...###", "##....##")
NEXT = tuple(row[::-1] for row in PREVIOUS)
PLAY = ("##......", "####....", "######..", "########", "########", "######..", "####....", "##......")
PAUSE = ("###..###",) * 8
STOP = ("########",) * 8
MOVE = ("....#....", "...###...", "....#....", ".#..#..#.", "#########", ".#..#..#.", "....#....", "...###...", "....#....")
OPEN = ("...######", "...#....#", "...#....#", "######..#", "#....#..#", "#....####", "#....#...", "######...")


def tokens(widget):
    return style.TOKENS[getattr(widget, "theme", None) or style.theme()]


class SdrSound:
    """The SDR's own sound as something to play and pause. It counts as playing only while the SDR page has its sound on."""

    def __init__(self, page):
        self.page, self.held = page, False                  # held: paused from here, so it can be carried on from here

    def now_playing_state(self):
        engine = getattr(self.page, "sdr", None)
        if engine is None or not getattr(engine, "active", True):
            self.held = False
            return None
        on = bool(getattr(engine, "audio_enabled", False))
        self.held = self.held and not on
        mhz = getattr(engine, "pending_freq", None)
        mhz = getattr(engine, "freq_mhz", None) if mhz is None else mhz
        if not (on or self.held) or not isinstance(mhz, (int, float)):
            return None
        whole, _, parts = f"{mhz:.5f}".partition(".")
        return {"kind": "sdr", "station": f"{whole}.{parts.rstrip('0').ljust(2, '0')} MHz", "frequency": mhz,
                "mode": str(getattr(engine, "modulation", "") or ""), "playing": on, "status": "Paused"}

    def toggle(self):
        self.held = bool(getattr(self.page.sdr, "audio_enabled", False))
        self.page.toggle_listen()

    def stop_playback(self):
        if getattr(self.page.sdr, "audio_enabled", False):
            self.page.toggle_listen()
        self.held = False


class Grip:
    """A press that travels is a drag of the whole player. A press that does not is left alone."""
    origin, dragging = None, False

    def grip_press(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin, self.dragging = event.globalPosition().toPoint(), False

    def grip_move(self, event):
        """True once the press is a drag."""
        if self.origin is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return False
        point = event.globalPosition().toPoint()
        if not self.dragging and (point - self.origin).manhattanLength() > DRAG:
            self.dragging = True
            self.drawer.drag_start(self)
        if self.dragging:
            self.drawer.drag_to(point)
        return self.dragging

    def grip_release(self):
        was, self.dragging, self.origin = self.dragging, False, None
        if was:
            self.drawer.drag_end()
        return was


class PlaybackEdge(Grip, QAbstractButton):
    """The tab at the edge: a small waveform while something plays, and an arrow that points the way it opens."""

    def __init__(self, drawer):
        super().__init__(drawer)
        self.drawer = drawer
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Now playing drawer")
        self.setToolTip("Open now playing. Drag it to any edge")
        self.setCheckable(True)
        self.clicked.connect(drawer.pressed)
        self.phase = 0
        self.beat = QTimer(self)
        self.beat.setInterval(140)
        self.beat.timeout.connect(self.advance)

    @staticmethod
    def playback_target(page, snap):
        # A menu runs a nested event loop. Ignore progress and metadata changes,
        # but never send a stale Pause to a different track or a paused player.
        return (id(page), snap.get("path"), snap.get("frequency"), bool(snap.get("playing")), snap.get("status"))

    def menu_target(self):
        drawer = self.drawer
        page, snap = drawer.sources.get(drawer.source, (None, {}))
        self._menu_source = drawer.source
        self._menu_target = self.playback_target(page, snap)
        self._menu_expanded = drawer.expanded
        state = {name: callable(getattr(page, name, None)) for name in drawer.buttons}
        state.update(source=drawer.source, playing=snap.get("playing"), stopped=snap.get("status") == "Stopped",
                     switch=drawer.other_source(), expanded=drawer.expanded)
        return "now_playing", state

    def menu_do(self, item_id):
        drawer = self.drawer
        if item_id == "drawer":
            if drawer.expanded == self._menu_expanded:
                drawer.toggle()
            return
        if drawer.source != self._menu_source or drawer.source not in drawer.sources:
            return
        if item_id == "switch":
            if len(drawer.sources) > 1:
                drawer.switch_source()
            return
        if item_id not in drawer.buttons or not drawer.buttons[item_id].isEnabled():
            return
        page, _ = drawer.sources[drawer.source]
        snap = page.now_playing_state()
        if snap and self.playback_target(page, snap) == self._menu_target:
            drawer.control(item_id)

    def sync_motion(self):
        drawer = self.drawer
        if self.isVisible() and not drawer.expanded and drawer.playing_sources and not drawer.still():
            if not self.beat.isActive():
                self.beat.start()
        else:
            self.beat.stop()
            self.phase = 0
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_motion()

    def hideEvent(self, event):
        self.beat.stop()
        super().hideEvent(event)

    def advance(self):
        self.phase = (self.phase + 1) % 8
        self.update()

    # ---- opening by itself, and being moved

    def enterEvent(self, event):
        self.drawer.linger(DWELL_MS)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.drawer.waiting.stop()
        super().leaveEvent(event)

    def focusInEvent(self, event):
        if event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason):
            self.drawer.linger(FOCUS_MS)
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self.drawer.waiting.stop()
        self.drawer.end_move()
        super().focusOutEvent(event)

    def mousePressEvent(self, event):
        self.drawer.waiting.stop()
        self.grip_press(event)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.grip_move(event):
            self.setDown(False)
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.grip_release():
            self.setDown(False)
        else:
            super().mouseReleaseEvent(event)

    def nav_move(self, way):
        """An arrow while it is being moved. Otherwise the arrow is not for us."""
        if not self.drawer.moving:
            return False
        self.drawer.move_step(way)
        return True

    def keyPressEvent(self, event):
        key = event.key()
        way = {Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right"}.get(key)
        if key in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            if not event.isAutoRepeat():
                self.click()
        elif self.drawer.moving and key == Qt.Key.Key_Escape:
            self.drawer.end_move()
        elif not (way and self.nav_move(way)):
            super().keyPressEvent(event)

    def paintEvent(self, _event):
        drawer, t = self.drawer, tokens(self.drawer.parentWidget())
        p, w, h, side = QPainter(self), self.width(), self.height(), drawer.side
        ink = QColor(t["text"])
        accent = ink if style.HIGH_CONTRAST else QColor(t["accent"])
        line = accent if drawer.moving or self.hasFocus() or self.underMouse() else QColor(t["border"])
        p.fillRect(self.rect(), QColor(t["panel"]))
        upright, joined = mini_place.upright(side), drawer.panel.isVisible()
        rims = {"left": QRect(0, 0, 2, h), "right": QRect(w - 2, 0, 2, h), "top": QRect(0, 0, w, 2), "bottom": QRect(0, h - 2, w, 2)}
        inner = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}[side]
        for name, rim in rims.items():
            if name != side and not (joined and name == inner):
                p.fillRect(rim, line)
        # Both marks keep to the part that always shows, whatever the tab has been drawn out to.
        half, down = mini_place.THICK // 2, int(self.isDown())
        middle = {"left": half - 1, "right": w - half + 1, "top": half - 1, "bottom": h - half + 1}[side]
        first, second = (QPoint(middle, 15 + down), QPoint(middle, 36 + down)) if upright else (QPoint(14, middle + down), QPoint(36, middle + down))
        self.paint_state(p, first, ink, accent)
        out = 1 if (side in ("left", "top")) != drawer.expanded else -1
        if drawer.moving:
            for y, row in enumerate(MOVE):
                for x, mark in enumerate(row):
                    if mark == "#":
                        p.fillRect(second.x() - 4 + x, second.y() - 4 + y, 1, 1, accent)
        else:
            for i in range(-3, 4):
                reach = out * (3 - 2 * abs(i))
                if upright:
                    p.fillRect(second.x() - 2 + reach, second.y() + 2 * i - 1, 4, 2, ink)
                else:
                    p.fillRect(second.x() + 2 * i - 1, second.y() - 2 + reach, 2, 4, ink)
        p.end()

    def paint_state(self, p, at, ink, accent):
        """Bars while something plays, else the mark of what it is doing. The bars show that it plays, not how loud."""
        drawer, x, y = self.drawer, at.x(), at.y()
        if drawer.playing_sources:
            for i in range(-2, 3):
                high = LEVELS[(self.phase + 3 * i) % len(LEVELS)]
                p.fillRect(x - 1 + 4 * i, y - high // 2, 2, high, accent)
        elif drawer.sources:
            if drawer.sources[drawer.source][1].get("status") == "Stopped":
                p.fillRect(x - 5, y - 5, 10, 10, ink)
            else:
                for offset in (-5, 2):
                    p.fillRect(x + offset, y - 6, 3, 12, ink)
        else:                                               # two joined notes, so it is known before anything plays
            p.fillRect(x - 4, y - 8, 11, 3, ink)
            for offset in (-4, 5):
                p.fillRect(x + offset, y - 5, 2, 10, ink)
                p.fillRect(x + offset - 4, y + 2, 6, 4, ink)


class Cover(QLabel):
    """Draw a pixel record for audio without embedded cover art."""

    def paintEvent(self, event):
        if self.pixmap() and not self.pixmap().isNull():
            super().paintEvent(event)
            return
        t = tokens(self.window())
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(t["card"]))
        painter.setPen(Qt.PenStyle.NoPen)
        # Render at 23 pixels, then scale in whole steps for crisp grooves.
        painter.scale(self.width() // 23, self.width() // 23)
        for inset, tone in ((1, "border"), (2, "field"), (3, "border"), (4, "field"),
                            (5, "border"), (6, "field"), (8, "accent"), (11, "text")):
            painter.setBrush(QColor(t[tone]))
            painter.drawEllipse(inset, inset, 23 - 2 * inset, 23 - 2 * inset)
        painter.end()


class Ticker(QLabel):
    """One line of words that rolls round when it is too long. With Reduce motion on it is cut short instead."""
    GAP = 40

    def __init__(self):
        super().__init__("")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.along, self.rolling, self.hold = 0, False, 0

    def setText(self, words):
        if words != self.text():
            if len(words) != len(self.text()):              # a clock ticking over does not start it again
                self.along, self.hold = 0, 12               # still for a moment, so its start can be read
            super().setText(words)
            self.setToolTip(words)

    def roll(self, on):
        if on != self.rolling:
            self.rolling, self.along, self.hold = on, 0, 12
            self.update()

    def wide(self):
        from PyQt6.QtGui import QFontMetrics
        return QFontMetrics(style.pixel_font(16)).horizontalAdvance(self.text())

    def advance(self):
        if self.wide() <= self.width():
            return
        if self.hold:
            self.hold -= 1
            return
        self.along += 4
        if self.along >= self.wide() + self.GAP:
            self.along, self.hold = 0, 12
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setFont(style.pixel_font(16))
        p.setPen(QColor(tokens(self.window())["text"]))
        flags = int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        wide = self.wide()
        if wide <= self.width() or not self.rolling:
            p.drawText(self.rect(), flags, p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width()))
        else:
            for left in (-self.along, wide + self.GAP - self.along):
                p.drawText(QRect(left, 0, wide + 8, self.height()), flags, self.text())
        p.end()


class Levels(QWidget):
    """A row of bars that move while something plays."""

    def __init__(self):
        super().__init__()
        self.phase, self.playing = 0, False

    def paintEvent(self, _event):
        t, p = tokens(self.window()), QPainter(self)
        many, ground = self.width() // 8, self.height() // 4
        for i in range(many):
            up = 1
            if self.playing:
                up = max(1, round(LEVELS[(self.phase * 3 + i * 5 + i // 3) % 8] * LEVELS[(self.phase + i * 3) % 8] / 256 * ground))
            for row in range(ground):
                tone = "border" if row >= up else "accent2" if row >= ground - 1 else "accent" if self.playing else "muted"
                p.fillRect(i * 8, self.height() - 4 * row - 3, 7, 3, QColor(t[tone]))
        p.end()


class TitleBar(Grip, QWidget):
    """The bar along the top of the player, to drag it by, with its name between two sets of lines."""

    def __init__(self, drawer):
        super().__init__(drawer.panel)
        self.drawer, self.words = drawer, "NOW PLAYING"
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setToolTip("Drag the player to any edge")

    # An event filter, not mouse methods: the D-pad stops on anything of ours that handles the mouse itself.
    def event(self, event):
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress:
            self.grip_press(event)
            return True
        if kind == QEvent.Type.MouseMove:
            self.grip_move(event)
            return True
        if kind == QEvent.Type.MouseButtonRelease:
            self.grip_release()
            return True
        return super().event(event)

    def say(self, words):
        if words != self.words:
            self.words = words
            self.update()

    def paintEvent(self, _event):
        t, p = tokens(self.window()), QPainter(self)
        p.setFont(style.pixel_font(16))
        wide = p.fontMetrics().horizontalAdvance(self.words)
        left = (self.width() - wide) // 2
        for x, long in ((0, left - 8), (left + wide + 8, self.width() - left - wide - 8)):
            for row in range(3):
                p.fillRect(x, self.height() // 2 - 6 + 5 * row, max(0, long), 2, QColor(t["accent" if row == 1 else "border"]))
        p.setPen(QColor(t["text"]))
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), self.words)
        p.end()


class Panel(QWidget):
    """The open player's face: a border, a dark display and a thin bar for how far through it is."""
    SCREEN, THROUGH = QRect(8, 36, 284, 79), QRect(8, 119, 284, 8)

    def __init__(self, drawer):
        super().__init__(drawer)
        self.drawer = drawer
        self.setObjectName("nowPlayingPanel")

    def paintEvent(self, _event):
        t, p = tokens(self.window()), QPainter(self)
        p.fillRect(self.rect(), QColor(t["border"]))
        p.fillRect(self.rect().adjusted(2, 2, -2, -2), QColor(t["panel"]))
        for box in (self.SCREEN, self.THROUGH):
            p.fillRect(box, QColor(t["border"]))
            p.fillRect(box.adjusted(2, 2, -2, -2), QColor(t["field"]))
        if self.drawer.progress is not None:
            box = self.THROUGH.adjusted(2, 2, -2, -2)
            at = round((box.width() - 6) * self.drawer.progress)
            p.fillRect(box.left(), box.top(), at, box.height(), QColor(t["text" if style.HIGH_CONTRAST else "accent"]))
            p.fillRect(box.left() + at, box.top() - 2, 6, box.height() + 4, QColor(t["text"]))
        p.end()


class NowPlayingDrawer(QWidget):
    WIDTH, HEIGHT, TAB = 300, 212, mini_place.THICK
    TABS = {"Media": media.TAB, "Radio": "Radio", "SDR": "SDR"}

    def __init__(self, win):
        super().__init__(win)
        self.setObjectName("nowPlayingDrawer")
        self.expanded, self.moving, self.pinned, self.dragged = False, False, False, None
        self.source, self.sources, self.playing_sources = None, {}, set()
        self.video_path, self.art_bytes, self.progress, self.sdr = None, None, None, None
        self.place = mini_place.saved((getattr(win, "settings", None) or {}).get(PLACE))
        self.side, self.part, self.arranged, self.dressed = self.place[0], 0.0, None, None
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(160)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self.slide_to)
        self.animation.finished.connect(self.finish_slide)
        self.waiting = self.single(self.open_quietly)
        self.idle = self.single(self.idled)
        self.beat = QTimer(self)
        self.beat.setInterval(140)
        self.beat.timeout.connect(self.advance)
        self.build()
        style.crisp_fonts(self)
        for child in self.findChildren(QWidget):
            child.setMouseTracking(True)
            child.installEventFilter(self)
        self.panel.hide()
        self.refresh()
        self.reposition()
        self.show()

    def single(self, act):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(act)
        return timer

    def build(self):
        self.panel = Panel(self)
        self.panel.resize(self.WIDTH, self.HEIGHT)
        self.bar = TitleBar(self)
        heading = QWidget(self.panel)
        heading.setGeometry(8, 5, self.WIDTH - 16, 28)
        row = QHBoxLayout(heading)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(self.bar, 1)
        self.bar.setFixedHeight(28)
        self.switch = ace_controls.DepthButton("Source")
        self.switch.setObjectName("row")
        self.switch.setProperty("aceCompact", True)
        self.switch.setStyleSheet("padding: 0px; min-width: 0px; min-height: 0px;")
        self.switch.setFixedSize(62, 28)
        self.switch.setToolTip("Switch playback source")
        self.switch.clicked.connect(self.switch_source)
        self.mover = volume_ui.picture_key(30, 28, "Move the player", self.start_move)
        self.mover.setToolTip("Move the player with the arrows. Enter keeps it there")
        self.opener = volume_ui.picture_key(30, 28, "Open its tab", self.open_tab)
        for key in (self.switch, self.mover, self.opener):
            row.addWidget(key)
        screen = Panel.SCREEN
        self.art = Cover(self.panel)
        self.art.setGeometry(screen.left() + 5, screen.top() + 5, 69, 69)
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title, self.detail, self.levels = Ticker(), Ticker(), Levels()
        for part in (self.title, self.detail, self.levels):
            part.setParent(self.panel)
        transport = QWidget(self.panel)
        transport.setGeometry(8, 131, self.WIDTH - 16, 38)
        keys = QHBoxLayout(transport)
        keys.setContentsMargins(0, 0, 0, 0)
        keys.setSpacing(4)
        self.buttons = {}
        for name, action in (("Previous", "play_prev"), ("Play", "toggle"), ("Stop", "stop_playback"), ("Next", "play_next")):
            key = volume_ui.picture_key(68, 38, name, lambda act=action: self.control(act))
            key.setMinimumWidth(0)
            key.setMaximumWidth(16777215)
            keys.addWidget(key, 1)
            self.buttons[action] = key
        self.transport = transport
        self.volume = volume_ui.VolumeBar()
        self.volume.setParent(self.panel)
        self.volume.setGeometry(8, 175, self.WIDTH - 16, 30)
        self.tab = PlaybackEdge(self)
        self.tab.raise_()

    def dress(self):
        """The pictures on the keys, in the theme's colours."""
        t, playing = tokens(self.parentWidget()), self.sources.get(self.source, (None, {}))[1].get("playing", False)
        look = (playing, t["text"], t["muted"])
        if look == self.dressed:
            return
        self.dressed = look
        for key, rows, scale in ((self.buttons["play_prev"], PREVIOUS, 2), (self.buttons["toggle"], PAUSE if playing else PLAY, 2),
                                 (self.buttons["stop_playback"], STOP, 2), (self.buttons["play_next"], NEXT, 2),
                                 (self.mover, MOVE, 1), (self.opener, OPEN, 1)):
            key.setIcon(volume_ui.icon(rows, scale))
            key.setIconSize(QSize(len(rows[0]) * scale, len(rows) * scale))
        self.buttons["toggle"].setAccessibleName("Pause" if playing else "Play")
        self.buttons["toggle"].setToolTip("Pause" if playing else "Play")

    def still(self):
        return bool((getattr(self.parentWidget(), "settings", None) or {}).get("reduce_motion"))

    # ---- where it is

    def room(self):
        """The window as it is now: its size, its glowing marks, and the bars along its top and bottom."""
        win = self.parentWidget()
        top = bottom = 0
        tabs = getattr(win, "tabs", None)
        bars = [] if tabs is None else [tabs.tabBar(), tabs.cornerWidget(Qt.Corner.TopRightCorner)]
        for bar in (*bars, getattr(win, "status_frame", None), getattr(win, "access_badge", None)):
            if isinstance(bar, QWidget) and bar.isVisible():
                y = bar.mapTo(win, QPoint(0, 0)).y()
                if y < win.height() // 2:
                    top = max(top, y + bar.height())
                else:
                    bottom = max(bottom, win.height() - y)
        glow = getattr(win, "edge_overlay", None)
        marks = [(edge, rect.getRect()) for edge, rect in glow.marks()] if glow is not None else []
        home, floor = getattr(win, "home", None), None
        if isinstance(home, QWidget) and home.isVisible() and getattr(home, "lay", None):
            floor = home.mapTo(win, QPoint(0, 0)).y() + int(home.lay["keys"][0][1])      # Home's F1 to F6
        return mini_place.Room(win.width(), win.height(), marks, top, bottom, floor)

    def reposition(self):
        """Against its edge, at the nearest place that is free now. Called often, and does nothing when nothing has changed."""
        if not hasattr(self, "animation"):
            return
        room = self.room()
        found = room.start(self.place)
        if found is None:
            self.hide()
            return
        side, start = found
        open_now = self.expanded or self.part > 0
        tab = room.tab(side, start)
        face = room.panel(side, start, self.WIDTH, self.HEIGHT) if open_now else None
        if open_now:
            tab = room.joined(side, start, face)
        look = (side, tab, face, round(self.part, 3))
        if look == self.arranged:
            return
        self.arranged, self.side = look, side
        tab_box, face_box = QRect(*tab), QRect(*face) if face else QRect()
        whole = tab_box.united(face_box) if face else tab_box
        self.setGeometry(whole)
        self.tab.setGeometry(tab_box.translated(-whole.topLeft()))
        shape = self.notched(self.tab.geometry(), side)
        if face:
            here = face_box.translated(-whole.topLeft())
            self.panel.move(here.topLeft())
            shown = QRect(here)
            wide, high = round(here.width() * self.part), round(here.height() * self.part)
            if side == "left":
                shown.setWidth(wide)
            elif side == "right":
                shown.setLeft(here.right() + 1 - wide)
            elif side == "top":
                shown.setHeight(high)
            else:
                shown.setTop(here.bottom() + 1 - high)
            shape = shape.united(self.notched(here).intersected(QRegion(shown)))
        self.setMask(shape)
        self.tab.update()

    @staticmethod
    def notched(box, side=None):
        """A rectangle with a small square out of each corner, except those against the window's edge."""
        shape = QRegion(box)
        for x, across in ((box.left(), "left"), (box.right() - 1, "right")):
            for y, up in ((box.top(), "top"), (box.bottom() - 1, "bottom")):
                if side not in (across, up):
                    shape = shape.subtracted(QRegion(x, y, 2, 2))
        return shape

    def keep_place(self):
        win = self.parentWidget()
        value = {"edge": self.place[0], "at": round(self.place[1], 4)}
        if isinstance(getattr(win, "settings", None), dict) and win.settings.get(PLACE) != value:
            win.settings[PLACE] = value
            data.save_settings(dict(data.load_settings(), **{PLACE: value}))

    def drag_start(self, grip):
        self.dragged = grip
        self.waiting.stop()
        if grip is self.tab and self.expanded:
            self.fold()

    def drag_to(self, point):
        """Follow the pointer round the edges. It is always shown where it would come to rest."""
        at = self.parentWidget().mapFromGlobal(point)
        self.place = self.room().nearest(at.x(), at.y())
        self.stir()
        self.reposition()

    def drag_end(self):
        self.dragged = None
        self.keep_place()

    def start_move(self):
        """The arrows move it from now until Enter, Esc or a few idle seconds."""
        self.fold()
        win = self.parentWidget()
        if getattr(win, "nav_on", False) and hasattr(win, "nav_to"):
            win.nav_to(self.tab)
        else:
            self.tab.setFocus(Qt.FocusReason.OtherFocusReason)
        self.waiting.stop()
        self.moving = True
        self.idle.start(2 * IDLE_MS)
        self.tab.update()
        if hasattr(win, "say"):
            win.say("The arrows move the player. Enter keeps it there.", 8)

    def move_step(self, way):
        self.place = self.room().moved(self.place, way)
        self.idle.start(2 * IDLE_MS)
        self.reposition()

    def end_move(self):
        if self.moving:
            self.moving = False
            self.idle.stop()
            self.keep_place()
            self.tab.update()

    # ---- opening and closing

    def linger(self, wait):
        """Open by itself if the pointer or the highlight stays on the tab this long."""
        if not self.expanded and not self.moving and self.dragged is None:
            self.waiting.start(wait)

    def open_quietly(self):
        if not self.expanded and not self.moving:
            self.unfold(pinned=False)

    def pressed(self):
        """The tab was pressed. If it had opened by itself the press means yes, and goes on to the Play key."""
        if self.moving:
            self.end_move()
            self.tab.setChecked(False)
        elif self.expanded and not self.pinned:
            self.pinned = True
            self.tab.setChecked(True)
            self.stir()
            win, play = self.parentWidget(), self.buttons["toggle"]
            if self.tab.hasFocus() and play.isEnabled() and getattr(win, "nav_on", False) and hasattr(win, "nav_to"):
                win.nav_to(play)
        else:
            self.toggle()

    def toggle(self):
        if self.expanded:
            self.fold()
        else:
            self.unfold()

    def unfold(self, pinned=True):
        self.expanded, self.pinned = True, pinned
        self.waiting.stop()
        self.refresh()
        self.panel.show()
        self.slide(1.0)
        self.raise_()
        self.stir()

    def fold(self):
        if not self.expanded:
            return
        inside = QApplication.focusWidget()
        self.expanded = self.pinned = False
        self.idle.stop()
        if inside is not None and self.panel.isAncestorOf(inside):
            self.tab.setFocus(Qt.FocusReason.OtherFocusReason)
        self.slide(0.0)

    def slide(self, to):
        self.tab.setChecked(self.expanded)
        self.tab.setToolTip("Close now playing" if self.expanded else "Open now playing. Drag it to any edge")
        self.sync_motion()
        self.animation.stop()
        if self.still() or not self.isVisible():
            self.slide_to(to)
            self.finish_slide()
        else:
            self.animation.setStartValue(float(self.part))
            self.animation.setEndValue(to)
            self.animation.start()

    def slide_to(self, part):
        self.part = float(part)
        self.reposition()

    def finish_slide(self):
        self.part = 1.0 if self.expanded else 0.0
        self.panel.setVisible(self.expanded)
        self.reposition()
        self.tab.update()

    def stir(self):
        """Somebody is using it, so it stays."""
        if self.expanded:
            self.idle.start(IDLE_MS)

    def idled(self):
        if self.moving:
            self.end_move()
        elif self.dragged is not None or QApplication.activePopupWidget() is not None or \
                any(slider.isSliderDown() for slider in self.findChildren(QAbstractSlider)):
            self.stir()
        else:
            self.fold()

    def eventFilter(self, _obj, event):
        if event.type() in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress, QEvent.Type.FocusIn,
                            QEvent.Type.Enter, QEvent.Type.Wheel):
            self.stir()
        return False

    def sync_motion(self):
        self.tab.sync_motion()
        moving = self.expanded and self.isVisible() and not self.still()
        if not moving:
            self.beat.stop()
        elif not self.beat.isActive():
            self.beat.start()
        for line in (self.title, self.detail):
            line.roll(moving)

    def advance(self):
        self.title.advance()
        self.detail.advance()
        if self.levels.playing:
            self.levels.phase += 1
            self.levels.update()

    def hideEvent(self, event):
        self.beat.stop()
        super().hideEvent(event)

    # ---- what is playing

    def sync(self, media_page, radio_page, current, sdr_page=None):
        if self.sdr is None or self.sdr.page is not sdr_page:
            self.sdr = SdrSound(sdr_page)
        sources = {}
        for name, page in (("Media", media_page), ("Radio", radio_page), ("SDR", self.sdr)):
            if name == "SDR" and "Radio" in sources:
                continue                                    # one receiver: the Radio tab has it
            snap = getattr(page, "now_playing_state", lambda: None)()
            if snap:
                sources[name] = (page, snap)
        video = sources.get("Media", (None, {}))[1]
        path = video.get("path") if video.get("kind") == "video" and current != "Media" else None
        pip_on = getattr(media_page, "pip_active", lambda: False)()
        if pip_on and not path:
            media_page.pip_stop()
        elif path and path != self.video_path and not pip_on:
            media_page.pip_start()
        elif pip_on:
            media_page.pip_reposition()
        self.video_path = path
        self._update_sources(sources, current)
        self.reposition()
        visible = not getattr(media_page, "fullscreen_active", lambda: False)()
        if visible and self.isHidden():
            self.show()
            self.raise_()
            self.sync_motion()
        elif not visible:
            self.hide()

    def _update_sources(self, sources, current):
        self.sources = sources
        playing = [name for name, (_, snap) in sources.items() if snap.get("playing")]
        newly_playing = [name for name in playing if name not in self.playing_sources]
        if newly_playing:
            self.source = current if current in newly_playing else newly_playing[0]
        elif self.source not in sources:
            self.source = next(iter(playing or sources), None)
        self.playing_sources = set(playing)
        self.sync_motion()
        self.refresh()

    def other_source(self):
        """The next source round, or None when there is only the one."""
        names = list(self.sources)
        if len(names) < 2:
            return None
        return names[(names.index(self.source) + 1) % len(names)] if self.source in names else names[0]

    def switch_source(self):
        self.source = self.other_source() or self.source
        self.refresh()

    def open_tab(self):
        """The tab that what is playing belongs to."""
        win, name = self.parentWidget(), self.TABS.get(self.source, media.TAB)
        if name in (getattr(win, "names", None) or ()):
            win.tabs.setCurrentIndex(win.names.index(name))
            self.fold()

    def control(self, action):
        source = self.source
        page, _ = self.sources.get(source, (None, {}))
        callback = getattr(page, action, None)
        if callback is not None:
            callback()
            # A callback may already have replaced the playback owner.
            if self.sources.get(source, (None,))[0] is not page:
                return
            snap = page.now_playing_state()
            sources = self.sources.copy()
            if snap:
                sources[source] = (page, snap)
            else:
                sources.pop(source)
            self._update_sources(sources, self.source)

    def words(self, snap):
        """(title, the line under it)."""
        if not snap:
            return "Nothing playing", ""
        status = "Playing" if snap.get("playing") else snap.get("status", "Paused")
        if self.source == "Radio":
            return snap.get("station") or "FM radio", f'{snap["frequency"]:.2f} MHz | {status}'
        if self.source == "SDR":
            return snap["station"], " | ".join(part for part in (snap["mode"], status) if part)
        # A station has no end, so only the time so far is shown.
        long = snap.get("duration") or 0
        time = media.time_readout(snap.get("position"), long) if long > 0 else media.format_time(snap.get("position") or 0)
        return media.now_playing_summary(snap) or "Nothing playing", f"{time} | {status}"

    def refresh(self):
        page, snap = self.sources.get(self.source, (None, {}))
        title, detail = self.words(snap)
        self.bar.say(self.source.upper() if self.source else "PLAYER")
        self.switch.setVisible(len(self.sources) > 1)
        self.title.setText(title)
        self.detail.setText(detail)
        self.tab.setAccessibleDescription(" ".join((title, detail)).strip())
        duration = snap.get("duration") or 0
        progress = max(0, min(1, (snap.get("position") or 0) / duration)) if duration > 0 else None
        if progress != self.progress:
            self.progress = progress
            self.panel.update(Panel.THROUGH)
        self.tab.update()
        artwork = (snap.get("tags") or {}).get("art")
        if artwork != self.art_bytes:
            self.art_bytes = artwork
            pixmap = QPixmap()
            if artwork and pixmap.loadFromData(bytes(artwork)):
                self.art.setPixmap(pixmap.scaled(69, 69, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation))
            else:
                self.art.clear()
        has_cover = bool(artwork and self.art.pixmap() and not self.art.pixmap().isNull())
        shown = has_cover or snap.get("kind") == "audio"
        self.art.setVisible(shown)
        screen = Panel.SCREEN
        left = screen.left() + (82 if shown else 10)
        for part, top, high in ((self.title, 6, 20), (self.detail, 28, 18), (self.levels, 50, 24)):
            part.setGeometry(left, screen.top() + top, screen.right() - 7 - left, high)
        playing = bool(snap.get("playing", False))
        if playing != self.levels.playing:
            self.levels.playing = playing
            self.levels.update()
        for action, button in self.buttons.items():
            works = callable(getattr(page, action, None))
            button.setEnabled(works)
            if action in ("play_prev", "play_next"):
                button.setVisible(works or page is None)
        self.opener.setEnabled(self.TABS.get(self.source, media.TAB) in (getattr(self.parentWidget(), "names", None) or ()))
        self.dress()
