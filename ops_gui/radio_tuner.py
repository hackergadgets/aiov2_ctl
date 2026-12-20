"""The retro FM radio face (#512): a dial, presets, a signal meter and a stereo light.

This is only the friendly front end. It drives ops_agent.fmradio.FmRadio, which in turn drives the one
shared ops_agent.sdr.SDR engine: no DSP, no second dongle owner, no new radio path. All the colours come
from ops_gui.style.TOKENS for the current theme, which already carries the Spectral palette when the
Spectral skin is on, so the same widget looks right in both the pixel UI and the Spectral UI.

Receive only: nothing here can transmit.
"""
import math
import time

from ops_agent.fmradio import FM_BAND_LOW_MHZ, FM_BAND_HIGH_MHZ, FM_STEP_MHZ, signal_fraction

TICK_MS = 300                       # how often the readout, meter, stereo light and RDS name refresh


def meter_fraction(panel, engine, radio, now):
    """Show the same fresh channel measurement as the SDR waterfall, even with audio muted."""
    if panel is None:
        return radio.signal_fraction()
    if engine is None or getattr(panel, "sdr", None) is not engine:
        return 0.0
    frames = getattr(panel, "frames", None)
    if frames is None or frames.label(now) or getattr(engine, "pending_freq", None) is not None:
        return 0.0
    if frames.capture is None or frames.capture is not getattr(engine, "panadapter_fd", None):
        return 0.0
    if getattr(engine, "modulation", None) != "WFM" or abs(engine.freq_mhz - radio.mhz) > 0.005:
        return 0.0
    db = getattr(panel.view, "snr", None)
    return signal_fraction(db) if db is not None and math.isfinite(db) else 0.0


def dial_fraction(mhz):
    """Where a frequency sits along the dial, 0.0 at 87.5 MHz to 1.0 at 108 MHz."""
    span = FM_BAND_HIGH_MHZ - FM_BAND_LOW_MHZ
    return max(0.0, min(1.0, (float(mhz) - FM_BAND_LOW_MHZ) / span))


