# Media player

The Media tab is a small player for the video and audio files already on the uConsole. It lives in its own tab of
the [Ops App](Ops-App), in the app's pixel style, with a file list, play and pause, a seek bar, elapsed and total
time, next and previous, a repeat control and a volume slider.

Media is recommended and selected on a fresh standard install. If you left it out, add it under **Settings > Features**.

## What it plays, and how well

The player uses Qt's own multimedia (QMediaPlayer with QAudioOutput, and QVideoWidget for video), which decodes
through ffmpeg. Where Qt's part does not fit your system, it plays through GStreamer instead. It does not use mpv or VLC.

- **Audio** plays well: `mp3`, `flac`, `ogg`, `wav` and `m4a`.
- **Video** (`mp4`, `mkv`, `webm` and `avi`) plays, but it is decoded in software on this board (the CM5 has no video decoder the player can use
  here), so high definition can be choppy. Smaller files are smoother. The tab says this plainly rather than
  pretending the hardware is faster than it is.

The tab is honest about this in a line at the top, so you know what to expect before you press play.

## Installing and removing

In the app: **Settings > Features**, add **Media**. From the command line, run the installer and pick the feature
called `media`. Either way the installer:

- installs the package `python3-pyqt6.qtmultimedia`, with `python3-mutagen` for track details and `python3-numpy` for the
  visualiser where your system has them;
- or, where that package does not fit your system, uses GStreamer: `python3-gi`, `gir1.2-gstreamer-1.0` and the `gstreamer1.0` base, good and libav plugins. This is for systems that are behind their own package sources, as Kali images often are. The tab looks and works the same;
- writes an empty switch file, `~/.local/share/aiov2_ctl/media/enabled`.

Restart the app to see the tab. Removing the feature takes away the switch file. Your media files are left exactly
where they are, and the package stays installed, as with every feature. If the package is missing, the tab says so
and points you back at Settings > Features rather than crashing.

## Where it looks for files

The tab lists files from three folders you already have, in this order:

- `~/Music`
- `~/Videos`
- `~/Downloads`

Music is grouped by artist, album and track. Expand a heading to browse or type in the search field to narrow the list while the current track keeps playing. Videos and Downloads list playable files directly in each folder. **Refresh** reads the folders again. Embedded album art takes priority; if there is none, the player looks for a cover in the track’s folder, such as `cover.jpg` or `folder.png`.

[![Browsing the local music library](img/app/media-library.webp)](img/app/media-library.webp)

## Playing

- **Up and down** choose a file in the list; **A** or **Enter** plays it, and a **double-click** on a file plays
  it too.
- **Play / Pause** starts or holds the current file. **Space** does the same.
- The **seek bar** shows how far through you are, with the elapsed and total time beside it. Drag it to move.
- **|<** and **>|** step to the previous or next file in the list, wrapping round at the ends. When a file
  finishes, the player rolls on to the next one by itself.
- **Repeat** sets what happens at the end of a track, cycling through three: off plays to the end of the list and
  stops, all loops the whole list, and one replays the current file.
- The **volume** slider sets the uConsole's own volume, the same one the keyboard's volume keys change, in steps of five
  up to 100%. The speaker key beside it mutes. With the slider highlighted, **Left** and **Right** change it, as do **-**
  and **=**, and **M** mutes.

Audio keeps playing when you move to another tab, so you can have music on while you do something else. Closing the
app stops playback.

## Cassette visualiser

**Vis** steps through the pictures shown with audio: Scope, Bars, Plasma, Starfield, Tunnel, Cassette and None.

We added Cassette to the audio visualiser choices. Press **Vis** until it reads **Vis: Cassette**. The tape face uses the track's metadata and reels that turn with the actual media clock, so pause and seek follow playback. The transport keys take on the cassette style and include a Stop key. The same treatment is available in fullscreen audio playback.

<!-- image: media-cassette.png - the Cassette visualiser and transport keys -->

## Fullscreen and background playback

Double-click the visualiser or video picture to enter fullscreen and double-click the picture again to return. **Fullscreen media**, Esc and B are also available. A compact transport strip along the bottom provides previous, play/pause, next, position and volume. Available album art appears with the audio visualiser. During playback the controls hide after inactivity. Move the trackball to show them again. Pausing keeps them visible. With video selected the same button opens the picture fullscreen. The D-pad left and right seek, and up and down change the volume. **Space** plays or pauses, **N** and **P** step to the next or previous file, and **V** changes the visualiser. **Esc**, **F** or **B** returns to the previous window while playback continues.

[![Opening fullscreen, letting the controls hide and revealing them again](img/clips/media-fullscreen.webp)](img/clips/media-fullscreen.webp)

### Now playing

Look for the small **Now playing** tab on the left edge of the Ops window. Rest the pointer on it, or
press it, and it opens into a mini player. It closes again after five seconds with nothing moving.
You can also press **Left** from the first tab in the top row, then **Enter**, **Space** or the
controller's **A** button. Press **Escape** or **B** to close it.

The mini player shows the title, which rolls along when it is too long, the artwork, the time and how
far through the track is. Its keys are Previous, Play or Pause, Stop and Next, with the uConsole's
volume and a mute key under them. The FM radio shows its station and frequency, and the SDR shows the
frequency it is playing. When more than one is available, choose **Source** to switch which one you
control. The key at the top right opens the tab the sound comes from.

