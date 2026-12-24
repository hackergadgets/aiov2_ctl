"""How the microphone listens: held, pressed or hands free, for Squelch and for dictation, in the real window."""
import time

import numpy as np
import pytest
from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLineEdit, QWidget

from ops_agent import dictate, ears
from ops_gui import controls, data, dictate_panel, push_to_talk as ptt, squelch_view as sv, terminal
from tests.test_squelch_view import Mic, settle, win  # noqa: F401 (win is a fixture)

HELD = .5                                                   # seconds on the made-up clock: long enough to have said something


class Parecord:
    """A microphone that gives a frame each time it is asked, a little faster than a real one."""
    made = []

    def __init__(self, argv, **_keys):
        self.argv, self.code, self.stdout = argv, None, self
        Parecord.made.append(self)

    def read(self, many):
        time.sleep(.002)
        return b"" if self.code is not None else b"\x00\x08" * (many // 2)

    def poll(self):
        return self.code

    def send_signal(self, _number):
        self.code = -15

    def wait(self, *_):
        return self.code

    def kill(self):
        self.code = -9


@pytest.fixture
def kit(win, monkeypatch):  # noqa: F811
    """The window with push to talk chosen, a clock that `after` moves, and a conversation's microphone that is made up."""
    Parecord.made = []
    now = [100.0]
    win.ptt.clock = lambda: now[0]
    win.after = lambda seconds=HELD: now.__setitem__(0, now[0] + seconds)
    monkeypatch.setattr(ears.ByTurns.__init__, "__defaults__", (lambda name: name, Parecord))
    monkeypatch.setattr(ears, "words", lambda samples: win.heard.append(len(samples)) or "tune to 98.8")
    win.heard = []
    win.settings[ptt.MODE] = ptt.HOLD
    return win


def key(win, which, down=True, repeat=False, code=0):  # noqa: F811
    """As the desktop sends it: an offer of a shortcut first, then the key, to whatever has the keyboard."""
    target = QApplication.focusWidget() or win
    kinds = (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) if down else (QEvent.Type.KeyRelease,)
    for kind in kinds:
        QApplication.sendEvent(target, QKeyEvent(kind, which, Qt.KeyboardModifier.NoModifier, code, 0, 0, "", repeat))


# ---- the choice

def test_until_somebody_chooses_everything_is_as_it_was():
    for saved in ({}, None, {ptt.MODE: "nonsense", ptt.KEY: 5}):
        assert ptt.saved_mode(saved) == ptt.FREE and ptt.saved_key(saved) == ptt.F7
    assert {ptt.MODE, ptt.KEY} <= set(data.SETTINGS_SCHEMA)
    assert [value for value, _name in ptt.KEYS] == list(ptt.SHORT)
    for mode, _name in ptt.MODES:
        said = ptt.explain({ptt.MODE: mode})
        assert "Conversation" in said and "F7" in said


# ---- dictation

def test_dictation_listens_while_f7_is_held_and_key_repeat_changes_nothing(kit):
    box = QLineEdit(kit)
    box.show()
    box.setFocus()
    key(kit, Qt.Key.Key_F7)
    assert len(Mic.made) == 1 and Mic.made[0].on and "Let go" in kit.dictation.words.text()
    for _ in range(12):                                     # Qt repeats both halves on X11 and only the press on Wayland
        key(kit, Qt.Key.Key_F7, False, repeat=True)
        key(kit, Qt.Key.Key_F7, True, repeat=True)
    assert len(Mic.made) == 1 and Mic.made[0].on and kit.dictation.phase == "listening"
    kit.after()
    key(kit, Qt.Key.Key_F7, False)
    assert settle(lambda: box.text() == "tune to 98.8") and not Mic.made[0].on and len(Mic.made) == 1


def test_a_tap_is_not_read(kit):
    key(kit, Qt.Key.Key_F7)
    kit.after(.1)
    key(kit, Qt.Key.Key_F7, False)
    assert not Mic.made[0].on and kit.dictation.phase == "resting" and kit.dictation.words.text() == ptt.TIP


@pytest.mark.parametrize("mode", [ptt.PRESS, ptt.FREE])
def test_in_the_other_ways_f7_is_one_press_and_then_another(kit, mode):
    kit.settings[ptt.MODE] = mode
    key(kit, Qt.Key.Key_F7)                                 # the app's own shortcut takes it
    kit.after()
    key(kit, Qt.Key.Key_F7, False)
    assert Mic.made[0].on and not kit.ptt.source and "Press F7 again" in kit.dictation.words.text()
    key(kit, Qt.Key.Key_F7)
    assert settle(lambda: not Mic.made[0].on, 2)
    assert settle(lambda: kit.dictation.phase == "resting") and len(Mic.made) == 1


def test_the_chosen_key_works_in_a_text_box_and_types_nothing(kit):
    kit.settings[ptt.KEY] = "f9"
    box = QLineEdit(kit)
    box.show()
    box.setFocus()
    key(kit, Qt.Key.Key_F8)
    assert not Mic.made
    key(kit, Qt.Key.Key_F9)
    assert Mic.made[0].on and box.text() == ""
    kit.after()
    key(kit, Qt.Key.Key_F9, False)
    assert settle(lambda: box.text() == "tune to 98.8")


def test_right_ctrl_is_told_from_the_left_one_and_still_works_with_other_keys(kit):
    kit.settings[ptt.KEY] = ptt.RIGHT_CTRL
    key(kit, Qt.Key.Key_Control, code=37)
    assert not Mic.made
    key(kit, Qt.Key.Key_Control, code=105)
    assert Mic.made[0].on
    kit.after()
    key(kit, Qt.Key.Key_C)                                  # Ctrl+C was meant
    assert not Mic.made[0].on and not kit.ptt.source and kit.dictation.phase == "resting"
    key(kit, Qt.Key.Key_Control, False, code=105)
    assert len(Mic.made) == 1


def test_a_release_that_never_comes_ends_it_soon(kit):
    key(kit, Qt.Key.Key_F7)
    kit.after()
    kit.ptt.lost()                                          # what the window says when it loses the keyboard
    assert Mic.made[0].on and kit.ptt.lost_timer.isActive() and kit.ptt.lost_timer.interval() <= 500
    assert settle(lambda: not Mic.made[0].on, 3) and not kit.ptt.source
    assert settle(lambda: kit.dictation.phase == "resting")
    key(kit, Qt.Key.Key_F7, False)                          # late, and harmless
    assert len(Mic.made) == 1


def test_it_never_fires_in_the_terminal_tab(kit, monkeypatch):
    page = QWidget(kit)
    inside = QLineEdit(page)
    page.show()
    inside.setFocus()
    monkeypatch.setitem(kit.pages, terminal.TAB, page)
    for chosen, which, code in (("f8", Qt.Key.Key_F8, 0), (ptt.RIGHT_CTRL, Qt.Key.Key_Control, 105)):
        kit.settings[ptt.KEY] = chosen
        key(kit, which, code=code)
        key(kit, which, False, code=code)
        assert not kit.ptt.source and not Mic.made
    kit.dictate()                                           # F7 is still press and press again there
    assert Mic.made[0].on and "Press F7 again" in kit.dictation.words.text()
    kit.dictate()
    assert not settle(lambda: Mic.made[0].on, .2)


def test_a_gamepad_button_can_be_held(kit, monkeypatch):
    done, sent = [], []
    monkeypatch.setattr(kit, "act", done.append)
    monkeypatch.setattr(controls, "read_events", lambda *_: (sent, b""))
    kit.settings[ptt.KEY] = "pad-x"

    def button(number, value):
        sent[:] = [{"kind": "button", "number": number, "value": value}]
        kit.pad_read()
    button(0, 1)
    assert Mic.made[0].on and done == []
    kit.after()
    button(0, 0)
    assert settle(lambda: not Mic.made[0].on)
    button(1, 1)
    assert done == ["a"]                                    # the others are as they were
    kit.settings[ptt.KEY] = ptt.F7
    settle(lambda: kit.dictation.phase == "resting")
    button(0, 1)
    assert done == ["a", "x"] and len(Mic.made) == 1


def test_a_question_on_the_screen_keeps_the_key_to_itself(kit, monkeypatch):
    monkeypatch.setattr(QApplication, "activeModalWidget", lambda *_: kit)
    kit.settings[ptt.KEY] = "f9"
    key(kit, Qt.Key.Key_F9)
    assert not Mic.made and not kit.ptt.source


# ---- Squelch: one thing said

def test_talk_is_held_with_the_pointer_wherever_it_rolls_to(kit):
    view = sv.open(kit)
    settle(seconds=.1)
    talk = view.talk_key if view.talk_key.isVisible() else view.big_talk
    QTest.mousePress(talk, Qt.MouseButton.LeftButton)
    assert Mic.made[0].on and view.phase == "listening" and view.word.text() == "MICROPHONE ON" and talk.isEnabled()
    QTest.mouseMove(talk, QPoint(400, -90))                 # the trackball rolled while it was held
    settle(seconds=.15)
    assert Mic.made[0].on
    kit.after()
    QTest.mouseRelease(talk, Qt.MouseButton.LeftButton, pos=QPoint(400, -90))
    assert settle(lambda: kit.did) and kit.did == [("tune", {"mhz": 98.8})] and len(Mic.made) == 1


def test_f7_enter_and_the_buttons_hold_it_too(kit):
    view = sv.open(kit)
    ways = [(lambda down: key(kit, Qt.Key.Key_F7, down)), (lambda down: key(kit, Qt.Key.Key_Return, down)),
            (lambda down: kit.ptt.pad("x", down)), (lambda down: kit.ptt.pad("a", down))]
    for at, way in enumerate(ways):
        talk = view.talk_key if view.talk_key.isVisible() else view.big_talk
        talk.setFocus()
        way(True)
        assert Mic.made[at].on and view.phase == "listening", at
        kit.after()
        way(False)
        assert settle(lambda: view.phase == "idle") and len(kit.did) == at + 1 and len(Mic.made) == at + 1


def test_a_tap_on_talk_says_to_hold_it(kit):
    view = sv.open(kit)
    view.talk_key.click()
    assert view.phase == "idle" and not Mic.made[0].on and view.word.text() == "HOLD TO TALK" and not kit.did


def test_the_microphone_key_holds_into_the_box(kit):
    view = sv.open(kit)
    view.fill(False)
    settle(seconds=.1)
    QTest.mousePress(view.mic_key, Qt.MouseButton.LeftButton)
    assert view.into_field and "Let go" in view.field.placeholderText()
    kit.after()
    QTest.mouseRelease(view.mic_key, Qt.MouseButton.LeftButton)
    assert settle(lambda: view.field.text() == "tune to 98.8") and not kit.did


def test_closing_him_while_the_key_is_down_shuts_the_microphone(kit):
    view = sv.open(kit)
    key(kit, Qt.Key.Key_F7)
    sv.close(kit)
    assert not Mic.made[0].on and view.phase == "idle"
    kit.after()
    key(kit, Qt.Key.Key_F7, False)
    assert len(Mic.made) == 1 and not kit.ptt.source


# ---- Squelch: a conversation

def test_a_held_conversation_listens_only_while_the_key_is_down_and_drops_the_radio(kit, monkeypatch):
    from ops_gui import squelch_control
    levels = []
    monkeypatch.setattr(squelch_control, "duck", lambda _win, part: levels.append(part), raising=False)
    view = sv.open(kit)
    view.converse()
    settle(seconds=.3)
    assert view.by_turns() and not Parecord.made and view.word.text() == "HOLD TO TALK" and view.state() != sv.him.LISTENING
    assert levels[-1] == sv.IN_CHAT
    key(kit, Qt.Key.Key_F7)
    assert levels[-1] == sv.TALKED_OVER and view.mic_open() and view.word.text() == "MICROPHONE ON"
    for _ in range(5):
        key(kit, Qt.Key.Key_F7, True, repeat=True)
    assert settle(lambda: Parecord.made) and "--device=" not in " ".join(Parecord.made[0].argv)      # the microphone chosen in Settings
    settle(seconds=.2)
    kit.after()
    key(kit, Qt.Key.Key_F7, False)
    assert settle(lambda: kit.did) and Parecord.made[0].code is not None and len(Parecord.made) == len(kit.heard) == 1
    assert kit.heard[0] >= ears.LEAST_TURN * ears.FRAME and view.ears is not None and not view.mic_open()
    settle(seconds=.9)
    assert levels[-1] == sv.IN_CHAT                         # it comes back a little while after
    key(kit, Qt.Key.Key_F7)
    assert settle(lambda: len(Parecord.made) == 2)
    kit.after(.1)
    key(kit, Qt.Key.Key_F7, False)                          # only a tap: nothing is read
    settle(seconds=.3)
    assert len(kit.heard) == 1 and Parecord.made[1].code is not None
    view.converse()
    assert view.ears is None and levels[-1] == 1.0


def test_pressing_opens_and_ends_each_turn(kit):
    kit.settings[ptt.MODE] = ptt.PRESS
    view = sv.open(kit)
    view.converse()
    settle(seconds=.15)
    talk = view.talk_key if view.talk_key.isVisible() else view.big_talk
    assert view.word.text() == "PRESS TALK" and talk.isEnabled() and talk.text() == "Talk"
    talk.click()
    assert view.mic_open() and talk.text() == "Done"
    settle(seconds=.2)
    talk.click()
    assert settle(lambda: kit.did) and not view.mic_open() and view.ears is not None


def test_holding_the_key_stops_him_talking(kit, monkeypatch):
    view = sv.open(kit)
    view.converse()
    view.speak("A long answer.")
    monkeypatch.setattr(view, "talking", lambda: True)
    key(kit, Qt.Key.Key_F7)
    assert view.voice.hushed and view.cut
    view.stop()
    assert view.ears is None


def test_hands_free_still_uses_the_ears_that_wait_for_a_gap(kit, monkeypatch):
    made = []
    monkeypatch.setattr(ears.Ears, "start", lambda self: made.append(self))
    kit.settings[ptt.MODE] = ptt.FREE
    view = sv.open(kit)
    view.converse()
    assert made == [view.ears] and view.mic_open() and not view.by_turns() and view.word.text() == "MICROPHONE ON"
    assert not view.talk_key.isEnabled()
    ptt.choose(kit, ptt.MODE, ptt.HOLD)                     # changed under way: it stops listening the old way at once
    assert view.ears is None and data.load_settings()[ptt.MODE] == ptt.HOLD
    assert made[0].closed or settle(lambda: made[0].closed)


# ---- the ears

def test_a_turn_ends_by_itself_and_a_lost_microphone_says_so():
    class Gone(Parecord):
        def read(self, many):
            return b""
    one = ears.ByTurns(which=lambda name: name, popen=Gone)
    one.start()
    one.begin()
    assert one.heard.get(timeout=2) == ("start", None) and one.heard.get(timeout=2)[0] == "lost"
    settle(lambda: not one.open, 1)
    assert not one.open and not one.speaking()
    with pytest.raises(dictate.DictateError):
        ears.ByTurns(which=lambda name: None).start()


def test_closing_ends_the_turn_and_gives_nothing():
    Parecord.made = []
    one = ears.ByTurns(which=lambda name: name, popen=Parecord)
    one.begin()
    settle(lambda: one.level > 0, 2)
    assert one.loud() > 0 and one.speaking()
    one.close()
    assert settle(lambda: Parecord.made[0].code is not None, 2)
    one.begin()                                             # closed for good
    assert one.heard.qsize() == 1 and len(Parecord.made) == 1


def test_a_turn_holds_what_was_said():
    one = ears.ByTurns(which=lambda name: name, popen=Parecord)
    one.begin()
    settle(seconds=.1)
    one.end()
    one.heard.get(timeout=2)
    kind, samples = one.heard.get(timeout=2)
    assert kind == "said" and samples.dtype == np.dtype("<i2") and set(samples.tolist()) == {2048}


def test_the_panel_says_whether_it_is_listening(kit):
    assert not dictate_panel.listening(kit)
    key(kit, Qt.Key.Key_F7)
    assert dictate_panel.listening(kit)
    kit.close()                                             # the app closing lets go of the key and the microphone
    assert not Mic.made[0].on and not kit.ptt.source
