"""The sound devices: reading them, choosing them, the person's choice kept, and a microphone test that writes nothing down."""
import builtins
import io
import os
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6")

from ops_agent import sound_devices as sound
from ops_agent.sound_devices import INPUT, OUTPUT
from ops_gui import audio_devices, data, volume
from tests import sound_server as fake


def names(devices):
    return [device.name for device in devices]


# ---- reading

def test_a_pipewire_kit_lists_what_a_person_would_call_a_device():
    found = sound.look(fake.Server().run, fake.Server().which)
    assert found.tool == "pactl" and names(found.outputs) == [fake.SPEAKER, fake.HDMI] and names(found.inputs) == [fake.USB_MIC]
    speaker, mic = found.current(OUTPUT), found.current(INPUT)
    assert (speaker.label, speaker.level, speaker.muted, speaker.number) == ("Built-in Audio Stereo", 45, False, "55")
    assert (mic.label, mic.level) == ("USB PnP Sound Device Mono", 74)


def test_a_plain_pulseaudio_kit_leaves_out_the_copy_of_the_output():
    outputs = sound.from_pactl(fake.PLAIN_SINKS, "alsa_output.pci-0000_00_1f.3.analog-stereo")
    inputs = sound.from_pactl(fake.PLAIN_SOURCES, "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor")
    assert len(outputs) == len(inputs) == 1 and outputs[0].default and outputs[0].level == 60
    assert inputs[0].name == "alsa_input.pci-0000_00_1f.3.analog-stereo" and inputs[0].muted and inputs[0].level == 130
    assert not inputs[0].default                            # with no microphone chosen the server names the copy


def test_wpctl_does_when_there_is_no_pactl():
    asked = []

    def run(argv):
        asked.append(argv)
        if argv[1] == "inspect":
            return f'id {argv[2]}, type PipeWire:Interface:Node\n  * node.name = "{fake.NAMES[argv[2]]}"\n'
        return fake.WPCTL if argv[1] == "status" else ""
    found = sound.look(run, lambda name: name if name == "wpctl" else None)
    assert found.tool == "wpctl" and names(found.outputs) == [fake.SPEAKER, fake.HDMI] and names(found.inputs) == [fake.USB_MIC]
    assert found.outputs[1].muted and found.outputs[0].default and found.inputs[0].level == 74
    asked.clear()
    assert sound.choose(found, OUTPUT, found.outputs[1], run) and sound.set_gain(found, found.inputs[0], 120, run)
    assert asked == [["wpctl", "set-default", "56"], ["wpctl", "set-volume", "-l", "1.5", "57", "1.20"]]


@pytest.mark.parametrize("which", [lambda name: None, lambda name: "/usr/bin/" + name])
def test_no_sound_server_is_an_empty_list(which):
    found = sound.look(lambda argv: None, which)
    assert found == sound.Found() and found.current(OUTPUT) is None


def test_two_of_the_same_are_told_apart_and_no_output_is_not_a_device():
    twice = [sound.Device("a", "USB Audio", "1"), sound.Device("b", "USB Audio", "2"), sound.Device("c", "Other", "3")]
    assert [device.label for device in sound.told_apart(twice)] == ["USB Audio 1", "USB Audio 2", "Other"]
    assert sound.from_pactl(fake.SINK.format(number=1, name="auto_null", label="Dummy Output", mute="no", raw=1, level=1), "auto_null") == ()


# ---- choosing

def devices(server, clock=lambda: 0.0):
    made = audio_devices.Devices(run=server.run, which=server.which, start=lambda work: work(), clock=clock, wait=lambda ready: ready())
    made.refresh()
    return made


def test_choosing_an_output_moves_what_is_playing_there_and_nothing_else():
    server = fake.Server()
    known = devices(server)
    assert known.choose(OUTPUT, fake.HDMI) and not known.choose(OUTPUT, "gone")
    assert server.changes() == ["set-default-sink " + fake.HDMI, "move-sink-input 81 " + fake.HDMI]      # 82 was there already
    assert known.current(OUTPUT).name == fake.HDMI


def test_choosing_a_microphone_and_the_gain_stays_in_range():
    server = fake.Server()
    server.inputs.append([fake.BT_MIC, "Sam's headset", 50])
    known = devices(server)
    assert known.choose(INPUT, fake.BT_MIC) and server.source == fake.BT_MIC
    known.gain(400)
    known.gain(-3)
    known.mute(True)
    known.gain(80)                                          # turning it up takes the mute off
    assert server.changes() == ["set-default-source " + fake.BT_MIC, f"set-source-volume {fake.BT_MIC} 150%", f"set-source-volume {fake.BT_MIC} 0%",
                                f"set-source-mute {fake.BT_MIC} 1", f"set-source-mute {fake.BT_MIC} 0", f"set-source-volume {fake.BT_MIC} 80%"]
    bar = audio_devices.InputGain(known)
    bar.set(98)
    bar.step(1)
    assert bar.level == 100 and bar.words() == "100%"
    bar.step(1)
    assert bar.level == 105
    bar.set(149)
    bar.step(1)
    assert bar.level == 150


