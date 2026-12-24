"""Settings > Audio in the real window, with a made-up sound server and microphone, and the same devices for an assistant."""
import threading
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QAbstractButton, QAbstractSlider, QApplication, QComboBox, QLabel, QSpinBox

from ops_agent import data_sources as ds, sound_devices as sound, toolbox
from ops_agent.sound_devices import INPUT, OUTPUT
from ops_gui import app, audio_devices, audio_page, data, dictate_panel, kit_works, push_to_talk as ptt, squelch_control as sq, volume, watchlist
from tests import sound_server as fake
from tests.test_squelch_view import settle


class Probe:
    made = []

    def __init__(self):
        self.closed, self.failed, self.level, self.kept, self.ready = False, False, .1, 0, False
        Probe.made.append(self)

    def start(self):
        pass

    def keep(self, seconds):
        self.kept = seconds

    def full(self):
        return self.ready

    def take(self):
        self.ready = False
        return b"clip"

    def close(self):
        self.closed = True


class Player:
    made = []

    def __init__(self, clip, rate=sound.RATE):
        self.clip, self.done, self.failed, self.stopped = clip, threading.Event(), False, False
        Player.made.append(self)

    def start(self):
        pass

    def stop(self):
        self.stopped = True


@pytest.fixture
def kit(tmp_path, monkeypatch, offline_layout):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(watchlist, "WATCHLIST_PATH", str(tmp_path / "watchlist.json"))
    server = fake.Server()
    known = audio_devices.Devices(run=server.run, which=server.which, start=lambda work: work(), wait=lambda ready: ready())
    monkeypatch.setattr(audio_devices, "_shared", known)
    monkeypatch.setattr(volume, "_shared", volume.SystemVolume(run=server.run, which=server.which, start=lambda work: work()))
    Probe.made, Player.made = [], []
    monkeypatch.setattr(audio_page.MicTest.__init__, "__defaults__", (Probe, Player))
    monkeypatch.setattr(sound, "Player", Player)
    data.save_settings({"theme": "dark", "guided_tour_seen": True, "reduce_motion": True})
    win = app.build_window()
    win.server = server
    win.resize(1280, 720)
    win.show()
    win.activateWindow()
    try:
        yield win
    finally:
        offline_layout(win)


def opened(win):
    win.goto_settings("Audio")
    QApplication.processEvents()
    return win.pages["Settings"].currentWidget()


def named(page, name, kind=None):
    from PyQt6.QtWidgets import QWidget
    return next(w for w in page.findChildren(kind or QWidget) if w.accessibleName() == name)


def words(page):
    return " ".join(label.text() for label in page.findChildren(QLabel) if label.isVisibleTo(page))


@pytest.mark.parametrize("height", [720, 480])
def test_every_control_is_named_fits_and_can_be_reached(kit, height):
    kit.resize(1280, height)
    page = opened(kit)
    settle(seconds=.2)                                      # the rows find their heights
    inner = page.widget()
    found = [w for kind in (QAbstractButton, QComboBox, QAbstractSlider, QSpinBox) for w in inner.findChildren(kind)
             if w.isVisible() and not (isinstance(w.parentWidget(), QComboBox) or "scroll" in type(w).__name__.lower())]
    assert len(found) >= 14 and page.horizontalScrollBar().maximum() == 0
    stops = kit.nav_widgets()
    for control in found:
        name = control.accessibleName() or control.text()
        at = control.mapTo(inner, QPoint(0, 0))
        assert name and at.x() >= 0 and at.x() + control.width() <= page.viewport().width(), name
        page.verticalScrollBar().setValue(at.y() - 20)      # ensureWidgetVisible is content with a spin box's text cursor
        top = control.mapTo(page.viewport(), QPoint(0, 0)).y()
        assert top >= 0 and top + control.height() <= page.viewport().height(), name
        assert control in stops or not control.isEnabled(), name
    assert all(key.width() >= 40 for bar in inner.findChildren(audio_page.volume_ui.VolumeBar) for key in bar.keys())
    boxes = {box.accessibleName() for box in inner.findChildren(QComboBox)}
    assert boxes == {"Output device", "Microphone", "How the microphone listens", "Key to hold"}


