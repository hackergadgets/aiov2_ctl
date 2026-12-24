"""The uConsole's volume: reading and setting it with a made-up sound server, and the controls that move it."""
import os
import sys
import types

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from ops_gui import app, data, squelch_view as sv, volume, volume_ui, watchlist


class Server:
    """A sound server that remembers. `tool` is the one program it answers to."""

    def __init__(self, level=43, muted=False, tool="pactl"):
        self.level, self.muted, self.tool, self.asked = level, muted, tool, []

    def which(self, name):
        return "/usr/bin/" + name if name == self.tool else None

    def run(self, argv):
        self.asked.append(argv)
        if argv[1] in ("set-sink-volume", "set-volume"):
            self.level = int(argv[-1][:-1]) if argv[0] == "pactl" else round(float(argv[-1]) * 100)
        elif argv[1] in ("set-sink-mute", "set-mute"):
            self.muted = argv[-1] == "1"
        elif argv[1] == "get-sink-volume":
            return f"Volume: front-left: 29491 /  {self.level}% / -20.81 dB,   front-right: 29491 /  {self.level}% / -20.81 dB"
        elif argv[1] == "get-sink-mute":
            return "Mute: " + ("yes" if self.muted else "no")
        elif argv[1] == "get-volume":
            return f"Volume: {self.level / 100:.2f}" + (" [MUTED]" if self.muted else "")
        return ""

    def sound(self, **more):
        made = volume.SystemVolume(run=self.run, which=self.which, start=lambda work: work(), **more)
        made.refresh(True)
        return made


@pytest.mark.parametrize("tool", ["pactl", "wpctl"])
def test_it_reads_sets_and_mutes(tool):
    server = Server(tool=tool)
    sound, seen = server.sound(), []
    sound.changed.connect(lambda: seen.append(sound.words()))
    assert (sound.level, sound.muted, sound.words()) == (43, False, "43%")
    sound.step(1)
    assert server.level == sound.level == 45
    sound.step(-1)
    assert server.level == 40
    sound.mute()
    assert server.muted and sound.words() == "Muted"
    sound.step(1)                                           # louder also takes the mute off
    assert not server.muted and server.level == 45
    assert seen == ["45%", "40%", "Muted", "45%"]


def test_it_never_goes_past_either_end():
    server = Server(level=130)
    sound = server.sound()
    assert sound.level == 100
    for _ in range(3):
        sound.step(1)
    sound.set(400)
    assert server.level == 100 and all("100%" == argv[-1] for argv in server.asked if argv[1] == "set-sink-volume")
    sound.set(-20)
    assert server.level == 0
    sound.step(-1)
    assert server.level == 0
    assert [volume.stepped(level, way) for level, way in ((43, 1), (43, -1), (45, -1), (0, 1), (98, 1), (3, -1))] == [45, 40, 40, 5, 100, 0]


def test_no_sound_server_is_said_and_nothing_is_sent():
    server = Server(tool="nothing")
    sound = server.sound()
    sound.step(1)
    sound.set(50)
    sound.mute()
    assert not sound.ready and sound.words() == "No sound" and server.asked == []
    bar = volume_ui.VolumeBar(sound)
    assert not any(key.isEnabled() for key in bar.keys()) and not bar.strip.isEnabled() and bar.share.text() == "No sound"
    assert volume.run_command(["/no/such/program"]) is None


def test_the_screen_never_waits_and_an_old_reading_does_not_undo_a_press():
    server, jobs, now = Server(level=40), [], [0.0]
    sound = volume.SystemVolume(run=server.run, which=server.which, start=jobs.append, clock=lambda: now[0])
    sound.refresh()
    assert not sound.ready and server.asked == []           # nothing ran on this thread
    jobs.pop()()
    assert sound.level == 40
    sound.refresh()
    assert not jobs                                         # too soon after the last one
    now[0] = 5.0
    sound.refresh()
    work, plain = jobs.pop(), server.run

    def pressed_meanwhile(argv):
        said = plain(argv)
        if argv[1] == "get-sink-mute" and sound.level == 40:
            sound.step(1)
            assert sound.level == 45 and not jobs           # shown at once, and left to the thread that is running
        return said
    sound.run = pressed_meanwhile
    work()
    assert server.level == sound.level == 45