The bars move while something plays. They indicate playback rather than sound level. Turn on
**Reduce motion** to keep the bars and the title still.

To move it, hold the tab or the player's title bar and drag it to any edge of the window. Without a
pointer, press the key with four arrows, move it with the arrow keys and press **Enter**. It always
settles clear of the glowing port marks, the tabs and the status bar, and it stays there next time.

Right-click the tab to control the selected player without opening it. Depending on the
source and playback state, you can play, pause, stop or choose **Next item** or **Next station**.
The menu also lets you open or close the player and switch source.

Audio continues across tabs. When you leave Media, video moves into picture-in-picture and returns
to the main player when you reopen Media. Minimising the window suspends cosmetic animation while
audio continues.

In fullscreen the mini player is hidden. Right-click the picture or visualiser for **Play** or **Pause**
and **Exit fullscreen**. Leaving fullscreen keeps playback going.

## Battery

The player does nothing special to the battery: it plays while you play and stops when you stop, and it respects
the app's own battery guard like every other tab. Video decoded in software uses more power than audio, so on a low
battery, audio is the kinder choice.

## What it sends

Artwork lookup is off by default. To enable it, turn on **Settings > General > Media > Automatically look up missing album artwork**. During playback AIO prefers embedded art, a folder cover and previously cached artwork, in that order. For a missing cover, it sends the tagged artist and album name to MusicBrainz and tries the Cover Art Archive for an exact release match. Missing tags or an unavailable cover leave the placeholder visible. Audio files and filenames stay on your device. You can switch lookup off again and keep using downloaded covers offline.

## SDR recordings

The SDR recordings list uses the shared Files catalogue. Audio recordings can be played, and an I/Q recording plays back as a spectrum with no receiver. **Trim recording**, **Auto trim** and **Delete recording** tidy them up. **Decode with rtl_433** names the sensors in an I/Q recording. The same key reads **Read EPIRB** on a beacon recording, or **Set up sensors** when the tools are missing. **Recover I/Q** finishes a recording that was interrupted. See [Saved Items](Saved-Items).

### Offline transcription

Select a finished audio WAV under **SDR RECORDINGS** and choose **Transcribe offline**. Search the timestamped lines by typing in the search box. Press Escape to return to Media. The **Search transcript** button reopens saved text without running speech recognition again. **Check saved text** means the text is empty, older than the WAV or cannot be verified. Both actions only read existing text. If it disappears, choose **Transcribe offline** separately to create a new transcript.

If Media is enabled but QtMultimedia cannot load, choose a saved WAV in the recording picker instead. **Refresh recordings** updates the list. Search still works without the player, a speech model or whisper.cpp.

Creating new text needs whisper.cpp and a model. If they are missing, choose **Set up offline speech**. It asks first, then downloads whisper.cpp from GitHub and the Tiny English model from Hugging Face, about 81 MiB, checks both, builds the program and tries a sample. The build needs 1 GiB free and can take several minutes. If build tools are missing, it shows the packages and asks before installing them. It all goes in `~/.local/share/aiov2_ctl/speech`. From a checkout, `python3 -m ops_agent.transcribe --install` does the same.

You can also use your own `whisper-cli` executable on PATH and a model such as `ggml-tiny.en.bin` or `ggml-base.en.bin` in `~/.local/share/whisper`. Set `AIO_WHISPER_MODEL` to use another local model file. The app uses English by default. It downloads nothing unless you ask for the setup, never uploads audio and does not transcribe raw I/Q recordings.

From a checkout, run `python3 -m ops_agent.transcribe recording.wav` or search saved recordings with `python3 -m ops_agent.transcribe --search "weather" --dir /path/to/recordings`. The command prints usable matches even if it skips invalid timestamps or cannot read some saved text. It reports an incomplete search on standard error and exits with status 1. A WAV with no transcript is skipped normally. The transcript sits beside the recording as `recording.txt`. Keep or remove it separately when deleting the audio. Review existing text before using `--force` to replace it. Speech recognition can mishear words, so check important details against the recording.

#### Compare tiny and base on the kit

Use one finished English voice recording and a matching pair of local whisper.cpp
models. The benchmark runs only when requested. It does not download anything,
read or replace the recording's transcript, or print the words it recognises.

```sh
python3 -m ops_agent.transcribe --benchmark recording.wav --models ~/.local/share/whisper
```

The folder must contain `ggml-tiny.en.bin` and `ggml-base.en.bin`, or both
multilingual files `ggml-tiny.bin` and `ggml-base.bin`. Without `--models`, the
usual model folders are searched for an English pair first. The single-model
`AIO_WHISPER_MODEL` override applies to normal transcription only.

The benchmark converts the recording once, then runs tiny and base in turn on the same temporary
16 kHz mono audio using four threads. Each time includes loading the model and
checking the result. It excludes audio conversion. A speed above 1x means the
run took less time than the recording lasts. For a CM4 comparison, repeat with
the same recording, power settings and other apps idle. A single run can vary
with temperature and file caching.