def dial_ticks(step_mhz=1.0):
    """Regular ticks across the band, each as (mhz, fraction, whole MHz)."""
    ticks = []
    mhz = FM_BAND_LOW_MHZ
    while mhz <= FM_BAND_HIGH_MHZ + 1e-9:
        ticks.append((round(mhz, 1), dial_fraction(mhz), abs(mhz - round(mhz)) < 1e-9))
        mhz += step_mhz
    return ticks


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the same shape the other tabs use.

    `win` is the main window. The radio shares the window's single SDR engine (win.sdr). activate() wakes
    the face and starts audio; deactivate() ends the listening session and stops the refresh timer.
    Qt is imported here so the pure helpers above load without it.
    """
    from PyQt6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, QVariantAnimation, QEasingCurve
    from PyQt6.QtGui import QColor, QFont, QPainter, QPen
    from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                                 QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

    from . import ace_controls, style
    from ops_agent import fmradio

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def engine():
        """The one shared receiver, or None before the SDR tab has built it."""
        return getattr(win, "sdr", None)

    class Dial(QWidget):
        """A receiver scale with a sliding tuning needle and favourite markers."""

        def __init__(self):
            super().__init__()
            self.setMinimumHeight(84)                       # scale, ticks and rail; the readout needs the rest
            self.mhz = FM_BAND_LOW_MHZ
            self._target = None
            self.motion = QVariantAnimation(self)
            self.motion.setDuration(180)
            self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.motion.valueChanged.connect(self._move_needle)
            self.favourites = []
            self.setAccessibleName("FM tuning scale")
            self._ticks = dial_ticks(0.5)

        def _move_needle(self, mhz):
            self.mhz = mhz
            self.update()

        def tune(self, mhz):
            if mhz == self._target:
                return
            first = self._target is None
            self._target = mhz
            if first:
                self._move_needle(mhz)
                return
            self.motion.stop()
            self.motion.setStartValue(self.mhz)
            self.motion.setEndValue(mhz)
            self.motion.start()

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            w, h = self.width(), self.height()
            p.fillRect(self.rect(), QColor(t["field"]))
            p.setPen(QColor(t["border"]))
            p.drawRect(self.rect().adjusted(0, 0, -1, -1))

            font = QFont(self.font()) if style.spectral_on() else style.pixel_font(16)
            if style.spectral_on():
                font.setPixelSize(14)
            p.setFont(font)
            label_width = p.fontMetrics().horizontalAdvance("108.0") + 8
            left, right = label_width // 2 + 5, w - label_width // 2 - 5
            span = right - left
            rail = h - 22
            label_bottom = 28
            p.setPen(QColor(t["muted"]))
            for mhz, frac, whole in self._ticks:
                x = int(left + span * frac)
                end = mhz in (FM_BAND_LOW_MHZ, FM_BAND_HIGH_MHZ)
                # Leave room for both end labels, even on the smaller receiver display.
                major = end or (whole and int(mhz) % 4 == 0 and
                                x - left >= label_width and right - x >= label_width)
                p.setPen(QColor(t["text"] if major else t["muted"]))
                p.drawLine(x, label_bottom + 3, x, label_bottom + (min(38, h - 54) if major else 14 if whole else 8))
                if major:
                    label = f"{mhz:.1f}" if end else str(int(mhz))
                    p.drawText(QRectF(x - label_width / 2, 4, label_width, 23),
                               Qt.AlignmentFlag.AlignCenter, label)

            # The lower rail represents the physical track the needle travels along.
            p.setPen(QPen(QColor(t["border"]), 5))
            p.drawLine(left, rail, right, rail)
            p.setPen(QPen(QColor(t["muted"]), 1))
            p.drawLine(left, rail, right, rail)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t["accent2"]))
            for fav in self.favourites:
                x = left + span * dial_fraction(fav["f"])
                p.drawRect(QRectF(x - 2, rail + 8, 4, 6))

            x = left + span * dial_fraction(self.mhz)
            p.setBrush(QColor(t["accent"]))
            p.drawRect(QRectF(x - 1.5, label_bottom, 3, rail - label_bottom + 3))
            p.drawRect(QRectF(x - 5, rail - 4, 10, 9))
            p.end()

    class CassetteWindow(QWidget):
        """A small, static tape window alongside the FM scale."""

        def __init__(self):
            super().__init__()
            self.setMinimumWidth(144)
            self.setMaximumWidth(190)

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, style.spectral_on())
            window = QRectF(self.rect()).adjusted(2, 2, -2, -2)
            p.setPen(QColor(t["border"]))
            p.setBrush(QColor(t["field"]))
            p.drawPath(ace_controls.shape(window, 1))
            y = window.center().y()
            p.setPen(QPen(QColor(t["muted"]), 2))
            p.drawLine(QPointF(window.width() * .25 + 2, y + 22), QPointF(window.width() * .75 + 2, y + 22))
            for x in (window.width() * .25 + 2, window.width() * .75 + 2):
                centre = QPointF(x, y)
                p.setPen(QColor(t["muted"]))
                p.setBrush(QColor(t["row"]))
                p.drawEllipse(centre, 23, 23)
                p.setPen(QColor(t["border"]))
                p.setBrush(QColor(t["field"]))
                p.drawEllipse(centre, 15, 15)
                p.setPen(QPen(QColor(t["accent2"]), 3))
                for angle in (0, 120, 240):
                    p.save()
                    p.translate(centre)
                    p.rotate(angle)
                    p.drawLine(0, -5, 0, -12)
                    p.restore()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(t["muted"]))
                p.drawEllipse(centre, 4, 4)
            p.end()

    class Speaker(QWidget):
        """Stepped speaker cones behind a slotted grille, drawn with the current skin."""

        def __init__(self):
            super().__init__()
            self.setMinimumWidth(104)
            self.setMaximumWidth(210)
            self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            frame = QRectF(self.rect()).adjusted(1, 1, -2, -2)
            p.setPen(QColor(t["border"]))
            p.setBrush(QColor(t["field"]))
            p.drawPath(ace_controls.shape(frame, 2))
            size = min(frame.width() - 16, frame.height() - 20)
            cone = QRectF(0, 0, size, size)
            cone.moveCenter(frame.center())
            for inset, colour in ((0, "border"), (6, "row"), (16, "field"), (size / 3, "muted")):
                p.setBrush(QColor(t[colour]))
                p.drawPath(ace_controls.shape(cone.adjusted(inset, inset, -inset, -inset), 3))
            p.setPen(QColor(t["border"]))
            for y in range(int(frame.top()) + 8, int(frame.bottom()) - 4, 7):
                p.drawLine(int(frame.left()) + 8, y, int(frame.right()) - 8, y)
            p.end()

    class TransportKey(QPushButton):
        """Keep native hit areas and signals over the shared cassette face."""

        def paintEvent(self, event):
            if not style.DEPTH_CONTROLS:
                super().paintEvent(event)

    class Transport(QWidget):
        def __init__(self):
            super().__init__()
            self.keys = []
            self.row = QHBoxLayout(self)
            self.row.setContentsMargins(0, 0, 0, 0)

        def add_key(self, text):
            button = TransportKey(text)
            button.setProperty("aceCompact", True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
            button.pressed.connect(self.update)
            button.released.connect(self.update)
            button.installEventFilter(self)
            self.row.addWidget(button, 1)
            self.keys.append(button)
            return button

        def eventFilter(self, obj, event):
            if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.EnabledChange,
                                QEvent.Type.StyleChange):
                self.update()
            return super().eventFilter(obj, event)

        def refresh(self):
            self.row.setSpacing(0 if style.DEPTH_CONTROLS else 4)
            self.setMinimumHeight(48 if style.DEPTH_CONTROLS else 0)
            self.setMaximumHeight(48 if style.DEPTH_CONTROLS else 16777215)
            for button in self.keys:
                button.update()
            self.update()

        def paintEvent(self, _):
            if not style.DEPTH_CONTROLS:
                return
            _, _, travel, hover = ace_controls.depth_metrics(self.height())
            items = [(button.text(), button.isDown(), button.isEnabled(),
                      ace_controls.DepthButton.depth_shift(button, travel, hover, self.update))
                     for button in self.keys]
            p = QPainter(self)
            ace_controls.paint_cassette(p, self.rect(), items, font=self.keys[0].font())
            p.end()

    class PresetName(QLineEdit):
        def keyPressEvent(self, event):
            super().keyPressEvent(event)
            # Let the editor handle selection and Return first. Unused arrows must
            # not reach the panel and retune while a name is being edited.
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Left, Qt.Key.Key_Right,
                               Qt.Key.Key_Up, Qt.Key.Key_Down):
                event.accept()

    class WrapLabel(QLabel):
        """A wrapping label that keeps the height its text needs at its width, so the dial gives way first."""

        def __init__(self, text=""):
            super().__init__(text)
            self.setWordWrap(True)

        def _hold(self):
            self.setMinimumHeight(max(0, self.heightForWidth(max(1, self.width()))))

        def setText(self, text):
            super().setText(text)
            self._hold()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self._hold()

        def changeEvent(self, event):
            super().changeEvent(event)
            self._hold()

    class Meter(QWidget):
        """A small segmented signal-strength meter."""

        def __init__(self):
            super().__init__()
            self.setMinimumSize(90, 18)
            self.fraction = 0.0

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            segs = 10
            on = int(round(self.fraction * segs))
            gap, w = 3, (self.width() - (segs - 1) * 3) / segs
            for i in range(segs):
                x = i * (w + gap)
                lit = i < on
                p.setPen(Qt.PenStyle.NoPen)
                colour = t["toast_good"] if lit else t["border"]
                p.setBrush(QColor(colour))
                p.drawRect(QRectF(x, 0, w, self.height()))
            p.end()

    class RadioTuner(QWidget):
        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._radio = None
            self._want_audio = False        # listening session, including when the face is hidden
            self._paused = False
            self._stopped = False
            self._audio_engine = None
            self._fav_store = fmradio.FavouritesStore()
            self._name_mhz = None
            self._step_mhz = FM_STEP_MHZ
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self._build()

        # ---- the one shared engine, wrapped once it exists
        def radio(self):
            eng = engine()
            if eng is None:
                return None
            if self._radio is None or self._radio._sdr is not eng:
                self._radio = fmradio.FmRadio(eng, favourites=self._fav_store)
                self._radio.step_mhz = self._step_mhz
            return self._radio

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(12, 3, 12, 3)
            root.setSpacing(8)

            self.receiver = QFrame()
            self.receiver.setObjectName("radioReceiver")
            face = QVBoxLayout(self.receiver)
            face.setContentsMargins(14, 3, 14, 3)
            face.setSpacing(4)
            root.addWidget(self.receiver, 1)

            deck = QHBoxLayout()
            self.speakers = [Speaker(), Speaker()]
            deck.addWidget(self.speakers[0], 1)
            centre = QVBoxLayout()
            centre.setSpacing(4)
            deck.addLayout(centre, 5)
            deck.addWidget(self.speakers[1], 1)
            face.addLayout(deck, 1)

            header = QHBoxLayout()
            self.band = QLabel("FM")
            header.addWidget(self.band)
            header.addStretch(1)
            self.stereo = QLabel("● STEREO")
            self.stereo.setObjectName("stereoLight")
            header.addWidget(self.stereo)
            self.step = ace_controls.DepthButton("Coarse · 100 kHz")
            self.step.setProperty("aceCompact", True)
            self.step.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.step.clicked.connect(self._toggle_step)
            header.insertWidget(1, self.step)
            centre.addLayout(header)

            self.dial = Dial()
            centre.addWidget(self.dial, 1)
            self.cassette_window = CassetteWindow()

            readout = QHBoxLayout()
            self.freq_label = QLabel("---.--")
            self.freq_label.setObjectName("radioFrequency")
            readout.addWidget(self.freq_label)
            self.unit = QLabel("MHz")
            readout.addWidget(self.unit, alignment=Qt.AlignmentFlag.AlignVCenter)
            readout.addSpacing(12)
            station_status = QVBoxLayout()
            self.station = WrapLabel("")
            self.station.setObjectName("stationName")
            self.station.setTextFormat(Qt.TextFormat.PlainText)
            self.station.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            station_status.addWidget(self.station)
            meter_row = QHBoxLayout()
            meter_row.addWidget(QLabel("Signal"))
            self.meter = Meter()
            self.meter.setFixedHeight(22)
            self.meter.setAccessibleName("Signal strength")
            meter_row.addWidget(self.meter, 1)
            station_status.addLayout(meter_row)
            readout.addLayout(station_status, 1)
            readout.addWidget(self.cassette_window, 1)
            centre.addLayout(readout)

            # The paired captions sit above a single five-key transport.
            captions = QHBoxLayout()
            self.transport = Transport()
            for title, actions in (("Tuning", (("−", "tune_down"), ("+", "tune_up"))),
                                   ("Seek", (("◀", "seek_down"), ("▶", "seek_up")))):
                caption = QLabel(title)
                caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
                captions.addWidget(caption, 2)
                for text, action in actions:
                    button = self.transport.add_key(text)
                    button.setAccessibleName(action.replace("_", " ").capitalize())
                    button.clicked.connect(lambda _=False, name=action: self._do(name))
                    if action.startswith("tune"):
                        button.setAutoRepeat(True)
                        button.setAutoRepeatDelay(350)
                        button.setAutoRepeatInterval(120)
            preset_caption = QLabel("Preset")
            preset_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
            captions.addWidget(preset_caption, 1)
            face.addLayout(captions)
            self.save = self.transport.add_key("☆ Save")
            self.save.clicked.connect(self._save_fav)
            face.addWidget(self.transport)

            editing = QHBoxLayout()
            editing.addWidget(QLabel("Preset name"))
            self.preset_name = PresetName()
            self.preset_name.setMaxLength(fmradio.NAME_LEN)
            self.preset_name.setPlaceholderText("Station name")
            self.preset_name.setAccessibleName("Preset station name")
            self.preset_name.returnPressed.connect(self._save_fav)
            self.preset_name.setMaximumWidth(265)
            editing.addWidget(self.preset_name, 1)
            self.remove = ace_controls.DepthButton("Remove preset")
            self.remove.setProperty("aceCompact", True)
            self.remove.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.remove.clicked.connect(self._remove_fav)
            editing.addWidget(self.remove)
            editing.addSpacing(8)
            editing.addWidget(QLabel("Presets"))
            editing.addSpacing(8)
            self.presets_scroll = QScrollArea()
            self.presets_scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.presets_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.presets_scroll.horizontalScrollBar().setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.presets_scroll.setWidgetResizable(True)
            self.presets_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.presets = QWidget()
            self.presets_row = QHBoxLayout(self.presets)
            self.presets_row.setContentsMargins(0, 3, 0, 3)
            self.presets_row.setSpacing(6)
            self.presets_scroll.setWidget(self.presets)
            self.presets.installEventFilter(self)
            editing.addWidget(self.presets_scroll, 3)
            face.addLayout(editing)
            self._appearance = None
            self._refresh_appearance(False)
            self._rebuild_presets()

        def _refresh_appearance(self, lit):
            t = tok()
            appearance = (tuple(t.items()), style.SPECTRAL, style.FONT_OVERRIDE, style.DEPTH_CONTROLS, lit)
            if appearance == self._appearance:
                return
            self._appearance = appearance
            self.receiver.setStyleSheet(
                f"QFrame#radioReceiver {{ background: {t['card']}; "
                f"border: 2px solid {t['border']}; }}")
            self.band.setStyleSheet(f"color: {t['muted']}; font-weight: bold;")
            self.unit.setStyleSheet(f"color: {t['muted']};")
            self.stereo.setStyleSheet(
                f"color: {t['toast_good'] if lit else t['muted']}; font-weight: bold;")
            font = (style.families()[0] if style.spectral_on()
                    else style.pixel_font(64).family())
            self.freq_label.setStyleSheet(
                f'color: {t["accent2"]}; background: {t["field"]}; font-family: "{font}"; font-size: 64px; font-weight: bold;')
            self.station.setStyleSheet(f"color: {t['accent2']}; font-size: 24px;")
            for speaker in self.speakers:
                speaker.update()
            self.freq_label.ensurePolished()                 # the readout keeps its whole glyph height
            self.freq_label.setMinimumHeight(self.freq_label.fontMetrics().height())
            self.dial.update()
            self.cassette_window.update()
            self.transport.refresh()
            self.meter.update()
            self._size_presets()

        def _rebuild_presets(self):
            while self.presets_row.count():
                item = self.presets_row.takeAt(0)
                if item.widget():
                    item.widget().hide()
                    item.widget().deleteLater()
            favs = self._fav_store.load()
            self.dial.favourites = favs
            self.dial.update()
            self._preset_buttons = []
            for fav in favs:
                label = fav["n"] or f"{fav['f']:.2f}"
                b = ace_controls.DepthButton(label)
                b.setProperty("aceCompact", True)
                b.setToolTip(f"{fav['f']:.2f} MHz")
                b.setCheckable(True)
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.clicked.connect(lambda _=False, f=fav["f"]: self._play(f))
                self.presets_row.addWidget(b)
                self._preset_buttons.append((fav["f"], b))
            self.presets_row.addStretch(1)
            self._size_presets()

        def eventFilter(self, obj, event):
            if obj is self.presets and event.type() == QEvent.Type.LayoutRequest:
                # A live skin change can alter the button hints after the row is built.
                self._size_presets()
            return super().eventFilter(obj, event)

        def _size_presets(self):
            for _, button in getattr(self, "_preset_buttons", []):
                button.ensurePolished()
            self.presets_scroll.setFixedHeight(
                max(40, self.presets_row.sizeHint().height()) +
                self.presets_scroll.horizontalScrollBar().sizeHint().height())

        def _do(self, action):
            radio = self.radio()
            if radio is None:
                return
            getattr(radio, action)()
            self.tick()

        def _play(self, mhz):
            radio = self.radio()
            if radio is not None:
                radio.play_favourite(mhz)
            self.tick()

        def jump_to(self, mhz):
            """Tune to a saved frequency from another page (Favourites)."""
            self._play(mhz)

        def _toggle_step(self):
            self._step_mhz = (fmradio.FM_FINE_STEP_MHZ if self._step_mhz == FM_STEP_MHZ
                              else FM_STEP_MHZ)
            self.step.setText("Fine · 10 kHz" if self._step_mhz == fmradio.FM_FINE_STEP_MHZ
                              else "Coarse · 100 kHz")
            radio = self.radio()
            if radio is not None:
                radio.step_mhz = self._step_mhz
            self.setFocus()

        def _save_fav(self):
            radio = self.radio()
            if radio is not None and radio.active:
                name = fmradio.clean_name(self.preset_name.text() or radio.station_name() or "")
                radio.save_favourite(name)
                self.preset_name.setText(name)
                self._rebuild_presets()
                self.tick()
                self.setFocus()

        def _remove_fav(self):
            radio = self.radio()
            if radio is not None and radio.active:
                radio.remove_favourite()
                self.preset_name.clear()
                self._rebuild_presets()
                self.tick()
                self.setFocus()

        def _toggle_fav(self):
            radio = self.radio()
            if radio is not None:
                if radio.is_favourite():
                    self._remove_fav()
                else:
                    self._save_fav()

        def keyPressEvent(self, e):
            k = e.key()
            if k in (Qt.Key.Key_Left,):
                self._do("tune_down")
            elif k in (Qt.Key.Key_Right,):
                self._do("tune_up")
            elif k in (Qt.Key.Key_Up,):
                self._do("seek_up")
            elif k in (Qt.Key.Key_Down,):
                self._do("seek_down")
            elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                self._toggle_fav()
            else:
                super().keyPressEvent(e)

        def tick(self):
            radio = self.radio()
            if radio is None or not radio.active:
                if not self.isVisible():
                    return
                self.freq_label.setText("---.--")
                self.station.setText("Open the SDR tab once to power up the receiver")
                self.meter.fraction = 0.0
                self.meter.update()
                self._refresh_appearance(False)
                for _, button in self._preset_buttons:
                    button.setChecked(False)
                self._set_saved(False, active=False)
                return
            eng = engine()
            owner = getattr(self, "_audio_engine", None)
            if (self._want_audio and not getattr(self, "_paused", False)
                    and eng is not owner and (owner is None or
                    getattr(win, "current_name", lambda: "Radio")() == "Radio")):
                self._start_listening(radio, eng)
            if not self.isVisible():
                return
            mhz = radio.mhz
            self.freq_label.setText(f"{mhz:.2f}")
            self.station.setText(radio.station_name() or "")
            favs = self._fav_store.load()
            if favs != self.dial.favourites:
                self._rebuild_presets()
            self.dial.tune(mhz)
            self.meter.fraction = meter_fraction(getattr(win, "pages", {}).get("SDR"), eng, radio, time.monotonic())
            self.meter.update()
            self._refresh_appearance(radio.stereo() is True)
            saved = False
            for frequency, button in self._preset_buttons:
                selected = frequency == mhz
                button.setChecked(selected)
                saved |= selected
            if mhz != self._name_mhz:
                self._name_mhz = mhz
                name = next((fav["n"] for fav in favs if fav["f"] == mhz), "")
                self.preset_name.setText(name)
            self.preset_name.setPlaceholderText(radio.station_name() or "Station name")
            self._set_saved(saved)

        def _set_saved(self, saved, active=True):
            text = "★ Overwrite" if saved else "☆ Save"
            if self.save.text() != text:
                self.save.setText(text)
                self.transport.update()
            self.save.setToolTip("Overwrite the name of this preset" if saved else "Save this frequency as a preset")
            self.save.setEnabled(active)
            self.remove.setEnabled(active and saved)
            self.preset_name.setEnabled(active)

        # ---- tab lifecycle
        def activate(self):
            if self._want_audio and self.now_playing_state() is not None:
                return                      # preserve the station and pause state when returning
            self._want_audio = True
            self._paused = False
            self._stopped = False
            self._name_mhz = None
            self.setFocus()
            eng = engine()
            radio = self.radio()
            if radio is not None and radio.active and eng is not None:
                self._start_listening(radio, eng)
            self._rebuild_presets()
            self.timer.start(TICK_MS)
            self.tick()

        def _start_listening(self, radio, eng):
            radio.tune(radio.mhz, step=fmradio.FM_FINE_STEP_MHZ)
            self._audio_engine = eng
            if hasattr(eng, "start_audio") and not getattr(eng, "audio_enabled", False):
                eng.start_audio(radio.mhz)

        def now_playing_state(self):
            if not getattr(self, "_want_audio", False):
                return None
            eng = engine()
            radio = self.radio()
            if radio is None or not radio.active or eng is None:
                return None
            if eng is not getattr(self, "_audio_engine", None) or getattr(eng, "modulation", None) != "WFM":
                return None
            frequency = getattr(eng, "pending_freq", None)
            if frequency is None:
                frequency = getattr(eng, "freq_mhz", radio.mhz)
            if not fmradio.in_band(frequency):
                return None
            mhz = radio.mhz
            name = radio.station_name() or next((fav["n"] for fav in self._fav_store.load()
                                                if fav["f"] == mhz), "")
            return {"kind": "radio", "station": name, "frequency": mhz,
                    "playing": bool(getattr(eng, "audio_enabled", False)),
                    "status": "Stopped" if getattr(self, "_stopped", False) else "Paused"}

        def toggle(self):
            snap = self.now_playing_state()
            eng = engine()
            if snap is None or eng is None:
                return
            self._paused = snap["playing"]
            self._stopped = False
            if snap["playing"]:
                eng.stop_audio()
            else:
                eng.start_audio(snap["frequency"])

        def stop_playback(self):
            self._paused = True
            self._stopped = True
            eng = engine()
            if self.now_playing_state() is not None and eng is not None:
                eng.stop_audio()

        def play_next(self):
            if self.now_playing_state() is not None:
                self._do("seek_up")

        def deactivate(self):
            was_active = self._want_audio
            self._want_audio = False
            owner = getattr(self, "_audio_engine", None)
            self._audio_engine = None
            self.timer.stop()
            self.dial.motion.stop()
            if self.dial._target is not None:
                self.dial._move_needle(self.dial._target)
            if not was_active:              # we were not the owner, so leave another consumer's audio running
                return
            eng = engine()
            if eng is not None and eng is owner and getattr(eng, "audio_enabled", False):
                eng.stop_audio()

    panel = RadioTuner()
    return panel, panel.activate, panel.deactivate

