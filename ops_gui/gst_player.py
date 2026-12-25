"""
A second engine for the Media tab, on GStreamer, for a system where Qt's own multimedia package cannot go in.

Qt's Python multimedia package must match the rest of PyQt exactly. A system that is behind its package sources, as
ready-made Kali images often are, can only get the newest one, which would bring an upgrade of Python and much else.
GStreamer and its codecs are usually on such a system already, so the player uses those instead.

Player, Output, Video and BufferOutput offer the part of QMediaPlayer, QAudioOutput, QVideoWidget and
QAudioBufferOutput that media.py uses, with the same names, so the tab is the same with either engine. Nothing here is
imported until media.py has found that QtMultimedia is missing. GStreamer calls back on its own threads: those
callbacks only copy bytes and emit a signal, and everything else happens on the GUI thread.
"""
import time

NEEDED = ("playbin", "appsink", "audioconvert", "audioresample", "capsfilter", "identity", "videoconvert", "videoscale",
          "autoaudiosink")
MAX_VIDEO = (1280, 720)                 # the screen is 1280 x 720, so a larger film is scaled down before it is copied
POLL_MS = 100
SAMPLE_GAP = 1 / 40                     # at most this often to the visualiser
_loaded = []


def gst():
    """The Gst module, started, or None when it or a part the player needs is missing."""
    if not _loaded:
        _loaded.append(_start())
    return _loaded[0]


def _start():
    try:
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        if not Gst.init_check(None)[0] or any(Gst.ElementFactory.find(name) is None for name in NEEDED):
            return None
        return Gst
    except Exception:
        return None


