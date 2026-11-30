"""
The Media tab: a native player for the local video and audio files on the uConsole.

It is there only when the installer's 'Media' feature is on (an empty file, enabled, in the user's own
~/.local/share/aiov2_ctl/media folder). The backend is Qt's own QtMultimedia (QMediaPlayer with QAudioOutput,
and QVideoWidget for video), which decodes through ffmpeg. That package, python3-pyqt6.qtmultimedia, is what
the feature installs; nothing else is pulled in.

Music (~/Music) is walked into the hierarchy it sits in on disk, artist then album then tracks, and shown with its
tags, cover art and a visualiser while it plays, so it feels like a music player rather than a flat list (issue
#368). Video and the other folders (~/Videos, ~/Downloads) keep the plain, non-recursed list and the ordinary
player. Audio (mp3, flac, ogg, wav, m4a) plays well. Video is software decoded on the CM5, so high definition can
be choppy; the tab says so rather than pretending otherwise.

The music side, including the tag readers and the visualiser maths, lives in music.py and is pure and testable.
Everything above build() here is pure too, so it can be tested without a screen and without QtMultimedia.
QtMultimedia, mutagen and numpy are all imported lazily inside build() (or music.py), exactly like the IGA browser
guards Qt WebEngine, so importing this module and using its helpers works on a machine where none of them is
installed (the test runners, for one). A missing mutagen falls back to music.py's own small tag parsers, and a
missing numpy falls back to an honest level driven visualiser.

The set of visualisers (a scope, a moving spectrum, and the trippy plasma, starfield and tunnel), the picker that
cycles them and the beat and energy maths that drive them all live in visualisers.py, pure and tested, so this tab
just hands each renderer a painter and the current audio read.
"""
import math
import os

TAB = "Media"

# The folders a person is likely to keep media in. Names under the home folder, listed in this order, never
# recursed: a music library can be deep, and walking a whole home folder would be slow and surprising.
SOURCE_NAMES = ("Music", "Videos", "Downloads")

AUDIO_EXTS = ("mp3", "flac", "ogg", "wav", "m4a")
VIDEO_EXTS = ("mp4", "mkv", "webm", "avi")

# What the tab says in plain words.
HARDWARE_NOTE = ("Audio (MP3 and the rest) plays well here. Video is decoded in software on this board, so high "
                 "definition can be choppy; smaller files are smoother.")
NOT_INSTALLED = ("The media player needs QtMultimedia, which is not installed. Add the Media feature in "
                 "Settings > Features to put it in, then restart the app.")
EMPTY_NOTE = ("Nothing to play yet. Put audio or video in ~/Music, ~/Videos or ~/Downloads and open this tab "
              "again.")
HINT = ("Up and down: browse artists, albums and tracks.  A or Enter: play.  Space: play or pause.  "
        "R: refresh.  Left and right: other tabs.")


# ---- switched on or not (mirrors ghost.py / iga.py) --------------------------------------------------------------

def user_folder(home=None):
    """Where the installer keeps this user's Media switch file."""
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "media")


def enabled(user=None, isfile=os.path.isfile):
    """True when the installer's Media feature is on for this user: its switch file is there."""
    return isfile(os.path.join(user or user_folder(), "enabled"))


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the feature is installed; never otherwise."""
    return enabled(user, isfile)


def disable(user=None):
    """Turn the Media feature off for this user by removing the per-user switch file the tab follows, the same
    switch the Features page's Remove takes away. The package is left as it is; the feature comes back from
    Settings > Features. A switch that is already gone is already off, so a missing file is fine."""
    import contextlib
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(user or user_folder(), "enabled"))


# ---- file listing and formatting (pure) --------------------------------------------------------------------------

def classify(name):
    """'audio', 'video' or None, from a file's name alone (its extension, case insensitive)."""
    _, _, ext = (name or "").rpartition(".")
    if not _:                                           # no dot: no extension to go on
        return None
    ext = ext.lower()
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def is_playable(name):
    """True when a file's name ends in a format the player can try to open."""
    return classify(name) is not None


def source_folders(home=None):
    """[(label, path)] for the folders to browse, in order. Labels are the plain folder names."""
    home = home or os.path.expanduser("~")
    return [(name, os.path.join(home, name)) for name in SOURCE_NAMES]


def scan_folder(path, listdir=os.listdir, isfile=os.path.isfile):
    """The playable files directly in one folder, as sorted entries [{name, path, kind}]. Not recursed. A folder
    that is missing or cannot be read gives an empty list, never an error."""
    try:
        names = listdir(path)
    except OSError:
        return []
    out = []
    for name in names:
        kind = classify(name)
        full = os.path.join(path, name)
        if kind and isfile(full):
            out.append({"name": name, "path": full, "kind": kind})
    out.sort(key=lambda e: e["name"].lower())
    return out


def catalogue(folders, listdir=os.listdir, isfile=os.path.isfile):
    """[(label, path, entries)] for each source folder, in order, so an empty folder keeps its place and can be
    shown with an honest note. `folders` is [(label, path)] from source_folders()."""
    return [(label, path, scan_folder(path, listdir, isfile)) for label, path in folders]


