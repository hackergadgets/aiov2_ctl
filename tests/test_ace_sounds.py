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


@pytest.mark.parametrize("settings, expected", [
    ({}, []),
    ({"alert_tones": True}, [("flock", 100)]),
    ({"alert_tones": True, "alert_volume": 35}, [("flock", 35)]),
    ({"alert_tones": True, "quiet_mode": True}, []),
    ({"alert_tones": True, "alert_volume": 0}, []),
])
def test_notification_alert_playback(monkeypatch, settings, expected):
    from types import SimpleNamespace
    from ops_gui import notify

    played = []

    class ImmediateThread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(notify.threading, "Thread", ImmediateThread)
    monkeypatch.setattr(alert_tones, "play", lambda name, volume: played.append((name, volume)))
    win = SimpleNamespace(settings=settings, flag=settings.get,
                          activity=SimpleNamespace(add=lambda text: None))
    centre = notify.build(win, {"notifications": {"toasts": False}})
    assert centre.add("flock", "High match", level="hot") is not None
    assert played == expected
    assert centre.history[-1]["title"] == "High match"


def test_alert_settings_persist_and_refresh(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget
    from ops_agent import mqtt_bridge
    from ops_gui import settings_sections

    settings, saved, controls = {}, {}, {}
    monkeypatch.setattr(mqtt_bridge, "load_settings", lambda: {})
    monkeypatch.setattr(settings_sections.data, "load_settings", lambda: dict(saved))
    monkeypatch.setattr(settings_sections.data, "save_settings", saved.update)

    def set_flag(key, value):
        settings[key] = saved[key] = value

    def page():
        widget = QWidget()
        return widget, QVBoxLayout(widget)

    def columns(layout):
        left, right = QVBoxLayout(), QVBoxLayout()
        layout.addLayout(left)
        layout.addLayout(right)
        return left, right

    def card(title, layout):
        section = QVBoxLayout()
        layout.addLayout(section)
        return section

    def onoff(changed):
        box = QPushButton()
        box.setCheckable(True)
        box.clicked.connect(changed)
        return box

    def setting(layout, title, hint, control):
        controls[title] = control
        layout.addWidget(control)

    win = SimpleNamespace(settings=settings, flag=settings.get, set_flag=set_flag)
    widget, refresh = settings_sections.build_platform(
        win, page, columns, card, onoff, setting, lambda text, muted=False: QLabel(text), QPushButton)
    volume = controls["Alert volume"]
    quiet = controls["Quiet mode"]
    assert volume.value() == 100
    assert not saved
    volume.setValue(35)
    quiet.click()
    assert settings == saved == {"alert_volume": 35, "quiet_mode": True}
    settings["alert_volume"] = 75
    refresh()
    assert volume.value() == 75
    assert saved["alert_volume"] == 35
    assert quiet.isChecked()
    widget.deleteLater()