class Samples:
    """A little of what is playing, as mono floats in -1..1, for the visualiser."""

    def __init__(self, data):
        self.data = data

    def mono(self, np):
        arr = np.frombuffer(self.data, dtype="<f4")
        if arr.size == 0:
            return None
        return arr[::max(1, arr.size // 1024)][:1024]


def classes():
    """(Player, Output, Video, BufferOutput), or None without GStreamer. Built here so importing this needs no Qt."""
    Gst = gst()
    if Gst is None:
        return None
    from enum import Enum

    from PyQt6.QtCore import QObject, QRectF, Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QImage, QPainter
    from PyQt6.QtWidgets import QWidget

    class Output(QObject):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.player, self.level = None, 1.0

        def setVolume(self, level):
            self.level = max(0.0, min(1.0, float(level)))
            if self.player is not None:
                self.player.bin.set_property("volume", self.level)

        def volume(self):
            return self.level

    class BufferOutput(QObject):
        audioBufferReceived = pyqtSignal(object)

    class Video(QWidget):
        arrived = pyqtSignal(object)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
            self.image, self.waiting = None, False
            self.arrived.connect(self.show_frame)

        def show_frame(self, frame):
            self.waiting = False
            if frame is None:
                self.image = None
            else:
                data, width, height, stride = frame
                # A copy of its own: QImage does not keep the bytes it is made from.
                self.image = QImage(data, width, height, stride, QImage.Format.Format_RGB32).copy()
            self.update()

        def paintEvent(self, _event):
            painter = QPainter(self)
            painter.fillRect(self.rect(), Qt.GlobalColor.black)
            if self.image is not None and not self.image.isNull():
                size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawImage(QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                                         size.width(), size.height()), self.image)
            painter.end()

    class Player(QObject):
        class PlaybackState(Enum):
            StoppedState = 0
            PlayingState = 1
            PausedState = 2

        class MediaStatus(Enum):
            NoMedia = 0
            LoadedMedia = 3
            EndOfMedia = 6
            InvalidMedia = 7

        class Error(Enum):
            NoError = 0
            ResourceError = 1

        positionChanged = pyqtSignal("qint64")
        durationChanged = pyqtSignal("qint64")
        playbackStateChanged = pyqtSignal(object)
        mediaStatusChanged = pyqtSignal(object)
        errorOccurred = pyqtSignal(object, str)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.state, self.fault, self.words = self.PlaybackState.StoppedState, self.Error.NoError, ""
            self.uri, self.at, self.length, self.start_at = "", 0, 0, None
            self.live, self.filling = False, False
            self.surface, self.samples, self.sampled = None, None, 0.0
            self.bin = Gst.ElementFactory.make("playbin", None)
            self.tap = Gst.parse_bin_from_description(
                "audioconvert ! capsfilter caps=audio/x-raw,format=F32LE ! identity name=tap signal-handoffs=true", True)
            self.tap.get_by_name("tap").connect("handoff", self.on_samples)
            self.bin.set_property("audio-filter", self.tap)
            wide, high = MAX_VIDEO
            sink = Gst.parse_bin_from_description(
                "videoconvert ! videoscale ! video/x-raw,format=BGRx,pixel-aspect-ratio=1/1,"
                f"width=[1,{wide}],height=[1,{high}] ! appsink name=frames emit-signals=true max-buffers=1 drop=true sync=true",
                True)
            sink.get_by_name("frames").connect("new-sample", self.on_frame)
            self.bin.set_property("video-sink", sink)
            self.bus = self.bin.get_bus()
            self.timer = QTimer(self)
            self.timer.setInterval(POLL_MS)
            self.timer.timeout.connect(self.poll)
            # The pipeline has threads of its own, which must end before this object's memory goes.
            pipeline = self.bin
            self.destroyed.connect(lambda *_: pipeline.set_state(Gst.State.NULL))

        # -- called on GStreamer's threads: copy, emit, return
        def on_samples(self, _identity, buf, *_):
            now = time.monotonic()
            if self.samples is None or now - self.sampled < SAMPLE_GAP:
                return
            self.sampled = now
            try:
                self.samples.audioBufferReceived.emit(Samples(buf.extract_dup(0, buf.get_size())))
            except RuntimeError:
                pass                                            # the window has just closed

        def on_frame(self, sink):
            sample = sink.emit("pull-sample")
            surface = self.surface
            if sample is None or surface is None or surface.waiting:
                return Gst.FlowReturn.OK                        # the last one is not drawn yet: miss this one
            shape = sample.get_caps().get_structure(0)
            width, height = shape.get_value("width"), shape.get_value("height")
            buf = sample.get_buffer()
            data = buf.extract_dup(0, buf.get_size())
            surface.waiting = True
            try:
                surface.arrived.emit((data, width, height, len(data) // height))
            except RuntimeError:
                pass
            return Gst.FlowReturn.OK

        # -- the QMediaPlayer names
        def setAudioOutput(self, output):
            output.player = self
            output.setVolume(output.level)

        def setVideoOutput(self, surface):
            self.surface = surface

        def setAudioBufferOutput(self, samples):
            self.samples = samples

        def playbackState(self):
            return self.state

        def error(self):
            return self.fault

        def errorString(self):
            return self.words

        def position(self):
            return self.at

        def duration(self):
            return self.length

        def setSource(self, url):
            self.halt()
            self.fault, self.words = self.Error.NoError, ""
            self.uri = bytes(url.toEncoded()).decode("ascii")
            self.bin.set_property("uri", self.uri)
            if self.surface is not None:
                self.surface.show_frame(None)
            self.set_length(0)

        def play(self):
            if not self.uri:
                return
            self.fault, self.words = self.Error.NoError, ""
            result = self.bin.set_state(Gst.State.PLAYING)
            self.live = self.live or result == Gst.StateChangeReturn.NO_PREROLL
            self.timer.start()
            self.become(self.PlaybackState.PlayingState)       # a failure to start is on the bus, with its reason

        def pause(self):
            if self.state == self.PlaybackState.PlayingState:
                self.bin.set_state(Gst.State.PAUSED)
                self.become(self.PlaybackState.PausedState)

        def stop(self):
            self.halt()
            self.positionChanged.emit(0)

        def setPosition(self, ms):
            self.start_at = max(0, int(ms))
            self.at = self.start_at
            self.seek_if_ready()
            self.positionChanged.emit(self.at)

        # -- inside
        def halt(self):
            self.timer.stop()
            self.bin.set_state(Gst.State.NULL)
            self.bus.set_flushing(True)                         # nothing the last file said is taken for the next one
            self.bus.set_flushing(False)
            self.at, self.start_at, self.live, self.filling = 0, None, False, False
            self.become(self.PlaybackState.StoppedState)

        def become(self, state):
            if state != self.state:
                self.state = state
                self.playbackStateChanged.emit(state)

        def set_length(self, ms):
            if ms != self.length:
                self.length = ms
                self.durationChanged.emit(ms)

        def seek_if_ready(self):
            """Seek once the file is open. Asked for sooner, it waits and poll() tries again."""
            if self.start_at is None or self.bin.get_state(0)[1] < Gst.State.PAUSED:
                return
            if self.bin.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                                    self.start_at * Gst.MSECOND):
                self.start_at = None

        def poll(self):
            wanted = (Gst.MessageType.ERROR | Gst.MessageType.EOS | Gst.MessageType.BUFFERING | Gst.MessageType.CLOCK_LOST)
            while True:
                message = self.bus.pop_filtered(wanted)
                if message is None:
                    break
                if message.type == Gst.MessageType.ERROR:
                    words = message.parse_error()[0].message
                    self.halt()
                    self.fault, self.words = self.Error.ResourceError, words.rstrip(".")
                    self.mediaStatusChanged.emit(self.MediaStatus.InvalidMedia)
                    self.errorOccurred.emit(self.fault, self.words)
                    return
                if message.type == Gst.MessageType.EOS:
                    self.halt()
                    self.mediaStatusChanged.emit(self.MediaStatus.EndOfMedia)     # this may start the next one
                    return
                playing = self.state == self.PlaybackState.PlayingState
                if message.type == Gst.MessageType.CLOCK_LOST:
                    if playing:                                 # the sound device changed: start its clock again
                        self.bin.set_state(Gst.State.PAUSED)
                        self.bin.set_state(Gst.State.PLAYING)
                elif not self.live:
                    self.filling = message.parse_buffering() < 100
                    if playing:
                        self.bin.set_state(Gst.State.PAUSED if self.filling else Gst.State.PLAYING)
            self.seek_if_ready()
            known, length = self.bin.query_duration(Gst.Format.TIME)
            if known and length > 0:
                self.set_length(length // Gst.MSECOND)
            known, at = self.bin.query_position(Gst.Format.TIME)
            if known and self.start_at is None and at // Gst.MSECOND != self.at:
                self.at = at // Gst.MSECOND
                self.positionChanged.emit(self.at)

    return Player, Output, Video, BufferOutput
