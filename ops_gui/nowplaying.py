"""Window-wide playback controls for the existing FM and media engines."""
from PyQt6.QtCore import QEvent, QPropertyAnimation, QEasingCurve, QRectF, Qt, QTimer, QVariantAnimation
from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap, QRegion
from PyQt6.QtWidgets import QAbstractButton, QWidget, QLabel, QHBoxLayout, QVBoxLayout, QSizePolicy

from . import ace_controls, media, style


class CassetteKey(ace_controls.DepthButton):
    def paintEvent(self, event):
        if not style.DEPTH_CONTROLS:
            super().paintEvent(event)


class CassetteTransport(QWidget):
    def __init__(self):
        super().__init__()
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(0)
        self.setFixedHeight(40)
        self.buttons = []

    def add_key(self, text):
        key = CassetteKey(text)
        key.setProperty("aceCompact", True)
        key.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        key.installEventFilter(self)
        key.pressed.connect(self.update)
        key.released.connect(self.update)
        self.row.addWidget(key, 1)
        self.buttons.append(key)
        return key

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.EnabledChange,
                            QEvent.Type.FocusIn, QEvent.Type.FocusOut, QEvent.Type.StyleChange):
            self.update()
        return super().eventFilter(obj, event)

    def paintEvent(self, event):
        if not style.DEPTH_CONTROLS:
            return
        keys = getattr(self, "buttons", [])
        _, _, travel, hover = ace_controls.depth_metrics(self.height())
        items = [(key.text(), key.isDown(), key.isEnabled(),
                  ace_controls.DepthButton.depth_shift(key, travel, hover, self.update)) for key in keys]
        focused = next((i for i, key in enumerate(keys) if key.hasFocus()), None)
        painter = QPainter(self)
        ace_controls.paint_cassette(painter, self.rect(), items, font=self.font(), focused=focused)
        painter.end()


