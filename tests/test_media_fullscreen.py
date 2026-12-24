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

    def test_double_click_toggles_only_the_playback_surface(self):
        native, video, vis, controls = object(), object(), object(), object()
        win = SimpleNamespace(trackball_left_click=True)
        full = SimpleNamespace(active=False, open=mock.Mock(), leave=mock.Mock())
        event = SimpleNamespace(type=lambda: "double", button=lambda: "middle", accept=mock.Mock())
        event_filter = production("eventFilter", owner="Fullscreen", video=video, win=win,
                                  video_windows={native}, music_view=SimpleNamespace(vis=vis),
                                  Qt=SimpleNamespace(MouseButton=SimpleNamespace(LeftButton="left", MiddleButton="middle")),
                                  QEvent=SimpleNamespace(Type=SimpleNamespace(MouseButtonDblClick="double")))
        self.assertTrue(event_filter(full, native, event))
        full.open.assert_called_once()
        full.active = True
        event.button = lambda: "left"
        self.assertTrue(event_filter(full, vis, event))
        full.leave.assert_called_once()
        self.assertFalse(event_filter(full, controls, event))
        win.trackball_left_click = False
        event.button = lambda: "middle"
        self.assertFalse(event_filter(full, video, event))

    def test_right_click_opens_once_on_release_and_popup_owns_escape(self):
        app = mock.Mock()
        app.activePopupWidget.return_value = app.activeModalWidget.return_value = None
        events = mock.Mock()
        qt = mock.Mock()
        route = production("input_event", owner="Fullscreen", QEvent=events, Qt=qt, QApplication=app)
        full = mock.Mock(menu_pressed=False)
        event = mock.Mock()
        event.button.return_value = qt.MouseButton.RightButton
        event.type.return_value = events.Type.MouseButtonPress
        self.assertTrue(route(full, None, event))
        full.playback_menu.assert_not_called()
        event.type.return_value = events.Type.MouseButtonRelease
        self.assertTrue(route(full, None, event))
        self.assertTrue(route(full, None, event))
        full.playback_menu.assert_called_once_with(event.globalPosition().toPoint())
        app.activePopupWidget.return_value = object()
        event.type.return_value = events.Type.KeyPress
        event.key.return_value = qt.Key.Key_Escape
        self.assertFalse(route(full, None, event))
        full.action.assert_not_called()
        full.leave.assert_not_called()

    def test_menu_dismissal_and_explicit_playback_choices(self):
        for playing, choice in [(True, None), (True, "Pause"), (False, "Play"), (True, "Exit fullscreen")]:
            with self.subTest(playing=playing, choice=choice):
                menu, player, full = mock.Mock(), mock.Mock(), mock.Mock(active=True)
                actions = {"Pause" if playing else "Play": object(), "Exit fullscreen": object()}
                menu.addAction.side_effect = actions.__getitem__
                menu.exec.return_value = actions.get(choice)
                player.playbackState.return_value = playing
                media_type = SimpleNamespace(PlaybackState=SimpleNamespace(PlayingState=True))
                show = production("playback_menu", owner="Fullscreen", QMenu=lambda _: menu,
                                  QMediaPlayer=media_type, player=player)
                show(full, "cursor")
                menu.exec.assert_called_once_with("cursor")
                menu.deleteLater.assert_called_once()
                self.assertEqual(player.pause.call_count, int(choice == "Pause"))
                self.assertEqual(player.play.call_count, int(choice == "Play"))
                self.assertEqual(full.leave.call_count, int(choice == "Exit fullscreen"))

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
        timer = mock.Mock()
        state = {"seeking": True}
        win = SimpleNamespace(last_input=0)
        production("leave", owner="Fullscreen", state=state, win=win, time=time,
                   Qt=SimpleNamespace(FocusReason=SimpleNamespace(OtherFocusReason="return")),
                   QTimer=timer, side=mock.Mock(), music_view=SimpleNamespace(vis=mock.Mock()), player=player)(full)
        self.assertFalse(full.active)
        self.assertFalse(state["seeking"])
        full.timer.stop.assert_called_once()
        full.dock.assert_called_once()
        full.restore_window_mode.assert_called_once()
        focus.setFocus.assert_called_once_with("return")
        player.stop.assert_not_called()
        timer.singleShot.assert_called_once()
        callback = timer.singleShot.call_args.args[1]
        focus.setFocus.reset_mock()
        callback()
        focus.setFocus.assert_called_once_with("return")
        focus.setFocus.reset_mock()
        full.active = True
        callback()
        focus.setFocus.assert_not_called()

    def test_the_late_focus_is_let_go_when_the_window_is_deleted_first(self):
        from PyQt6 import sip
        from PyQt6.QtWidgets import QWidget
        focus = SimpleNamespace(isVisible=lambda: True, setFocus=mock.Mock())
        full = SimpleNamespace(active=True, timer=mock.Mock(), dock=mock.Mock(), hide=mock.Mock(),
                               unsetCursor=mock.Mock(), previous_focus=focus, restore_window_mode=mock.Mock())
        win, timer = QWidget(), mock.Mock()
        win.last_input = 0
        production("leave", owner="Fullscreen", state={"seeking": True}, win=win, time=time,
                   Qt=SimpleNamespace(FocusReason=SimpleNamespace(OtherFocusReason="return")),
                   QTimer=timer, side=mock.Mock(), music_view=SimpleNamespace(vis=mock.Mock()))(full)
        focus.setFocus.reset_mock()
        sip.delete(win)
        timer.singleShot.call_args.args[1]()
        focus.setFocus.assert_not_called()

    def test_open_keeps_meaningful_control_focus_and_falls_back_from_native_video(self):
        library = object()
        native_child = SimpleNamespace(focusPolicy=lambda: 11)
        video = SimpleNamespace(focusPolicy=lambda: 11, isAncestorOf=lambda widget: widget is native_child)
        control = SimpleNamespace(focusPolicy=lambda: 11)
        container = SimpleNamespace(focusPolicy=lambda: 0)
        for focus, expected in ((control, control), (video, library), (native_child, library),
                                (container, library), (None, library)):
            full = mock.Mock(active=False)
            opened = production("open", owner="Fullscreen", state={"path": "/film.mp4"},
                                player=SimpleNamespace(error=lambda: 0),
                                QMediaPlayer=SimpleNamespace(Error=SimpleNamespace(NoError=0)),
                                QApplication=SimpleNamespace(focusWidget=lambda: focus),
                                Qt=SimpleNamespace(FocusPolicy=SimpleNamespace(NoFocus=0),
                                                   FocusReason=SimpleNamespace(OtherFocusReason=1)),
                                video=video, side=library, win=mock.Mock(), pip_stop=mock.Mock(),
                                music_view=SimpleNamespace(vis=mock.Mock()))
            self.assertTrue(opened(full))
            self.assertIs(full.previous_focus, expected)

    def test_native_gamepad_actions_stay_in_fullscreen_media(self):
        media_action = mock.Mock()
        page = SimpleNamespace(fullscreen_active=lambda: True, fullscreen_action=media_action)
        win = SimpleNamespace(guide_has_keys=lambda: False, squelch_open=lambda: None,
                              iga_showing=lambda: False, saver_wake=lambda: False, pad_to_dialog=lambda action: False,
                              shortcuts_live=lambda: True, media_page=lambda: page)
        for name in ("dpad", "nav_press", "primary", "back", "refresh", "toggle_fullscreen"):
            setattr(win, name, mock.Mock())
        act = production("act", path="ops_gui/app.py", owner="Window")
        for action in ("left", "right", "up", "down", "a", "b", "x", "y"):
            act(win, action)
        self.assertEqual([call.args[0] for call in media_action.call_args_list],
                         ["left", "right", "up", "down", "a", "b", "x", "y"])
        for name in ("dpad", "nav_press", "primary", "back", "refresh", "toggle_fullscreen"):
            getattr(win, name).assert_not_called()

    def test_native_gamepad_keeps_dialog_and_inactive_app_guards(self):
        for dialog, active in ((True, True), (False, False)):
            media_action = mock.Mock()
            win = SimpleNamespace(guide_has_keys=lambda: False, squelch_open=lambda: None,
                              iga_showing=lambda: False, saver_wake=lambda: False, pad_to_dialog=lambda action: dialog,
                                  shortcuts_live=lambda: active,
                                  media_page=lambda: SimpleNamespace(fullscreen_active=lambda: True,
                                                                     fullscreen_action=media_action))
            production("act", path="ops_gui/app.py", owner="Window")(win, "a")
            media_action.assert_not_called()

    def test_native_gamepad_uses_regular_navigation_outside_fullscreen(self):
        win = SimpleNamespace(guide_has_keys=lambda: False, squelch_open=lambda: None,
                              iga_showing=lambda: False, saver_wake=lambda: False, pad_to_dialog=lambda action: False,
                              shortcuts_live=lambda: True, media_page=lambda: None, dpad=mock.Mock())
        production("act", path="ops_gui/app.py", owner="Window")(win, "left")
        win.dpad.assert_called_once_with("left")

    def test_fullscreen_gamepad_and_keyboard_share_playback_operations(self):
        full = SimpleNamespace(reveal=mock.Mock(), leave=mock.Mock())
        player = SimpleNamespace(position=lambda: 15000, duration=lambda: 60000, setPosition=mock.Mock())
        loudness = SimpleNamespace(step=mock.Mock())
        toggle, populate = mock.Mock(), mock.Mock()
        act = production("action", owner="Fullscreen", player=player, loudness=loudness,
                         toggle=toggle, populate=populate)
        for action in ("left", "right", "up", "down", "a", "b", "x", "y"):
            self.assertTrue(act(full, action))
        self.assertEqual(player.setPosition.call_args_list, [mock.call(5000), mock.call(25000)])
        self.assertEqual(loudness.step.call_args_list, [mock.call(1), mock.call(-1)])
        toggle.assert_called_once()
        populate.assert_called_once()
        self.assertEqual(full.leave.call_count, 2)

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
    def test_recording_delete_feedback_and_cancellation(self):
        from ops_agent.files_store import Denied
        try:
            from PyQt6.QtWidgets import QMessageBox
        except ImportError:
            self.skipTest("PyQt6 unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, "clip.cu8")
        Path(path).write_bytes(b"ab")
        for result in (None, False, Denied("private"), OSError("private"), True):
            with self.subTest(result=result):
                box, stop, refresh = object(), mock.Mock(), mock.Mock()
                delete = production("delete_recording", os=os, box=box, state={"path": path},
                                    recording_at=lambda: path, _stop=stop, populate=refresh)
                answer = QMessageBox.StandardButton.No if result is None else QMessageBox.StandardButton.Yes
                with mock.patch.object(QMessageBox, "question", return_value=answer), mock.patch.object(
                        QMessageBox, "warning") as warning, mock.patch("ops_agent.files_store.FilesStore") as store:
                    store.return_value.recording_path.return_value = path
                    remove = store.return_value.delete_recording
                    if isinstance(result, Exception):
                        remove.side_effect = result
                    else:
                        remove.return_value = result
                    delete()
                if result is None:
                    stop.assert_not_called()
                    remove.assert_not_called()
                    refresh.assert_not_called()
                else:
                    stop.assert_called_once()
                    remove.assert_called_once_with(path)
                    refresh.assert_called_once()
                if result is None or result is True:
                    warning.assert_not_called()
                else:
                    warning.assert_called_once()
                    self.assertIn("clip.cu8", warning.call_args.args[2])
                    self.assertNotIn("private", warning.call_args.args[2])

    def test_recording_changed_while_confirming_is_never_deleted(self):
        try:
            from PyQt6.QtWidgets import QMessageBox
        except ImportError:
            self.skipTest("PyQt6 unavailable")
        for change in ("replace", "edit", "removed", "new note", "changed note", "missing note"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as folder:
                clip = Path(folder) / "clip.cu8"
                clip.write_bytes(b"ab")
                note = clip.with_suffix(".json")
                if change != "new note":
                    note.write_text("{}")

                def confirm(*args):
                    if change == "replace":
                        other = clip.with_suffix(".new")
                        other.write_bytes(b"ab")
                        other.replace(clip)
                    elif change == "edit":
                        clip.write_bytes(b"abcd")
                    elif change == "removed":
                        clip.unlink()
                    elif change == "missing note":
                        note.unlink()
                    else:
                        note.write_text('{"new":true}')
                    return QMessageBox.StandardButton.Yes

                box, stop, refresh = object(), mock.Mock(), mock.Mock()
                delete = production("delete_recording", os=os, box=box, state={"path": str(clip)},
                                    recording_at=lambda: str(clip), _stop=stop, populate=refresh)
                with mock.patch.object(QMessageBox, "question", side_effect=confirm) as prompt, mock.patch.object(
                        QMessageBox, "warning") as warning, mock.patch("ops_agent.files_store.FilesStore") as store:
                    store.return_value.recording_path.return_value = str(clip)
                    delete()
                prompt.assert_called_once()
                store.return_value.delete_recording.assert_not_called()
                stop.assert_not_called()
                refresh.assert_called_once()
                warning.assert_called_once()
                self.assertIn("changed", warning.call_args.args[2])
                self.assertNotIn(folder, warning.call_args.args[2])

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

    def test_visible_iq_selection_takes_priority_over_loaded_audio(self):
        play = mock.Mock()
        production("toggle", state={"path": "/song.wav"}, selected_path=lambda: "/capture.cu8",
                   play_path=play)()
        play.assert_called_once_with("/capture.cu8")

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
