"""Button sounds can be tested without a sound device."""
import io
import wave

import numpy as np
import pytest

from ops_gui import ace_sounds
from ops_agent import alert_tones


@pytest.mark.parametrize("enabled", [None, False])
@pytest.mark.parametrize("checkable", [False, True])
def test_silent_by_default(enabled, checkable):
    assert ace_sounds.sound_for(enabled, checkable) is None


def test_enabled_sounds():
    assert ace_sounds.sound_for(True, False) == "thock"
    assert ace_sounds.sound_for(True, True) == "tick"


@pytest.mark.parametrize("name, duration", [("thock", 0.045), ("tick", 0.025)])
def test_render(name, duration):
    data = ace_sounds.render(name)
    assert data.startswith(b"RIFF")
    assert ace_sounds.render(name) is data
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getnframes() / wav.getframerate() == pytest.approx(duration)
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    assert samples[0] == samples[-1] == 0
    peak = np.max(np.abs(samples))
    assert 0 < peak < 32767
    assert np.max(np.abs(samples[-len(samples) // 4:])) < peak / 4


def test_different_sounds():
    assert ace_sounds.render("thock") != ace_sounds.render("tick")


@pytest.mark.parametrize("name", ["beep", "ping", "flock"])
def test_radar_reuses_alert_waveforms(name):
    assert ace_sounds.render(name) == alert_tones.render(name)
    assert ace_sounds.render(name) is ace_sounds.render(name)


def test_radar_and_flock_notice_share_sound_gate(monkeypatch):
    from types import SimpleNamespace

    flags, played = {}, []
    win = SimpleNamespace(flag=flags.get)
    monkeypatch.setattr(ace_sounds, "_play", played.append)
    high = {"source": "flock", "level": "hot"}
    ace_sounds.play_radar(win, "beep")
    ace_sounds.flock_notice(win, high)
    assert played == []
    flags["ui_sounds"] = True
    ace_sounds.play_radar(win, "beep")
    ace_sounds.flock_notice(win, {"source": "flock", "level": "warn"})
    ace_sounds.flock_notice(win, high)
    assert played == ["beep", "flock"]
    flags["alert_tones"] = True
    ace_sounds.flock_notice(win, high)
    assert played == ["beep", "flock"]
