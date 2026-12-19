"""Synthetic SDR recordings only. No tuner or sound device required."""
import os
import tempfile
import unittest
import wave
from unittest.mock import patch

import numpy as np

from ops_agent import recorder
from ops_gui import iq_playback, sdr_extras


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name

    def tones(self):
        with recorder.IQWriter(100e6, 8192, folder=self.folder, min_free_bytes=0) as writer:
            tone = np.exp(2j * np.pi * np.arange(8192) / 8)
            writer.write(recorder.iq_to_cu8(np.concatenate([tone, tone.conj()])))
        return writer.path

    def test_seek_and_end(self):
        replay = iq_playback.Replay(self.tones())
        self.assertEqual(replay.duration, 2)
        self.assertEqual(np.argmax(replay.frame(0)), 2048 + 512)
        self.assertEqual(np.argmax(replay.frame(2)), 2048 - 512)

    def test_play_pause_and_close(self):
        try:
            from PyQt6.QtCore import QTimer
            from PyQt6.QtWidgets import QApplication, QPushButton, QSlider
        except ImportError:
            self.skipTest("PyQt6 unavailable")
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            app = QApplication.instance() or QApplication([])
        dialog = iq_playback.build(None, iq_playback.Replay(self.tones()))
        dialog.show()
        app.processEvents()
        timer = dialog.findChild(QTimer)
        play = next(b for b in dialog.findChildren(QPushButton) if b.text() == "Pause")
        play.click()
        self.assertFalse(timer.isActive())
        play.click()
        self.assertTrue(timer.isActive())
        dialog.findChild(QSlider).setValue(iq_playback.SLIDER_STEPS)
        self.assertFalse(timer.isActive())
        play.click()
        self.assertTrue(timer.isActive())
        dialog.close()
        self.assertFalse(timer.isActive())

    def test_missing_file_on_restart_keeps_playback_stopped(self):
        try:
            from PyQt6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PyQt6 unavailable")
        app = QApplication.instance() or QApplication([])
        path = self.tones()
        dialog = iq_playback.build(None, iq_playback.Replay(path))
        self.addCleanup(dialog.close)
        dialog.show()
        app.processEvents()
        dialog.slider.setValue(iq_playback.SLIDER_STEPS)
        self.assertFalse(dialog.timer.isActive())
        os.unlink(path)
        dialog.play.click()
        self.assertIn("Cannot read recording", dialog.position.text())
        self.assertFalse(dialog.timer.isActive())
        self.assertFalse(dialog.play.isEnabled())
        self.assertFalse(dialog.slider.isEnabled())
        self.assertEqual(dialog.play.text(), "Play")
        self.assertIsNone(dialog.plot.bins)
        with patch.object(dialog.replay, "frame") as frame:
            dialog.timer.timeout.emit()
            frame.assert_not_called()

    def test_queued_tick_cannot_outlive_parent(self):
        try:
            from PyQt6.QtCore import QEvent, QMetaObject, Qt, QTimer
            from PyQt6.QtWidgets import QApplication, QWidget
        except ImportError:
            self.skipTest("PyQt6 unavailable")
        app = QApplication.instance() or QApplication([])
        path = self.tones()
        for _ in range(5):
            parent = QWidget()
            replay = iq_playback.Replay(path)
            dialog = iq_playback.build(parent, replay)
            dialog.show()
            app.processEvents()
            with patch.object(replay, "frame", wraps=replay.frame) as frame:
                dialog.findChild(QTimer).timeout.emit()
                frame.assert_called_once()
                QMetaObject.invokeMethod(dialog, "tick", Qt.ConnectionType.QueuedConnection)
                parent.deleteLater()
                app.sendPostedEvents(parent, QEvent.Type.DeferredDelete)
                app.processEvents()
                frame.assert_called_once()

    def test_bad_rate(self):
        path = self.tones()
        with open(recorder.sidecar_path(path), "w") as out:
            out.write('{"sample_rate": "unknown"}')
        self.assertIsNone(recorder.list_recordings(self.folder)[0]["seconds"])
        with self.assertRaises(ValueError):
            iq_playback.Replay(path)

    def test_iq_trim_failure_leaves_source_only(self):
        path = self.tones()
        with patch.object(recorder, "_write_json_atomic", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                recorder.trim_iq(path, 1)
        self.assertEqual([entry["path"] for entry in recorder.list_recordings(self.folder)], [path])
        self.assertEqual(iq_playback.Replay(path).duration, 2)

    def test_one_second_at_capture_rate(self):
        with recorder.IQWriter(100e6, 2400000, folder=self.folder, min_free_bytes=0) as writer:
            for _ in range(48):
                writer.write(bytes(100000))
        self.assertEqual(os.path.getsize(writer.path) * 60, 288000000)
        self.assertEqual(iq_playback.Replay(writer.path).duration, 1)

    def test_low_disk(self):
        from ops_agent.sdr import SDR
        radio = SDR.__new__(SDR)
        radio.iq_recorder = recorder.IQWriter(100e6, 8192, folder=self.folder, free_space=lambda _: 0)
        radio._check_audio_health = lambda: None
        radio.panadapter_proc = radio.panadapter_fd = None
        radio.link_state = "ok"
        radio.read_panadapter()
        self.assertIsNone(radio.iq_recorder)
        self.assertIn("low disk", radio.recording_error)
        self.assertIn("low disk", sdr_extras.recording_label(recorder.list_recordings(self.folder)[0]))

    def test_bounded_wav_trim(self):
        data = np.arange(200000, dtype=np.int16)
        with recorder.WavWriter(100e6, 48000, folder=self.folder) as writer:
            writer.write(data)
        read = wave.Wave_read.readframes
        with patch.object(wave.Wave_read, "readframes", autospec=True, side_effect=read) as calls:
            result = recorder.trim_wav(writer.path, .5, 4)
            self.assertGreater(calls.call_count, 1)
            self.assertLessEqual(max(c.args[1] for c in calls.call_args_list), 65536)
        with wave.open(result, "rb") as clip:
            self.assertEqual(clip.readframes(200000), data[24000:192000].tobytes())