class PlaybackEdge(QAbstractButton):
    """The drawer paints the continuous edge. This hit area supplies button semantics."""

    def __init__(self, drawer):
        super().__init__(drawer)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Now playing drawer")
        self.setToolTip("Open now playing")
        self.setCheckable(True)
        self.clicked.connect(drawer.toggle)
        self.move(drawer.WIDTH - 2, 16)
        self.slide = QVariantAnimation(self)
        self.slide.setDuration(110)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.slide.valueChanged.connect(self.set_extent)
        self.phase = 0
        self.beat = QTimer(self)
        self.beat.setInterval(140)
        self.beat.timeout.connect(self.advance)
        self.set_extent(drawer.TAB)

    @staticmethod
    def playback_target(page, snap):
        # A menu runs a nested event loop. Ignore progress and metadata changes,
        # but never send a stale Pause to a different track or a paused player.
        return (id(page), snap.get("path"), snap.get("frequency"), bool(snap.get("playing")), snap.get("status"))

    def menu_target(self):
        drawer = self.parentWidget()
        page, snap = drawer.sources.get(drawer.source, (None, {}))
        self._menu_source = drawer.source
        self._menu_target = self.playback_target(page, snap)
        self._menu_expanded = drawer.expanded
        state = {name: callable(getattr(page, name, None)) for name in drawer.buttons}
        state.update(source=drawer.source, playing=snap.get("playing"), stopped=snap.get("status") == "Stopped",
                     switch=len(drawer.sources) > 1, expanded=drawer.expanded)
        return "now_playing", state

    def menu_do(self, item_id):
        drawer = self.parentWidget()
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
        drawer = self.parentWidget()
        animate = (self.isVisible() and not drawer.expanded and drawer.playing_sources
                   and not getattr(drawer.parentWidget(), "settings", {}).get("reduce_motion"))
        if animate:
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

    def set_extent(self, width):
        self.setFixedSize(width + 2, 68)
        self.parentWidget().shape_edge(self)

    def peek(self, hover):
        drawer = self.parentWidget()
        width = drawer.PEEK if hover and not drawer.expanded else drawer.TAB
        self.slide.stop()
        if getattr(drawer.parentWidget(), "settings", {}).get("reduce_motion"):
            self.set_extent(width)
        elif width != self.width() - 2:
            self.slide.setStartValue(self.width() - 2)
            self.slide.setEndValue(width)
            self.slide.start()
        self.update()

    def enterEvent(self, event):
        self.peek(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.peek(False)
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            if not event.isAutoRepeat():
                self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        drawer = self.parentWidget()
        tokens = style.TOKENS[getattr(drawer.parentWidget(), "theme", "dark")]
        painter = QPainter(self)
        ink = QColor(tokens["text"])
        # Centre both marks in the exposed lip, excluding the two-pixel seam.
        x = (self.width() + 2) // 2
        y = self.height() // 2 + int(self.isDown())
        # A small pixel equaliser unfolds with the handle. This indicates
        # activity only and never samples audio or polls the player.
        accent = ink if style.HIGH_CONTRAST else QColor(tokens["accent"])
        if drawer.playing_sources:
            levels = (6, 10, 16, 10, 4, 8, 14, 8)
            radius = min(4, (self.width() - 10) // 8)
            for i in range(-radius, radius + 1):
                height = levels[(self.phase + 3 * i) % len(levels)]
                painter.fillRect(x - 1 + 4 * i, y - 13 - height // 2, 2, height, accent)
        elif drawer.sources:
            snap = drawer.sources[drawer.source][1]
            if snap.get("status") == "Stopped":
                painter.fillRect(x - 5, y - 18, 10, 10, ink)
            else:
                for offset in (-5, 2):
                    painter.fillRect(x + offset, y - 19, 3, 12, ink)
        else:
            # Beamed notes keep the drawer recognisable before playback.
            painter.fillRect(x - 4, y - 20, 11, 3, ink)
            for offset in (-4, 5):
                painter.fillRect(x + offset, y - 17, 2, 10, ink)
                painter.fillRect(x + offset - 4, y - 10, 6, 4, ink)
        direction = -1 if drawer.expanded else 1
        for i in range(-3, 4):
            painter.fillRect(x - 2 + direction * (3 - 2 * abs(i)), y + 12 + 2 * i, 4, 2, ink)
        if self.hasFocus() or self.underMouse():
            painter.fillRect(self.width() - 3, 11, 2, self.height() - 22,
                             ink if self.hasFocus() else accent)
        painter.end()


class Cover(QLabel):
    """Draw a pixel record for audio without embedded cover art."""

    def paintEvent(self, event):
        if self.pixmap() and not self.pixmap().isNull():
            super().paintEvent(event)
            return
        tokens = style.TOKENS[getattr(self.window(), "theme", "dark")]
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(tokens["card"]))
        painter.setPen(Qt.PenStyle.NoPen)
        # Render at 23 pixels, then scale in whole steps for crisp grooves.
        painter.scale(4, 4)
        for inset, tone in ((1, "border"), (2, "field"), (3, "border"), (4, "field"),
                            (5, "border"), (6, "field"), (8, "accent"), (11, "text")):
            painter.setBrush(QColor(tokens[tone]))
            painter.drawEllipse(inset, inset, 23 - 2 * inset, 23 - 2 * inset)
        painter.end()


class NowPlayingDrawer(QWidget):
    WIDTH = 300
    TAB = 26
    PEEK = 44
    HEIGHT = 238

    def __init__(self, win):
        super().__init__(win)
        self.setObjectName("nowPlayingDrawer")
        self.setFixedSize(self.WIDTH + self.PEEK, self.HEIGHT)
        self.expanded = False
        self.source = None
        self.sources = {}
        self.video_path = None
        self.playing_sources = set()
        self.art_bytes = None
        self.progress = None
        self.animation = QPropertyAnimation(self, b"pos", self)
        self.animation.finished.connect(self.finish_slide)
        self.animation.setDuration(160)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.panel = QWidget(self)
        self.panel.setGeometry(0, 0, self.WIDTH, self.HEIGHT)
        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("NOW PLAYING"), 1)
        self.switch = ace_controls.DepthButton("Source")
        self.switch.setProperty("aceCompact", True)
        self.switch.setFixedHeight(28)
        self.switch.setToolTip("Switch playback source")
        self.switch.clicked.connect(self.switch_source)
        heading.addWidget(self.switch)
        layout.addLayout(heading)
        row = QHBoxLayout()
        self.art = Cover()
        self.art.setFixedSize(92, 92)
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.art)
        self.title = QLabel("Nothing playing")
        self.title.setWordWrap(True)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        row.addWidget(self.title, 1)
        layout.addLayout(row, 1)
        self.detail = QLabel("")
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.detail)
        transport = CassetteTransport()
        self.buttons = {}
        for label, action in (("Play", "toggle"), ("Stop", "stop_playback"), ("Next", "play_next")):
            button = transport.add_key(label)
            button.clicked.connect(lambda _, name=action: self.control(name))
            self.buttons[action] = button
        layout.addWidget(transport)
        self.transport = transport
        self.tab = PlaybackEdge(self)
        style.crisp_fonts(self)
        self.reposition()
        self.panel.hide()
        self.show()

    def shape_edge(self, edge):
        body = ace_controls.shape(QRectF(0, 0, self.WIDTH - 1, self.HEIGHT - 1), 2)
        lip = ace_controls.shape(QRectF(edge.x(), edge.y(), edge.width() - 1, edge.height() - 1), 2, "last")
        self.outline = body.united(lip)
        self.setMask(QRegion(self.outline.toFillPolygon().toPolygon()).united(
            QRegion(self.outline.translated(1, 1).toFillPolygon().toPolygon())))
        self.update()

    def paintEvent(self, event):
        tokens = style.TOKENS[getattr(self.parentWidget(), "theme", "dark")]
        painter = QPainter(self)
        painter.setPen(QPen(QColor(tokens["border"])))
        painter.setBrush(QColor(tokens["panel"]))
        painter.drawPath(self.outline)
        if self.progress is not None:
            width = self.WIDTH - 24
            painter.fillRect(12, self.HEIGHT - 7, width, 3, QColor(tokens["border"]))
            ink = tokens["text" if style.HIGH_CONTRAST else "accent"]
            painter.fillRect(12, self.HEIGHT - 7, round(width * self.progress), 3, QColor(ink))
        painter.end()

    def target(self):
        from PyQt6.QtCore import QPoint
        return QPoint(0 if getattr(self, "expanded", False) else -self.WIDTH,
                      max(0, min(round(self.parentWidget().height() * 0.42) - 50,
                                 self.parentWidget().height() - self.HEIGHT - 32)))

    def reposition(self):
        animation = getattr(self, "animation", None)
        if animation is not None and animation.state() == QPropertyAnimation.State.Stopped:
            self.move(self.target())

    def toggle(self):
        self.expanded = not self.expanded
        self.tab.setChecked(self.expanded)
        self.tab.peek(False)
        self.tab.sync_motion()
        self.tab.setToolTip("Close now playing" if self.expanded else "Open now playing")
        self.animation.stop()
        self.panel.show()
        if getattr(self.parentWidget(), "settings", {}).get("reduce_motion"):
            self.move(self.target())
            self.finish_slide()
        else:
            self.animation.setStartValue(self.pos())
            self.animation.setEndValue(self.target())
            self.animation.start()
        self.raise_()

    def finish_slide(self):
        # A resize while sliding can invalidate the original end point.
        self.reposition()
        self.panel.setVisible(getattr(self, "expanded", False))

    def sync(self, media_page, radio_page, current):
        sources = {}
        for name, page in (("Media", media_page), ("Radio", radio_page)):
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
        self.tab.sync_motion()
        self.refresh()

    def switch_source(self):
        self.source = next((name for name in self.sources if name != self.source), self.source)
        self.refresh()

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

    def refresh(self):
        page, snap = self.sources.get(self.source, (None, {}))
        playing = snap.get("playing", False)
        self.switch.setVisible(len(self.sources) > 1)
        self.title.setText((snap.get("station") or "FM radio") if self.source == "Radio" else
                           media.now_playing_summary(snap) or "Nothing playing")
        if self.source == "Radio" and snap:
            detail = f'{snap["frequency"]:.2f} MHz'
        elif snap:
            detail = media.time_readout(snap.get("position"), snap.get("duration"))
        else:
            detail = ""
        if snap:
            status = "Playing" if playing else snap.get("status", "Paused")
            detail += "  |  " + status
        self.detail.setText(detail)
        self.tab.setAccessibleDescription(" ".join((self.title.text(), detail)).strip())
        duration = snap.get("duration") or 0
        progress = max(0, min(1, (snap.get("position") or 0) / duration)) if duration > 0 else None
        if progress != self.progress:
            self.progress = progress
            self.update(12, self.HEIGHT - 7, self.WIDTH - 24, 3)
        self.tab.update()
        artwork = (snap.get("tags") or {}).get("art")
        if artwork != getattr(self, "art_bytes", None):
            self.art_bytes = artwork
            pixmap = QPixmap()
            if artwork and pixmap.loadFromData(bytes(artwork)):
                self.art.setPixmap(pixmap.scaled(92, 92, Qt.AspectRatioMode.KeepAspectRatio,
                                                  Qt.TransformationMode.FastTransformation))
            else:
                self.art.clear()
        has_cover = bool(artwork and self.art.pixmap() and not self.art.pixmap().isNull())
        self.art.setVisible(has_cover or snap.get("kind") == "audio")
        self.buttons["toggle"].setText("Pause" if playing else "Play")
        for action, button in self.buttons.items():
            button.setEnabled(callable(getattr(page, action, None)))
        self.transport.update()
