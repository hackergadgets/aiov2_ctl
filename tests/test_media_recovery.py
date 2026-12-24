"""Only interrupted I/Q files can be recovered from the Media catalogue."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QPushButton, QTreeWidget, QWidget

from ops_agent import files_store
from ops_gui import dialogs, media
from tests._settle import close_widget, settle


@pytest.mark.parametrize("failure", [None, files_store.Denied, OSError, ValueError, "clip", "note", "queued"])
def test_media_recovery(offline_layout, tmp_path, monkeypatch, failure):
    win = QWidget()
    monkeypatch.setattr(media, "_load_qt", lambda: (Mock(), Mock(), QWidget))
    monkeypatch.setattr(media, "_buffer_output_cls", lambda: None)
    monkeypatch.setattr(dialogs, "confirm", Mock(return_value=False))
    monkeypatch.setattr(dialogs, "info", Mock())
    pending = []
    monkeypatch.setattr(media, "in_background", lambda work, done: pending.append((work, done)))
    entries = [dict(path=str(tmp_path / name), name=name, size=5, kind=kind,
                    interrupted=interrupted, complete=complete)
               for name, kind, interrupted, complete in [
                   ("complete.cu8", "iq", False, True), ("active.cu8", "iq", False, False),
                   ("audio.wav", "audio", True, False), ("broken.cu8", "iq", True, False)]]
    clip = tmp_path / "broken.cu8"
    note = clip.with_suffix(".json")
    clip.write_bytes(b"abcde")
    note.write_text("{}")
    store = Mock()
    store.recording_path.side_effect = lambda path: path
    store.recordings.return_value = entries
    monkeypatch.setattr(files_store, "FilesStore", lambda: store)
    page = media.build(win)
    try:
        side = page.findChild(QTreeWidget)
        button = next(b for b in page.findChildren(QPushButton) if b.text() == "Recover I/Q")
        for entry in entries:
            item, = side.findItems(entry["name"], Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive)
            side.setCurrentItem(item)
            assert button.isHidden() == (entry is not entries[-1])
        button.click()
        assert not pending
        assert dialogs.confirm.call_args.kwargs["default"] == "no"
        assert "final byte" in dialogs.confirm.call_args.args[1]
        def replace(target):
            other = tmp_path / "new"
            other.write_bytes(target.read_bytes())
            other.replace(target)
            return True

        if failure in ("clip", "note"):
            dialogs.confirm.side_effect = lambda *a, **kw: replace(clip if failure == "clip" else note)
            before = store.recordings.call_count
            button.click()
            assert not pending and store.recordings.call_count > before
            store.recover_recording.assert_not_called()
            assert "changed" in dialogs.info.call_args.args[1]
            assert str(tmp_path) not in dialogs.info.call_args.args[1]
            return
        dialogs.confirm.return_value = True
        button.click()
        button.click()
        assert not button.isEnabled()
        store.recover_recording.assert_not_called()
        (work, done), = pending
        if failure == "queued":
            replace(note)
            with pytest.raises(files_store.Denied) as raised:
                work()
            done(raised.value)
            store.recover_recording.assert_not_called()
            assert "changed" in dialogs.info.call_args.args[1]
            assert button.isEnabled() and side.isEnabled()
            return
        if failure:
            store.recover_recording.side_effect = failure("fixture error")
            with pytest.raises(failure) as raised:
                work()
            done(raised.value)
            assert "fixture error" in dialogs.info.call_args.args[1]
            assert not button.isHidden()
        else:
            entries[-1].update(interrupted=False, complete=True, size=4)
            store.recover_recording.return_value = {"complete": True}
            done(work())
            assert "Recovered broken.cu8" in dialogs.info.call_args.args[1]
            assert button.isHidden()
        store.recover_recording.assert_called_once_with(entries[-1]["path"])
        assert store.recordings.call_count >= 2 and button.isEnabled() and side.isEnabled()
    finally:
        close_widget(page)
        close_widget(win)


def test_the_player_slides_down_and_back_without_changing_the_volume_chosen(offline_layout, monkeypatch):
    Player, Output, saved = Mock(), Mock(), Mock()
    monkeypatch.setattr(media, "_load_qt", lambda: (Player, Output, QWidget))
    monkeypatch.setattr(media, "_buffer_output_cls", lambda: None)
    monkeypatch.setattr(media, "load_volume", lambda *_: 50)
    monkeypatch.setattr(media, "save_volume", saved)
    page, set_to = media.build(QWidget()), Output.return_value.setVolume
    try:
        assert page.heard_volume() == 0                                   # nothing plays
        set_to.reset_mock()
        page.duck(.2)
        page.duck(.2)
        assert not set_to.called                                          # it does not jump
        Player.return_value.playbackState.return_value = Player.PlaybackState.PlayingState
        assert page.heard_volume() == 1                                   # still loud until the slide is over
        seen = [1.0]
        set_to.side_effect = seen.append
        assert settle(until=lambda: abs(seen[-1] - .2) < 1e-6)
        assert len(seen) >= 8 and all(0 < a - b < .101 for a, b in zip(seen, seen[1:])) and abs(page.heard_volume() - .2) < 1e-6
        page.duck(1.0)
        assert settle(until=lambda: seen[-1] == 1.0) and not saved.called
        count = len(seen)
        settle(stable=6)
        assert len(seen) == count                                         # and then it rests
    finally:
        close_widget(page)
