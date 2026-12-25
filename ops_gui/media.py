"""
The Media tab: a native player for the local video and audio files on the uConsole.

It is there only when the installer's 'Media' feature is on (an empty file, enabled, in the user's own
~/.local/share/aiov2_ctl/media folder). The backend is Qt's own QtMultimedia (QMediaPlayer with QAudioOutput,
and QVideoWidget for video), which decodes through ffmpeg. That package, python3-pyqt6.qtmultimedia, is what
the feature installs; nothing else is pulled in. Where it cannot go in, gst_player.py does the same on GStreamer.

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

The scope, spectrum, plasma, starfield and tunnel renderers and their audio maths live in visualisers.py.
The Cassette treatment uses the media clock and the shared Ace Controls transport keys here.
"""
import math
import os
import stat
import time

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
        "Fullscreen opens the visualiser or video.  R: refresh.  Left and right: other tabs.")

CASSETTE_KEY = "cassette"
FULLSCREEN_IDLE_SECONDS = 3.0
DUCK_SLIDE_MS, DUCK_STEP_MS = 250, 25                          # from silent to full while Squelch turns it down or up, and each step
ARTWORK_LIMIT = 8 * 1024 * 1024
ARTWORK_NAMES = ("cover.jpg", "cover.jpeg", "cover.png", "cover.webp", "folder.jpg", "folder.png", "front.jpg", "front.png")


def fullscreen_controls_visible(idle_seconds, playing, dragging=False):
    """Paused playback and an active slider keep controls available; playing hides them after idle time."""
    return not playing or dragging or idle_seconds < FULLSCREEN_IDLE_SECONDS


def folder_art(path, opener=open, listdir=os.listdir):
    """A small cover file beside a track, or None. Never searches outside that folder or downloads artwork."""
    folder = os.path.dirname(path or "")
    if not folder:
        return None
    try:
        names = {name.casefold(): name for name in listdir(folder)}
    except OSError:
        return None
    for wanted in ARTWORK_NAMES:
        name = names.get(wanted)
        if not name:
            continue
        try:
            with opener(os.path.join(folder, name), "rb") as source:
                data = source.read(ARTWORK_LIMIT + 1)
        except OSError:
            continue
        if data and len(data) <= ARTWORK_LIMIT:
            return data
    return None


def browse_label(name):
    """Readable file titles keep their track number but lose the already-known media extension."""
    return os.path.splitext(name or "")[0] or name or "Untitled"


# ---- switched on or not (mirrors ghost.py / iga.py) --------------------------------------------------------------

def user_folder(home=None):
    """Where the installer keeps this user's Media switch file."""
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "media")


def enabled(user=None, isfile=os.path.isfile):
    """True when the installer's Media feature is on for this user: its switch file is there."""
    from . import feature_switch

    return feature_switch.enabled(user or user_folder(), isfile)


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the feature is installed; never otherwise."""
    return enabled(user, isfile)


def disable(user=None):
    """Turn the Media feature off for this user by removing the per-user switch file the tab follows, the same
    switch the Features page's Remove takes away. The package is left as it is; the feature comes back from
    Settings > Features. A switch that is already gone is already off, so a missing file is fine."""
    from . import feature_switch

    feature_switch.disable(user or user_folder())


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


def normalise_visualiser(key):
    from . import visualisers

    return CASSETTE_KEY if key == CASSETTE_KEY else visualisers.normalise(key)


def next_visualiser(key):
    from . import visualisers

    choices = visualisers.keys() + (CASSETTE_KEY,)
    return choices[(choices.index(normalise_visualiser(key)) + 1) % len(choices)]


def load_visualiser(folder):
    from . import visualisers

    try:
        with open(visualisers.visualiser_file(folder)) as source:
            return normalise_visualiser(source.read().strip())
    except OSError:
        return visualisers.DEFAULT


def save_visualiser(key, folder):
    from . import visualisers

    try:
        with open(visualisers.visualiser_file(folder), "w") as target:
            target.write(normalise_visualiser(key))
    except OSError:
        pass


# ---- the tab -----------------------------------------------------------------------------------------------------

def _load_qt():
    """QtMultimedia's player classes, or GStreamer's when that package is not installed, or None. Imported here, never at module
    top level, so this module and its helpers load without QtMultimedia present (the test runners, CI)."""
    try:
        from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
        from PyQt6.QtMultimediaWidgets import QVideoWidget
        return QMediaPlayer, QAudioOutput, QVideoWidget
    except Exception:
        from . import gst_player
        native = gst_player.classes()
        return native[:3] if native else None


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
    if hasattr(buf, "mono"):                                  # GStreamer's, unpacked already
        return buf.mono(np)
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


def in_background(work, done):
    """Run work() off the GUI thread, then done(result or exception) back on it."""
    import threading
    from PyQt6.QtCore import QTimer
    out = {}

    def run():
        try:
            out["r"] = work()
        except Exception as e:  # handed to done() to show
            out["r"] = e

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    def poll():
        if thread.is_alive():
            QTimer.singleShot(200, poll)
        else:
            done(out.get("r"))
    QTimer.singleShot(200, poll)


def _bind_transcript(box, transcribe_b, recording_at):
    """Keep saved-text and new recognition actions identical with and without playback."""
    def sync(*_):
        path = recording_at() or ""
        wav = path.lower().endswith(".wav")
        transcribe_b.setVisible(wav)
        if wav and transcribe_b.isEnabled():
            action = transcript_action(path)
            transcribe_b.setProperty("transcript_action", action)
            transcribe_b.setText({"search": "Search transcript", "review": "Check saved text",
                                  "transcribe": "Transcribe offline"}[action])
            transcribe_b.setToolTip("Use local whisper.cpp to create a timestamped transcript."
                                    if action == "transcribe" else
                                    "Read the saved text only. This never runs speech recognition.")

    def offer_setup():
        from PyQt6 import sip
        from PyQt6.QtWidgets import QMessageBox
        from ops_agent import speech_setup
        packages = speech_setup.missing_packages()
        answer = QMessageBox.question(
            box, "Set up offline speech",
            "Download whisper.cpp 1.8.2 from GitHub and Tiny English from Hugging Face (about 81 MiB)?"
            "\n\nThe build needs 1 GiB free and can take several minutes. Keep Ops open. "
            "Setup checks both downloads and tests a bundled sample. Recordings stay on this device.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        transcribe_b.setEnabled(False)
        transcribe_b.setText("Setting up speech…")

        def finished(result):
            if sip.isdeleted(box):
                return
            transcribe_b.setEnabled(True)
            sync()
            message = str(result) if isinstance(result, Exception) else (
                "Offline speech is ready. Select a WAV and choose Transcribe offline.")
            QMessageBox.information(box, "Offline speech", message)

        def reviewed(result):
            if sip.isdeleted(box):
                return
            if isinstance(result, Exception):
                finished(result)
                return
            details, command = result
            from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout
            review = QDialog(box)
            review.setWindowTitle("Review speech build tools")
            layout = QVBoxLayout(review)
            layout.addWidget(QLabel("Install these system packages before building Whisper?"))
            view = QPlainTextEdit(details)
            view.setReadOnly(True)
            layout.addWidget(view)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
            apply = buttons.addButton("Approve changes", QDialogButtonBox.ButtonRole.AcceptRole)
            apply.setAutoDefault(False)
            buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
            buttons.accepted.connect(review.accept)
            buttons.rejected.connect(review.reject)
            layout.addWidget(buttons)
            review.resize(560, 320)
            accepted = review.exec() == QDialog.DialogCode.Accepted
            review.deleteLater()
            if not accepted:
                transcribe_b.setEnabled(True)
                sync()
                return
            transcribe_b.setText("Setting up speech…")
            in_background(lambda: speech_setup.install_reviewed(command), finished)

        if packages:
            transcribe_b.setText("Checking packages…")
            in_background(speech_setup.package_review, reviewed)
        else:
            in_background(speech_setup.install, finished)

    def transcribe_recording():
        from PyQt6 import sip
        from PyQt6.QtWidgets import QMessageBox
        path = recording_at()
        if not path or not path.lower().endswith(".wav"):
            return
        action = transcribe_b.property("transcript_action")
        transcribe_b.setEnabled(False)
        transcribe_b.setText("Transcribing..." if action == "transcribe" else "Reading saved text...")

        def work():
            warnings = []
            result = run_transcript_action(path, action, warn=warnings.append)
            return (*result, " ".join(warnings))

        def done(result):
            if sip.isdeleted(box):
                return
            transcribe_b.setEnabled(True)
            sync()
            from ops_agent.transcribe import SpeechSetupRequired
            if action == "transcribe" and isinstance(result, SpeechSetupRequired) and recording_at() == path:
                offer_setup()
            elif isinstance(result, Exception):
                QMessageBox.information(box, "Offline transcription", str(result))
            elif recording_at() == path and box.isVisible():
                dialog = transcript_dialog(box, *result)
                dialog.exec()
                dialog.deleteLater()
        in_background(work, done)

    transcribe_b.clicked.connect(transcribe_recording)
    return sync


def _note_panel(text, win=None, feature=""):
    """Playback is unavailable, but local WAV transcription and search need no player. Given the window and an
    installer feature, a key opens that feature's row in Settings > Features."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QComboBox, QLabel, QPushButton, QVBoxLayout, QWidget
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(16, 16, 16, 16)
    label = QLabel(text)
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignTop)
    lay.addWidget(label)
    if feature and callable(getattr(win, "show_decoder_feature", None)):
        box.add_feature = QPushButton("Open Settings > Features")
        box.add_feature.clicked.connect(lambda: win.show_decoder_feature(feature))
        lay.addWidget(box.add_feature, 0, Qt.AlignmentFlag.AlignLeft)
    note = QLabel()
    note.setWordWrap(True)
    lay.addWidget(note)
    picker = QComboBox()
    picker.setAccessibleName("Saved audio recordings")
    lay.addWidget(picker)
    action = QPushButton()
    lay.addWidget(action)
    sync = _bind_transcript(box, action, picker.currentData)
    picker.currentIndexChanged.connect(sync)
    refresh = QPushButton("Refresh recordings")
    lay.addWidget(refresh)
    lay.addStretch(1)

    def reload_recordings():
        previous = picker.currentData()
        picker.clear()
        for entry in _sdr_recordings():
            if entry.get("kind") == "audio" and entry["path"].lower().endswith(".wav"):
                picker.addItem(entry["name"], entry["path"])
        if previous:
            picker.setCurrentIndex(picker.findData(previous))
        picker.setEnabled(bool(picker.count()))
        note.setText("Choose a finished WAV to transcribe offline or search saved text."
                     if picker.count() else "No saved audio recordings.")
        sync()

    refresh.clicked.connect(reload_recordings)
    reload_recordings()
    box.main_action = lambda: (picker if picker.isEnabled() else refresh).setFocus()
    box.refresh = reload_recordings
    box.stop = lambda: None
    return box


