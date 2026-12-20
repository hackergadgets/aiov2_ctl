"""An explicit choice in Media passes only the selected local recording to the beacon reader."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFileDialog, QMessageBox, QPushButton, QTreeWidget, QWidget

from ops_agent import files_store, recorder
from ops_gui import decoders_panel as dp, media
from tests._settle import close_widget


@pytest.mark.parametrize("hz,expected", [(405999999, False), (406000000, True), (406100000, True),
                                         (406100001, False), (None, False)])
def test_beacon_band(hz, expected):
    assert media._beacon_capture({"kind": "iq", "frequency_hz": hz}) is expected
    assert not media._beacon_capture({"kind": "audio", "frequency_hz": hz})


def test_media_hands_selected_recording_to_decoder(offline_layout, tmp_path, monkeypatch):
    win = QWidget()
    win.names = ["Media", "Decoders"]
    win.goto = Mock()
    win.current_name = lambda: "Decoders"
    win.say = Mock()
    win.show_decoder_feature = Mock()
    monkeypatch.setattr(media, "_load_qt", lambda: (Mock(), Mock(), QWidget))
    monkeypatch.setattr(media, "_buffer_output_cls", lambda: None)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", Mock(return_value=("", "")))
    monkeypatch.setattr(QMessageBox, "information", Mock())
    root = files_store.FilesStore({"recordings": (str(tmp_path), "Recordings", True)})
    monkeypatch.setattr(files_store, "FilesStore", lambda: root)
    with recorder.IQWriter(406025000, 48000, folder=tmp_path, min_free_bytes=0) as writer:
        writer.write(bytes(96000))
    monkeypatch.setattr(media, "_sdr_recordings", lambda: recorder.list_recordings(str(tmp_path)))
    panel, _, _ = dp.build_panel(win)
    win.pages = {"Decoders": panel}
    player = media.build(win)
    try:
        card = next(c for c in panel.cards if c.spec.key == "epirb")
        reader = dp.RecordingAdapter("epirb")
        reader.start = Mock(return_value=(True, "Reading"))
        card.adapter = reader
        side = player.findChild(QTreeWidget)
        item, = side.findItems("406.025", Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive)
        side.setCurrentItem(item)
        button = next(b for b in player.findChildren(QPushButton) if b.text() == "Read EPIRB")
        reader.start.assert_not_called()
        button.click()
        win.goto.assert_called_once_with(1)
        reader.start.assert_called_once_with(str(writer.path))
        QFileDialog.getOpenFileName.assert_not_called()
        reader.busy = True
        button.click()
        assert reader.start.call_count == 1 and reader.busy
        reader.busy = False
        monkeypatch.setattr(dp, "_library_ready", lambda name: False)
        button.click()
        win.show_decoder_feature.assert_called_once_with("iqfiles")
        assert reader.start.call_count == 1
        item.setData(0, Qt.ItemDataRole.UserRole + 2, str(tmp_path.parent / "outside.cu8"))
        button.click()
        QMessageBox.information.assert_called_once()
        assert win.goto.call_count == 3
    finally:
        for widget in (player, panel, win):
            close_widget(widget)


def test_stopped_read_cannot_publish_late_results(monkeypatch):
    import threading
    from ops_agent import epirb
    reader = dp.RecordingAdapter("epirb")
    reader.epirb_lines = Mock(return_value=["obsolete"])
    pending = []
    monkeypatch.setattr(threading.Thread, "start", lambda thread: pending.append(thread))
    monkeypatch.setattr(epirb, "beacons_in", lambda path: {"summary": "old"})
    reader.start("first.cu8")
    reader.stop()
    reader.start("next.cu8")
    pending[0].run()
    assert reader.busy and not reader.lines()
    reader.epirb_lines.assert_not_called()
    reader.epirb_lines.return_value = ["current"]
    pending[1].run()
    assert not reader.busy and reader.lines() == ["current"]