def flatten(groups):
    """Every entry across the groups in one flat list, top to bottom, for stepping through as a playlist."""
    out = []
    for _label, _path, entries in groups:
        out.extend(entries)
    return out


def total_count(groups):
    """How many playable files there are across all the groups."""
    return sum(len(entries) for _label, _path, entries in groups)


def is_empty(groups):
    """True when there is nothing playable in any of the folders."""
    return total_count(groups) == 0


def index_of(entries, path):
    """Where `path` sits in a flat list of entries, or -1 when it is not there."""
    for i, entry in enumerate(entries):
        if entry["path"] == path:
            return i
    return -1


def step(index, count, delta, wrap=True):
    """The index `delta` places from `index` in a list of `count` entries. With wrap it loops past either end;
    without, it returns None once it would step off the end. None when there is nothing to step through."""
    if count <= 0:
        return None
    target = index + delta
    if wrap:
        return target % count
    if 0 <= target < count:
        return target
    return None


def format_time(ms):
    """A play time as M:SS, or H:MM:SS once it passes an hour. Anything unknown or negative reads as 0:00, so a
    track whose length is not known yet does not show a mess."""
    try:
        seconds = int(ms) // 1000
    except (TypeError, ValueError):
        seconds = 0
    if seconds < 0:
        seconds = 0
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def time_readout(position, duration):
    """The 'elapsed / total' line under the seek bar."""
    return f"{format_time(position)} / {format_time(duration)}"


# ---- the bottom-bar mini-player and picture-in-picture (issue #370, pure) ----------------------------------------

def now_playing_summary(snapshot):
    """One short line for the bottom-bar mini-player, built from a now_playing_state() snapshot: 'Title - Artist'
    for a tagged track, or just the title when there is no artist. The title is the tag when there is one, else
    the file name without its extension (music.display_title). None, meaning nothing is loaded, reads as an empty
    string so a caller can hand it straight to a label and hide the bar."""
    if not snapshot:
        return ""
    from . import music
    tags = snapshot.get("tags") or {}
    title = music.display_title(tags, snapshot.get("path"))
    artist = tags.get("artist") or tags.get("albumartist")
    if artist:
        return f"{title} - {artist}"
    return title


def mini_player_visible(snapshot, on_media_tab):
    """Whether the bottom-bar mini-player (play/pause, position, prev and next) should be shown. It appears when
    an audio track is loaded and the person has moved off the Media tab, so the music stays to hand everywhere
    else; it is hidden on the Media tab itself (the full player is right there) and whenever nothing is loaded. A
    paused track still counts as loaded, so pausing from the mini-player does not make it disappear."""
    if not snapshot or on_media_tab:
        return False
    return snapshot.get("kind") == "audio"


def pip_available(snapshot, on_media_tab):
    """Whether to offer picture-in-picture: a video is loaded and the person has moved off the Media tab, so the
    film can be popped out to a small frame rather than stopping or hiding. Not offered on the Media tab itself,
    and never for audio."""
    if not snapshot or on_media_tab:
        return False
    return snapshot.get("kind") == "video"


# ---- repeat mode (pure) ------------------------------------------------------------------------------------------

# How the playlist behaves when a track ends. 'off' plays to the end of the list and stops; 'all' loops the whole
# list; 'one' replays the current track. Cycled by the Repeat button so the playlist no longer loops forever with
# no way to end it.
REPEAT_MODES = ("off", "all", "one")


def next_repeat(mode):
    """The mode after this one, cycling off -> all -> one -> off. An unknown mode starts the cycle again."""
    try:
        return REPEAT_MODES[(REPEAT_MODES.index(mode) + 1) % len(REPEAT_MODES)]
    except ValueError:
        return REPEAT_MODES[0]


def repeat_label(mode):
    """The Repeat button's text for a mode."""
    return {"off": "Repeat: off", "all": "Repeat: all", "one": "Repeat: one"}.get(mode, "Repeat: off")


def after_track(index, count, mode):
    """Which index to play when the current track ends, or None to stop there. 'one' replays the same track,
    'all' wraps on to the next, 'off' steps on but stops once it falls off the last file."""
    if count <= 0:
        return None
    if mode == "one":
        return index if 0 <= index < count else None
    return step(index, count, 1, wrap=(mode == "all"))


# ---- remembering the volume (pure) -------------------------------------------------------------------------------

def volume_file(user=None):
    """Where the last volume is kept: a small file beside this user's Media switch."""
    return os.path.join(user or user_folder(), "volume")


def clamp_volume(value, default=70):
    """A volume read back from anywhere, pinned to 0..100. Anything unreadable falls back to `default`."""
    try:
        v = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(0, min(100, v))


def load_volume(user=None, default=70, opener=open):
    """The volume saved last time, or `default` when there is nothing readable to go on."""
    try:
        with opener(volume_file(user)) as fh:
            return clamp_volume(fh.read(), default)
    except OSError:
        return default


def save_volume(value, user=None, opener=open):
    """Remember the volume for next launch. A folder that is not there, or any write trouble, is left alone."""
    try:
        with opener(volume_file(user), "w") as fh:
            fh.write(str(clamp_volume(value)))
    except OSError:
        pass


