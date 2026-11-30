"""Fullscreen playback shares its existing player and keeps idle controls and browsing predictable."""
import ast
import io
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from ops_gui import media, visualisers

ROOT = Path(__file__).resolve().parents[1]


def production(name, path="ops_gui/media.py", owner=None, **namespace):
    tree = ast.parse((ROOT / path).read_text())
    if owner:
        tree = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == owner)
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / path), "exec"), namespace)
    return namespace[name]


class FullscreenPolicyTests(unittest.TestCase):
    def test_playing_controls_hide_after_idle_but_not_during_a_drag(self):
        self.assertTrue(media.fullscreen_controls_visible(0, True))
        self.assertFalse(media.fullscreen_controls_visible(media.FULLSCREEN_IDLE_SECONDS, True))
        self.assertTrue(media.fullscreen_controls_visible(60, True, dragging=True))

    def test_paused_controls_stay_available(self):
        self.assertTrue(media.fullscreen_controls_visible(60, False))

    def test_idle_saver_cannot_cover_fullscreen_media(self):
        win = SimpleNamespace(media_page=lambda: SimpleNamespace(fullscreen_active=lambda: True))
        production("idle_tick", path="ops_gui/app.py", owner="Window")(win)

    def test_window_routes_fullscreen_keys_to_media_before_normal_navigation(self):
        handled = mock.Mock(return_value=True)
        page = SimpleNamespace(fullscreen_active=lambda: True, fullscreen_event=handled)
        win = SimpleNamespace(media_page=lambda: page)
        obj, event = object(), SimpleNamespace(type=lambda: "key")
        self.assertTrue(production("eventFilter", path="ops_gui/app.py", owner="Window")(win, obj, event))
        handled.assert_called_once_with(obj, event)

    def test_leaving_fullscreen_restores_focus_without_stopping_playback(self):
        focus = SimpleNamespace(isVisible=lambda: True, setFocus=mock.Mock())
        full = SimpleNamespace(active=True, timer=mock.Mock(), dock=mock.Mock(), hide=mock.Mock(),
                               unsetCursor=mock.Mock(), previous_focus=focus, restore_window_mode=mock.Mock())
        player = mock.Mock()
        state = {"seeking": True}
        win = SimpleNamespace(last_input=0)
        production("leave", owner="Fullscreen", state=state, win=win, time=time,
                   Qt=SimpleNamespace(FocusReason=SimpleNamespace(OtherFocusReason="return")),
                   side=mock.Mock(), music_view=SimpleNamespace(vis=mock.Mock()), player=player)(full)
        self.assertFalse(full.active)
        self.assertFalse(state["seeking"])
        full.timer.stop.assert_called_once()
        full.dock.assert_called_once()
        full.restore_window_mode.assert_called_once()
        focus.setFocus.assert_called_once_with("return")
        player.stop.assert_not_called()

    def test_desktop_window_enters_true_fullscreen_and_restores_its_saved_state(self):
        win = SimpleNamespace(isFullScreen=lambda: False, windowState=lambda: "maximised",
                              saveGeometry=lambda: b"saved geometry", showFullScreen=mock.Mock(),
                              restoreGeometry=mock.Mock(), setWindowState=mock.Mock())
        full = SimpleNamespace(window_return=None)
        production("enter_window_mode", owner="Fullscreen", win=win)(full)
        win.showFullScreen.assert_called_once()
        self.assertEqual(full.window_return, ("maximised", b"saved geometry"))
        production("restore_window_mode", owner="Fullscreen", win=win)(full)
        win.restoreGeometry.assert_called_once_with(b"saved geometry")
        win.setWindowState.assert_called_once_with("maximised")
        self.assertIsNone(full.window_return)

    def test_already_fullscreen_device_does_not_change_its_window_state(self):
        win = SimpleNamespace(isFullScreen=lambda: True, windowState=mock.Mock(),
                              saveGeometry=mock.Mock(), showFullScreen=mock.Mock(),
                              restoreGeometry=mock.Mock(), setWindowState=mock.Mock())
        full = SimpleNamespace(window_return=None)
        production("enter_window_mode", owner="Fullscreen", win=win)(full)
        production("restore_window_mode", owner="Fullscreen", win=win)(full)
        win.showFullScreen.assert_not_called()
        win.saveGeometry.assert_not_called()
        win.restoreGeometry.assert_not_called()
        win.setWindowState.assert_not_called()

    def test_minimisation_stops_visualiser_animation(self):
        vis = SimpleNamespace(active=True, mode="bars", isVisible=lambda: True,
                              timer=mock.Mock(), update=mock.Mock())
        production("_maybe_run", owner="Visualiser", visualisers=visualisers,
                   win=SimpleNamespace(isMinimized=lambda: True))(vis)
        vis.timer.stop.assert_called_once()
        vis.timer.start.assert_not_called()