def test_the_lists_hold_real_devices_and_a_choice_reaches_the_server(kit):
    page = opened(kit)
    out, mic = named(page, "Output device"), named(page, "Microphone", QComboBox)
    assert [out.itemText(i) for i in range(out.count())] == ["In use: Built-in Audio Stereo", "Built-in Audio Digital Stereo (HDMI)"]
    assert [mic.itemText(i) for i in range(mic.count())] == ["In use: USB PnP Sound Device Mono"]
    assert volume.system().level == 45
    out.setCurrentIndex(1)
    out.activated.emit(1)
    assert kit.server.sink == fake.HDMI and data.load_settings()["audio_output"] == fake.HDMI and out.currentText().startswith("In use: Built-in Audio Digital")
    assert volume.system().level == 40                      # the one volume is now the new output's
    kit.server.inputs.append([fake.BT_MIC, "Sam's headset", 50])
    audio_devices.shared().refresh()
    assert mic.count() == 2
    kit.server.up = False
    audio_devices.shared().refresh()
    assert audio_page.NO_SERVER in words(page) and not out.isEnabled() and not mic.isEnabled()
    assert not named(page, "More gain").isEnabled() and out.currentText() == "No output found"


def test_the_gain_warns_above_a_hundred(kit):
    page = opened(kit)
    assert audio_page.LOUD_GAIN not in words(page)
    bar = page.findChild(audio_page.GainBar)
    assert bar.share.text() == "74%" and bar.strip.maximum() == 150
    bar.more.click()
    assert kit.server.inputs[0][2] == 75
    bar.strip.setValue(120)
    assert kit.server.inputs[0][2] == 120 and audio_page.LOUD_GAIN in words(page)
    named(page, "Mute the microphone").click()
    assert fake.USB_MIC in kit.server.muted and bar.share.text() == "Muted"


def test_the_microphone_is_open_only_while_the_page_shows(kit):
    assert not settle(lambda: Probe.made, .2)
    opened(kit)
    assert settle(lambda: Probe.made) and not Probe.made[0].closed and Probe.made[0].kept == 0
    level = kit.pages["Settings"].currentWidget().findChild(audio_page.Level)
    assert settle(lambda: level.now > .6) and level.peak == level.now
    Probe.made[0].level = 0
    settle(lambda: level.now == 0)
    assert level.peak > .6                                  # held for a moment
    kit.goto_settings("General")
    assert Probe.made[0].closed and level.now == 0
    settle(seconds=.2)
    assert len(Probe.made) == 1


@pytest.mark.parametrize("busy", ["squelch", "dictation", "muted", "behind", "gone"])
def test_the_meter_rests_when_the_microphone_is_wanted_elsewhere(kit, monkeypatch, busy):
    page = opened(kit)
    assert settle(lambda: Probe.made)
    if busy == "squelch":
        monkeypatch.setattr(kit, "squelch_open", lambda: SimpleNamespace(faded=lambda: False))
    elif busy == "dictation":
        monkeypatch.setattr(dictate_panel, "listening", lambda _win: True)
    elif busy == "muted":
        audio_devices.shared().mute(True)
    elif busy == "behind":
        monkeypatch.setattr(QApplication, "activeWindow", lambda *_: None)
    else:
        kit.server.inputs.clear()
        audio_devices.shared().refresh()
    assert settle(lambda: Probe.made[0].closed, 2)
    settle(seconds=.2)
    assert len(Probe.made) == 1 and not named(page, "Hear yourself").isEnabled()
    monkeypatch.undo() if busy in ("squelch", "dictation", "behind") else None


