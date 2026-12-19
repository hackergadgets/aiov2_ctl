"""Offline spectrum replay of cu8 recordings. Never opens a receiver or an audio device."""
import os
import time

from ops_agent import recorder

FRAME_SAMPLES = 4096
SLIDER_STEPS = 10000


class Replay:
    """Read one short FFT window per display frame, even on multi-gigabyte recordings."""

    def __init__(self, path):
        self.path = path
        self.meta = recorder.read_sidecar(path)
        self.rate = self.meta.get("sample_rate")
        if type(self.rate) is not int or not 0 < self.rate <= 1_000_000_000:
            raise ValueError("The recording needs a valid sample rate in its JSON note.")
        self.samples = os.path.getsize(path) // recorder.IQ_BYTES_PER_SAMPLE
        if self.samples < 8:
            raise ValueError("Too few complete samples for spectrum playback.")
        self.duration = self.samples / self.rate

    def frame(self, seconds):
        import numpy as np
        count = min(FRAME_SAMPLES, self.samples)
        first = min(max(0, int(seconds * self.rate)), self.samples - count)
        samples = recorder.read_iq(self.path, first / self.rate, count / self.rate, self.rate)
        if len(samples) < 8:
            raise ValueError("The recording changed during playback.")
        window = np.hanning(len(samples))
        bins = np.abs(np.fft.fftshift(np.fft.fft(samples * window))) / window.sum()
        return 20 * np.log10(np.maximum(bins, 1e-5))


def build(parent, replay):
    from PyQt6.QtCore import Qt, QTimer, pyqtSlot
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget
    from . import style

    class Spectrum(QWidget):
        bins = None

        def paintEvent(self, _event):
            painter = QPainter(self)
            tokens = style.TOKENS[style.theme()]
            painter.fillRect(self.rect(), QColor(tokens["field"]))
            painter.setPen(QColor(tokens["border"]))
            w, h = self.width(), self.height()
            painter.drawLine(w // 2, 0, w // 2, h)
            if self.bins is not None:
                painter.setPen(QColor(tokens["accent"]))
                n = len(self.bins)
                for x in range(w):
                    a = x * n // w
                    peak = max(self.bins[a:max(a + 1, (x + 1) * n // w)])
                    y = int(h * min(1, max(0, -peak / 100)))
                    painter.drawLine(x, h, x, y)
            painter.end()

    class Playback(QDialog):
        # Give Qt a receiver it can disconnect when the dialog is destroyed.
        @pyqtSlot()
        def tick(self):
            if self.timer.isActive():
                self.draw(time.monotonic() - self.origin)

        def pause(self):
            self.timer.stop()
            self.play.setText("Play")

        def draw(self, seconds):
            self.offset = min(self.replay.duration, seconds)
            try:
                self.plot.bins = self.replay.frame(self.offset)
            except (OSError, ValueError) as exc:
                self.pause()
                self.plot.bins = None
                self.plot.update()
                self.position.setText("Cannot read recording: " + str(exc))
                self.play.setEnabled(False)
                self.slider.setEnabled(False)
                return
            self.plot.update()
            self.position.setText(f"{self.offset:.2f} / {self.replay.duration:.2f} s")
            self.slider.blockSignals(True)
            self.slider.setValue(round(SLIDER_STEPS * self.offset / self.replay.duration))
            self.slider.blockSignals(False)
            if self.offset >= self.replay.duration:
                self.pause()

        @pyqtSlot(int)
        def seek(self, value):
            self.draw(value / SLIDER_STEPS * self.replay.duration)
            self.origin = time.monotonic() - self.offset

        @pyqtSlot()
        def toggle(self):
            if self.timer.isActive():
                self.pause()
                return
            if self.offset >= self.replay.duration:
                self.draw(0)
                if not self.play.isEnabled():
                    return
            self.origin = time.monotonic() - self.offset
            self.timer.start()
            self.play.setText("Pause")

    dialog = Playback(parent)
    dialog.setWindowTitle("I/Q spectrum playback")
    dialog.resize(760, 360)
    layout = QVBoxLayout(dialog)
    title = QLabel()
    title.setTextFormat(Qt.TextFormat.PlainText)
    title.setWordWrap(True)
    warning = ""
    if not replay.meta.get("complete") or replay.meta.get("failed") or replay.meta.get("stopped"):
        warning = " · incomplete recording"
    elif replay.meta.get("dropped_bytes"):
        warning = " · dropped samples"
    title.setText(f"{os.path.basename(replay.path)}  ·  {replay.rate:,} samples/s{warning}")
    layout.addWidget(title)
    plot = Spectrum()
    layout.addWidget(plot, 1)
    span = replay.rate / 2000
    layout.addWidget(QLabel(f"Frequency offset from capture centre: -{span:g} to +{span:g} kHz"))
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setAccessibleName("I/Q playback position")
    slider.setRange(0, SLIDER_STEPS)
    layout.addWidget(slider)
    row = QHBoxLayout()
    layout.addLayout(row)
    play = QPushButton("Play")
    position = QLabel()
    close = QPushButton("Close")
    row.addWidget(play)
    row.addWidget(position, 1)
    row.addWidget(close)
    timer = QTimer(dialog)
    timer.setInterval(100)
    dialog.offset = dialog.origin = 0.0

    dialog.replay = replay
    dialog.timer, dialog.play, dialog.slider = timer, play, slider
    dialog.position, dialog.plot = position, plot
    slider.valueChanged.connect(dialog.seek)
    timer.timeout.connect(dialog.tick)
    play.clicked.connect(dialog.toggle)
    close.clicked.connect(dialog.reject)
    dialog.finished.connect(timer.stop)
    dialog.draw(0)
    if play.isEnabled():
        dialog.toggle()
    return dialog
