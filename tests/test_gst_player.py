"""The GStreamer engine is only used without QtMultimedia, and asks for nothing when GStreamer is not here either."""
import sys

import pytest

from ops_gui import gst_player, media


@pytest.fixture
def no_qt(monkeypatch):
    pytest.importorskip("PyQt6")
    monkeypatch.setitem(sys.modules, "PyQt6.QtMultimedia", None)


def test_without_either_there_is_no_player(monkeypatch, no_qt):
    monkeypatch.setattr(gst_player, "_loaded", [None])
    assert media._load_qt() is None and gst_player.classes() is None


def test_gstreamer_is_asked_only_when_qts_player_is_missing(monkeypatch, no_qt):
    monkeypatch.setattr(gst_player, "classes", lambda: ("player", "output", "video", "buffer"))
    assert media._load_qt() == ("player", "output", "video")


def test_samples_are_a_short_run_of_floats():
    np = pytest.importorskip("numpy")
    data = gst_player.Samples(np.linspace(-1, 1, 5000, dtype="<f4").tobytes())
    mono = media._buffer_mono(data, np)
    assert mono.size == 1024 and mono[0] == -1
    assert media._buffer_mono(gst_player.Samples(b""), np) is None
