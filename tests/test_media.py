"""
The Media tab's pure helpers: format classification, file listing against a temp folder, time formatting and
stepping through a playlist. None of this needs a screen or QtMultimedia, so it runs on the test machines where
QtMultimedia is not installed. Importing the module must also work there.

    python3 -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_gui import media  # noqa: E402  (must import with no QtMultimedia present)
from tests._settle import restyle


class ClassifyTests(unittest.TestCase):
    def test_audio_video_and_neither(self):
        self.assertEqual(media.classify("song.mp3"), "audio")
        self.assertEqual(media.classify("tune.FLAC"), "audio")        # case does not matter
        self.assertEqual(media.classify("clip.mp4"), "video")
        self.assertEqual(media.classify("movie.MKV"), "video")
        self.assertIsNone(media.classify("notes.txt"))
        self.assertIsNone(media.classify("README"))                   # no extension
        self.assertIsNone(media.classify(""))

    def test_every_listed_extension_classifies(self):
        for ext in media.AUDIO_EXTS:
            self.assertEqual(media.classify("x." + ext), "audio", ext)
        for ext in media.VIDEO_EXTS:
            self.assertEqual(media.classify("x." + ext), "video", ext)

    def test_is_playable(self):
        self.assertTrue(media.is_playable("a.ogg"))
        self.assertFalse(media.is_playable("a.pdf"))


class ListingTests(unittest.TestCase):
    def test_scan_sorts_and_keeps_only_playable_files(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("b.mp3", "A.mp4", "notes.txt", "c.flac"):
                open(os.path.join(d, name), "w").close()
            os.mkdir(os.path.join(d, "sub.mp3"))                      # a directory, not a file: left out
            entries = media.scan_folder(d)
            self.assertEqual([e["name"] for e in entries], ["A.mp4", "b.mp3", "c.flac"])
            self.assertEqual(entries[0]["kind"], "video")
            self.assertEqual(entries[0]["path"], os.path.join(d, "A.mp4"))

    def test_missing_folder_is_empty_not_an_error(self):
        self.assertEqual(media.scan_folder("/no/such/folder/here"), [])

    def test_catalogue_keeps_a_place_for_every_folder(self):
        with tempfile.TemporaryDirectory() as home:
            os.mkdir(os.path.join(home, "Music"))
            open(os.path.join(home, "Music", "a.mp3"), "w").close()
            os.mkdir(os.path.join(home, "Videos"))                    # left empty
            # Downloads is missing entirely
            groups = media.catalogue(media.source_folders(home))
            labels = [label for label, _p, _e in groups]
            self.assertEqual(labels, ["Music", "Videos", "Downloads"])
            self.assertEqual(media.total_count(groups), 1)
            self.assertFalse(media.is_empty(groups))
            self.assertEqual([e["name"] for e in media.flatten(groups)], ["a.mp3"])

    def test_empty_when_nothing_playable_anywhere(self):
        with tempfile.TemporaryDirectory() as home:
            os.mkdir(os.path.join(home, "Music"))
            open(os.path.join(home, "Music", "readme.txt"), "w").close()
            groups = media.catalogue(media.source_folders(home))
            self.assertTrue(media.is_empty(groups))
            self.assertEqual(media.total_count(groups), 0)

    def test_index_of(self):
        entries = [{"path": "/a"}, {"path": "/b"}]
        self.assertEqual(media.index_of(entries, "/b"), 1)
        self.assertEqual(media.index_of(entries, "/z"), -1)


class TimeTests(unittest.TestCase):
    def test_minutes_and_seconds(self):
        self.assertEqual(media.format_time(0), "0:00")
        self.assertEqual(media.format_time(5000), "0:05")
        self.assertEqual(media.format_time(65_000), "1:05")
        self.assertEqual(media.format_time(600_000), "10:00")

    def test_hours(self):
        self.assertEqual(media.format_time(3_600_000), "1:00:00")
        self.assertEqual(media.format_time(3_661_000), "1:01:01")

    def test_unknown_or_negative_reads_as_zero(self):
        self.assertEqual(media.format_time(None), "0:00")
        self.assertEqual(media.format_time(-500), "0:00")
        self.assertEqual(media.format_time("bad"), "0:00")

    def test_readout(self):
        self.assertEqual(media.time_readout(5000, 65_000), "0:05 / 1:05")


class StepTests(unittest.TestCase):
    def test_wrapping(self):
        self.assertEqual(media.step(0, 3, 1), 1)
        self.assertEqual(media.step(2, 3, 1), 0)                      # off the end wraps to the start
        self.assertEqual(media.step(0, 3, -1), 2)                     # before the start wraps to the end

    def test_no_wrap_stops_at_the_ends(self):
        self.assertEqual(media.step(1, 3, 1, wrap=False), 2)
        self.assertIsNone(media.step(2, 3, 1, wrap=False))
        self.assertIsNone(media.step(0, 3, -1, wrap=False))

    def test_nothing_to_step_through(self):
        self.assertIsNone(media.step(0, 0, 1))


class RepeatTests(unittest.TestCase):
    def test_cycle_off_all_one(self):
        self.assertEqual(media.next_repeat("off"), "all")
        self.assertEqual(media.next_repeat("all"), "one")
        self.assertEqual(media.next_repeat("one"), "off")
        self.assertEqual(media.next_repeat("nonsense"), "off")     # unknown starts the cycle again

    def test_labels(self):
        self.assertEqual(media.repeat_label("off"), "Repeat: off")
        self.assertEqual(media.repeat_label("all"), "Repeat: all")
        self.assertEqual(media.repeat_label("one"), "Repeat: one")

    def test_after_track_off_stops_at_the_end(self):
        self.assertEqual(media.after_track(0, 3, "off"), 1)
        self.assertIsNone(media.after_track(2, 3, "off"))          # last file: stop, do not loop

    def test_after_track_all_wraps(self):
        self.assertEqual(media.after_track(2, 3, "all"), 0)

    def test_after_track_one_replays_the_same(self):
        self.assertEqual(media.after_track(1, 3, "one"), 1)

    def test_after_track_nothing_to_play(self):
        self.assertIsNone(media.after_track(0, 0, "all"))


class VolumeTests(unittest.TestCase):
    def test_clamp_pins_and_falls_back(self):
        self.assertEqual(media.clamp_volume(50), 50)
        self.assertEqual(media.clamp_volume("80"), 80)
        self.assertEqual(media.clamp_volume(140), 100)
        self.assertEqual(media.clamp_volume(-5), 0)
        self.assertEqual(media.clamp_volume("bad"), 70)
        self.assertEqual(media.clamp_volume(None), 70)

    def test_save_then_load_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            media.save_volume(42, folder)
            self.assertEqual(media.load_volume(folder), 42)

    def test_save_clamps_before_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            media.save_volume(250, folder)
            self.assertEqual(media.load_volume(folder), 100)

    def test_load_default_when_nothing_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(media.load_volume(folder), 70)
            self.assertEqual(media.load_volume(folder, default=30), 30)

    def test_save_is_quiet_when_folder_is_missing(self):
        media.save_volume(55, "/no/such/folder/here")             # no error, nothing written
        self.assertEqual(media.load_volume("/no/such/folder/here"), 70)


class MiniPlayerTests(unittest.TestCase):
    """The bottom-bar mini-player and picture-in-picture helpers (issue #370). All pure: they work off a
    now_playing_state() snapshot, so no screen and no QtMultimedia are needed."""

    def test_summary_prefers_title_and_artist(self):
        snap = {"path": "/m/t.mp3", "kind": "audio", "tags": {"title": "Hey", "artist": "Band"}}
        self.assertEqual(media.now_playing_summary(snap), "Hey - Band")

    def test_summary_falls_back_to_album_artist_then_title_only(self):
        self.assertEqual(media.now_playing_summary(
            {"path": "/m/t.mp3", "kind": "audio", "tags": {"title": "Hey", "albumartist": "V/A"}}), "Hey - V/A")
        self.assertEqual(media.now_playing_summary(
            {"path": "/m/t.mp3", "kind": "audio", "tags": {"title": "Hey"}}), "Hey")

    def test_summary_uses_file_name_without_extension_when_untagged(self):
        self.assertEqual(media.now_playing_summary(
            {"path": "/m/My Song.mp3", "kind": "audio", "tags": {}}), "My Song")
        self.assertEqual(media.now_playing_summary(
            {"path": "/v/clip.mp4", "kind": "video", "tags": None}), "clip")

    def test_summary_of_nothing_is_empty(self):
        self.assertEqual(media.now_playing_summary(None), "")

    def test_mini_player_shows_for_audio_only_when_away_from_the_tab(self):
        audio = {"path": "/m/t.mp3", "kind": "audio"}
        self.assertTrue(media.mini_player_visible(audio, on_media_tab=False))
        self.assertFalse(media.mini_player_visible(audio, on_media_tab=True))     # the full player is right there

    def test_mini_player_hidden_for_video_and_for_nothing(self):
        self.assertFalse(media.mini_player_visible({"kind": "video"}, on_media_tab=False))  # video gets PiP instead
        self.assertFalse(media.mini_player_visible(None, on_media_tab=False))               # nothing loaded

    def test_pip_offered_for_video_only_when_away_from_the_tab(self):
        video = {"path": "/v/clip.mp4", "kind": "video"}
        self.assertTrue(media.pip_available(video, on_media_tab=False))
        self.assertFalse(media.pip_available(video, on_media_tab=True))
        self.assertFalse(media.pip_available({"kind": "audio"}, on_media_tab=False))
        self.assertFalse(media.pip_available(None, on_media_tab=False))


class SwitchTests(unittest.TestCase):
    def test_enabled_follows_the_switch_file(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(media.enabled(folder))
            self.assertFalse(media.wanted(folder))
            open(os.path.join(folder, "enabled"), "w").close()
            self.assertTrue(media.enabled(folder))
            self.assertTrue(media.wanted(folder))

    def test_disable_removes_the_switch_and_is_fine_if_already_gone(self):
        with tempfile.TemporaryDirectory() as folder:
            open(os.path.join(folder, "enabled"), "w").close()
            media.disable(folder)
            self.assertFalse(media.enabled(folder))
            media.disable(folder)                                     # already off: no error

    def test_user_folder_is_under_the_app_share(self):
        self.assertTrue(media.user_folder("/home/x").endswith("/.local/share/aiov2_ctl/media"))


class CassetteTests(unittest.TestCase):
    def test_cassette_preference_and_cycle(self):
        from ops_gui import visualisers

        with tempfile.TemporaryDirectory() as folder:
            for key in visualisers.keys() + (media.CASSETTE_KEY,):
                media.save_visualiser(key, folder)
                self.assertEqual(media.load_visualiser(folder), key)
            self.assertEqual(media.next_visualiser(visualisers.keys()[-1]), media.CASSETTE_KEY)
            self.assertEqual(media.next_visualiser(media.CASSETTE_KEY), visualisers.NONE_KEY)

    def check_iq_transport(self, panel, home):
        from unittest.mock import patch
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QDialog, QPushButton, QTreeWidget
        from ops_agent import recorder
        from ops_agent.files_store import FilesStore
        with recorder.IQWriter(99e6, 8192, folder=home, min_free_bytes=0) as writer:
            writer.write(bytes(8192))
        with patch.object(media, "_sdr_recordings", return_value=recorder.list_recordings(home)), \
             patch.object(FilesStore, "root_of", return_value=(home, "", False)), \
             patch.object(QDialog, "exec", return_value=0) as opened:
            next(b for b in panel.findChildren(QPushButton) if b.text() == "Refresh").click()
            tree = panel.findChild(QTreeWidget)
            rows = tree.findItems("[I/Q]", Qt.MatchFlag.MatchRecursive | Qt.MatchFlag.MatchContains)
            tree.setCurrentItem(rows[0])
            panel.toggle()
            opened.assert_called_once()
            self.assertEqual(panel.now_playing_state()["status"], "Stopped")

    def test_cassette_panel_and_transport_offscreen(self):
        from unittest.mock import patch
        try:
            from PyQt6.QtCore import QObject, pyqtSignal
            from PyQt6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget
            from ops_gui import ace_controls, style
        except ImportError:
            self.skipTest("PyQt6 widgets unavailable")
        from types import SimpleNamespace

        class Player(QObject):
            positionChanged = pyqtSignal(int)
            durationChanged = pyqtSignal(int)
            playbackStateChanged = pyqtSignal(int)
            mediaStatusChanged = pyqtSignal(int)
            errorOccurred = pyqtSignal(int)
            PlaybackState = SimpleNamespace(PlayingState=1)
            MediaStatus = SimpleNamespace(EndOfMedia=1)
            Error = SimpleNamespace(NoError=0)

            def __init__(self, parent):
                super().__init__(parent)
                self.status = 0
                self.ms = 0

            def setAudioOutput(self, output):
                pass

            def setVideoOutput(self, output):
                pass

            def setSource(self, url):
                self.source = url
                self.stop()

            def playbackState(self):
                return self.status

            def position(self):
                return self.ms

            def duration(self):
                return 60000

            def error(self):
                return 0

            def setPosition(self, ms):
                self.ms = ms
                self.positionChanged.emit(ms)

            def play(self):
                self.status = 1
                self.playbackStateChanged.emit(1)

            def pause(self):
                self.status = 2
                self.playbackStateChanged.emit(2)

            def stop(self):
                self.status = 0
                self.setPosition(0)
                self.playbackStateChanged.emit(0)

        class Audio(QObject):
            def setVolume(self, value):
                pass

        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            app = QApplication.instance() or QApplication([])
        previous_depth, previous_skin = style.DEPTH_CONTROLS, style.SPECTRAL
        previous_sheet = app.styleSheet()
        try:
            with tempfile.TemporaryDirectory() as home:
                os.mkdir(os.path.join(home, "Music"))
                open(os.path.join(home, "Music", "Track.mp3"), "wb").close()
                open(os.path.join(home, "Music", "Second.mp3"), "wb").close()
                os.mkdir(os.path.join(home, "Videos"))
                open(os.path.join(home, "Videos", "Film.mp4"), "wb").close()
                folder = media.user_folder(home)
                os.makedirs(folder)
                media.save_visualiser(media.CASSETTE_KEY, folder)
                with patch.dict(os.environ, {"HOME": home}), \
                     patch.object(media, "_load_qt", return_value=(Player, Audio, QWidget)), \
                     patch.object(media, "_sdr_recordings", return_value=[]):
                    for skin in (None, "orbiter"):
                        for depth in (False, True):
                            with self.subTest(skin=skin, depth=depth):
                                style.set_spectral(skin)
                                style.set_depth_controls(depth)
                                restyle(app, sheet=style.stylesheet("dark"))
                                win = QWidget()
                                win.theme = "dark"
                                panel = media.build(win)
                                QVBoxLayout(win).addWidget(panel)
                                win.resize(1000, 650)
                                win.show()
                                panel.toggle()
                                app.processEvents()
                                vis = next(w for w in panel.findChildren(QWidget) if type(w).__name__ == "Visualiser")
                                self.assertEqual(vis.mode, media.CASSETTE_KEY)
                                self.assertTrue(vis.timer.isActive(), (panel.now_playing_state(), vis.active, vis.isVisible(), win.isMinimized()))
                                before = vis.grab().toImage()
                                panel.player.setPosition(1234)
                                app.processEvents()
                                self.assertNotEqual(before, vis.grab().toImage())
                                stop = next(b for b in panel.findChildren(QPushButton) if b.text() == "Stop")
                                self.assertTrue(stop.isVisible())
                                with patch.object(ace_controls, "paint_cassette", wraps=ace_controls.paint_cassette) as paint:
                                    stop.parentWidget().grab()
                                    self.assertTrue(paint.called)
                                    self.assertEqual(len(paint.call_args.args[2]), 4)
                                stop.click()
                                self.assertFalse(vis.timer.isActive())
                                self.assertEqual(panel.player.position(), 0)
                                panel.toggle()
                                panel.toggle()
                                self.assertFalse(vis.timer.isActive())
                                panel.play_next()
                                self.assertTrue(vis.timer.isActive(), (panel.now_playing_state(), vis.active, vis.isVisible(), win.isMinimized()))
                                self.assertTrue(panel.fullscreen_start())
                                app.processEvents()
                                self.assertTrue(panel.fullscreen_view.stop_button.isVisible())
                                panel.fullscreen_view.stop_button.click()
                                self.assertFalse(vis.timer.isActive())
                                panel.fullscreen_stop()
                                app.processEvents()
                                picker = next(b for b in panel.findChildren(QPushButton) if b.text() == "Vis: Cassette")
                                picker.click()
                                self.assertEqual(vis.mode, "none")
                                self.assertFalse(stop.isVisible())
                                # Return to Cassette and move onto video: the normal video transport remains.
                                for _ in range(6):
                                    picker.click()
                                self.assertEqual(vis.mode, media.CASSETTE_KEY)
                                panel.play_next()
                                self.assertFalse(stop.isVisible())
                                self.assertFalse(vis.timer.isActive())
                                self.assertEqual(panel.now_playing_state()["kind"], "video")
                                self.assertTrue(panel.pip_start())
                                self.assertTrue(panel.pip_active())
                                self.assertTrue(panel.now_playing_state()["playing"])
                                panel.play_next()
                                self.assertFalse(panel.pip_active())
                                self.assertEqual(panel.now_playing_state()["kind"], "audio")
                                panel.stop_playback()
                                self.assertEqual(panel.now_playing_state()["status"], "Stopped")
                                media.save_visualiser(media.CASSETTE_KEY, folder)
                                self.check_iq_transport(panel, home)
                                panel.stop()
                                win.close()
                                win.deleteLater()
                                app.processEvents()
        finally:
            style.set_spectral(previous_skin)
            style.set_depth_controls(previous_depth)
            restyle(app, sheet=previous_sheet)


if __name__ == "__main__":
    unittest.main()