# ---- the tab -----------------------------------------------------------------------------------------------------

def _load_qt():
    """QtMultimedia's player classes, or None when the package is not installed. Imported here, never at module
    top level, so this module and its helpers load without QtMultimedia present (the test runners, CI)."""
    try:
        from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
        from PyQt6.QtMultimediaWidgets import QVideoWidget
        return QMediaPlayer, QAudioOutput, QVideoWidget
    except Exception:
        return None


def _numpy():
    """numpy for the visualiser's FFT, or None. Imported lazily and guarded: the suite and a plain device without
    numpy fall back to the level driven bars, which need nothing extra."""
    try:
        import numpy
        return numpy
    except Exception:
        return None


def _buffer_output_cls():
    """QAudioBufferOutput, where this Qt build offers it (Qt 6.8 and up), so the visualiser can read the real
    audio and show a true spectrum. On the older Qt that ships with the Pi's Debian it is not there, and the
    visualiser falls back to an honest level driven animation. Guarded so a missing class is never a crash."""
    try:
        from PyQt6.QtMultimedia import QAudioBufferOutput
        return QAudioBufferOutput
    except Exception:
        return None


def _buffer_mono(buf, np):
    """A QAudioBuffer turned into a short mono float array in -1..1 for the FFT, or None when the format is one we
    do not unpack. Decimated to at most ~1024 samples so the FFT stays cheap and never stutters playback. Kept at
    module level, guarded by its caller, so it is only reached on a Qt build that has QAudioBufferOutput."""
    from PyQt6.QtMultimedia import QAudioFormat
    fmt = buf.format()
    channels = max(1, fmt.channelCount())
    sf = fmt.sampleFormat()
    dtypes = {QAudioFormat.SampleFormat.Int16: ("<i2", 32768.0),
              QAudioFormat.SampleFormat.Int32: ("<i4", 2147483648.0),
              QAudioFormat.SampleFormat.UInt8: ("u1", 128.0),
              QAudioFormat.SampleFormat.Float: ("<f4", 1.0)}
    if sf not in dtypes:
        return None
    dtype, scale = dtypes[sf]
    raw = bytes(buf.constData().asstring(buf.byteCount()))
    arr = np.frombuffer(raw, dtype=dtype).astype("float32")
    if arr.size == 0:
        return None
    if sf == QAudioFormat.SampleFormat.UInt8:
        arr = (arr - 128.0) / scale
    else:
        arr = arr / scale
    if channels > 1:
        usable = (arr.size // channels) * channels
        arr = arr[:usable].reshape(-1, channels).mean(axis=1)
    if arr.size > 1024:                                        # decimate to keep the transform light
        step = arr.size // 1024
        arr = arr[::step][:1024]
    return arr


def _note_panel(text):
    """A plain panel that says why there is nothing to play. Used when QtMultimedia is missing."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(16, 16, 16, 16)
    label = QLabel(text)
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignTop)
    lay.addWidget(label)
    lay.addStretch(1)
    box.main_action = lambda: None
    box.refresh = lambda: None
    box.stop = lambda: None
    return box


def build(win):
    """The Media page: the file list on the left, the player on the right. QtMultimedia is imported here."""
    loaded = _load_qt()
    if loaded is None:
        return _note_panel(NOT_INSTALLED)
    QMediaPlayer, QAudioOutput, QVideoWidget = loaded

    from PyQt6.QtCore import QPoint, QSize, Qt, QTimer, QUrl
    from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QPolygon
    from PyQt6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider,
                                 QSplitter, QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
    import types
    from . import music, style, visualisers

    def tokens():
        return style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"]

    # The handful of Qt classes a renderer draws with, bundled once so visualisers.py itself imports no Qt.
    qt_kit = types.SimpleNamespace(QColor=QColor, QPoint=QPoint, QPolygon=QPolygon, QPen=QPen)
    VALUE_CYAN = "#29d2ff"                                      # the live value colour (DESIGN.md), for glow and marks

    np = _numpy()                                              # numpy for a real FFT, or None: a graceful fall back
    order = []                                                 # every playable file, top to bottom: the playlist
    state = {"path": None, "seeking": False, "repeat": "off",
             "vis": visualisers.load_visualiser(user_folder())}  # the remembered visualiser choice
    music_root = os.path.join(os.path.expanduser("~"), "Music")

    def muted():
        return QColor(style.MUTED["light" if getattr(win, "theme", "dark") == "light" else "dark"])

    def placeholder_art(size):
        """A tidy chamfered placeholder for when a track or album has no embedded cover: the app's cut-corner card
        with a simple pixel note drawn in the label colour. Drawn once into a pixmap, never per frame."""
        col = tokens()
        pm = QPixmap(size, size)
        pm.fill(QColor(col["card"]))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        c = 10
        poly = QPolygon([QPoint(c, 0), QPoint(size - 1, 0), QPoint(size - 1, size - 1 - c),
                         QPoint(size - 1 - c, size - 1), QPoint(0, size - 1), QPoint(0, c)])
        p.setPen(QPen(QColor(col["border"]), 1))
        p.setBrush(QColor(col["card"]))
        p.drawPolygon(poly)
        # A plain eighth-note: a filled head and a stem, in the label (orange) colour. Cheap rectangles only.
        note = QColor(col["accent2"])
        cx, cy = size // 2 - 8, size // 2 + 14
        p.fillRect(cx, cy - 6, 14, 10, note)                   # the head
        p.fillRect(cx + 12, cy - 34, 3, 34, note)              # the stem
        p.fillRect(cx + 12, cy - 34, 12, 3, note)              # the flag
        p.end()
        return pm

    def pixmap_from_bytes(data, size):
        """An album cover scaled to a `size` square, or None when the bytes are not an image Qt can read."""
        if not data:
            return None
        img = QImage()
        if not img.loadFromData(bytes(data)):
            return None
        pm = QPixmap.fromImage(img)
        if pm.isNull():
            return None
        return pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)

    class Visualiser(QWidget):
        """The pixel visualiser shown while audio plays. It reads the real audio when the Qt build and numpy allow
        (QAudioBufferOutput feeds mono samples, an FFT makes the spectrum and the waveform, the energy and beat are
        read off the block); otherwise it is an honest level driven animation that moves while a track plays and
        settles when it is paused. Which visual is drawn is the chosen renderer from visualisers.py; the maths all
        live there, pure and tested. Its timer stops the moment playback stops or the choice is None, so an idle or
        quiet tab draws nothing (DESIGN.md: animations use a timer that stops when nothing is moving)."""

        N_BARS = 24

        def __init__(self, qt_kit, mode):
            super().__init__()
            self.setMinimumHeight(72)
            self.mode = visualisers.normalise(mode)
            self.level = 0.0
            self.samples = None
            self.active = False                                # playing and on this view: should animate
            self._renderers = {}                               # key -> renderer instance, cached so state persists
            self._beat = visualisers.BeatTracker()
            self.frame = visualisers.Frame()
            self.frame.qt = qt_kit
            self.timer = QTimer(self)
            self.timer.setInterval(45)                         # about 22 frames a second: light on the board
            self.timer.timeout.connect(self._tick)

        def set_mode(self, key):
            self.mode = visualisers.normalise(key)
            self._maybe_run()

        def _maybe_run(self):
            """Run the timer only when there is something to animate: playing, and not on the None choice."""
            if self.active and self.mode != visualisers.NONE_KEY:
                if not self.timer.isActive():
                    self.timer.start()
            else:
                self.timer.stop()
            self.update()

        def start(self):
            self.active = True
            self._maybe_run()

        def pause(self):
            self.active = False
            self.level = 0.0
            self.timer.stop()

        def stop(self):
            self.active = False
            self.timer.stop()
            self.samples = None
            self.level = 0.0
            f = self.frame
            f.spectrum, f.peaks, f.wave = [], [], []
            f.energy = f.beat = 0.0
            self.update()

        def feed(self, mono):
            self.samples = mono

        def _renderer(self):
            if self.mode == visualisers.NONE_KEY:
                return None
            r = self._renderers.get(self.mode)
            if r is None:
                r = visualisers.renderer_for(self.mode)
                self._renderers[self.mode] = r
            return r

        def _tick(self):
            f = self.frame
            f.phase += 0.3
            f.t += 1
            samples = self.samples
            self.samples = None
            targets = None
            if samples is not None and np is not None:
                targets = music.spectrum_from_samples(samples, self.N_BARS, np)
            if targets is None:
                targets = music.level_bars(self.level, self.N_BARS, f.phase)
            f.spectrum = music.ease_bars(f.spectrum, targets)
            f.peaks = visualisers.peak_falloff(f.peaks, f.spectrum)
            if samples is not None:
                f.wave = samples                               # the real block, read by index for the scope
                energy = visualisers.rms_energy(samples)
            else:
                f.wave = visualisers.synth_wave(self.level, f.phase, 96)
                energy = self.level * (0.4 + 0.6 * abs(math.sin(f.phase)))  # an honest moving stand in
            f.energy = visualisers.ease(f.energy, energy, 0.5)
            f.beat = max(self._beat.push(energy), f.beat * 0.8)   # a beat flash that decays over a few frames
            self.update()

        def paintEvent(self, _event):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            col = tokens()
            w, h = self.width(), self.height()
            f = self.frame
            f.cols = {"field": QColor(col["field"]), "muted": muted(), "text": QColor(col["text"]),
                      "accent": QColor(col["accent"]), "accent2": QColor(col["accent2"]),
                      "value": QColor(VALUE_CYAN)}
            renderer = self._renderer()
            if renderer is None:                               # None: a clean panel, with the album art beside it
                p.fillRect(0, 0, w, h, f.cols["field"])
                p.fillRect(0, h - 1, w, 1, f.cols["muted"])
                p.end()
                return
            try:
                renderer.draw(p, w, h, f)
            except Exception:                                  # a renderer must never take the player down
                p.fillRect(0, 0, w, h, f.cols["field"])
            p.end()

    class MusicView(QWidget):
        """What fills the player's right side when audio is playing, in place of the blank video surface: the
        album art, the track or album details, and the visualiser. The same panel also previews an album when one
        is picked in the browser, with the visualiser quiet."""

        ART = 150

        def __init__(self):
            super().__init__()
            lay = QHBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            self.art = QLabel()
            self.art.setObjectName("card")
            self.art.setFixedSize(self.ART, self.ART)
            self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(self.art, 0, Qt.AlignmentFlag.AlignTop)
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(6)
            self.info = QLabel("")
            self.info.setWordWrap(True)
            self.info.setAlignment(Qt.AlignmentFlag.AlignTop)
            self.info.setTextFormat(Qt.TextFormat.PlainText)
            col.addWidget(self.info, 0)
            self.vis = Visualiser(qt_kit, state["vis"])
            col.addWidget(self.vis, 1)
            lay.addLayout(col, 1)
            self._placeholder = None

        def _set_art(self, data):
            pm = pixmap_from_bytes(data, self.ART) if data else None
            if pm is None:
                if self._placeholder is None:
                    self._placeholder = placeholder_art(self.ART)
                pm = self._placeholder
            self.art.setPixmap(pm)

        def now_playing(self, tags, path):
            self._set_art(tags.get("art"))
            title = music.display_title(tags, path)
            lines = ["Now playing", title]
            who = tags.get("artist") or ""
            alb = tags.get("album") or ""
            if who or alb:
                lines.append(" - ".join(x for x in (who, alb) if x))
            extra = []
            if tags.get("year"):
                extra.append(str(tags["year"]))
            if tags.get("genre"):
                extra.append(tags["genre"])
            if tags.get("length_ms"):
                extra.append(format_time(tags["length_ms"]))
            if extra:
                lines.append("  ".join(extra))
            self.info.setText("\n".join(lines))
            self.vis.start()

        def show_album(self, album, art):
            self._set_art(art)
            self.vis.stop()
            lines = [album.get("artist") or "Unknown artist", album.get("album") or "Unknown album"]
            tail = []
            if album.get("year"):
                tail.append(str(album["year"]))
            count = len(album.get("tracks") or [])
            tail.append(f"{count} track" + ("" if count == 1 else "s"))
            lines.append("  ".join(tail))
            lines.append("")
            for i, track in enumerate(album.get("tracks") or [], 1):
                tags = track.get("tags") or {}
                num = tags.get("track") or i
                lines.append(f"{num:>2}  {music.display_title(tags, track.get('path'))}")
            self.info.setText("\n".join(lines))

        def set_level(self, level):
            self.vis.level = level

    box = QWidget()
    outer = QVBoxLayout(box)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(4)

    note = QLabel(HARDWARE_NOTE)
    note.setWordWrap(True)
    note.setStyleSheet("font-size: 10pt;")
    outer.addWidget(note)

    split = QSplitter()
    side = QTreeWidget()
    side.setHeaderHidden(True)
    side.setRootIsDecorated(True)
    side.setItemsExpandable(True)
    side.setIndentation(14)
    side.setExpandsOnDoubleClick(False)
    side.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    side.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    side.setStyleSheet("QTreeWidget { font-size: 14pt; padding: 6px 4px; } "
                       "QTreeWidget::item { padding-left: 10px; }")

    right = QWidget()
    rlay = QVBoxLayout(right)
    rlay.setContentsMargins(6, 0, 0, 0)
    rlay.setSpacing(6)

    # The video surface and, for audio, a plain 'now playing' panel share one spot.
    stack = QStackedWidget()
    video = QVideoWidget()
    now_playing = QLabel("")
    now_playing.setObjectName("card")
    now_playing.setWordWrap(True)
    now_playing.setAlignment(Qt.AlignmentFlag.AlignCenter)
    music_view = MusicView()
    stack.addWidget(now_playing)                               # index 0: a plain note (nothing playing, or an error)
    stack.addWidget(video)                                     # index 1: video
    stack.addWidget(music_view)                                # index 2: the music interface (art, info, visualiser)
    stack.setMinimumHeight(180)
    rlay.addWidget(stack, 1)

    times = QLabel(time_readout(0, 0))
    times.setStyleSheet("font-size: 10pt;")
    seek = QSlider(Qt.Orientation.Horizontal)
    seek.setRange(0, 0)
    rlay.addWidget(times)
    rlay.addWidget(seek)

    controls = QHBoxLayout()
    prev_b = QPushButton("|<")
    play_b = QPushButton("Play")
    next_b = QPushButton(">|")
    for b in (prev_b, play_b, next_b):
        b.setObjectName("row")
        controls.addWidget(b)
    refresh_b = QPushButton("Refresh")
    refresh_b.setObjectName("row")
    repeat_b = QPushButton(repeat_label(state["repeat"]))
    repeat_b.setObjectName("row")

    def vis_text():
        return "Vis: " + visualisers.label_for(state["vis"])
    vis_b = QPushButton(vis_text())                            # cycles the visualiser, None included
    vis_b.setObjectName("row")
    controls.addSpacing(10)
    controls.addWidget(refresh_b)
    controls.addWidget(repeat_b)
    controls.addWidget(vis_b)
    controls.addSpacing(10)
    vol_label = QLabel("Vol")
    vol_label.setStyleSheet("font-size: 10pt;")
    volume = QSlider(Qt.Orientation.Horizontal)
    volume.setRange(0, 100)
    volume.setValue(load_volume())
    volume.setMaximumWidth(140)
    controls.addWidget(vol_label)
    controls.addWidget(volume)
    controls.addStretch(1)
    rlay.addLayout(controls)

    split.addWidget(side)
    split.addWidget(right)
    split.setStretchFactor(0, 0)
    split.setStretchFactor(1, 1)
    split.setSizes([300, 620])
    outer.addWidget(split, 1)

    hint = QLabel(HINT)
    hint.setStyleSheet("font-size: 10pt;")
    outer.addWidget(hint)

    player = QMediaPlayer(box)
    audio = QAudioOutput(box)
    player.setAudioOutput(audio)
    player.setVideoOutput(video)
    audio.setVolume(volume.value() / 100.0)

    # Where the Qt build and numpy allow, feed the visualiser the real audio so it shows a true spectrum. On the
    # Pi's older Qt this class is absent and the visualiser stays on its honest level driven animation.
    BufferOutput = _buffer_output_cls()
    if BufferOutput is not None and np is not None:
        def on_buffer(buf):
            try:
                mono = _buffer_mono(buf, np)
            except Exception:
                mono = None
            if mono is not None:
                music_view.vis.feed(mono)
        try:
            buffer_out = BufferOutput(box)
            player.setAudioBufferOutput(buffer_out)
            buffer_out.audioBufferReceived.connect(on_buffer)
        except Exception:
            pass                                               # any wiring trouble: just use the level bars

    # The list: Music as an artist / album / track hierarchy (the way it sits on disk), then Videos and Downloads
    # as the plain flat lists they were, since a film is not an album. Headings are non-selectable.
    rows = {}                                                  # track path -> its tree item
    albums_by_item = {}                                        # an album heading item -> its track paths, for the preview

    def _heading(parent, text, height=30):
        head = QTreeWidgetItem(parent, [text])
        head.setFlags(Qt.ItemFlag.ItemIsEnabled)
        head.setSizeHint(0, QSize(0, height))
        font = head.font(0)
        font.setBold(True)
        head.setFont(0, font)
        return head

    def _track_item(parent, path, name, kind):
        mark = "[V] " if kind == "video" else ""
        item = QTreeWidgetItem(parent, [mark + name])
        item.setSizeHint(0, QSize(0, 34))
        item.setData(0, Qt.ItemDataRole.UserRole, path)
        rows[path] = item
        return item

    def populate():
        """Scan the folders and (re)fill the list. Music is walked into its artist/album/track hierarchy; Videos
        and Downloads stay flat. Called at build and on Refresh, so files added later show up without a restart.
        Playback is left untouched."""
        order[:] = []
        rows.clear()
        albums_by_item.clear()
        side.clear()

        # Music: the hierarchy.
        tree = music.library_tree(music_root)
        music_head = _heading(side, "MUSIC")
        if music.is_empty_tree(tree):
            empty = QTreeWidgetItem(music_head, ["(nothing here)"])
            empty.setFlags(Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
        for artist in tree:
            artist_item = _heading(music_head, artist["name"], height=26)
            for album in artist["albums"]:
                album_item = QTreeWidgetItem(artist_item, [album["name"]])
                album_item.setSizeHint(0, QSize(0, 28))
                album_item.setData(0, Qt.ItemDataRole.UserRole + 1, album["path"])
                albums_by_item[id(album_item)] = (album_item, list(album["tracks"]))
                for track in album["tracks"]:
                    order.append({"name": track["name"], "path": track["path"], "kind": "audio"})
                    _track_item(album_item, track["path"], track["name"], "audio")

        # Videos and Downloads: the flat lists, unchanged.
        for label, path in source_folders():
            if label == "Music":
                continue
            entries = scan_folder(path)
            head = _heading(side, label.upper())
            if not entries:
                empty = QTreeWidgetItem(head, ["(nothing here)"])
                empty.setFlags(Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
                continue
            for entry in entries:
                order.append(entry)
                _track_item(head, entry["path"], entry["name"], entry["kind"])

        side.expandAll()
        if not order and state["path"] is None:
            now_playing.setText(EMPTY_NOTE)
            stack.setCurrentIndex(0)
        playing = rows.get(state["path"])
        if playing is not None:
            side.setCurrentItem(playing)

    populate()

    def entry_for(path):
        for e in order:
            if e["path"] == path:
                return e
        return None

    tag_cache = {}                                             # path -> its tags (with art); read once, kept

    def tags_for(path):
        if path not in tag_cache:
            tag_cache[path] = music.read_tags(path, want_art=True)
        return tag_cache[path]

    def album_preview(tracks):
        """Read the tags of an album folder's tracks (lazily, cached) and return (album dict, cover bytes or
        None). Only ever called when an album is picked, so a big library is never read all at once."""
        enriched, art = [], None
        for t in tracks:
            tags = tags_for(t["path"])
            if art is None and tags.get("art"):
                art = tags["art"]
            enriched.append({"path": t["path"], "name": t["name"], "tags": tags})
        albums = music.group_albums(enriched)
        if len(albums) == 1:
            return albums[0], art
        folder = os.path.basename(os.path.dirname(tracks[0]["path"])) if tracks else "Album"
        first = enriched[0]["tags"] if enriched else {}
        album = {"artist": first.get("albumartist") or first.get("artist") or "Various",
                 "album": folder, "year": None, "tracks": enriched}
        return album, art

    def set_error(message):
        now_playing.setText(message)
        music_view.vis.stop()
        stack.setCurrentIndex(0)

    def play_path(path):
        entry = entry_for(path)
        if entry is None:
            return
        state["path"] = path
        item = rows.get(path)
        if item is not None and side.currentItem() is not item:
            side.setCurrentItem(item)
        player.setSource(QUrl.fromLocalFile(path))
        if entry["kind"] == "video":
            music_view.vis.stop()                              # nothing to visualise over a film
            stack.setCurrentIndex(1)
        else:
            # Audio: show the music interface (art, info, visualiser) in place of the blank video surface.
            music_view.now_playing(tags_for(path), path)
            music_view.set_level(0.7)
            stack.setCurrentIndex(2)
        player.play()

    def selected_path():
        """The path of the file the highlight is on, or None when the highlight is on a heading or nothing."""
        item = side.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None

    def toggle():
        """Play or pause. With nothing loaded yet, start the highlighted file (or the first one)."""
        if state["path"] is None:
            path = selected_path() or (order[0]["path"] if order else None)
            if path:
                play_path(path)
            return
        if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            player.pause()
        else:
            player.play()

    def jump(delta):
        if not order:
            return
        here = index_of(order, state["path"]) if state["path"] else -1
        if here < 0:
            play_path(order[0]["path"])
            return
        nxt = step(here, len(order), delta, wrap=True)
        if nxt is not None:
            play_path(order[nxt]["path"])

    def chosen(item, _previous=None):
        if item is None:
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path:
            play_path(path)

    def on_position(ms):
        if not state["seeking"]:
            seek.setValue(ms)
        times.setText(time_readout(ms, player.duration()))

    def on_duration(ms):
        seek.setRange(0, max(0, ms))
        times.setText(time_readout(player.position(), ms))

    def on_state(_state):
        playing = player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        play_b.setText("Pause" if playing else "Play")
        if stack.currentIndex() == 2:                          # the music view is up: keep the visualiser in step
            if playing:
                music_view.set_level(0.7)
                music_view.vis.start()
            else:
                music_view.vis.pause()                         # paused: the bars freeze where they are, honestly

    def on_status(status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            here = index_of(order, state["path"]) if state["path"] else -1
            nxt = after_track(here, len(order), state["repeat"])
            if nxt is None:
                return                                         # end of the list with repeat off: stop here
            if nxt == here:
                player.setPosition(0)                          # repeat one: start the same track again
                player.play()
            else:
                play_path(order[nxt]["path"])

    def on_error(*_a):
        if player.error() != QMediaPlayer.Error.NoError:
            set_error("This file would not play: " + (player.errorString() or "unknown error") + ".")

    seek.sliderPressed.connect(lambda: state.update(seeking=True))

    def seek_release():
        state["seeking"] = False
        player.setPosition(seek.value())
    seek.sliderReleased.connect(seek_release)

    def set_volume(v):
        audio.setVolume(v / 100.0)
        save_volume(v)                                         # remember it for next launch
    volume.valueChanged.connect(set_volume)

    def cycle_repeat():
        state["repeat"] = next_repeat(state["repeat"])
        repeat_b.setText(repeat_label(state["repeat"]))

    def cycle_vis():
        """Step to the next visualiser (wrapping through None), show it live and remember it for next launch."""
        state["vis"] = visualisers.next_key(state["vis"])
        music_view.vis.set_mode(state["vis"])
        vis_b.setText(vis_text())
        visualisers.save_visualiser(state["vis"], user_folder())

    play_b.clicked.connect(toggle)
    prev_b.clicked.connect(lambda: jump(-1))
    next_b.clicked.connect(lambda: jump(1))
    refresh_b.clicked.connect(populate)
    repeat_b.clicked.connect(cycle_repeat)
    vis_b.clicked.connect(cycle_vis)
    def on_select(item, _previous=None):
        """Moving the highlight onto an album heading previews it (art and track list) in the music panel, as
        long as nothing is playing, so browsing shows the album without hijacking a track that is on. Moving onto
        a track only chooses it; playing still waits for A, Enter, double-click, Space or the Play button."""
        if item is None:
            return
        if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            return
        rec = albums_by_item.get(id(item))
        if rec is None:
            return
        _, tracks = rec
        if not tracks:
            return
        album, art = album_preview(tracks)
        music_view.show_album(album, art)
        stack.setCurrentIndex(2)

    side.currentItemChanged.connect(on_select)
    side.itemActivated.connect(lambda item, _col=0: chosen(item))
    side.itemDoubleClicked.connect(lambda item, _col=0: chosen(item))
    player.positionChanged.connect(on_position)
    player.durationChanged.connect(on_duration)
    player.playbackStateChanged.connect(on_state)
    player.mediaStatusChanged.connect(on_status)
    player.errorOccurred.connect(on_error)

    def stop():
        """Called as the app closes, or when it tidies up: stop playback so nothing keeps sounding, and stop the
        visualiser's timer so no animation runs on a tab nobody is watching."""
        try:
            music_view.vis.stop()
        except Exception:
            pass
        try:
            player.stop()
        except Exception:
            pass

    def main_action():
        """The app's A / Enter: play what is picked in the list."""
        chosen(side.currentItem())

    def recolour():
        pass                                                   # the widgets follow the app's style sheet already

    def now_playing_state():
        """A small, read-only snapshot of what is playing, or None when nothing is loaded: the path, its kind,
        its cached tags, whether it is playing, and the position and length. This is the seam a persistent
        bottom-bar mini-player can build on later (issue #370: play controls in the bottom bar when audio is on,
        picture-in-picture for video) without reaching into this tab's internals. Left here deliberately so #370
        is a small addition rather than a refactor; nothing in #368 drives it yet."""
        if state["path"] is None:
            return None
        entry = entry_for(state["path"])
        return {"path": state["path"], "kind": entry["kind"] if entry else None,
                "tags": tag_cache.get(state["path"]),
                "playing": player.playbackState() == QMediaPlayer.PlaybackState.PlayingState,
                "position": player.position(), "duration": player.duration()}

    # ---- picture-in-picture (issue #370) -------------------------------------------------------------------------
    # True always-on-top PiP is unreliable on this Wayland setup, so the film pops out into a small frame that is a
    # child of the app window (not a separate top-level window) and sits over the bottom-right corner. The one
    # QVideoWidget is simply reparented in and out of the player's stack, so the same decoder keeps running and the
    # video never restarts or stops. A Return button brings the Media tab back; the close button just re-docks it.
    pip = QWidget(win)
    pip.setObjectName("card")
    pip.hide()
    pip_lay = QVBoxLayout(pip)
    pip_lay.setContentsMargins(5, 5, 5, 5)
    pip_lay.setSpacing(3)
    pip_bar = QHBoxLayout()
    pip_title = QLabel("")
    pip_title.setStyleSheet('font-family: "Spleen 8x16"; font-size: 16px;')
    pip_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    pip_return = QPushButton("Return")
    pip_return.setObjectName("row")
    pip_close = QPushButton("x")
    pip_close.setObjectName("row")
    for b in (pip_return, pip_close):
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    pip_bar.addWidget(pip_title, 1)
    pip_bar.addWidget(pip_return)
    pip_bar.addWidget(pip_close)
    pip_lay.addLayout(pip_bar)
    pip_state = {"active": False}

    def pip_reposition():
        w, h = 240, 150
        try:
            pw, ph = win.width(), win.height()
        except Exception:
            pw, ph = 480, 320
        pip.setFixedSize(w, h)
        pip.move(max(0, pw - w - 12), max(0, ph - h - 36))

    def pip_start():
        """Pop the current film out of the tab's stack and into the floating frame. Nothing happens unless a video
        is loaded; returns whether it popped out."""
        snap = now_playing_state()
        if not snap or snap.get("kind") != "video":
            return False
        pip_title.setText(os.path.basename(snap["path"]))
        pip_lay.addWidget(video, 1)                        # reparents the surface out of the stack, still playing
        video.show()
        pip_reposition()
        pip.show()
        pip.raise_()
        pip_state["active"] = True
        return True

    def pip_stop():
        """Dock the film back into the tab's stack. Safe to call when nothing is popped out."""
        if not pip_state["active"]:
            return
        pip_state["active"] = False
        pip.hide()
        stack.insertWidget(1, video)                       # back to its old slot between the note and the music view
        snap = now_playing_state()
        if snap and snap.get("kind") == "video":
            stack.setCurrentIndex(1)

    def pip_return_to_tab():
        pip_stop()
        try:
            win.tabs.setCurrentIndex(win.names.index(TAB))
        except Exception:
            pass

    pip_return.clicked.connect(pip_return_to_tab)
    pip_close.clicked.connect(pip_stop)

    _stop = stop

    def stop_all():
        pip_stop()
        _stop()

    box.stop = stop_all
    box.pip_start = pip_start
    box.pip_stop = pip_stop
    box.pip_reposition = pip_reposition
    box.pip_active = lambda: pip_state["active"]
    box.main_action = main_action
    box.refresh = populate
    box.recolour = recolour
    box.player, box.side = player, side
    # The playback controls the bottom-bar mini-player drives (issue #370), exposed as plain callables so it need
    # not know this tab's layout. app.py reads now_playing_state() and calls these from the status bar.
    box.toggle = toggle
    box.play_next = lambda: jump(1)
    box.play_prev = lambda: jump(-1)
    box.now_playing_state = now_playing_state
    return box