def _beacon_capture(entry):
    hz = entry.get("frequency_hz")
    return (entry.get("kind") == "iq" and type(hz) in (float, int)
            and 406000000 <= hz <= 406100000)


def _sdr_recordings():
    """The SDR tab's recordings, newest first; [] when the catalogue is unavailable.

    The catalogue is read through ops_agent.files_store, the one shared capture catalogue the Files
    tab browses too, so a capture added, trimmed or deleted in either tab shows the same here.
    """
    try:
        from ops_agent.files_store import FilesStore
        return FilesStore().recordings()
    except Exception:
        return []


def transcript_action(path):
    """Choose a label using metadata only. Leave imports and text parsing to the worker."""
    try:
        saved = os.stat(os.path.splitext(path)[0] + ".txt", follow_symlinks=False)
    except FileNotFoundError:
        return "transcribe"
    except OSError:
        return "review"
    try:
        wav = os.stat(path)
    except OSError:
        return "review"
    if (stat.S_ISREG(saved.st_mode) and saved.st_size and stat.S_ISREG(wav.st_mode)
            and saved.st_mtime_ns >= wav.st_mtime_ns):
        return "search"
    return "review"


def run_transcript_action(path, action, *, warn=None):
    """A click on saved text must never turn into a new recognition job."""
    from ops_agent import transcribe
    from ops_agent.files_store import FilesStore
    recording = FilesStore().recording_path(path)
    if action == "transcribe":
        return transcribe.transcribe(recording)
    segments = transcribe.read_transcript(recording, warn=warn)
    if not segments:
        raise transcribe.TranscribeError(
            "Saved text is missing, older than the WAV or unreadable. Review the .txt beside the "
            "recording. No speech recognition was started.")
    return transcribe.transcript_path(recording), segments


def transcript_dialog(parent, path, segments, warning=""):
    """Search the local transcript without invoking the recogniser again."""
    from PyQt6.QtWidgets import QDialog, QLabel, QLineEdit, QPlainTextEdit, QVBoxLayout
    from ops_agent.transcribe import format_transcript
    dialog = QDialog(parent)
    dialog.setWindowTitle(os.path.basename(path))
    dialog.resize(700, 350)
    layout = QVBoxLayout(dialog)
    query = QLineEdit()
    if warning:
        notice = QLabel("Partial results. " + warning)
        notice.setWordWrap(True)
        layout.addWidget(notice)
    query.setPlaceholderText("Find words in this transcript...")
    query.setAccessibleName("Search transcript")
    query.setClearButtonEnabled(True)
    layout.addWidget(query)
    text = QPlainTextEdit()
    text.setAccessibleName("Timestamped transcript results")
    text.setReadOnly(True)
    layout.addWidget(text, 1)

    def update(words):
        needle = words.strip().casefold()
        matches = [seg for seg in segments if needle in seg[2].casefold()]
        text.setPlainText(format_transcript(matches) or "No matching lines.")

    query.textChanged.connect(update)
    update("")
    query.setFocus()
    return dialog