def test_the_screen_never_waits_for_the_sound_server():
    server, jobs = fake.Server(), []
    known = audio_devices.Devices(run=server.run, which=server.which, start=jobs.append, wait=lambda ready: ready())
    known.refresh()
    assert known.found is None and not server.asked and len(jobs) == 1
    jobs.pop()()
    known.gain(90)
    known.gain(100)
    assert known.current(INPUT).level == 100 and not server.changes() and len(jobs) == 1
    jobs.pop()()
    assert server.changes() == [f"set-source-volume {fake.USB_MIC} 100%"]


def test_a_thing_plugged_in_shows_at_the_next_look():
    server = fake.Server()
    known, seen = devices(server), []
    known.changed.connect(lambda: seen.append(len(known.of(INPUT))))
    known.refresh()
    server.inputs.append([fake.BT_MIC, "Headset", 50])
    known.refresh()
    server.inputs.pop()
    known.refresh()
    assert seen == [2, 1]
    server.up = False
    known.refresh()
    assert not known.ready and known.of(INPUT) == () and known.current(OUTPUT) is None


# ---- the choice that is kept

@pytest.fixture
def kept(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(volume, "_shared", volume.SystemVolume(run=lambda argv: None, which=lambda name: None, start=lambda work: work()))
    from PyQt6.QtCore import QObject

    def build(server, clock=lambda: 0.0, **saved):
        win = QObject()
        win.settings = dict(saved)
        data.save_settings(saved)
        known = audio_devices.Devices(run=server.run, which=server.which, start=lambda work: work(), clock=clock, wait=lambda ready: ready())
        return win, audio_devices.Keeper(win, known), known
    return build


def test_the_first_run_leaves_the_system_alone_and_asks_it_nothing(kept):
    server = fake.Server()
    win, keeper, known = kept(server)
    keeper.start()
    assert server.asked == [] and not keeper.timer.isActive()
    known.refresh()                                         # the page was opened, and nothing chosen
    assert server.changes() == [] and win.settings == {}


def saved():
    now = data.load_settings()
    return now["audio_output"], now["audio_output_seen"]


def test_changed_elsewhere_while_the_app_was_closed(kept):
    server = fake.Server()                                  # we left it on HDMI, and it is on the speaker now
    _win, keeper, known = kept(server, audio_output=fake.HDMI, audio_output_seen=fake.HDMI)
    keeper.start()
    assert server.changes() == [] and server.sink == fake.SPEAKER and saved() == (fake.SPEAKER, fake.SPEAKER)
    known.refresh()
    assert server.changes() == []


def test_a_choice_with_nothing_seen_beside_it_gives_way(kept):
    server = fake.Server()
    kept(server, audio_output=fake.HDMI)[1].start()
    assert server.changes() == [] and saved() == (fake.SPEAKER, fake.SPEAKER)


def test_a_device_that_came_back_while_the_app_was_closed_is_used_again(kept):
    server = fake.Server()                                  # it was unplugged when we last looked, and the speaker was in use
    server.inputs.append([fake.BT_MIC, "Headset", 50])
    kept(server, audio_output=fake.HDMI, audio_output_seen=fake.SPEAKER, audio_input=fake.BT_MIC, audio_input_seen=fake.USB_MIC)[1].start()
    assert server.sink == fake.HDMI and server.source == fake.BT_MIC and saved() == (fake.HDMI, fake.HDMI)
    assert not [change for change in server.changes() if "volume" in change]      # the gain is the system's to keep


def test_changed_elsewhere_while_the_app_runs(kept):
    server, now = fake.Server(), [0.0]
    _win, keeper, known = kept(server, lambda: now[0])
    known.refresh()
    assert keeper.choose(OUTPUT, fake.HDMI) and saved() == (fake.HDMI, fake.HDMI)
    before = server.changes()
    server.sink = fake.SPEAKER                              # the desktop's own mixer
    now[0] = 1.0
    known.refresh()
    assert saved() == (fake.HDMI, fake.HDMI)                # too soon to tell: the server may still be moving
    now[0] = 60.0
    known.refresh()                                         # the same reading again is still noticed
    assert saved() == (fake.SPEAKER, fake.SPEAKER) and server.changes() == before and known.current(OUTPUT).name == fake.SPEAKER


def test_unplugged_and_plugged_in_again(kept):
    server, now = fake.Server(), [0.0]
    headset = [fake.HEADSET, "Sam's headset", 50]
    server.outputs.append(headset)
    _win, keeper, known = kept(server, lambda: now[0])
    known.refresh()
    keeper.choose(OUTPUT, fake.HEADSET)
    server.outputs.remove(headset)
    server.sink, now[0] = fake.SPEAKER, 60.0
    known.refresh()
    assert saved() == (fake.HEADSET, fake.SPEAKER) and server.sink == fake.SPEAKER
    server.outputs.append(headset)
    known.refresh()
    assert server.sink == fake.HEADSET and saved() == (fake.HEADSET, fake.HEADSET)


def test_another_one_picked_while_ours_was_unplugged_stays(kept):
    server = fake.Server()
    _win, keeper, known = kept(server, audio_output=fake.HEADSET, audio_output_seen=fake.SPEAKER)
    server.sink = fake.HDMI
    keeper.start()
    assert saved() == (fake.HDMI, fake.HDMI)
    server.outputs.append([fake.HEADSET, "Sam's headset", 50])
    known.refresh()
    assert server.changes() == [] and server.sink == fake.HDMI


def test_a_system_that_will_not_move_is_not_asked_twice(kept, monkeypatch):
    server, now = fake.Server(), [0.0]
    monkeypatch.setattr(sound, "choose", lambda *_: server.asked.append(["pactl", "set-default-sink", "tried"]) or True)
    _win, keeper, known = kept(server, lambda: now[0], audio_output=fake.HDMI, audio_output_seen=fake.SPEAKER)
    keeper.start()
    for now[0] in (1.0, 60.0, 120.0):
        known.refresh()
    assert server.changes() == ["set-default-sink tried"] and saved() == (fake.SPEAKER, fake.SPEAKER)


# ---- for an assistant

def test_a_bluetooth_name_stays_here_and_either_name_finds_it():
    server = fake.Server()
    server.outputs.append([fake.HEADSET, "Sam's headset", 50])
    found = sound.look(server.run, server.which)
    headset = found.named(OUTPUT, fake.HEADSET)
    assert sound.public_label(found, OUTPUT, headset) == "Bluetooth output"
    assert sound.matching(found, OUTPUT, "bluetooth output") is sound.matching(found, OUTPUT, "SAM'S HEADSET") is headset
    assert sound.matching(found, OUTPUT, "hdmi").name == fake.HDMI
    assert sound.matching(found, OUTPUT, "built-in") is None and sound.matching(found, OUTPUT, "kitchen") is None      # two fit, none fits


# ---- the microphone test

class Recorder:
    """A parecord with this much sound in it, which then waits to be stopped."""

    def __init__(self, raw):
        self.raw, self.code, self.over = io.BytesIO(raw), None, threading.Event()
        self.stdout = self

    def read(self, many):
        got = self.raw.read(many)
        if not got:
            self.over.wait(5)
        return got

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15
        self.over.set()

    kill = terminate

    def wait(self, *_):
        return self.code


def until(ready, seconds=5):
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:
        time.sleep(.005)
    return ready()


def no_files(monkeypatch):
    def refuse(*_args, **_keys):
        raise AssertionError("the microphone test opened a file")
    monkeypatch.setattr(builtins, "open", refuse)
    monkeypatch.setattr(io, "open", refuse)
    monkeypatch.setattr(os, "open", refuse)
    for name in ("mkstemp", "mkdtemp", "TemporaryFile", "NamedTemporaryFile", "TemporaryDirectory", "SpooledTemporaryFile"):
        monkeypatch.setattr(tempfile, name, refuse)


def test_the_clip_is_only_ever_in_memory_and_is_dropped(monkeypatch):
    mic = Recorder(b"\x00\x40" * 48000)
    probe = sound.Probe(which=lambda name: name, popen=lambda argv, **_keys: mic)
    with monkeypatch.context() as patch:
        no_files(patch)
        probe.keep(3)
        probe.start()
        assert until(probe.full) and len(probe.clip) == 96000 and probe.level == .5
        clip = probe.take()
        assert not probe.clip and not probe.full()
        probe.close()
        assert until(lambda: mic.over.is_set())
        heard = []
        player = sound.Player(clip, which=lambda name: name, popen=lambda argv, **_keys: SimpleNamespace(
            communicate=lambda raw: heard.append((argv, raw)), returncode=0, poll=lambda: 0))
        player.play()
    assert heard[0][0][:3] == ["pacat", "--playback", "--raw"] and heard[0][1] == b"\x00\x40" * 48000
    assert player.done.is_set() and player.clip == b"" and not player.failed


def test_letting_go_of_the_microphone_ends_it_and_forgets_the_clip():
    mic = Recorder(b"\x00\x40" * 4800)
    probe = sound.Probe(which=lambda name: name, popen=lambda argv, **_keys: mic)
    probe.keep(3)
    probe.start()
    assert until(lambda: len(probe.clip) == 9600)
    probe.close()
    assert mic.code == -15 and not probe.clip and until(lambda: probe.level == 0) and not probe.failed


def test_a_microphone_that_will_not_open_says_so():
    def popen(*_args, **_keys):
        raise OSError("no")
    probe = sound.Probe(which=lambda name: name, popen=popen)
    probe._listen()
    assert probe.failed
    player = sound.Player(b"\0\0", which=lambda name: None, popen=popen)
    player.play()
    assert player.failed and player.done.is_set()


def test_the_meter_has_a_scale_a_voice_moves():
    assert sound.meter(0) == sound.meter(.0005) == 0 and sound.meter(1) == sound.meter(2) == 1
    assert .3 < sound.meter(.01) < .4 and .6 < sound.meter(.1) < .7
    assert len(sound.chime()) == 48000 and max(sound.chime()) > 0
