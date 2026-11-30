# Media player

The Media tab is a small player for the video and audio files already on the uConsole. It lives in its own tab of
the [Ops App](Ops-App), in the app's pixel style, with a file list, play and pause, a seek bar, elapsed and total
time, next and previous, a repeat control and a volume slider.

It is optional and off by default. Until you install it, the app shows nothing of it: no tab and no setting.

## What it plays, and how well

The player uses Qt's own multimedia (QMediaPlayer with QAudioOutput, and QVideoWidget for video), which decodes
through ffmpeg. There is no second backend: it does not reach for mpv or VLC.

- **Audio** plays well: `mp3`, `flac`, `ogg`, `wav` and `m4a`.
- **Video** plays, but it is decoded in software on this board (the CM5 has no video decoder the player can use
  here), so high definition can be choppy. Smaller files are smoother. The tab says this plainly rather than
  pretending the hardware is faster than it is.

The tab is honest about this in a line at the top, so you know what to expect before you press play.

## Installing and removing

In the app: **Settings > Features**, add **Media**. From the command line, run the installer and pick the feature
called `media`. Either way the installer:

- installs the package `python3-pyqt6.qtmultimedia`;
- writes an empty switch file, `~/.local/share/aiov2_ctl/media/enabled`.

Restart the app to see the tab. Removing the feature takes away the switch file. Your media files are left exactly
where they are, and the package stays installed, as with every feature. If the package is missing, the tab says so
and points you back at Settings > Features rather than crashing.

## Where it looks for files

The tab lists files from three folders you already have, in this order:

- `~/Music`
- `~/Videos`
- `~/Downloads`

It lists only the files directly in those folders; it does not walk your whole home folder, which would be slow and
surprising. Each folder is a heading in the list, with its playable files underneath, marked `[A]` for audio or
`[V]` for video. A folder with nothing playable in it shows a quiet "(nothing here)" line, and if all three are
empty the tab says so and tells you where to put a file.

## Playing

- **Up and down** choose a file in the list; **A** or **Enter** plays it, and a **double-click** on a file plays
  it too.
- **Play / Pause** starts or holds the current file. **Space** does the same.
- The **seek bar** shows how far through you are, with the elapsed and total time beside it. Drag it to move.
- **|<** and **>|** step to the previous or next file in the list, wrapping round at the ends. When a file
  finishes, the player rolls on to the next one by itself.
- **Repeat** sets what happens at the end of a track, cycling through three: off plays to the end of the list and
  stops, all loops the whole list, and one replays the current file.
- **Vol** sets the volume for the app's audio.

Audio keeps playing when you move to another tab, so you can have music on while you do something else. Closing the
app stops playback.

## Battery

The player does nothing special to the battery: it plays while you play and stops when you stop, and it respects
the app's own battery guard like every other tab. Video decoded in software uses more power than audio, so on a low
battery, audio is the kinder choice.

## What it sends

Nothing. The player opens only the local files you pick. It fetches no artwork, looks nothing up, and sends no
usage reports.