def build(win):
    """The Media page: the file list on the left, the player on the right. QtMultimedia is imported here."""
    loaded = _load_qt()
    if loaded is None:
        return _note_panel(NOT_INSTALLED, win, "media")
    QMediaPlayer, QAudioOutput, QVideoWidget = loaded

    from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QUrl
    from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QPolygon
    from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QSlider, QStyle,
                                 QSplitter, QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
    import types
    from . import ace_controls, music, style, visualisers, volume as sound_level, volume_ui
    from .context_popup import ContextMenu as QMenu

    def tokens():
        return style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"]

    # The handful of Qt classes a renderer draws with, bundled once so visualisers.py itself imports no Qt.
    qt_kit = types.SimpleNamespace(QColor=QColor, QPoint=QPoint, QPolygon=QPolygon, QPen=QPen)
    VALUE_CYAN = "#29d2ff"                                      # the live value colour (DESIGN.md), for glow and marks

    np = _numpy()                                              # numpy for a real FFT, or None: a graceful fall back
    order = []                                                 # every playable file, top to bottom: the playlist
    state = {"path": None, "seeking": False, "repeat": "off",
             "vis": load_visualiser(user_folder())}  # the remembered visualiser choice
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
            self.mode = normalise_visualiser(mode)
            self.level = 0.0
            self.tape_label = "Cassette"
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
            self.mode = normalise_visualiser(key)
            self._maybe_run()

        def _maybe_run(self):
            """Run the timer only when there is something to animate: playing, and not on the None choice."""
            if self.active and self.mode != visualisers.NONE_KEY and self.isVisible() and not win.isMinimized():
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
            if self.mode == CASSETTE_KEY:
                self.update()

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
            if self.mode != CASSETTE_KEY:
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
            if not self.isVisible() or win.isMinimized():
                self.timer.stop()
                return
            if self.mode == CASSETTE_KEY:
                self.samples = None
                self.update()
                return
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

        def showEvent(self, event):
            super().showEvent(event)
            self._maybe_run()

        def hideEvent(self, event):
            self.timer.stop()
            super().hideEvent(event)

        def paintEvent(self, _event):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            col = tokens()
            w, h = self.width(), self.height()
            f = self.frame
            f.cols = {"field": QColor(col["field"]), "muted": muted(), "text": QColor(col["text"]),
                      "accent": QColor(col["accent"]), "accent2": QColor(col["accent2"]),
                      "value": QColor(VALUE_CYAN)}
            if self.mode == CASSETTE_KEY:
                self.paint_tape(p, w, h, col)
                p.end()
                return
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

        def paint_tape(self, painter, width, height, col):
            """A scalable cassette, with reel rotation driven by the actual media clock."""
            painter.fillRect(self.rect(), QColor(col["field"]))
            scale = min(width / 320, height / 200)
            painter.translate((width - 320 * scale) / 2, (height - 200 * scale) / 2)
            painter.scale(scale, scale)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, style.spectral_on())

            def panel(x, y, w, h, fill, edge="border", corner_unit=1):
                painter.setPen(QPen(QColor(col[edge]), 2))
                painter.setBrush(QColor(col[fill]))
                painter.drawPath(ace_controls.shape(QRectF(x, y, w, h), corner_unit))

            panel(5, 5, 310, 190, "card", "muted", 2)
            panel(20, 18, 280, 117, "row")
            painter.fillRect(QRectF(23, 19, 274, 5), QColor(col["accent"]))
            painter.setPen(QColor(col["text"]))
            font = painter.font()
            font.setPixelSize(14)
            painter.setFont(font)
            label = painter.fontMetrics().elidedText(self.tape_label, Qt.TextElideMode.ElideRight, 264)
            painter.drawText(QRectF(28, 26, 264, 25), Qt.AlignmentFlag.AlignCenter, label)
            panel(47, 53, 226, 73, "field", "muted")
            position = player.position()
            duration = player.duration()
            progress = min(1, max(0, position / duration)) if duration > 0 else 0
            painter.fillRect(QRectF(88, 83, 144, 13), QColor(col["muted"]))
            for centre, radius, angle in ((92, 21 + 12 * (1 - progress), position * 0.18),
                                          (228, 21 + 12 * progress, position * 0.24)):
                painter.save()
                painter.translate(centre, 89)
                painter.setPen(QPen(QColor(col["border"]), 2))
                painter.setBrush(QColor(col["panel"]))
                painter.drawEllipse(QPointF(0, 0), radius, radius)
                painter.rotate(angle % 360)
                painter.setPen(QPen(QColor(col["accent2"]), 3))
                painter.setBrush(QColor(col["card"]))
                painter.drawEllipse(QPointF(0, 0), 15, 15)
                for _ in range(6):
                    painter.drawLine(QPointF(0, -6), QPointF(0, -14))
                    painter.rotate(60)
                painter.restore()
            panel(78, 148, 164, 46, "panel", "muted")
            painter.setPen(QPen(QColor(col["muted"]), 2))
            painter.setBrush(QColor(col["field"]))
            for x, y in ((18, 18), (302, 18), (18, 182), (302, 182), (104, 177), (216, 177)):
                painter.drawEllipse(QPointF(x, y), 3, 3)
            painter.drawText(QRectF(125, 153, 70, 26), Qt.AlignmentFlag.AlignCenter, "A")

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
            self.visual_layout = col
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
            self.vis.tape_label = " - ".join(x for x in (tags.get("artist"), title) if x)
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
            self.vis.update()

        def show_album(self, album, art):
            self._set_art(art)
            self.vis.stop()
            self.vis.tape_label = album.get("album") or "Cassette"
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

    def cassette_active():
        return state["vis"] == CASSETTE_KEY and (entry_for(state["path"]) or {}).get("kind") != "video"

    class TransportKey(ace_controls.DepthButton):
        """Keep the native button's input and focus over the shared cassette face."""

        def paintEvent(self, event):
            if not cassette_active():
                super().paintEvent(event)

    class Transport(QWidget):
        def __init__(self):
            super().__init__()
            self.row = QHBoxLayout(self)
            self.row.setContentsMargins(0, 0, 0, 0)
            self.buttons = []

        def add_key(self, label, accessible=None):
            key = TransportKey(label)
            key.setObjectName("row")
            if accessible:
                key.setAccessibleName(accessible)
                key.setToolTip(accessible)
            self.row.addWidget(key, 1)
            self.buttons.append(key)
            key.installEventFilter(self)
            key.pressed.connect(self.update)
            key.released.connect(self.update)
            return key

        def sync(self):
            cassette = cassette_active()
            self.row.setSpacing(0 if cassette or style.DEPTH_CONTROLS else -1)
            self.update()
            for key in self.buttons:
                key.setSizePolicy(QSizePolicy.Policy.Ignored if cassette else QSizePolicy.Policy.Preferred,
                                  QSizePolicy.Policy.Preferred)
                key.update()

        def eventFilter(self, obj, event):
            if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.FocusIn,
                                QEvent.Type.FocusOut, QEvent.Type.EnabledChange):
                self.update()
            return super().eventFilter(obj, event)

        def paintEvent(self, event):
            if not cassette_active():
                return super().paintEvent(event)
            keys = [key for key in self.buttons if not key.isHidden()]
            _, _, travel, hover = ace_controls.depth_metrics(self.height())
            items = [(key.text() or key.accessibleName(), key.isDown(), key.isEnabled(),
                      travel if key.isDown() and key.isEnabled() else
                      hover if key.underMouse() and key.isEnabled() else 0) for key in keys]
            focused = next((i for i, key in enumerate(keys) if key.hasFocus()), None)
            painter = QPainter(self)
            ace_controls.paint_cassette(painter, self.rect(), items, font=self.font(), focused=focused)
            painter.end()

    box = QWidget()
    outer = QVBoxLayout(box)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(4)

    note = QLabel(HARDWARE_NOTE)
    note.setWordWrap(True)
    note.setStyleSheet("font-size: 10pt;")
    outer.addWidget(note)

    split = QSplitter()
    browser = QWidget()
    browser_layout = QVBoxLayout(browser)
    browser_layout.setContentsMargins(4, 4, 4, 4)
    browser_layout.setSpacing(6)
    search = QLineEdit()
    search.setPlaceholderText("Find a track or album...")
    search.setClearButtonEnabled(True)
    search.setAccessibleName("Find media")
    browser_layout.addWidget(search)
    side = QTreeWidget()
    side.setHeaderHidden(True)
    side.setRootIsDecorated(True)
    side.setItemsExpandable(True)
    side.setIndentation(12)
    side.setExpandsOnDoubleClick(False)
    side.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    side.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    side.setStyleSheet("QTreeWidget { font-size: 12pt; padding: 4px 2px; } "
                       "QTreeWidget::item { padding-left: 4px; }")
    side.setAccessibleName("Artists albums and files")
    browser_layout.addWidget(side, 1)
    browse_count = QLabel("")
    browse_count.setStyleSheet('font-family: "Spleen 8x16"; font-size: 16px;')
    browser_layout.addWidget(browse_count)
    transcribe_b = QPushButton("Transcribe offline")
    transcribe_b.setObjectName("row")
    transcribe_b.setToolTip("Use local whisper.cpp to save and search timestamped text beside this WAV.")
    transcribe_b.hide()
    browser_layout.addWidget(transcribe_b)
    rec_recover_b = QPushButton("Recover I/Q")
    rec_recover_b.setToolTip("Finish an interrupted I/Q recording using the complete samples on disk.")
    rec_recover_b.setObjectName("row")
    rec_recover_b.hide()
    browser_layout.addWidget(rec_recover_b)

    right = QWidget()
    rlay = QVBoxLayout(right)
    rlay.setContentsMargins(6, 0, 0, 0)
    rlay.setSpacing(6)

    # The video surface and, for audio, a plain 'now playing' panel share one spot.
    stack = QStackedWidget()
    # Qt Multimedia can receive pointer events on a separate native window. Capture
    # this player's windows at construction, before another player can be created.
    before_video = set(QApplication.allWindows())
    video = QVideoWidget()
    video_windows = set(QApplication.allWindows()) - before_video
    now_playing = QLabel("")
    now_playing.setObjectName("card")
    now_playing.setTextFormat(Qt.TextFormat.PlainText)         # a station server words its own errors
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
    transport = Transport()
    prev_b = transport.add_key("|<", "Previous")
    play_b = transport.add_key("Play")
    stop_b = transport.add_key("Stop")
    next_b = transport.add_key(">|", "Next")
    stop_b.hide()
    controls.addWidget(transport, 1)
    refresh_b = QPushButton("Refresh")
    refresh_b.setObjectName("row")
    repeat_b = QPushButton(repeat_label(state["repeat"]))
    repeat_b.setObjectName("row")

    def vis_text():
        return "Vis: " + ("Cassette" if state["vis"] == CASSETTE_KEY else visualisers.label_for(state["vis"]))
    vis_b = QPushButton(vis_text())                            # cycles the visualiser, None included
    vis_b.setObjectName("row")
    fullscreen_b = QPushButton("Fullscreen")
    fullscreen_b.setObjectName("row")
    fullscreen_b.setAccessibleName("Fullscreen media")
    rec_delete_b = QPushButton("Delete recording")
    rec_trim_b = QPushButton("Trim recording")
    rec_auto_b = QPushButton("Auto trim")
    rec_auto_b.setToolTip("Find where the signal is and keep just that part, as a new file beside it.")
    rec_replay_b = QPushButton("Decode with rtl_433")
    rec_replay_b.setToolTip("Run rtl_433 over this I/Q recording to name the sensors and remotes in it.")
    for b in (rec_delete_b, rec_trim_b, rec_auto_b, rec_replay_b):
        b.setObjectName("row")
        b.hide()                                               # shown only on an SDR recording

    def action_row(*buttons):
        row = QHBoxLayout()
        row.setProperty("aceCassette", True)
        for button in buttons:
            button.setProperty("aceCompact", True)
            row.addWidget(button)
        return row

    # The one volume a person sees is the uConsole's own. The player itself stays at full, and only Squelch turns it down.
    loudness = sound_level.system()
    volume_bar = volume_ui.VolumeBar(loudness, keys=False, knob=True, key=(40, 34))
    volume_bar.setMinimumWidth(270)
    volume = QSlider(Qt.Orientation.Horizontal, box)
    volume.setRange(0, 100)
    volume.setValue(100)
    volume.hide()
    controls.addSpacing(8)
    controls.addWidget(volume_bar, 1)
    rlay.addLayout(controls)
    # Keep recording actions on their own line so the longest labels still fit.
    for options in (action_row(refresh_b, repeat_b, vis_b, fullscreen_b),
                    action_row(rec_delete_b, rec_trim_b, rec_auto_b, rec_replay_b)):
        rlay.addLayout(options)
        rlay.setAlignment(options, Qt.AlignmentFlag.AlignLeft)

    split.addWidget(browser)
    split.addWidget(right)
    split.setStretchFactor(0, 0)
    split.setStretchFactor(1, 1)
    split.setSizes([290, 630])
    outer.addWidget(split, 1)

    hint = QLabel(HINT)
    hint.setStyleSheet("font-size: 10pt;")
    outer.addWidget(hint)

    player = QMediaPlayer(box)
    audio = QAudioOutput(box)
    player.setAudioOutput(audio)
    player.setVideoOutput(video)
    ducked, duck_to = [1.0], [1.0]                             # Squelch turns it down: where the slide is, and where to
    audio.setVolume(volume.value() / 100.0)

    # Where the Qt build and numpy allow, feed the visualiser the real audio so it shows a true spectrum. On the
    # Pi's older Qt this class is absent and the visualiser stays on its honest level driven animation.
    BufferOutput = _buffer_output_cls()
    if BufferOutput is None and QMediaPlayer.__module__.endswith("gst_player"):
        from . import gst_player
        BufferOutput = gst_player.classes()[3]
    if BufferOutput is not None and np is not None:
        def on_buffer(buf):
            if music_view.vis.mode == CASSETTE_KEY:
                return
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
        head.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        head.setSizeHint(0, QSize(0, height))
        font = head.font(0)
        font.setBold(True)
        head.setFont(0, font)
        return head

    def _track_item(parent, path, name, kind):
        mark = "[V] " if kind == "video" else ""
        item = QTreeWidgetItem(parent, [mark + browse_label(name)])
        item.setSizeHint(0, QSize(0, 34))
        item.setData(0, Qt.ItemDataRole.UserRole, path)
        item.setToolTip(0, path)
        rows[path] = item
        return item

    def folder_identity(item):
        """Artist/album headings can share a path for loose tracks, so their tree depth is part of identity."""
        path = item.data(0, Qt.ItemDataRole.UserRole + 1) if item is not None else None
        if not path:
            return None
        depth, parent = 0, item.parent()
        while parent is not None:
            depth += 1
            parent = parent.parent()
        return path, depth

    def populate():
        """Scan the folders and (re)fill the list. Music is walked into its artist/album/track hierarchy; Videos
        and Downloads stay flat. Called at build and on Refresh, so files added later show up without a restart.
        Playback is left untouched."""
        picked = side.currentItem()
        picked_file = picked.data(0, Qt.ItemDataRole.UserRole) if picked is not None else None
        picked_folder = folder_identity(picked)
        folders = {}
        def remember(item):
            identity = folder_identity(item)
            if identity is not None:
                folders[identity] = item.isExpanded()
            for index in range(item.childCount()):
                remember(item.child(index))
        for index in range(side.topLevelItemCount()):
            remember(side.topLevelItem(index))
        side.blockSignals(True)
        order[:] = []
        rows.clear()
        albums_by_item.clear()
        side.clear()

        # Music: the hierarchy.
        tree = music.library_tree(music_root)
        music_head = _heading(side, "MUSIC")
        music_head.setData(0, Qt.ItemDataRole.UserRole + 1, music_root)
        if music.is_empty_tree(tree):
            empty = QTreeWidgetItem(music_head, ["(nothing here)"])
            empty.setFlags(Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
        for artist in tree:
            artist_item = _heading(music_head, artist["name"], height=26)
            artist_item.setData(0, Qt.ItemDataRole.UserRole + 1, artist["path"])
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
            head.setData(0, Qt.ItemDataRole.UserRole + 1, path)
            if not entries:
                empty = QTreeWidgetItem(head, ["(nothing here)"])
                empty.setFlags(Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
                continue
            for entry in entries:
                order.append(entry)
                _track_item(head, entry["path"], entry["name"], entry["kind"])

        # SDR recordings (#451): audio joins the playlist. Raw I/Q has a separate spectrum player.
        recs = _sdr_recordings()
        if recs:
            head = _heading(side, "SDR RECORDINGS")
            from . import sdr_extras
            for entry in recs:
                if entry.get("kind") == "audio":
                    order.append({"name": entry["name"], "path": entry["path"], "kind": "audio"})
                    item = _track_item(head, entry["path"], entry["name"], "audio")
                    item.setText(0, sdr_extras.recording_label(entry))
                else:
                    item = _track_item(head, entry["path"], entry["name"], "iq")
                    item.setText(0, sdr_extras.recording_label(entry))
                    item.setToolTip(0, "Play the recorded spectrum offline: " + entry["path"])
                item.setData(0, Qt.ItemDataRole.UserRole + 2, entry["path"])
                item.setData(0, Qt.ItemDataRole.UserRole + 3, _beacon_capture(entry))
                if entry.get("kind") == "iq" and entry.get("interrupted") is True:
                    item.setData(0, Qt.ItemDataRole.UserRole + 4, entry["path"])

        side.expandAll()
        picked_node = None
        def restore(item):
            nonlocal picked_node
            identity = folder_identity(item)
            if identity in folders:
                item.setExpanded(folders[identity])
            if identity is not None and identity == picked_folder:
                picked_node = item
            for index in range(item.childCount()):
                restore(item.child(index))
        for index in range(side.topLevelItemCount()):
            restore(side.topLevelItem(index))
        if not order and state["path"] is None:
            now_playing.setText("Select an I/Q recording and press Play." if recs else EMPTY_NOTE)
            stack.setCurrentIndex(0)
        selected = rows.get(picked_file) or picked_node or rows.get(state["path"])
        if selected is not None:
            side.setCurrentItem(selected)
        side.blockSignals(False)
        sync_recording_buttons()
        filter_browser(search.text())

    def filter_browser(text):
        """Filter visible rows without changing the playlist or the current playback."""
        needle = str(text).strip().casefold()
        visible = []
        def visit(item, parents):
            words = parents + [item.text(0)]
            path = item.data(0, Qt.ItemDataRole.UserRole)
            if path:
                matched = not needle or needle in " ".join(words + [os.path.basename(path)]).casefold()
                if matched:
                    visible.append(item)
            else:
                matched = not needle and not item.childCount()
                for index in range(item.childCount()):
                    matched = visit(item.child(index), words) or matched
            item.setHidden(not matched)
            if needle and matched and item.childCount():
                item.setExpanded(True)
            return matched
        for index in range(side.topLevelItemCount()):
            visit(side.topLevelItem(index), [])
        current = side.currentItem()
        if current is not None and current.isHidden() and visible:
            side.setCurrentItem(visible[0])
        browse_count.setText(f"{len(visible)} of {len(rows)} files" if needle else f"{len(rows)} files")

    search.textChanged.connect(filter_browser)

    streams = {}                                               # a station's address -> its entry, for this run only

    def entry_for(path):
        if path in streams:
            return streams[path]
        for e in order:
            if e["path"] == path:
                return e
        return None

    tag_cache = {}                                             # path -> its tags (with art); read once, kept
    artwork_cache = {}                                         # shared folder covers are read only once per album

    from . import cover_lookup
    from concurrent.futures import Future
    from threading import Event, Thread
    from ops_agent.persistence import atomic_write_bytes

    art_timer = QTimer(box)
    art_timer.setSingleShot(True)
    pending = None
    attempted = {}
    last_lookup = 0.0
    permission = Event()

    def update_artwork():
        nonlocal pending, last_lookup
        path = state["path"]
        enabled = bool(getattr(win, "flag", lambda key: False)("online_album_art"))
        if enabled:
            permission.set()
        else:
            permission.clear()
        tags = tag_cache.get(path, {})
        key = cover_lookup.album_key(tags)
        if pending is not None:
            old_key, result = pending
            if not result.done():
                art_timer.start(200)
                return
            pending = None
            try:
                image = result.result()
            except Exception:
                image = None  # Network, catalogue and decoding failures leave playback alone.
            if enabled and image and pixmap_from_bytes(image, 112) is not None:
                try:
                    atomic_write_bytes(cover_lookup.cache_file(old_key), image)
                except OSError:
                    pass
                if old_key == key and not tags.get("art"):
                    tags["art"] = image
        if not key:
            return
        if not tags.get("art"):
            try:
                with cover_lookup.cache_file(key).open("rb") as cached:
                    image = cached.read(cover_lookup.MAX_BYTES + 1)
                if len(image) <= cover_lookup.MAX_BYTES:
                    tags["art"] = image
            except OSError:
                pass
        if tags.get("art"):
            if stack.currentWidget() is music_view and not albums_by_item.get(id(side.currentItem())):
                music_view._set_art(tags["art"])
            if fullscreen.active:
                fullscreen.info_path = None
                fullscreen.sync_source()
            return
        now = time.monotonic()
        if not enabled or attempted.get(key, 0) > now:
            return
        if now - last_lookup < 1.1:
            art_timer.start(1100)
            return
        last_lookup = now
        attempted[key] = now + 900
        future = Future()
        pending = (key, future)
        def lookup():
            try:
                future.set_result(cover_lookup.front_cover(key, permission.is_set))
            except Exception as exc:
                future.set_exception(exc)
        Thread(target=lookup, daemon=True).start()
        art_timer.start(200)

    art_timer.timeout.connect(update_artwork)

    def tags_for(path):
        if path not in tag_cache:
            tags = music.read_tags(path, want_art=True)
            if not tags.get("art"):
                folder = os.path.dirname(path)
                if folder not in artwork_cache:
                    artwork_cache[folder] = folder_art(path)
                tags["art"] = artwork_cache[folder]
            tag_cache[path] = tags
            item = rows.get(path)
            if item is not None:
                item.setText(0, music.display_title(tags, path))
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
        fullscreen.leave()
        now_playing.setText(message)
        music_view.vis.stop()
        stack.setCurrentIndex(0)

    def play_path(path):
        if path.lower().endswith(".cu8"):
            from ops_agent.files_store import Denied, FilesStore
            from . import dialogs, iq_playback
            try:
                replay = iq_playback.Replay(FilesStore().recording_path(path))
                dialog = iq_playback.build(box, replay)
            except (Denied, OSError, ValueError) as exc:
                dialogs.info(box, str(exc), title="I/Q playback")
                return
            if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                player.pause()
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
            return
        entry = entry_for(path)
        if entry is None:
            return
        if entry["kind"] != "video":
            pip_stop()
        state["path"] = path
        item = rows.get(path)
        if item is not None and side.currentItem() is not item:
            side.setCurrentItem(item)
        player.setSource(QUrl.fromLocalFile(path))
        if entry["kind"] == "video":
            music_view.vis.stop()                              # nothing to visualise over a film
            if pip_state["active"]:
                pip_title.setText(os.path.basename(path))
            else:
                stack.setCurrentIndex(1)
        else:
            # Audio: show the music interface (art, info, visualiser) in place of the blank video surface.
            music_view.now_playing(tags_for(path), path)
            music_view.set_level(0.7)
            stack.setCurrentWidget(music_view)
        sync_transport()
        if fullscreen.active:
            fullscreen.sync_source()
        player.play()
        on_state(player.playbackState())
        update_artwork()

    def play_stream(url, name):
        """Play a station from its web address. Its name is shown, and it joins no list and reads no file."""
        streams.clear()
        streams[url] = {"path": url, "name": name, "kind": "audio"}
        tag_cache[url] = {"title": name}
        pip_stop()
        state["path"] = url
        player.setSource(QUrl(url))
        music_view.now_playing(tag_cache[url], url)
        music_view.set_level(0.7)
        stack.setCurrentWidget(music_view)
        sync_transport()
        player.play()
        on_state(player.playbackState())

    def play_video():
        """Play a film from the library, a different one each time when there are several. False when there are none."""
        films = [e["path"] for e in order if e["kind"] == "video"]
        if not films:
            return False
        at = films.index(state["path"]) + 1 if state["path"] in films else 0
        play_path(films[at % len(films)])
        return True

    def selected_path():
        """The path of the file the highlight is on, or None when the highlight is on a heading or nothing."""
        item = side.currentItem()
        def first_track(node):
            if node is None or node.isHidden():
                return None
            path = node.data(0, Qt.ItemDataRole.UserRole)
            if path:
                return path
            for index in range(node.childCount()):
                path = first_track(node.child(index))
                if path:
                    return path
            return None
        return first_track(item)

    def toggle():
        """Play or pause. With nothing loaded yet, start the highlighted file (or the first one)."""
        selected = selected_path()
        if selected and selected.lower().endswith(".cu8"):
            play_path(selected)
            return
        if state["path"] is None:
            path = selected or (order[0]["path"] if order and not search.text().strip() else None)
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

    def recording_at():
        item = side.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole + 2) if item is not None else None

    def beacon_selected():
        return bool(recording_at() and side.currentItem().data(0, Qt.ItemDataRole.UserRole + 3))

    def interrupted_at():
        path = recording_at()
        if path and path.lower().endswith(".cu8") and side.currentItem().data(0, Qt.ItemDataRole.UserRole + 4) == path:
            return path
        return None

    def sync_recording_buttons(*_):
        on = bool(recording_at())
        rec_recover_b.setVisible(bool(interrupted_at()))
        rec_delete_b.setVisible(on)
        rec_trim_b.setVisible(on)
        rec_auto_b.setVisible(on)
        import shutil
        path = recording_at() or ""
        sync_transcript()
        beacon = beacon_selected()
        sensors = shutil.which("rtl_433") is not None
        setup = callable(getattr(win, "show_decoder_feature", None))
        rec_replay_b.setVisible(path.lower().endswith(".cu8") and (beacon or sensors or setup))
        if rec_replay_b.isEnabled() and path:
            rec_replay_b.setText("Read EPIRB" if beacon else "Decode with rtl_433" if sensors else "Set up sensors")
            rec_replay_b.setToolTip("Check this saved recording for 406 MHz beacon bursts." if beacon else
                                    "Decode this recording with rtl_433." if sensors else
                                    "Review the 433 MHz sensor tools in Settings.")

    def recover_recording():
        from PyQt6 import sip
        from ops_agent.files_store import Denied, FilesStore
        from . import dialogs

        path = interrupted_at()
        if not path or not rec_recover_b.isEnabled():
            return
        name = os.path.basename(path)
        title = "Recover interrupted I/Q recording"
        buttons = (rec_recover_b, rec_delete_b, rec_trim_b, rec_auto_b, rec_replay_b, side)
        if not all(button.isEnabled() for button in buttons):
            dialogs.info(box, "Wait for the current recording task to finish and try again.", title)
            return
        store = FilesStore()
        changed = f"{name} changed or is unavailable. Check the refreshed list and try again."

        def identity(filename):
            info = os.lstat(filename)
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

        def snapshot():
            try:
                target = store.recording_path(path)
                return target, identity(target), identity(os.path.splitext(target)[0] + ".json")
            except (Denied, OSError):
                return None

        before = snapshot()
        if before is None:
            populate()
            dialogs.info(box, changed, title)
            return
        question = (f"Recover {name}? Only continue if recording has stopped. "
                    "This updates the original recording in place. It removes the final byte if it is "
                    "half a sample, recalculates the duration and marks the recording complete.")
        if dialogs.confirm(box, question, title, yes="Recover", default="no") is not True:
            return
        if sip.isdeleted(box) or interrupted_at() != path:
            return
        if snapshot() != before:
            populate()
            dialogs.info(box, changed, title)
            return
        for button in buttons:
            button.setEnabled(False)
        rec_recover_b.setText("Recovering…")

        def done(result):
            if sip.isdeleted(box):
                return
            rec_recover_b.setText("Recover I/Q")
            for button in buttons:
                button.setEnabled(True)
            populate()
            if isinstance(result, Exception):
                dialogs.info(box, f"Could not recover {name}. {result}", title)
            else:
                dialogs.info(box, f"Recovered {name}. The recording is complete.", title)

        def recover():
            # The worker may have queued behind another task after confirmation.
            if snapshot() != before:
                raise Denied(changed)
            return store.recover_recording(before[0])

        in_background(recover, done)

    def delete_recording():
        from PyQt6.QtWidgets import QMessageBox
        from ops_agent.files_store import Denied, FilesStore
        path = recording_at()
        if not path:
            return
        name = os.path.basename(path)
        store = FilesStore()

        def identity(filename):
            info = os.lstat(filename)
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

        def snapshot():
            try:
                target = store.recording_path(path)
                capture = identity(target)
                note = None
                if target.lower().endswith(".cu8"):
                    try:
                        note = identity(os.path.splitext(target)[0] + ".json")
                    except FileNotFoundError:
                        pass
                return target, capture, note
            except (Denied, OSError):
                return None

        before = snapshot()
        if before is not None:
            answer = QMessageBox.question(box, "Delete recording", f"Delete {name}?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        if before is None or snapshot() != before:
            populate()
            QMessageBox.warning(box, "Delete recording",
                                f"{name} changed or is unavailable. Check the refreshed list and try again.")
            return
        if state["path"] == path:
            _stop()
        try:
            removed = store.delete_recording(before[0])
        except (Denied, OSError):
            removed = False
        populate()
        if not removed:
            QMessageBox.warning(box, "Delete recording",
                                f"Could not delete {name}. Check the recordings folder and try again.")

    def trim_recording():
        from PyQt6.QtWidgets import QInputDialog, QMessageBox
        from ops_agent import recorder
        from . import sdr_extras
        path = recording_at()
        if not path:
            return
        text, ok = QInputDialog.getText(box, "Trim recording",
                                        "Keep from and to, in seconds (for example 5 30, or 5 for the rest). "
                                        "The trim is saved as a new file beside it.")
        if not ok:
            return
        window = sdr_extras.parse_trim(text)
        if window is None:
            QMessageBox.information(box, "Trim recording", "Give a start, and an end after it, in seconds.")
            return
        from ops_agent.files_store import FilesStore
        rec_trim_b.setEnabled(False)
        rec_trim_b.setText("Trimming...")

        def done(result):
            rec_trim_b.setEnabled(True)
            rec_trim_b.setText("Trim recording")
            if isinstance(result, Exception):
                QMessageBox.information(box, "Trim recording", f"Could not trim it: {result}")
            else:
                populate()

        in_background(lambda: recorder.trim(FilesStore().recording_path(path), *window), done)

    def auto_trim():
        from PyQt6.QtWidgets import QMessageBox
        from ops_agent import recorder
        from . import sdr_extras
        path = recording_at()
        if not path:
            return
        rec_auto_b.setEnabled(False)

        def done(act):
            rec_auto_b.setEnabled(True)
            if isinstance(act, Exception):
                QMessageBox.information(box, "Auto trim", f"Could not read it: {act}")
                return
            words = sdr_extras.trim_activity_words(act)
            if words is None:
                QMessageBox.information(box, "Auto trim", "The recording is quiet all the way through.")
                return
            if QMessageBox.question(box, "Auto trim", words) != QMessageBox.StandardButton.Yes:
                return
            try:
                recorder.trim_active(path)
            except (ValueError, OSError) as e:
                QMessageBox.information(box, "Auto trim", f"Could not trim it: {e}")
                return
            populate()
        in_background(lambda: recorder.activity(path), done)

    def replay_recording():
        from PyQt6.QtWidgets import QMessageBox
        from ops_agent import recorder
        from . import sdr_extras
        path = recording_at()
        if not path:
            return
        import shutil
        from ops_agent.files_store import Denied, FilesStore
        try:
            store = FilesStore()
            path = store.recording_path(path)
            store.recording_path(recorder.sidecar_path(path))
            if not path.lower().endswith(".cu8") or not os.path.isfile(path):
                raise Denied("Recording unavailable. Refresh the list.")
        except (Denied, OSError) as exc:
            QMessageBox.information(box, "Recording unavailable", str(exc))
            return
        if beacon_selected():
            from .sdr_panel import open_decoder
            if not open_decoder(win, "epirb"):
                QMessageBox.information(box, "EPIRB", "The Decoders page is unavailable.")
                return
            win.pages["Decoders"].read_beacon_recording(path)
            return
        if not shutil.which("rtl_433"):
            if callable(getattr(win, "show_decoder_feature", None)):
                win.show_decoder_feature("sensors433")
            else:
                sync_recording_buttons()
            return
        rec_replay_b.setEnabled(False)
        rec_replay_b.setText("Decoding...")

        def done(result):
            rec_replay_b.setEnabled(True)
            sync_recording_buttons()
            if isinstance(result, Exception):
                QMessageBox.information(box, "Decode with rtl_433", f"Could not decode it: {result}")
                return
            QMessageBox.information(box, "Decode with rtl_433", sdr_extras.replay_words(result))
        in_background(lambda: recorder.replay_433(path), done)

    sync_transcript = _bind_transcript(box, transcribe_b, recording_at)
    rec_auto_b.clicked.connect(auto_trim)
    rec_replay_b.clicked.connect(replay_recording)
    rec_recover_b.clicked.connect(recover_recording)
    rec_delete_b.clicked.connect(delete_recording)
    rec_trim_b.clicked.connect(trim_recording)
    side.currentItemChanged.connect(sync_recording_buttons)

    def chosen(item, _previous=None):
        if item is None:
            return
        path = selected_path()
        if path:
            play_path(path)

    def on_position(ms):
        if not state["seeking"]:
            seek.setValue(ms)
        times.setText(time_readout(ms, player.duration()))
        if state["vis"] == CASSETTE_KEY and not music_view.vis.timer.isActive():
            music_view.vis.update()
        if fullscreen.active:
            fullscreen.sync_controls()

    def on_duration(ms):
        seek.setRange(0, max(0, ms))
        times.setText(time_readout(player.position(), ms))
        if state["vis"] == CASSETTE_KEY and not music_view.vis.timer.isActive():
            music_view.vis.update()
        if fullscreen.active:
            fullscreen.sync_controls()

    def on_state(_state):
        playing = player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        play_b.setText("Pause" if playing else "Play")
        transport.update()
        if stack.currentWidget() is music_view:                # the music view is up: keep the visualiser in step
            if playing:
                music_view.set_level(0.7)
                music_view.vis.start()
            else:
                music_view.vis.pause()                         # paused: the bars freeze where they are, honestly
        if fullscreen.active:
            fullscreen.sync_controls()

    def on_status(status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if state["path"] in streams:
                return                                         # a station that stops is not followed by a file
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
            set_error(f"This {'station' if state['path'] in streams else 'file'} would not play: " + (player.errorString() or "unknown error") + ".")

    seek.sliderPressed.connect(lambda: state.update(seeking=True))

    def seek_release():
        state["seeking"] = False
        player.setPosition(seek.value())
    seek.sliderReleased.connect(seek_release)

    def set_volume(v):
        audio.setVolume(v / 100.0 * ducked[0])
        save_volume(v)                                         # remember it for next launch
    volume.valueChanged.connect(set_volume)

    def duck(part):
        """Turn the player down for a while. The volume that was chosen is kept."""
        if duck_to[0] != part:
            duck_to[0] = part
            duck_timer.start()

    def slide():
        gap = duck_to[0] - ducked[0]
        step = DUCK_STEP_MS / DUCK_SLIDE_MS
        ducked[0] = duck_to[0] if abs(gap) <= step else ducked[0] + (step if gap > 0 else -step)
        audio.setVolume(volume.value() / 100.0 * ducked[0])
        if ducked[0] == duck_to[0]:
            duck_timer.stop()

    duck_timer = QTimer(box)
    duck_timer.setInterval(DUCK_STEP_MS)
    duck_timer.timeout.connect(slide)

    def heard_volume():
        """0 to 1, how far up the player is while something plays. A slide counts as its louder end."""
        playing = player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        return volume.value() / 100.0 * max(ducked[0], duck_to[0]) if playing else 0.0

    def cycle_repeat():
        state["repeat"] = next_repeat(state["repeat"])
        repeat_b.setText(repeat_label(state["repeat"]))

    def sync_transport():
        cassette = cassette_active()
        stop_b.setVisible(cassette)
        transport.sync()
        music_view.art.setVisible(state["vis"] != CASSETTE_KEY)
        if fullscreen.active:
            fullscreen.sync_controls()

    def cycle_vis():
        """Step to the next visualiser (wrapping through None), show it live and remember it for next launch."""
        state["vis"] = next_visualiser(state["vis"])
        music_view.vis.set_mode(state["vis"])
        vis_b.setText(vis_text())
        save_visualiser(state["vis"], user_folder())
        sync_transport()
        if fullscreen.active:
            fullscreen.vis_button.setText(vis_text())
            fullscreen.sync_source()

    play_b.clicked.connect(toggle)
    stop_b.clicked.connect(player.stop)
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
        music_view.vis.update()
        sync_transport()

    def now_playing_state():
        """Read-only playback state for the global drawer, including cached tags and artwork."""
        if state["path"] is None:
            return None
        entry = entry_for(state["path"])
        playback = player.playbackState()
        playing = playback == QMediaPlayer.PlaybackState.PlayingState
        stopped = playback == getattr(QMediaPlayer.PlaybackState, "StoppedState", 0)
        return {"path": state["path"], "kind": entry["kind"] if entry else None,
                "tags": tag_cache.get(state["path"]),
                "playing": playing, "status": "Playing" if playing else "Stopped" if stopped else "Paused",
                "position": player.position(), "duration": player.duration()}

    class Fullscreen(QWidget):
        """The existing playback surface enlarged over the app, with controls on the same player."""

        def __init__(self):
            super().__init__(win)
            self.setObjectName("mediaFullscreen")
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setMouseTracking(True)
            self.active = False
            self.menu_pressed = False
            self.surface = self.previous_focus = None
            self.window_return = None
            self.last_input = 0.0
            self.pointer = None
            self.info_path = None
            self.canvas = QVBoxLayout(self)
            self.canvas.setContentsMargins(0, 0, 0, 0)
            self.header = QWidget(self)
            self.header.setObjectName("card")
            self.header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            header_layout = QHBoxLayout(self.header)
            header_layout.setContentsMargins(10, 10, 10, 10)
            self.art = QLabel()
            self.art.setFixedSize(112, 112)
            self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
            header_layout.addWidget(self.art)
            self.info = QLabel()
            self.info.setWordWrap(True)
            self.info.setTextFormat(Qt.TextFormat.PlainText)
            self.info.setStyleSheet('font-family: "Spleen 12x24"; font-size: 24px;')
            header_layout.addWidget(self.info, 1)
            self.bar = QWidget(self)
            self.bar.setObjectName("transport")
            self.normal_bar_sheet = (
                "QWidget#transport { background: #242736; border: 2px solid #787d91; }"
                "QPushButton { background: #bcc1cb; color: #151824; border: 2px outset #e1e4ea; padding: 3px; }"
                "QPushButton:pressed { border-style: inset; background: #959caa; }"
                "QPushButton:focus { border-color: #f2b544; }"
                "QLabel { color: #a7e67a; background: #141a17; }"
                "QSlider::groove:horizontal { height: 5px; background: #11141c; }"
                "QSlider::handle:horizontal { background: #dca847; width: 13px; margin: -5px 0; }")
            self.bar.setStyleSheet(self.normal_bar_sheet)
            self.bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            bar_layout = QVBoxLayout(self.bar)
            bar_layout.setContentsMargins(7, 3, 7, 3)
            bar_layout.setSpacing(1)
            self.time_label = QLabel()
            self.time_label.setStyleSheet('font-family: "Spleen 8x16"; font-size: 16px;')
            self.seek = QSlider(Qt.Orientation.Horizontal)
            self.seek.setAccessibleName("Fullscreen playback position")
            row = QHBoxLayout()
            self.transport = Transport()
            previous = self.transport.add_key("", "Previous")
            self.play_button = self.transport.add_key("Play")
            self.stop_button = self.transport.add_key("Stop")
            following = self.transport.add_key("", "Next")
            for button, icon, action in ((previous, QStyle.StandardPixmap.SP_MediaSkipBackward, lambda: jump(-1)),
                                         (following, QStyle.StandardPixmap.SP_MediaSkipForward, lambda: jump(1))):
                button.setIcon(button.style().standardIcon(icon))
                button.clicked.connect(action)
            self.play_button.clicked.connect(toggle)
            self.stop_button.clicked.connect(player.stop)
            self.stop_button.hide()
            row.addWidget(self.transport)
            self.vis_button = QPushButton(vis_text())
            self.vis_button.setObjectName("row")
            self.vis_button.clicked.connect(cycle_vis)
            return_button = QPushButton("Return")
            return_button.setObjectName("row")
            return_button.clicked.connect(self.leave)
            row.addLayout(action_row(self.vis_button, return_button))
            self.volume = QSlider(Qt.Orientation.Horizontal)
            self.volume.setRange(0, 100)
            self.volume.setMaximumWidth(180)
            self.volume.setAccessibleName("Fullscreen volume")
            self.volume.valueChanged.connect(loudness.set)
            row.addWidget(self.time_label)
            row.addWidget(self.seek, 2)
            row.addWidget(QLabel("Vol"))
            row.addWidget(self.volume, 1)
            bar_layout.addLayout(row)
            self.focus_controls = [self.seek, previous, self.play_button, self.stop_button,
                                   following, self.vis_button, self.volume, return_button]
            self.bar.setToolTip("Esc/B: return · Space/A: play/pause · Left/right: seek · Up/down: volume")
            self.seek.sliderPressed.connect(lambda: state.update(seeking=True))
            self.seek.sliderReleased.connect(self.seek_release)
            self.seek.valueChanged.connect(lambda value: player.setPosition(value)
                                           if not self.seek.isSliderDown() else None)
            self.timer = QTimer(self)
            self.timer.setInterval(150)
            self.timer.timeout.connect(self.tick)
            for window in video_windows:
                window.installEventFilter(self)
            video.installEventFilter(self)
            music_view.vis.installEventFilter(self)
            win.installEventFilter(self)
            self.hide()

        def open(self):
            if state["path"] is None:
                toggle()
            if state["path"] is None:
                return False
            if player.error() != QMediaPlayer.Error.NoError:
                return False
            if self.active:
                return True
            focus = QApplication.focusWidget()
            # A native video surface can leave focus on its plain container after playback starts.
            # Return to a usable library control when there is no meaningful previous control.
            self.previous_focus = (focus if focus is not None and focus.focusPolicy() != Qt.FocusPolicy.NoFocus
                                   and focus is not video and not video.isAncestorOf(focus) else side)
            if hasattr(win, "saver_stop"):
                win.saver_stop()
            if hasattr(win, "nav_drop"):
                win.nav_drop()
            pip_stop()
            self.active = True
            self.enter_window_mode()
            self.setGeometry(win.rect())
            self.sync_source()
            self.show()
            self.raise_()
            self.setFocus(Qt.FocusReason.OtherFocusReason)
            self.reveal()
            self.sync_controls()
            music_view.vis._maybe_run()
            return True

        def enter_window_mode(self):
            """Borrow the whole screen, remembering a desktop window's state and normal geometry."""
            self.window_return = None
            if not win.isFullScreen():
                self.window_return = win.windowState(), win.saveGeometry()
                win.showFullScreen()

        def restore_window_mode(self):
            previous, self.window_return = self.window_return, None
            if previous is not None:
                state, geometry = previous
                win.restoreGeometry(geometry)
                win.setWindowState(state)

        def dock(self):
            if self.surface is music_view.vis:
                music_view.visual_layout.addWidget(music_view.vis, 1)
                music_view.vis.show()
            elif self.surface is video:
                stack.insertWidget(1, video)
                if (entry_for(state["path"]) or {}).get("kind") == "video":
                    stack.setCurrentIndex(1)
                video.show()
            self.surface = None

        def sync_source(self):
            entry = entry_for(state["path"]) or {}
            surface = video if entry.get("kind") == "video" else music_view.vis
            if surface is not self.surface:
                self.dock()
                self.canvas.addWidget(surface)
                self.surface = surface
                surface.show()
            if self.info_path != state["path"]:
                self.info_path = state["path"]
                tags = tags_for(state["path"]) if entry.get("kind") == "audio" else {}
                self.info.setText("\n".join(x for x in (music.display_title(tags, state["path"]),
                                                        tags.get("artist"), tags.get("album")) if x))
                self.art.setPixmap(pixmap_from_bytes(tags.get("art"), 112) or placeholder_art(112))
            self.header.setVisible(entry.get("kind") == "audio" and state["vis"] != CASSETTE_KEY)
            self.header.raise_()
            self.bar.raise_()
            self.reposition()

        def reposition(self):
            self.header.setGeometry(18, 18, max(160, min(620, self.width() - 36)), 136)
            width = max(100, self.width() - 28)
            height = self.bar.layout().heightForWidth(width)
            if height < 0:
                height = self.bar.sizeHint().height()
            self.bar.setGeometry(14, max(0, self.height() - height - 14), width, height)

        def leave(self):
            self.menu_pressed = False
            if not self.active:
                return
            self.active = False
            self.timer.stop()
            self.dock()
            self.hide()
            self.restore_window_mode()
            state["seeking"] = False
            self.unsetCursor()
            if hasattr(win, "last_input"):
                win.last_input = time.monotonic()
            focus = self.previous_focus
            def restore_focus():
                # Reparenting a native video surface can post a later focus change. Restore once now and once
                # after the window transition settles, unless a new fullscreen session or window shutdown has superseded this.
                try:
                    if self.active or getattr(win, "_closing", False):
                        return
                    if focus is not None and focus.isVisible():
                        focus.setFocus(Qt.FocusReason.OtherFocusReason)
                    else:
                        side.setFocus(Qt.FocusReason.OtherFocusReason)
                except RuntimeError:
                    pass                                   # the page, or the whole window, may have gone away
            restore_focus()
            QTimer.singleShot(50, restore_focus)
            music_view.vis._maybe_run()

        def reveal(self):
            self.last_input = time.monotonic()
            self.bar.show()
            self.bar.raise_()
            self.setCursor(Qt.CursorShape.ArrowCursor)

        def sync_controls(self):
            playing = player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            label = "Pause" if playing else "Play"
            cassette = state["vis"] == CASSETTE_KEY and (entry_for(state["path"]) or {}).get("kind") == "audio"
            self.stop_button.setVisible(cassette)
            col = tokens()
            sheet = (f"QWidget#transport {{ background: {col['panel']}; border: 2px solid {col['border']}; }}"
                     if cassette else self.normal_bar_sheet)
            if self.bar.styleSheet() != sheet:
                self.bar.setStyleSheet(sheet)
            self.play_button.setText(label if cassette else "")
            self.transport.sync()
            self.play_button.setAccessibleName(label)
            self.play_button.setToolTip(label)
            icon = QStyle.StandardPixmap.SP_MediaPause if playing else QStyle.StandardPixmap.SP_MediaPlay
            self.play_button.setIcon(self.play_button.style().standardIcon(icon))
            self.time_label.setText(time_readout(player.position(), player.duration()))
            if not state["seeking"]:
                self.seek.blockSignals(True)
                self.seek.setRange(0, max(0, player.duration()))
                self.seek.setValue(player.position())
                self.seek.blockSignals(False)
            self.volume.blockSignals(True)
            self.volume.setValue(loudness.level or 0)
            self.volume.setEnabled(loudness.ready)
            self.volume.blockSignals(False)
            if self.active and self.isVisible() and not win.isMinimized() and playing:
                if not self.timer.isActive():
                    self.timer.start()
            else:
                self.timer.stop()
                self.reveal()

        def volume_moved(self):
            if self.active:
                self.sync_controls()

        def seek_release(self):
            state["seeking"] = False
            player.setPosition(self.seek.value())
            self.reveal()

        def tick(self):
            from PyQt6.QtGui import QCursor
            if not self.active or win.isMinimized() or not win.isVisible():
                self.timer.stop()
                return
            point = QCursor.pos()
            here = (point.x(), point.y())
            if here != self.pointer:
                self.pointer = here
                self.reveal()
            playing = player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            show = fullscreen_controls_visible(time.monotonic() - self.last_input, playing,
                                                self.seek.isSliderDown() or self.volume.isSliderDown())
            self.bar.setVisible(show)
            self.setCursor(Qt.CursorShape.ArrowCursor if show else Qt.CursorShape.BlankCursor)

        def playback_menu(self, point):
            menu = QMenu(self)
            playing = player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
            transport = menu.addAction("Pause" if playing else "Play")
            exit_view = menu.addAction("Exit fullscreen")
            choice = menu.exec(point)
            menu.deleteLater()
            if self.active and choice is transport:
                # Honour the displayed choice even if playback ended while the menu was open.
                if playing:
                    player.pause()
                else:
                    player.play()
            elif self.active and choice is exit_view:
                self.leave()

        def input_event(self, obj, event):
            # Let Qt own popup keys, particularly Escape, and dismissal clicks.
            if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
                return False
            kind = event.type()
            if kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel,
                        QEvent.Type.TouchBegin, QEvent.Type.KeyPress):
                self.reveal()
            if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease) and \
                    event.button() == Qt.MouseButton.RightButton:
                if kind == QEvent.Type.MouseButtonPress:
                    self.menu_pressed = True
                elif self.menu_pressed:
                    self.menu_pressed = False
                    self.playback_menu(event.globalPosition().toPoint())
                return True
            if kind not in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride):
                return False
            key = event.key()
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down) and obj in (self.seek, self.volume):
                return False                              # focused sliders keep their native keyboard behaviour
            known = key in (Qt.Key.Key_Escape, Qt.Key.Key_F, Qt.Key.Key_Space, Qt.Key.Key_A,
                            Qt.Key.Key_Tab, Qt.Key.Key_Backtab,
                            Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down,
                            Qt.Key.Key_N, Qt.Key.Key_P, Qt.Key.Key_V)
            if not known:
                return False
            event.accept()
            if kind == QEvent.Type.ShortcutOverride:
                return True
            if key in (Qt.Key.Key_Escape, Qt.Key.Key_F):
                self.action("b")
            elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                current = QApplication.focusWidget()
                controls = [control for control in self.focus_controls if not control.isHidden()]
                index = controls.index(current) if current in controls else -1
                backwards = key == Qt.Key.Key_Backtab or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                controls[(index + (-1 if backwards else 1)) % len(controls)].setFocus()
            elif key in (Qt.Key.Key_Space, Qt.Key.Key_A):
                self.action("a")
            elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
                self.action({Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right",
                             Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down"}[key])
            elif key in (Qt.Key.Key_N, Qt.Key.Key_P):
                jump(1 if key == Qt.Key.Key_N else -1)
            elif key == Qt.Key.Key_V:
                cycle_vis()
            return True

        def action(self, action):
            """Keyboard and native gamepad actions belong to this playback view, never the tab behind it."""
            self.reveal()
            if action in ("b", "y"):
                self.leave()
            elif action == "a":
                toggle()
            elif action in ("left", "right"):
                player.setPosition(max(0, min(player.duration(), player.position() +
                                              (-10000 if action == "left" else 10000))))
            elif action in ("up", "down"):
                loudness.step(1 if action == "up" else -1)
            elif action == "x":
                populate()
            else:
                return False
            return True

        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.MouseButtonDblClick and (obj in (video, music_view.vis) or obj in video_windows):
                primary = event.button() == Qt.MouseButton.LeftButton
                ball = event.button() == Qt.MouseButton.MiddleButton and getattr(win, "trackball_left_click", False)
                if not (primary or ball):
                    return False
                if self.active:
                    self.leave()
                else:
                    self.open()
                event.accept()
                return True
            if obj is win and event.type() in (QEvent.Type.Resize, QEvent.Type.WindowStateChange,
                                               QEvent.Type.Show, QEvent.Type.Hide):
                if self.active:
                    self.setGeometry(win.rect())
                    self.reposition()
                    self.sync_controls()
                music_view.vis._maybe_run()
            return False

    fullscreen = Fullscreen()
    fullscreen_b.clicked.connect(fullscreen.open)
    loudness.changed.connect(fullscreen.volume_moved)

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
    pip_return = ace_controls.DepthButton("Return")
    pip_return.setObjectName("row")
    pip_close = ace_controls.DepthButton("x")
    pip_close.setObjectName("row")
    for b in (pip_return, pip_close):
        b.setFixedHeight(ace_controls.COMPACT_HEIGHT)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    pip_bar.addWidget(pip_title, 1)
    pip_bar.addLayout(action_row(pip_return, pip_close))
    pip_lay.addLayout(pip_bar)
    pip_state = {"active": False}

    pip_room = [lambda: None]                              # Squelch's view gives the film a larger place while it is open

    def pip_reposition():
        room = pip_room[0]()
        if room is not None:
            pip.setFixedSize(room.size())
            pip.move(room.topLeft())
            return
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
        fullscreen.leave()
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
        permission.clear()
        art_timer.stop()
        fullscreen.leave()
        pip_stop()
        _stop()

    box.update_artwork = update_artwork
    box.stop = stop_all
    box.pip_start = pip_start
    box.pip_stop = pip_stop
    box.pip_reposition = pip_reposition
    box.pip_active = lambda: pip_state["active"]
    box.main_action = main_action
    box.refresh = populate
    box.recolour = recolour
    box.player, box.side = player, side
    # Playback controls exposed to the window-wide drawer.
    box.toggle = toggle
    box.duck, box.heard_volume = duck, heard_volume
    box.play_video = play_video
    box.pip_raise = pip.raise_
    box.pip_use = lambda room: pip_room.__setitem__(0, room)
    box.play_stream = play_stream
    box.stop_playback = player.stop
    box.play_next = lambda: jump(1)
    box.play_prev = lambda: jump(-1)
    box.now_playing_state = now_playing_state
    box.fullscreen_start = fullscreen.open
    box.fullscreen_stop = fullscreen.leave
    box.fullscreen_active = lambda: fullscreen.active
    box.fullscreen_event = fullscreen.input_event
    box.fullscreen_action = fullscreen.action
    box.fullscreen_view = fullscreen
    box.search = search
    box.volume_bar = volume_bar
    populate()
    sync_transport()
    return box
