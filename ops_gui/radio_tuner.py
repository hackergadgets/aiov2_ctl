"""The retro FM radio face (#512): a dial, presets, a signal meter and a stereo light.

This is only the friendly front end. It drives ops_agent.fmradio.FmRadio, which in turn drives the one
shared ops_agent.sdr.SDR engine: no DSP, no second dongle owner, no new radio path. All the colours come
from ops_gui.style.TOKENS for the current theme, which already carries the Spectral palette when the
Spectral skin is on, so the same widget looks right in both the pixel UI and the Spectral UI.

See build_panel's docstring and the module-level WIRING note for exactly how the app registers this and
how the two skins feed it. Receive only: nothing here can transmit.
"""
from ops_agent.fmradio import FM_BAND_LOW_MHZ, FM_BAND_HIGH_MHZ, FM_STEP_MHZ

TICK_MS = 300                       # how often the readout, meter, stereo light and RDS name refresh


def dial_fraction(mhz):
    """Where a frequency sits along the dial, 0.0 at 87.5 MHz to 1.0 at 108 MHz."""
    span = FM_BAND_HIGH_MHZ - FM_BAND_LOW_MHZ
    return max(0.0, min(1.0, (float(mhz) - FM_BAND_LOW_MHZ) / span))


def dial_ticks(step_mhz=1.0):
    """Whole-MHz tick marks across the band, each as (mhz, fraction, labelled)."""
    ticks = []
    mhz = FM_BAND_LOW_MHZ
    while mhz <= FM_BAND_HIGH_MHZ + 1e-9:
        ticks.append((round(mhz, 1), dial_fraction(mhz), abs(mhz - round(mhz)) < 1e-9))
        mhz += step_mhz
    return ticks


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the same shape the other tabs use.

    `win` is the main window. The radio shares the window's single SDR engine (win.sdr). activate() wakes
    the face and starts audio; deactivate() stops audio and the refresh timer so the dongle is free for
    the SDR tab (one owner only). Qt is imported here so the pure helpers above load without it.
    """
    from PyQt6.QtCore import QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QFont, QPainter, QPen
    from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)

    from . import style
    from ops_agent import fmradio

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def engine():
        """The one shared receiver, or None before the SDR tab has built it."""
        return getattr(win, "sdr", None)

    class Dial(QWidget):
        """The sweep dial: a lit scale with a needle at the tuned frequency and dots on favourites."""

        def __init__(self):
            super().__init__()
            self.setMinimumHeight(110)
            self.mhz = FM_BAND_LOW_MHZ
            self.favourites = []
            self.signal = 0.0

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            w, h = self.width(), self.height()
            face = QColor(t["field"] if theme() == "dark" else t["card"])
            p.fillRect(self.rect(), face)
            left, right, base = 16, w - 16, h - 34
            # The lit scale line, brightened by the live signal strength.
            glow = QColor(style.good_colour(theme()))
            glow.setAlpha(80 + int(150 * max(0.0, min(1.0, self.signal))))
            p.setPen(QPen(glow, 3))
            p.drawLine(left, base, right, base)
            span = right - left
            p.setFont(QFont(self.font().family(), 8))
            for mhz, frac, labelled in dial_ticks():
                x = left + span * frac
                p.setPen(QPen(QColor(t["text"]), 1))
                p.drawLine(int(x), base - (9 if labelled else 5), int(x), base)
                if labelled and int(mhz) % 2 == 0:
                    p.setPen(QColor(t["muted"]))
                    p.drawText(QRectF(x - 14, base + 2, 28, 14), Qt.AlignmentFlag.AlignCenter, str(int(mhz)))
            # Favourite dots sit just under the scale.
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t["accent2"]))
            for fav in self.favourites:
                x = left + span * dial_fraction(fav["f"])
                p.drawEllipse(QRectF(x - 2.5, base - 20, 5, 5))
            # The needle.
            nx = left + span * dial_fraction(self.mhz)
            p.setPen(QPen(QColor(t["accent"]), 2))
            p.drawLine(int(nx), 8, int(nx), base + 6)
            p.end()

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
                colour = style.good_colour(theme()) if lit else t["border"]
                p.setBrush(QColor(colour))
                p.drawRect(QRectF(x, 0, w, self.height()))
            p.end()

    class RadioTuner(QWidget):
        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._radio = None
            self._want_audio = False        # set while the Radio tab is showing; tick starts audio once the engine is up
            self._fav_store = fmradio.FavouritesStore()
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
            return self._radio

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(14, 14, 14, 14)
            root.setSpacing(10)

            readout = QHBoxLayout()
            self.freq_label = QLabel("---.-")
            self.freq_label.setFont(QFont(self.font().family(), 34, QFont.Weight.Bold))
            self.unit = QLabel("MHz")
            self.stereo = QLabel("STEREO")
            self.stereo.setObjectName("stereoLight")
            readout.addWidget(self.freq_label)
            readout.addWidget(self.unit)
            readout.addStretch(1)
            readout.addWidget(self.stereo)
            root.addLayout(readout)

            self.station = QLabel("")
            self.station.setObjectName("stationName")
            root.addWidget(self.station)

            self.dial = Dial()
            root.addWidget(self.dial)

            meter_row = QHBoxLayout()
            meter_row.addWidget(QLabel("Signal"))
            self.meter = Meter()
            meter_row.addWidget(self.meter, 1)
            root.addLayout(meter_row)

            # D-pad row: step, seek, favourite. One thumb runs the lot.
            keys = QHBoxLayout()
            for text, slot in (("◀ Tune", lambda: self._do("tune_down")),
                               ("▶ Tune", lambda: self._do("tune_up")),
                               ("▼ Seek", lambda: self._do("seek_down")),
                               ("▲ Seek", lambda: self._do("seek_up")),
                               ("★ Save", self._toggle_fav)):
                b = QPushButton(text)
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.clicked.connect(slot)
                keys.addWidget(b)
            root.addLayout(keys)

            self.presets = QFrame()
            self.presets_row = QHBoxLayout(self.presets)
            self.presets_row.setContentsMargins(0, 0, 0, 0)
            root.addWidget(self.presets)
            root.addStretch(1)
            self._rebuild_presets()

        def _rebuild_presets(self):
            while self.presets_row.count():
                item = self.presets_row.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            favs = self._fav_store.load()
            for fav in favs:
                label = fav["n"] or f"{fav['f']:.1f}"
                b = QPushButton(label)
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.clicked.connect(lambda _=False, f=fav["f"]: self._play(f))
                self.presets_row.addWidget(b)
            self.presets_row.addStretch(1)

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

        def _toggle_fav(self):
            radio = self.radio()
            if radio is not None:
                radio.toggle_favourite()
                self._rebuild_presets()
                self.tick()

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
            t = tok()
            if radio is None or not radio.active:
                self.freq_label.setText("---.-")
                self.station.setText("Open the SDR tab once to power up the receiver")
                self.stereo.setStyleSheet(f"color: {t['muted']};")
                return
            eng = engine()
            if (self._want_audio and eng is not None and hasattr(eng, "start_audio")
                    and not getattr(eng, "audio_enabled", False)):
                eng.start_audio(radio.mhz)      # the engine came up after activate(): start audio now
            self.freq_label.setText(f"{radio.mhz:.1f}")
            name = radio.station_name()
            self.station.setText(name or "")
            self.dial.mhz = radio.mhz
            self.dial.favourites = self._fav_store.load()
            self.dial.signal = radio.signal_fraction()
            self.dial.update()
            self.meter.fraction = radio.signal_fraction()
            self.meter.update()
            lit = radio.stereo() is True
            colour = style.good_colour(theme()) if lit else t["muted"]
            self.stereo.setStyleSheet(f"color: {colour};")
            self.station.setStyleSheet(f"color: {t['accent']};")
            self.unit.setStyleSheet(f"color: {t['muted']};")

        # ---- tab lifecycle
        def activate(self):
            if self._want_audio:            # already showing: do not re-tune, which would reset the scale
                return
            self._want_audio = True
            eng = engine()
            radio = self.radio()
            if radio is not None and eng is not None:
                radio.tune(radio.mhz)                  # make sure we are in WFM on the FM band
                if hasattr(eng, "start_audio") and not getattr(eng, "audio_enabled", False):
                    eng.start_audio(radio.mhz)
            self._rebuild_presets()
            self.timer.start(TICK_MS)
            self.tick()

        def deactivate(self):
            was_active = self._want_audio
            self._want_audio = False
            self.timer.stop()
            if not was_active:              # we were not the owner, so leave another consumer's audio running
                return
            eng = engine()
            if eng is not None and getattr(eng, "audio_enabled", False):
                eng.stop_audio()

    panel = RadioTuner()
    return panel, panel.activate, panel.deactivate


# =================================================================================================
# WIRING (for the later wiring pass, not done here so no existing file is edited)
# -------------------------------------------------------------------------------------------------
# 1. One shared engine. sdr_panel owns the SDR() instance as its own `self.sdr`. Expose that single
#    instance on the main window as `win.sdr` (set it where sdr_panel.build_panel's engine is created,
#    and clear it on shutdown) so the radio reuses the exact same receiver. The dongle has one owner,
#    so only one of the SDR tab and the Radio tab may run audio at a time: this panel starts audio in
#    activate() and stops it in deactivate(), matching how app.py already stops the SDR engine when its
#    tab is left (see the sdr_sync()/open_selected_page wiring in ops_gui/app.py).
#
# 2. Register the tab beside the SDR tab in ops_gui/app.py, the same way as sdr_panel:
#        from . import radio_tuner
#        radio_widget, self.radio_on, self.radio_off = radio_tuner.build_panel(self, Switch)
#        self.pages["Radio"] = radio_widget
#    then add ("Radio", <icon>, "Radio", <factory>) alongside the other optional_tabs entries if the
#    radio should be an opt-in tab, and drive radio_on()/radio_off() from the currentChanged handler
#    exactly like sdr_on()/sdr_off(). Give it a tab icon via data.tab_icon_path like the others.
#
# 3. Both skins, for free. Every colour this panel paints is read live from style.TOKENS[theme()] plus
#    the helpers style.good_colour() and style.MUTED:
#      - dial face         -> TOKENS["field"]/["card"], scale ticks TOKENS["text"], labels TOKENS["muted"]
#      - needle            -> TOKENS["accent"]          (pixel hot pink; Spectral's accent in Spectral)
#      - favourite dots    -> TOKENS["accent2"]
#      - signal meter lit  -> style.good_colour(theme()); unlit -> TOKENS["border"]
#      - stereo light      -> style.good_colour() when stereo, TOKENS["muted"] when not
#      - station name      -> TOKENS["accent"]
#    style.TOKENS is rewritten in place by style._refresh_tokens() whenever the Spectral look changes
#    (ops_gui/spectral_style.tokens() supplies the same key names: bg, panel, card, field, text, muted,
#    border, accent, accent2, good via good_colour). So when the app calls style.switch(app, look_id),
#    the next tick() repaints the dial, presets, meter and stereo light in the Spectral palette with no
#    code change here. For the pixel skin the panel inherits the Spleen font and dotted surfaces from the
#    app stylesheet automatically. If a crisper retro look is wanted later, read spectral_style.is_on()
#    in paintEvent to pick square (pixel) versus rounded (Spectral) tick caps; not required for parity.
#
# 4. The frequency readout uses the window font so it follows the pixel/Spectral font switch; no literal
#    colours or fonts are hard-coded anywhere above, which is what keeps both skins correct.