def test_the_strip_answers_to_the_pointer_and_the_keys():
    server = Server(level=50)
    bar = volume_ui.VolumeBar(server.sound(), keys=False, knob=True, key=(40, 34))
    bar.resize(320, 40)
    bar.show()
    QApplication.processEvents()
    strip = bar.strip
    strip.setFocus()
    for key, level in ((Qt.Key.Key_Right, 55), (Qt.Key.Key_Left, 50), (Qt.Key.Key_Equal, 55), (Qt.Key.Key_Minus, 50)):
        QTest.keyClick(strip, key)
        assert server.level == strip.value() == level and bar.share.text() == f"{level}%"
    QTest.keyClick(strip, Qt.Key.Key_M)
    assert server.muted and bar.share.text() == "Muted" and bar.mute_key.accessibleName() == "Unmute"
    bar.mute_key.click()
    assert not server.muted
    QTest.mouseClick(strip, Qt.MouseButton.LeftButton, pos=QPoint(strip.width() - 2, strip.height() // 2))
    assert server.level == 100
    QTest.mouseClick(strip, Qt.MouseButton.LeftButton, pos=QPoint(1, strip.height() // 2))
    assert server.level == 0
    assert bar.less.isHidden() and bar.more.isHidden() and bar.timer.isActive()
    bar.hide()
    assert not bar.timer.isActive()
    bar.close()


# ---- in the real window

@pytest.fixture
def made(tmp_path, monkeypatch):
    server = Server(level=70)
    monkeypatch.setattr(volume, "_shared", server.sound())
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(watchlist, "WATCHLIST_PATH", str(tmp_path / "watchlist.json"))
    control = types.ModuleType("ops_gui.squelch_control")
    control.ACTIONS = {}
    import ops_gui
    monkeypatch.setitem(sys.modules, "ops_gui.squelch_control", control)
    monkeypatch.setattr(ops_gui, "squelch_control", control, raising=False)
    data.save_settings({"theme": "dark", "guided_tour_seen": True, "reduce_motion": True})
    windows = []

    def build(height=720):
        win = app.build_window()
        windows.append(win)
        win.resize(1280, height)
        win.show()
        win.settings[sv.ON] = True
        win.sync_squelch()
        QApplication.processEvents()
        return win
    yield server, build
    for win in windows:
        sv.close(win)
        win._closing = True
        win.close()
        win.deleteLater()
    QApplication.processEvents()


@pytest.mark.parametrize("height", [720, 480])
def test_squelch_has_the_volume_in_a_corner_and_it_goes_with_his_keys(made, height):
    server, build = made
    win = build(height)
    win.settings[sv.HEAD] = True
    view = sv.open(win)
    view.fill(True)
    QApplication.processEvents()
    loud = view.loud
    assert loud.isVisible() and loud.share.text() == "70%" and loud.geometry().right() < win.width() - 36
    assert not any(loud.geometry().intersects(key.geometry()) for key in view.big_keys())
    assert view.veil.geometry().contains(loud.geometry()) or view.height() - 90 <= loud.y()
    assert set(loud.keys()) <= set(view.controls())
    loud.more.click()
    assert server.level == 75 and loud.share.text() == "75%"
    view.big_close.setFocus()
    view.move_focus("right")
    assert QApplication.focusWidget() in loud.keys()
    loud.mute_key.setFocus()
    view.press()
    assert server.muted and loud.share.text() == "Mute"
    view.head.sunk = 1.0
    view.fade_keys(1.0)
    assert loud.y() > view.height() and view.ring.isHidden()     # gone with the keys, and nothing left to press
    view.head.sunk = 0.0
    view.fade_keys(0.0)
    assert loud.geometry().bottom() < view.height()
    view.swap()                                                  # all of him: no volume there
    assert not loud.isVisible()


def test_the_media_tab_moves_the_uconsoles_volume(made, tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtMultimedia")
    from ops_gui import media
    server, build = made
    monkeypatch.setattr(media, "enabled", lambda *_args, **_more: True)
    monkeypatch.setattr(media, "user_folder", lambda *_args: str(tmp_path))
    page = media.build(build())
    bar = page.volume_bar
    try:
        assert bar.share.text() == "70%" and bar.strip.value() == 70 and bar.strip.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert page.player.audioOutput().volume() == pytest.approx(1.0)
        QTest.keyClick(bar.strip, Qt.Key.Key_Right)
        assert server.level == 75 and bar.share.text() == "75%"
        page.fullscreen_action("up")
        assert server.level == 80
        page.duck(.25)                                           # Squelch turns the player down, never the uConsole
        assert server.level == 80                                # the slide itself is checked in test_media_recovery
        page.duck(1.0)
        assert server.level == 80
        assert not os.path.exists(os.path.join(str(tmp_path), "volume"))
    finally:
        page.stop()
        page.deleteLater()