def test_the_test_clip_is_played_once_and_not_while_the_microphone_is_on(kit):
    page = opened(kit)
    assert settle(lambda: Probe.made)
    settle(seconds=.1)
    key = named(page, "Hear yourself")
    assert key.isEnabled()
    key.click()
    assert Probe.made[0].kept == 3 and "Listening for 3 seconds" in words(page) and not key.isEnabled()
    Probe.made[0].ready = True
    assert settle(lambda: Player.made) and Player.made[0].clip == b"clip" and Probe.made[0].closed
    settle(seconds=.2)
    assert len(Probe.made) == 1
    Player.made[0].done.set()
    assert settle(lambda: len(Probe.made) == 2)
    key.click()
    kit.goto_settings("General")                            # left half way: it is dropped
    assert Probe.made[1].closed and len(Player.made) == 1
    assert "in memory" in audio_page.KEPT


def test_the_test_sound_and_the_ways_to_listen(kit):
    page = opened(kit)
    named(page, "Test the output").click()
    assert Player.made[0].clip == sound.chime()
    mode, key = named(page, "How the microphone listens"), named(page, "Key to hold")
    assert mode.currentText() == "Hands free" and not key.isEnabled() and ptt.explain({}) in words(page)
    mode.setCurrentIndex(mode.findData(ptt.HOLD))
    assert key.isEnabled() and data.load_settings()[ptt.MODE] == ptt.HOLD
    key.setCurrentIndex(key.findData("f9"))
    assert data.load_settings()[ptt.KEY] == "f9" and "Hold F9" in words(page)
    assert "Settings > Accessibility > Squelch" in words(page)


# ---- an assistant

def ask(win, name, who=ds.LOCAL, **args):
    got = []
    sq.run_async(win, name, args, got.append, who)
    assert settle(lambda: got, 8)
    return got[0]


def test_an_assistant_can_read_the_devices_but_not_a_bluetooth_name(kit):
    kit.server.inputs.append([fake.BT_MIC, "Sam's headset", 50])
    here, outside = ask(kit, "audio_devices")["text"], ask(kit, "audio_devices", ds.OUTSIDE)["text"]
    assert "USB PnP Sound Device Mono, in use" in here and "Sam's headset" in here and "Microphone gain: 74%" in here
    assert "Sam" not in outside and "Bluetooth microphone" in outside and "hands free" in outside
    assert toolbox.for_memory("audio_devices", here) is None


def test_another_output_is_done_and_another_microphone_is_asked(kit, monkeypatch):
    asked, answer = [], [False]
    monkeypatch.setattr(kit, "ask", lambda question, *_a, **_k: asked.append(question) or answer[0])
    kit.server.inputs.append([fake.BT_MIC, "Sam's headset", 50])
    assert ask(kit, "audio_switch", output="hdmi")["ok"] and kit.server.sink == fake.HDMI and not asked
    assert not ask(kit, "audio_switch", microphone="Bluetooth microphone")["ok"]
    assert kit.server.source == fake.USB_MIC and "Bluetooth microphone" in asked[0]
    answer[0] = True
    got = ask(kit, "audio_switch", microphone="Sam's headset")
    assert got["ok"] and kit.server.source == fake.BT_MIC and "Sam" not in got["text"]
    assert not ask(kit, "audio_switch", output="kitchen")["ok"] and not ask(kit, "audio_switch")["ok"]
    asked.clear()
    assert ask(kit, "audio_switch", listening="push to talk")["ok"] and kit.settings[ptt.MODE] == ptt.HOLD and not asked
    assert ask(kit, "audio_switch", listening="hands free")["ok"] and kit.settings[ptt.MODE] == ptt.FREE and len(asked) == 1
    kit.server.up = False
    assert ask(kit, "audio_devices")["text"] == ask(kit, "audio_switch", output="hdmi")["text"] == sq.NO_SERVER


# ---- what works on my kit

def test_the_kit_page_knows_about_the_microphone_and_the_speaker(monkeypatch):
    server = fake.Server()
    monkeypatch.setattr(sound.look, "__defaults__", (None, server.which))
    assert kit_works.sound_here(server.run) == {"microphone": True, "speaker": True}
    server.inputs.clear()
    assert kit_works.sound_here(server.run) == {"microphone": False, "speaker": True}
    server.up = False
    assert kit_works.sound_here(server.run) == {"microphone": None, "speaker": None}
    assert audio_devices.SAVED == {OUTPUT: "audio_output", INPUT: "audio_input"}
