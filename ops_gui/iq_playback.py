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
    from PyQt6.QtCore import Qt, QTimer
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

    dialog = QDialog(parent)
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
    offset = origin = 0.0

    def pause():
        timer.stop()
        play.setText("Play")

    def draw(seconds):
        nonlocal offset
        offset = min(replay.duration, seconds)
        try:
            plot.bins = replay.frame(offset)
        except (OSError, ValueError) as exc:
            pause()
            position.setText("Cannot read recording: " + str(exc))
            play.setEnabled(False)
            slider.setEnabled(False)
            return
        plot.update()
        position.setText(f"{offset:.2f} / {replay.duration:.2f} s")
        slider.blockSignals(True)
        slider.setValue(round(SLIDER_STEPS * offset / replay.duration))
        slider.blockSignals(False)
        if offset >= replay.duration:
            pause()

    def seek(value):
        nonlocal origin
        draw(value / SLIDER_STEPS * replay.duration)
        origin = time.monotonic() - offset

    def toggle():
        nonlocal origin
        if timer.isActive():
            pause()
            return
        if offset >= replay.duration:
            draw(0)
        origin = time.monotonic() - offset
        timer.start()
        play.setText("Pause")

    slider.valueChanged.connect(seek)
    timer.timeout.connect(lambda: draw(time.monotonic() - origin))
    play.clicked.connect(toggle)
    close.clicked.connect(dialog.reject)
    dialog.finished.connect(timer.stop)
    draw(0)
    if play.isEnabled():
        toggle()
    return dialog
