"""
The Media tab: a native player for the local video and audio files on the uConsole.

It is there only when the installer's 'Media' feature is on (an empty file, enabled, in the user's own
~/.local/share/aiov2_ctl/media folder). The backend is Qt's own QtMultimedia (QMediaPlayer with QAudioOutput,
and QVideoWidget for video), which decodes through ffmpeg. That package, python3-pyqt6.qtmultimedia, is what
the feature installs; nothing else is pulled in.

Files are listed, not recursed, from three folders the person already has: ~/Music, ~/Videos and ~/Downloads.
Audio (mp3, flac, ogg, wav, m4a) plays well. Video is software decoded on the CM5, so high definition can be
choppy; the tab says so rather than pretending otherwise.

Everything above build() is pure, so it can be tested without a screen and without QtMultimedia. QtMultimedia is
imported lazily inside build(), exactly like the IGA browser guards Qt WebEngine, so importing this module and
using its helpers works on a machine where QtMultimedia is not installed (the test runners, for one).
"""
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
HINT = ("Up and down: choose a file.  A or Enter: play it.  Space: play or pause.  R: refresh the list.  "
        "Left and right: other tabs.")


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

    from PyQt6.QtCore import QSize, Qt, QUrl
    from PyQt6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QPushButton, QSlider, QSplitter,
                                 QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
    from . import style

    def tokens():
        return style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"]

    order = []                                                 # every file, top to bottom: the playlist
    state = {"path": None, "seeking": False, "repeat": "off"}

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
    side.setRootIsDecorated(False)
    side.setItemsExpandable(False)
    side.setIndentation(18)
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
    stack.addWidget(now_playing)                               # index 0: audio / nothing playing
    stack.addWidget(video)                                     # index 1: video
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
    controls.addSpacing(10)
    controls.addWidget(refresh_b)
    controls.addWidget(repeat_b)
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

    # Build the list: a non-selectable folder heading, then its files, or an honest 'nothing here' line.
    rows = {}                                                  # path -> its tree item

    def populate():
        """Scan the source folders and (re)fill the list. Called once at build and again on Refresh, so files
        added after the tab was built show up without a restart. Playback is left untouched."""
        groups = catalogue(source_folders())
        order[:] = flatten(groups)                             # the playlist, kept in step with the list
        rows.clear()
        side.clear()
        for label, _path, entries in groups:
            head = QTreeWidgetItem(side, [label.upper()])
            head.setFlags(Qt.ItemFlag.ItemIsEnabled)
            head.setSizeHint(0, QSize(0, 30))
            font = head.font(0)
            font.setBold(True)
            head.setFont(0, font)
            if not entries:
                empty = QTreeWidgetItem(head, ["(nothing here)"])
                empty.setFlags(Qt.ItemFlag.ItemIsEnabled & ~Qt.ItemFlag.ItemIsSelectable)
                continue
            for entry in entries:
                mark = "[V] " if entry["kind"] == "video" else "[A] "
                item = QTreeWidgetItem(head, [mark + entry["name"]])
                item.setSizeHint(0, QSize(0, 40))
                item.setData(0, Qt.ItemDataRole.UserRole, entry["path"])
                rows[entry["path"]] = item
        side.expandAll()
        if is_empty(groups) and state["path"] is None:
            now_playing.setText(EMPTY_NOTE)
        # Keep the highlight on whatever is playing, if it is still in the list.
        playing = rows.get(state["path"])
        if playing is not None:
            side.setCurrentItem(playing)

    populate()

    def entry_for(path):
        for e in order:
            if e["path"] == path:
                return e
        return None

    def set_error(message):
        now_playing.setText(message)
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
            stack.setCurrentIndex(1)
        else:
            stack.setCurrentIndex(0)
            now_playing.setText("Playing\n" + entry["name"])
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

    play_b.clicked.connect(toggle)
    prev_b.clicked.connect(lambda: jump(-1))
    next_b.clicked.connect(lambda: jump(1))
    refresh_b.clicked.connect(populate)
    repeat_b.clicked.connect(cycle_repeat)
    # Moving the highlight only chooses a file; playing waits for A, Enter, double-click, Space or the Play
    # button. This matches the tab's own hint, which the old currentItemChanged wiring contradicted.
    side.itemActivated.connect(lambda item, _col=0: chosen(item))
    side.itemDoubleClicked.connect(lambda item, _col=0: chosen(item))
    player.positionChanged.connect(on_position)
    player.durationChanged.connect(on_duration)
    player.playbackStateChanged.connect(on_state)
    player.mediaStatusChanged.connect(on_status)
    player.errorOccurred.connect(on_error)

    def stop():
        """Called as the app closes, or when it tidies up: stop playback so nothing keeps sounding."""
        try:
            player.stop()
        except Exception:
            pass

    def main_action():
        """The app's A / Enter: play what is picked in the list."""
        chosen(side.currentItem())

    def recolour():
        pass                                                   # the widgets follow the app's style sheet already

    box.stop = stop
    box.main_action = main_action
    box.refresh = populate
    box.recolour = recolour
    box.player, box.side = player, side
    return box