class ArtworkTests(unittest.TestCase):
    def test_folder_cover_is_case_insensitive_and_read_beside_the_track(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "Cover.PNG").write_bytes(b"cover")
            self.assertEqual(media.folder_art(os.path.join(root, "01 song.wav")), b"cover")

    def test_missing_art_and_unreadable_folders_are_honest_empty_results(self):
        self.assertIsNone(media.folder_art("/missing/track.wav", listdir=mock.Mock(side_effect=OSError())))
        self.assertIsNone(media.folder_art("track.wav"))

    def test_oversized_cover_is_skipped_and_reads_are_bounded(self):
        reads = []
        class Cover(io.BytesIO):
            def read(self, size=-1):
                reads.append(size)
                return super().read(size)
        def opener(path, mode):
            return Cover(b"too large" if path.endswith("cover.jpg") else b"ok")
        with mock.patch.object(media, "ARTWORK_LIMIT", 4):
            result = media.folder_art("/album/track.wav", opener=opener,
                                      listdir=lambda folder: ["cover.jpg", "folder.png"])
        self.assertEqual(result, b"ok")
        self.assertEqual(reads, [5, 5])

    def test_embedded_art_wins_without_reading_a_folder_cover(self):
        folder = mock.Mock(side_effect=AssertionError("embedded art already exists"))
        read = production("tags_for", tag_cache={}, artwork_cache={}, rows={}, os=os,
                          music=SimpleNamespace(read_tags=lambda path, want_art: {"art": b"embedded"}),
                          folder_art=folder)
        self.assertEqual(read("/album/track.wav")["art"], b"embedded")

    def test_folder_art_is_shared_across_tracks_in_the_same_album(self):
        folder = mock.Mock(return_value=b"shared cover")
        read = production("tags_for", tag_cache={}, artwork_cache={}, rows={}, os=os,
                          music=SimpleNamespace(read_tags=lambda path, want_art: {"art": None}),
                          folder_art=folder)
        self.assertIs(read("/album/one.wav")["art"], read("/album/two.wav")["art"])
        folder.assert_called_once()


class BrowsingTests(unittest.TestCase):
    def test_loose_artist_and_album_headings_keep_distinct_refresh_identity(self):
        class Folder:
            def __init__(self, parent=None):
                self.up = parent
            def data(self, col, role):
                return "/Music"
            def parent(self):
                return self.up
        root = Folder()
        artist = Folder(root)
        album = Folder(artist)
        identify = production("folder_identity", Qt=SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole=1)))
        keys = [identify(item) for item in (root, artist, album)]
        self.assertEqual(len(set(keys)), 3)
        self.assertIsNone(identify(None))

    def test_empty_search_does_not_play_a_hidden_first_file(self):
        play = mock.Mock()
        production("toggle", state={"path": None}, selected_path=lambda: None,
                   order=[{"path": "/hidden.wav"}], search=SimpleNamespace(text=lambda: "no matches"),
                   play_path=play)()
        play.assert_not_called()

    def test_file_labels_drop_only_the_extension(self):
        self.assertEqual(media.browse_label("01 The track.FLAC"), "01 The track")
        self.assertEqual(media.browse_label("name.with.dots.mp3"), "name.with.dots")

    def test_playing_an_album_uses_its_first_visible_track(self):
        class Item:
            def __init__(self, path=None, children=(), hidden=False):
                self.path, self.children, self.hidden = path, children, hidden
            def isHidden(self):
                return self.hidden
            def data(self, col, role):
                return self.path
            def childCount(self):
                return len(self.children)
            def child(self, index):
                return self.children[index]
        album = Item(children=(Item("/album/hidden.wav", hidden=True), Item("/album/two.wav")))
        chosen = production("selected_path", side=SimpleNamespace(currentItem=lambda: album),
                            Qt=SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole=1)))
        self.assertEqual(chosen(), "/album/two.wav")


if __name__ == "__main__":
    unittest.main()
