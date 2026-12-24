"""Squelch's voice, his ears, his drawing, and a conversation with him in the real window with a made-up microphone."""
import io
import json
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtWidgets import QApplication

from ops_agent import dictate, ears, squelch_agent as sa, voice, voice_synth
from ops_gui import dialogs, squelch_body as him, squelch_stage as stage, squelch_view as sv, style
from tests.test_squelch_view import press, settle, win  # noqa: F401


# ---- the voice

def test_sound_settings_are_kept_in_range_and_louder_never_crackles():
    assert voice_synth.SETTINGS == voice.SLIDERS
    assert voice_synth.chosen({"volume": 900, "pitch": -4, "speed": "fast", "tone": float("nan")}) == {
        "volume": 100, "pitch": 0, "speed": 45, "tone": 40, "expression": 40}
    t = np.arange(22050) / 22050
    wave = (np.sin(2 * np.pi * 300 * t) * 6000 + np.sin(2 * np.pi * 3000 * t) * 3000).astype("<i2").tobytes()

    def level(tone, volume):
        x = np.frombuffer(voice_synth.finish(wave, 22050, tone, volume), "<i2") / 32768
        return np.sqrt((x * x).mean()), np.abs(x).max(), np.abs(np.fft.rfft(x))[3000] / np.abs(np.fft.rfft(x))[300]
    quiet, usual, loud = level(50, 0), level(50, 80), level(50, 100)
    assert quiet[0] < usual[0] / 3 < loud[0] / 3 and loud[1] < 1
    assert level(0, 80)[2] < usual[2] < level(100, 80)[2]
    assert voice.settings({"squelch_pitch": 60, "squelch_tone": True, "squelch_speed": "x"}) == {"pitch": 60}


@pytest.mark.parametrize(("sound", "wanted"), [("m", "closed"), ("b", "closed"), ("f", "teeth"), ("\u03b8", "tongue"), ("i\u02d0", "narrow"),
                                               ("\u02c8a", "open"), ("o\u028a", "round"), ("w", "small"), ("\u0259", "mid"), ("_:", "rest")])
def test_each_sound_has_its_own_mouth(sound, wanted):
    assert voice_synth.shape(sound) == wanted and wanted in him.MOUTHS


class Player:
    def __init__(self, *_args, **_keys):
        self.stdin, self.returncode, self.done = io.BytesIO(), None, threading.Event()

    def poll(self):
        return self.returncode

    def wait(self, *_):
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode

    def terminate(self):
        self.returncode = -15

    kill = terminate


def test_the_mouth_follows_the_sound_and_a_hush_stops_both():
    made = (8000, [(0.0, "closed"), (0.2, "open"), (0.4, "rest")], b"\0\0" * 16000)
    speaker = voice.Voice(which=lambda name: "/usr/bin/" + name, popen=Player, make=lambda line, sound: made)
    assert speaker.mouth() == "rest" and speaker.say("Hello there.")
    end = time.monotonic() + 3
    while speaker.playing is None and time.monotonic() < end:
        time.sleep(.005)
    began = speaker.playing[0]
    assert [speaker.mouth(began + at) for at in (-.01, .1, .3, .5)] == ["rest", "closed", "open", "rest"]
    speaker.hush()
    end = time.monotonic() + 1
    while speaker.busy() and time.monotonic() < end:
        time.sleep(.005)
    assert not speaker.busy() and speaker.mouth() == "rest"
    speaker.close()


@pytest.mark.parametrize(("broken", "used", "fault"), [
    ((), ["paplay"], ""), (("paplay",), ["paplay", "pw-play"], ""),
    (("paplay", "pw-play"), ["paplay", "pw-play"], "The voice could not be played with paplay or pw-play. Check the sound output.")])
@pytest.mark.parametrize("starts", [True, False])
def test_a_sound_player_that_fails_gives_way_to_the_next_once(broken, used, fault, starts):
    asked = []

    class Fails(Player):
        def wait(self, *_):
            self.returncode = 1
            return 1

    def popen(argv, **keys):
        name = Path(argv[0]).name
        asked.append(name)
        if name in broken and not starts:
            raise OSError("gone")
        return (Fails if name in broken else Player)(argv, **keys)
    speaker = voice.Voice(which=lambda name: "/usr/bin/" + name, popen=popen, make=lambda line, sound: (8000, [], b"\0\0" * 80))
    speaker._speak(speaker.turn, "Hello.")
    assert asked == used and speaker.fault == fault


def test_a_broken_maker_is_no_voice_rather_than_an_error():
    def ran(out, code=0):
        return lambda *_a, **_k: SimpleNamespace(stdout=out, returncode=code)
    good = json.dumps({"rate": 22050, "mouth": [[0, "open"]]}).encode() + b"\n" + b"\1\0" * 10
    assert voice.make("x", run=ran(good)) == (22050, [(0.0, "open")], b"\1\0" * 10)
    assert voice.make("x", run=ran(good, 1)) is None and voice.make("x", run=ran(b"nonsense")) is None
    assert voice.player(22050, lambda _name: None) is None


# ---- the ears

def speech(seconds, loud=2000):
    t = np.arange(int(16000 * seconds)) / 16000
    return (sum(np.sin(2 * np.pi * f * t) for f in (220, 700, 1500)) / 3 * loud).astype(np.int16)


def room(seconds, loud=12):
    return np.random.default_rng(3).normal(0, loud, int(16000 * seconds)).astype(np.int16)


def hear(sound, talking=False):
    turns, out = ears.Turns(), []
    for at in range(0, len(sound) - ears.FRAME, ears.FRAME):
        found = turns.feed(sound[at:at + ears.FRAME], talking)
        if found is not None:
            out.append((round(at / 16000, 2), found if isinstance(found, str) else len(found) / 16000))
    return out


def test_a_gap_ends_a_turn_and_a_short_pause_does_not():
    found = hear(np.concatenate([room(1), speech(1), room(.4), speech(.6), room(1.5), speech(.5), room(1.5)]))
    assert [kind for _, kind in found if kind == "start"] == ["start"] * 2 and len(found) == 4
    assert 1 < found[0][0] < 1.3 and 2.3 < found[1][1] < 3.6              # the whole of it, with the start kept


def test_a_click_a_hum_and_a_quiet_room_are_not_speech():
    hum = (np.sin(2 * np.pi * 50 * np.arange(32000) / 16000) * 3000).astype(np.int16)
    assert hear(room(3)) == [] and hear(np.concatenate([room(1), speech(.06), room(1)])) == []
    assert hear(np.concatenate([room(1), hum])) == []


def test_talking_over_him_takes_more_than_a_murmur():
    assert hear(np.concatenate([room(1), speech(.2), room(1)]), talking=True) == []
    assert hear(np.concatenate([room(1), speech(1), room(1.5)]), talking=True)[0][1] == "start"


def test_without_the_echo_canceller_he_does_not_listen_to_himself():
    listener = ears.Ears(lambda: True, which=lambda _name: None)
    for at in range(0, 32000, ears.FRAME):
        listener._take(speech(2)[at:at + ears.FRAME])
    assert listener.heard.empty() and listener.loud() == 0
    with pytest.raises(dictate.DictateError):
        listener.start()


# ---- the drawing

UCONSOLE = [("a1", "top", 70), ("a2", "top", 250), ("a3", "top", 410), ("a4", "top", 575), ("a5", "top", 755), ("a6", "top", 960), ("a7", "top", 1200),
            ("audio", "right", 174), ("hdmi", "right", 295), ("charge", "right", 430), ("usb-a", "right", 618), ("usb-c", "left", 463),
            ("ethernet", "left", 621), ("inside", "bottom", 154), ("m2", "bottom", 1126)]


def crossings(lines):
    def cells(points):
        out = set()
        for a, b in zip(points, points[1:], strict=False):
            n = max(abs(a[0] - b[0]), abs(a[1] - b[1]), 1)
            out |= {(round(a[0] + (b[0] - a[0]) * i / n) // 2, round(a[1] + (b[1] - a[1]) * i / n) // 2) for i in range(n + 1)}
        return out
    drawn = {name: cells(points) for name, points in lines.items()}
    names = sorted(drawn)
    return [(a, b) for i, a in enumerate(names) for b in names[i + 1:] if drawn[a] & drawn[b]], drawn


@pytest.mark.parametrize("size", [(1280, 720), (1280, 660), (1024, 600)])
def test_wires_never_cross_each_other_or_him(size):
    view = stage.Stage(None, lambda: him.Look())
    view.resize(*size)
    ports = [(name, edge, round(at * (size[1] / 720 if edge in ("left", "right") else size[0] / 1280))) for name, edge, at in UCONSOLE]
    lines = stage.routes(ports, size, view.case(), view.unit(), view.around())
    crossed, drawn = crossings(lines)
    assert len(lines) == len(ports) and not crossed
    inside, words = view.case().adjusted(6, 6, -6, -6), view.caption_rect()
    for name, cells in drawn.items():
        assert not any(inside.contains(x * 2, y * 2) or words.contains(x * 2, y * 2) for x, y in cells), name
    assert view.caption_rect().top() > view.case().bottom() and view.rect().contains(view.case())


def test_every_state_looks_different_and_keeps_to_its_own_ground():
    from PyQt6.QtGui import QPainter, QPixmap
    seen = {}
    for state in him.WORDS:
        pm = QPixmap(700, 560)
        pm.fill(Qt.GlobalColor.black)
        p = QPainter(pm)
        inks = him.colours(style.TOKENS["dark"], style.MUTED["dark"])
        case = QRect(110, 110, him.WIDE * 4, him.HIGH * 4)
        stage.draw_moving(p, case, 4, inks, him.Look(state, 5, "open", .6))
        p.end()
        picture = pm.toImage()
        seen[state] = bytes(picture.constBits().asarray(picture.sizeInBytes()))
        allowed = [r.translated(case.topLeft()) for r in him.moving(4)] + [QRect(case.left(), case.top() - 3, 160, 32)]
        strays = [(x, y) for y in range(0, 560, 4) for x in range(0, 700, 4)
                  if picture.pixelColor(x + 1, y + 1).rgb() & 0xffffff and not any(r.contains(x + 1, y + 1) for r in allowed)]
        assert not strays, (state, strays[:5])
    assert len(set(seen.values())) == len(him.WORDS)


def test_dots_run_only_where_something_moves_and_the_way_it_moves(win):
    win.settings["reduce_motion"] = False
    view = sv.open(win)
    view.fill(True)
    glow = win.edge_overlay
    stg, now = view.stage, [100.0]
    stg.clock = lambda: now[0]
    names = [port[0] for port in stg.ports()]
    assert names
    glow.activity = {name: set() for name in names}
    stg.build()
    assert stg.find_dots(him.Look()) == []
    glow.activity[names[0]] = {"in"}
    stg.build()
    parts, length, _colour, _joined = stg.wires[names[0]]
    assert length > 100

    def lead():
        dots = [d for d in stg.find_dots(him.Look()) if d[2] == 2 * stg.unit()]
        end = parts[-1][2]
        return min(abs(x - end[0]) + abs(y - end[1]) for x, y, *_ in dots)
    now[0] = 0.02
    first = stg.find_dots(him.Look())
    now[0] = 0.04
    assert stg.find_dots(him.Look()) != first and lead() >= 0
    assert len(stg.find_dots(him.Look(him.THINKING))) > len(first)      # his own thoughts run in along every wire
    still = him.Look(him.THINKING, 0, "rest", 0, True)
    before = stg.find_dots(still)
    now[0] = 9
    assert stg.find_dots(still) == before


# ---- a conversation

class Ears:
    made = []

    def __init__(self, talking, playing=lambda: 0.0):
        self.talking, self.playing, self.heard, self.on = talking, playing, queue.Queue(), False
        Ears.made.append(self)

    def start(self):
        self.on = True

    def loud(self):
        return .5

    def speaking(self):
        return False

    def close(self):
        self.on = False


@pytest.fixture
def chat(win, monkeypatch):  # noqa: F811
    Ears.made = []
    monkeypatch.setattr(ears, "Ears", Ears)
    monkeypatch.setattr(ears, "words", lambda said: said)                # the made-up ears hand over words, not sound
    view = sv.open(win)
    view.converse()
    return view


def say(view, words):
    Ears.made[-1].heard.put(("start", None))
    Ears.made[-1].heard.put(("said", words))


def test_a_conversation_takes_turns_until_it_is_ended(win, chat):  # noqa: F811
    assert Ears.made[0].on and chat.state() == him.LISTENING and chat.word.text() == "MICROPHONE ON" and not chat.talk_key.isEnabled()
    say(chat, "tune to 98.8")
    assert settle(lambda: win.did == [("tune", {"mhz": 98.8})] and chat.phase == "idle")
    assert Ears.made[0].on and chat.voice.said[-1] == "Did tune."
    say(chat, "")                                                         # only a noise
    settle(seconds=.4)
    assert len(win.did) == 1 and chat.reading == 0
    say(chat, "Goodbye Squelch.")
    assert settle(lambda: chat.ears is None) and settle(lambda: not Ears.made[0].on) and chat.voice.said[-1] == "Bye for now."


def test_talking_over_him_stops_him(win, chat):  # noqa: F811
    chat.speak("A long answer.")
    chat.voice.busy = lambda: chat.voice.hushed == 0
    assert chat.state() == him.TALKING and Ears.made[0].talking()
    say(chat, "stop")
    assert settle(lambda: chat.voice.hushed) and settle(lambda: chat.lines[-1].text() == "stop")
    assert win.did == [] and Ears.made[0].on                              # hushed, and the radio was left alone


def test_more_words_while_he_thinks_join_the_question(chat, monkeypatch):
    asked, go = [], threading.Event()

    def ask(text, _choice, job, *_rest):
        asked.append((text, job))
        go.wait(3) if len(asked) == 1 else None
        return sa.Reply(True, "Because.", sa.LOCAL)
    monkeypatch.setattr(sa, "ask", ask)
    say(chat, "why is the sky blue")
    assert settle(lambda: asked and chat.phase == "asking")
    say(chat, "and what about on Mars")
    assert settle(lambda: len(asked) == 2 and chat.phase == "idle")
    go.set()
    assert asked[0][1].stopped.is_set() and asked[1][0] == "why is the sky blue. and what about on Mars"
    settle(seconds=.2)
    assert [line.text() for line in chat.lines].count("Because.") == 1
    chat.submit("what about now")
    assert settle(lambda: len(asked) == 3) and asked[2][1].earlier == (("why is the sky blue. and what about on Mars", "Because."),)


def test_silence_and_closing_both_switch_the_microphone_off(win, chat):  # noqa: F811
    chat.stirred -= sv.SILENCE_S + 1
    assert settle(lambda: chat.ears is None and not Ears.made[0].on) and "microphone off" in chat.lines[-1].text()
    chat.converse()
    assert Ears.made[1].on
    press(win, Qt.Key.Key_Escape)
    assert settle(lambda: not Ears.made[1].on) and sv.opened(win) is None


def test_a_lost_microphone_is_said_once(chat):
    Ears.made[0].heard.put(("lost", "The microphone stopped."))
    assert settle(lambda: chat.ears is None) and chat.lines[-1].text() == "The microphone stopped." and chat.state() == him.ERROR


def test_dictation_fills_the_box_and_sends_nothing(win):  # noqa: F811
    view = sv.open(win)
    view.field.setText("please")
    view.mic_key.click()
    assert view.phase == "listening" and view.into_field and not view.talk_key.isEnabled()
    view.mic_key.click()
    assert settle(lambda: view.field.text() == "please tune to 98.8") and view.phase == "idle" and not win.did
    assert QApplication.focusWidget() is view.field


def test_the_face_alone_can_be_worked_with_the_dpad_and_is_remembered(win):  # noqa: F811
    view = sv.open(win)
    view.face_key.click()
    assert view.stage.isVisible() and not view.chat.isVisible() and win.settings["squelch_full"] is True
    assert QApplication.focusWidget() is view.big_chat
    for way in ("left", "right", "right", "up", "down"):
        view.act(way)
        assert QApplication.focusWidget() in view.big_keys()
    sv.close(win)
    assert sv.opened(win) is None and sv.open(win).stage.isVisible()
    press(win, Qt.Key.Key_H, "h")                                         # typing brings the words back
    assert view.chat.isVisible() and not view.stage.isVisible() and view.field.text() == "h"


def test_the_keys_fade_when_nothing_moves_and_his_face_comes_down_to_the_middle(win):  # noqa: F811
    from PyQt6.QtCore import QEvent, QPointF
    from PyQt6.QtGui import QMouseEvent
    win.settings["squelch_head"], was = True, win.settings.get("reduce_motion")
    win.settings["reduce_motion"] = False
    view = sv.open(win)
    view.fill(True)
    head = view.head
    head.build()
    assert view.stage is head and head.sunk == 0 and not view.faded() and not view.veil.isVisible()
    high, brain, roots, mouth = head.eyes()[0].top(), head.brain(), head.roots(), head.mouth_rect()
    view.moved = time.monotonic() - sv.KEYS_STAY - 1
    view.tick()
    assert head.sink_to == 1
    for _ in range(3):                                                     # a frame may go on drawing him afresh
        head.step()
        if head.sunk:
            break
    assert view.veil.isVisible() and 0 < view.veil.part < 1 and not view.veil.mask().isEmpty()      # going, square by square
    assert all(view.veil.geometry().contains(key.geometry()) for key in view.big_keys())
    for _ in range(8):
        head.step()
    assert view.faded() and not view.veil.isVisible() and not view.ring.isVisible()
    assert not any(view.rect().intersects(key.geometry()) for key in view.big_keys())
    assert view.data_key in view.big_keys() and not view.rect().intersects(view.data_key.geometry())       # Data goes with the rest
    low, u = head.eyes()[0].top(), head.unit()
    assert low > high and abs(head.case().top() + head.drop() + 27 * u - head.height() // 2) <= 1      # in the middle now
    assert head.brain() == brain and head.roots().left() == roots.left() and head.mouth_rect().top() - mouth.top() == low - high
    assert head.caption_rect().bottom() < head.height() and head.caption_rect().top() > head.mouth_rect().top()
    focus = QApplication.focusWidget()
    press(win, Qt.Key.Key_Return)                                          # the first press only brings them back
    assert view.stage is head and view.stage.isVisible() and QApplication.focusWidget() is focus and head.sink_to == 0
    for _ in range(8):
        head.step()
    assert not view.faded() and head.eyes()[0].top() == high and not view.veil.isVisible()
    assert all(view.rect().contains(key.geometry()) for key in view.big_keys())
    view.moved = time.monotonic() - sv.KEYS_STAY - 1                       # and so does the trackball
    view.tick()
    for _ in range(8):
        head.step()
    assert view.faded()
    at = QPointF(300, 300)
    QApplication.sendEvent(head, QMouseEvent(QEvent.Type.MouseMove, at, head.mapToGlobal(at), Qt.MouseButton.NoButton,
                                             Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    assert head.sink_to == 0
    win.settings["reduce_motion"] = True                                   # with Reduce motion they go and come at once
    try:
        head.step()
        assert head.sunk == 0
        view.moved = time.monotonic() - sv.KEYS_STAY - 1
        view.tick()
        head.step()
        assert view.faded()
    finally:
        win.settings["reduce_motion"] = was
    view.swap_key.click()                                                  # all of him keeps his keys
    assert view.stage is view.whole and not view.faded() and all(view.rect().contains(key.geometry()) for key in view.big_keys())
    view.moved = time.monotonic() - sv.KEYS_STAY - 1
    view.tick()
    assert head.sink_to == 0
    view.swap_key.click()
    sv.close(win)


# ---- setting up

def test_an_assistant_that_is_not_ready_offers_the_way_there(win, monkeypatch):  # noqa: F811
    asked, went = [], []
    monkeypatch.setattr(dialogs, "confirm", lambda _p, text, title, **_k: asked.append((title, text)) or True)
    monkeypatch.setattr(dialogs, "menu", lambda _p, options, *_a, **_k: [value for _label, value in options][0])
    monkeypatch.setattr(sv, "go_to_setup", lambda _win, what: went.append(what))
    view = sv.open(win)
    for reply in (sa.Reply(False, sa.NEEDS_SIGN_IN["claude"], "claude", setup="claude"), sa.Reply(False, sa.NO_LOCAL, setup=sa.LOCAL),
                  sa.Reply(False, sa.NOBODY, setup=sa.ANY)):
        view.replied(reply)
    assert went == ["claude", "local", "local"] and [title for title, _ in asked] == ["Set up Claude Code?", "Set up Local AI?"]
    monkeypatch.setattr(sa, "state", lambda name: "missing")
    view.picker.setCurrentIndex(view.picker.findData("codex"))            # choosing it is enough to be asked
    assert settle(lambda: went[-1] == "codex")
    monkeypatch.setattr(dictate, "engine", lambda: None)
    view.talk()
    assert went[-1] == sv.SPEECH and view.phase == "idle"


def test_each_setup_goes_to_the_right_place(win, monkeypatch):  # noqa: F811
    went = []
    monkeypatch.setattr(win, "open_tab", lambda name: went.append(name), raising=False)
    monkeypatch.setattr(win, "show_decoder_feature", went.append, raising=False)
    monkeypatch.setitem(win.pages, "AI Console", SimpleNamespace(set_up=lambda name: went.append("set up " + name)))
    for what in ("local", sv.SPEECH, "claude"):
        sv.open(win)
        sv.go_to_setup(win, what)
        assert sv.opened(win) is None
    assert went == ["localai", "Media", "AI Console", "set up claude"]


def test_who_is_told_to_set_up_what():
    how = dict(local=lambda *_a: None, quiet=lambda: False, allowed=("claude", "codex"))
    assert sa.ask("why", sa.LOCAL, model_of=lambda: None, **how).setup == sa.LOCAL
    passed = sa.ask("why", sa.LOCAL, model_of=lambda: ("llama", "m"), **how)
    assert passed.text == sa.PASSED and not passed.setup
    assert sa.ask("why", sa.CLAUDE, state_of=lambda _n: "signed-out", **how).setup == sa.CLAUDE
    assert sa.ask("why", sa.AUTO, state_of=lambda _n: "missing", model_of=lambda: None, **how).setup == sa.ANY
    assert not sa.ask("why", sa.AUTO, state_of=lambda _n: "signed-out", model_of=lambda: ("llama", "m"), **how).setup


def test_the_question_carries_what_went_before_and_the_guard_still_holds():
    earlier = (("turn on GPS", "GPS is on."),)
    assert sa.framed("why") == "why"
    assert sa.framed("turn it off", earlier, "Be brief.").splitlines() == [
        "The owner's guidance: Be brief.", "Just before this. They said: turn on GPS You said: GPS is on.", "Now they say: turn it off"]
    assert sa.read_local("DO: turn off GPS", "turn it off", (), earlier).action[0] == "rail"
    assert sa.read_local("DO: turn off GPS", "turn it off") is None
    assert sa.read_local("DO: turn off LORA", "turn it off", (), earlier) is None
    assert sa.read_local("DO: tune to 101.1 MHz", "tune it", (), (("tune to 98.8", "Done."),)) is None


def test_a_sudden_voice_over_him_is_heard_at_once():
    turns = ears.Turns()
    noisy = np.concatenate([room(1), room(.2, 3000), speech(1.2)])           # a hiss first, as in "stop"
    found = [turns.feed(noisy[at:at + ears.FRAME], at > 16000) for at in range(0, len(noisy) - ears.FRAME, ears.FRAME)]
    assert "start" in [f for f in found if isinstance(f, str)] and turns.room < 60


def test_the_local_model_never_guesses_live_facts_and_may_forget_the_word_say():
    said = "SAY: The temperature outside is 72 degrees."
    assert sa.read_local(said, "how hot is it outside") is None and sa.read_local("SAY: It is 1.", "what is the battery level") is None
    plain = "An antenna picks up radio waves."
    assert sa.read_local(plain, "What is an antenna for?").text == plain
    assert sa.read_local("DO: status", "how hot is it outside") is None and sa.read_local("DO: status", "how is the battery doing").action
    assert sa.read_local(plain, "text my brother") is None and sa.read_local("I turned it off.", "what is on") is None
    assert sa.turns((("turn on GPS", "GPS is on."), ("why", "Because."))) == [
        {"role": "user", "content": "turn on GPS"}, {"role": "assistant", "content": "DO: turn on GPS"},
        {"role": "user", "content": "why"}, {"role": "assistant", "content": "SAY: Because."}]


def test_the_battery_comes_first_when_it_is_known():
    from ops_gui import squelch_control
    win = SimpleNamespace(snap={"power": {"capacity": 82, "status": "Charging", "direction": "charging"}})
    assert squelch_control.battery_words(win) == "The battery is at 82 percent and charging."
    win.snap = {}
    assert squelch_control.battery_words(win) == ""


def test_only_what_changed_is_painted_again():
    inks, case = him.colours(style.TOKENS["dark"], style.MUTED["dark"]), QRect(50, 90, him.WIDE * 4, him.HIGH * 4)
    one, two = (him.squares(case, 4, inks, him.Look(him.TALKING, 1, mouth)) for mouth in ("open", "closed"))
    assert one[him.arms] == two[him.arms] and one[him.head] != two[him.head]


def test_the_voice_sliders_are_saved_and_can_be_reset(win, monkeypatch):  # noqa: F811
    from PyQt6.QtWidgets import QPushButton, QSlider

    from ops_gui import data
    said = []
    monkeypatch.setattr(voice, "Voice", lambda sound: SimpleNamespace(hush=lambda: None, say=lambda text: said.append((text, sound()))))
    win.goto_settings("Accessibility")
    QApplication.processEvents()
    sliders = {s.accessibleName(): s for s in win.findChildren(QSlider)}
    assert sliders["Voice volume"].value() == 80 and "squelch_pitch" not in data.load_settings()
    sliders["Voice pitch"].setValue(70)
    assert settle(lambda: data.load_settings().get("squelch_pitch") == 70, 3)
    keys = {b.text(): b for b in win.findChildren(QPushButton) if b.text() in ("Listen", "Reset")}
    keys["Listen"].click()
    assert said[-1][1]["pitch"] == 70
    keys["Reset"].click()
    assert data.load_settings()["squelch_pitch"] == 45 and said[-1][1]["pitch"] == 45


# ---- hearing over a radio

def test_words_come_from_the_plain_microphone_unless_he_was_talking():
    listener, talking = ears.Ears(lambda: talking[0]), [False]
    listener.clear, listener.plain = True, __import__("collections").deque(maxlen=2000)
    sound = np.concatenate([room(1), speech(1), room(1.5)])
    for over_him in (False, True):
        talking[0] = over_him
        for at in range(0, len(sound) - ears.FRAME, ears.FRAME):
            listener.plain.append(np.full(ears.FRAME, 7, "<i2"))
            listener._take(sound[at:at + ears.FRAME])
            talking[0] = over_him and listener.heard.empty()
        assert listener.heard.get()[0] == "start"
        kind, samples = listener.heard.get()
        assert kind == "said" and len(samples) > 16000 and bool((samples == 7).all()) is not over_him
    assert not listener.speaking()


def test_a_quiet_recording_is_brought_up_and_its_offset_removed(tmp_path):
    import wave
    path = str(tmp_path / "quiet.wav")

    def write(samples):
        with wave.open(path, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(samples.astype("<i2").tobytes())

    def read():
        with wave.open(path, "rb") as sound:
            return np.frombuffer(sound.readframes(sound.getnframes()), "<i2").astype(float)
    write(speech(1, 600) + 1000)
    dictate.louder(path)
    assert abs(read().mean()) < 20 and 9000 < np.abs(read()).max() < 32001
    write(np.zeros(16000))
    dictate.louder(path)
    assert not read().any()
    dictate.louder(str(tmp_path / "missing.wav"))                         # nothing to do, and no error


def test_the_radio_gives_way_to_the_person(win, chat, monkeypatch):  # noqa: F811
    import ops_gui.squelch_control as control
    levels = []
    monkeypatch.setattr(control, "duck", lambda _win, part: levels.append(part), raising=False)
    chat.duck()
    monkeypatch.setattr(Ears.made[0], "speaking", lambda: True)
    chat.duck()
    chat.ask_aloud("Shall I turn the GPS rail on?", lambda _yes: None)
    chat.duck()
    chat.converse()
    assert [levels[0], levels[1], levels[2], levels[-1]] == [sv.IN_CHAT, sv.TALKED_OVER, sv.YES_OR_NO, 1.0] and chat.pending is None
    assert 0 < sv.YES_OR_NO < sv.TALKED_OVER < sv.HIS_TURN < sv.IN_CHAT < 1


def test_the_radio_waits_a_moment_before_it_comes_back(win, chat, monkeypatch):  # noqa: F811
    import ops_gui.squelch_control as control
    chat.timer.stop()
    levels, now, person, his = [], [1000.0], [False], [False]
    monkeypatch.setattr(control, "duck", lambda _win, part: levels.append(part), raising=False)
    monkeypatch.setattr(sv, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(Ears.made[0], "speaking", lambda: person[0])
    monkeypatch.setattr(chat, "talking", lambda: his[0])

    def after(seconds, someone=False, him_too=False):
        now[0] += seconds
        person[0], his[0] = someone, him_too
        chat.duck()
        return levels[-1]
    assert after(1) == sv.IN_CHAT and after(.1, True) == sv.TALKED_OVER                    # down at once
    assert after(.2) == sv.TALKED_OVER and after(.1, True) == sv.TALKED_OVER               # a gap between words
    assert after(sv.HOLD_S - .1) == sv.TALKED_OVER and after(.2) == sv.IN_CHAT
    assert after(.1, False, True) == sv.HIS_TURN and after(.1, True, True) == sv.TALKED_OVER
    assert after(.1) == sv.TALKED_OVER
    chat.duck(over=True)
    assert levels[-1] == 1.0                                                              # finished, so no waiting


def test_the_radio_drops_for_his_voice_outside_a_conversation_and_returns_on_closing(win, monkeypatch):  # noqa: F811
    import ops_gui.squelch_control as control
    levels = []
    monkeypatch.setattr(control, "duck", lambda _win, part: levels.append(part), raising=False)
    view = sv.open(win)
    view.timer.stop()
    monkeypatch.setattr(view, "talking", lambda: True)
    view.duck()
    assert levels[-1] == sv.HIS_TURN
    view.stop()
    assert levels[-1] == 1.0


def test_the_radio_choice_scales_the_levels_and_is_saved(win, chat):  # noqa: F811
    from PyQt6.QtWidgets import QComboBox

    from ops_gui import data
    assert "squelch_radio" in data.SETTINGS_SCHEMA and chat.radio_wanted() == sv.IN_CHAT
    win.goto_settings("Accessibility")
    QApplication.processEvents()
    box = next(b for b in win.findChildren(QComboBox) if b.accessibleName() == "Radio under the conversation")
    assert box.currentText() == "Balanced" and "squelch_radio" not in data.load_settings()
    levels = {}
    for name in ("Loud", "Quiet"):
        box.setCurrentText(name)
        assert data.load_settings()["squelch_radio"] == name.lower()
        view = sv.open(win)
        view.ears = Ears(lambda: False)
        levels[name] = view.radio_wanted()
    assert levels == {"Loud": sv.IN_CHAT * 1.6, "Quiet": sv.IN_CHAT * .5}
    win.settings["squelch_radio"] = ["odd"]
    assert sv.saved_radio(win.settings) == "balanced"


def test_his_ears_are_told_how_loud_the_kit_is(win, chat, monkeypatch):  # noqa: F811
    import ops_gui.squelch_control as control
    monkeypatch.setattr(control, "sounding", lambda _win: .05, raising=False)
    chat.duck()
    assert Ears.made[0].playing() == pytest.approx(.05)
    monkeypatch.setattr(chat, "talking", lambda: True)
    win.settings["squelch_volume"] = 40
    assert Ears.made[0].playing() == pytest.approx(.05 + sv.VOICE_LOUDNESS / 2)


def gated(sound, played, talking=False, leak=ears.LEAK):
    """The moments at which something starts, in a microphone hearing `sound` while the kit plays at `played`."""
    turns, starts = ears.Turns(), []
    turns.leak = leak
    for i, at in enumerate(range(0, len(sound) - ears.FRAME, ears.FRAME)):
        if isinstance(turns.feed(sound[at:at + ears.FRAME], talking, played(at / 16000) if callable(played) else played), str):
            starts.append(i / 50)
    return starts


@pytest.mark.parametrize("leak", [ears.LEAK, ears.PLAIN_LEAK])
def test_a_radio_alone_is_not_a_person_and_a_voice_over_it_is(leak):
    played = .06
    in_mic = played * leak * .8 / .41                                     # speech() has a level of .41 of its size
    radio = np.concatenate([room(1), speech(3, in_mic)])
    assert gated(radio, 0.0, leak=leak), "the radio would have counted"
    assert gated(radio, lambda t: played if t >= 1 else 0.0, leak=leak) == []
    both = radio.astype(int)
    both[32000:48000] += speech(1, in_mic * 5)
    starts = gated(both, lambda t: played if t >= 1 else 0.0, leak=leak)
    assert len(starts) == 1 and 2 < starts[0] < 2.4


def test_the_radio_coming_back_up_is_not_a_person_even_where_it_is_louder_than_expected():
    loud = ears.LEAK * 2                                                  # this room lets in twice what was allowed for
    low, high = .03, .12
    sound = np.concatenate([speech(6, low * loud / .41), speech(2, high * loud / .41)])
    turns = ears.Turns()
    turns.room = low * loud                                               # learned while it was low
    found = [turns.feed(sound[at:at + ears.FRAME], False, low if at < 96000 else high) for at in range(0, len(sound), ears.FRAME)]
    assert not any(isinstance(f, str) for f in found)


def test_his_own_voice_does_not_stop_him_and_a_louder_person_does():
    played = sv.VOICE_LOUDNESS
    own = speech(3, played * ears.LEAK / .41)
    assert gated(np.concatenate([room(1), own]), lambda t: played if t >= 1 else 0.0, True) == []
    both = own.astype(int)
    both[16000:] += speech(2, 4000)
    assert gated(both, played, True)


class Process:
    """A made-up program: `sound` is all it will ever put out."""

    def __init__(self, argv, sound=b""):
        self.argv, self.stdout, self.ended = argv, io.BytesIO(sound), 0

    def poll(self):
        return 0 if self.ended else None

    def send_signal(self, _signal):
        self.ended += 1

    def wait(self, _seconds=None):
        return 0


@pytest.mark.parametrize("case", ["works", "no pipewire", "never ready", "no pactl", "will not start"])
def test_the_echo_canceller_is_used_once_when_it_is_there_and_never_missed(case, monkeypatch):
    monkeypatch.setattr(ears, "CANCEL_WAIT_S", .15)
    made, asked = [], []

    def popen(argv, **_options):
        if case == "will not start" and argv[0] == "pipewire":
            raise OSError("no")
        made.append(Process(argv, bytes(ears.FRAME * 2 * 30)))
        return made[-1]

    def run(argv, **_options):
        asked.append(argv)
        if case == "no pactl":
            raise FileNotFoundError(argv[0])
        return SimpleNamespace(stdout=ears.SOURCE.encode() if case == "works" else b"alsa_input.usb")
    listener = ears.Ears(which=lambda name: None if case == "no pipewire" and name == "pipewire" else name, popen=popen, run=run)
    ready = []
    monkeypatch.setattr(listener, "_take", lambda _frame: ready.append([p.ended for p in made if p.argv[0] == "pipewire"]))
    listener._listen()
    filters = [p for p in made if p.argv[0] == "pipewire"]
    recorders = [p for p in made if p.argv[0] == "parecord"]
    assert len(filters) == (0 if case in ("no pipewire", "will not start") else 1) and all(p.ended == 1 for p in made)
    assert listener.clear is (case == "works") and listener.folder is None
    assert ["--device=" + ears.SOURCE in p.argv for p in recorders] == ([False, True] if case == "works" else [False])
    assert ready and ready[0] == ([0] if case == "works" else [1] * len(filters))          # a failed one is gone before listening
    assert listener.turns.leak == (ears.LEAK if case == "works" else ears.PLAIN_LEAK)
    assert all(argv[1:] == ["list", "short", "sources"] for argv in asked)                 # it never changes a sound setting
    assert [kind for kind, _ in list(listener.heard.queue)] == ["lost"]                    # only as the made-up microphone ran out


@pytest.mark.parametrize(("words", "want"), [("Yes.", True), ("Yeah, go ahead", True), ("OK", True), ("No", False), ("No thanks", False),
                                             ("Yes, no, don't", False), ("Stop", False)])
def test_a_yes_or_a_no_is_taken_by_voice(win, chat, words, want):  # noqa: F811
    got = []
    chat.ask_aloud("This drops the keyboard. " * 12 + "Shall I turn the USB rail off?", got.append)
    assert chat.voice.said[-1].endswith("rail off?") and chat.state() == him.LISTENING       # never cut short
    say(chat, words)
    assert settle(lambda: got) and got == [want] and win.did == [] and chat.pending is None


def test_an_unclear_answer_is_asked_once_more_and_silence_is_not_a_yes(win, chat):  # noqa: F811
    got = []
    chat.ask_aloud("Shall I?", got.append)
    say(chat, "the news at ten")
    assert settle(lambda: chat.voice.said[-1] == "Was that a yes or a no?") and got == []
    say(chat, "and now the weather")
    assert settle(lambda: got) and got == [None]
    chat.ask_aloud("Shall I?", got.append)
    chat.pending[1] = 0
    assert settle(lambda: len(got) == 2) and got[1] is None
    chat.ask_aloud("Shall I?", got.append)
    sv.close(win)
    assert got == [None] * 3 and win.did == []


def test_an_assistant_is_told_the_words_were_heard_and_may_stay_quiet(chat, monkeypatch):
    asked = []
    monkeypatch.setattr(sa, "ask", lambda text, _choice, job, *_rest: asked.append((text, job.spoken)) or sa.Reply(True, "Not for me.", sa.CLAUDE))
    chat.speak("Hello.")
    before = len(chat.voice.said)
    say(chat, "and that was the shipping forecast")
    assert settle(lambda: asked and chat.phase == "idle") and asked == [("and that was the shipping forecast", True)]
    assert len(chat.voice.said) == before and chat.lines[-1].text() == "and that was the shipping forecast"
    chat.submit("why is the sky blue")                                    # typed words are taken as they are
    assert settle(lambda: len(asked) == 2 and chat.phase == "idle") and asked[1][1] is False
    assert sa.NOT_ME in sa.framed("x", spoken=True) and sa.NOT_ME not in sa.framed("x")


# ---- his voice, and just his face

def test_his_voice_is_one_key_away_and_never_starts_at_nothing(win):  # noqa: F811
    view = sv.open(win)
    assert view.voice_key.text() == "Voice on" == view.big_voice.text()
    view.voice_key.click()
    assert view.voice_key.text() == "Voice off" == view.big_voice.text() and win.settings["squelch_voice"] is False
    view.voice_key.click()
    assert view.voice.said[-1] == "You can hear me now." and win.settings["squelch_voice"] is True
    argv = voice.player(22050, lambda name: "/usr/bin/" + name)
    assert "--volume=65536" in argv and any(a.startswith("--client-name=") for a in argv)


def test_the_swap_between_his_face_and_all_of_him_is_kept(win):  # noqa: F811
    view = sv.open(win)
    view.face_key.click()
    assert view.stage is view.whole
    view.swap_key.click()
    assert view.stage is view.head and view.head.isVisible() and not view.whole.isVisible() and win.settings["squelch_head"] is True
    assert all(key.isVisible() and view.rect().contains(key.geometry()) for key in view.big_keys())
    sv.close(win)
    assert sv.open(win).head.isVisible()


@pytest.mark.parametrize("size", [(1280, 720), (1280, 480), (1024, 600)])
def test_wires_into_his_brain_never_cross_or_reach_his_eyes_or_mouth(size):
    from ops_gui import squelch_head as head
    view = head.Head(None, lambda: him.Look())
    view.resize(*size)
    ports = [(name, edge, round(at * (size[1] / 720 if edge in ("left", "right") else size[0] / 1280))) for name, edge, at in UCONSOLE]
    lines = head.into_brain(ports, size, view.roots(), view.case(), view.unit())
    crossed, drawn = crossings(lines)
    kept = [*view.eyes(), view.mouth_rect()]
    assert len(lines) == len(ports) and not crossed and all(view.rect().contains(part) for part in (view.case(), view.brain(), *kept))
    assert view.unit() * head.HIGH > size[1] * .55 and view.caption_rect().top() >= kept[0].bottom() and view.caption_rect().bottom() < size[1] - 84
    assert not any(part.intersects(view.plate_rect()) for part in kept) and not kept[2].intersects(view.caption_rect())
    for name, cells in drawn.items():
        assert not any(part.contains(x * 2, y * 2) for x, y in cells for part in kept), name


def face_view(look, words="", wave=()):
    from ops_gui import squelch_head as head
    now = [look, words, wave]
    view = head.Head(None, lambda: now[0], signal=lambda: now[1], wave=lambda: now[2])
    view.resize(1280, 720)
    view.words = words
    view.look = look
    view.build()
    return view, now


def test_the_station_is_on_a_plate_and_his_mouth_still_moves():
    quiet, _ = face_view(him.Look())
    view, _now = face_view(him.Look(), "98.8 MHz WFM", (1.0, .5) * 6)
    loud = view.squares["mouth"]
    assert loud != quiet.squares["mouth"]
    before, after = quiet.grab().toImage(), view.grab().toImage()
    box = view.plate_rect()
    assert before.copy(box) != after.copy(box)
    view.wave = lambda: (.1,) * 12
    assert view.parts(view.look)["mouth"] != loud           # it follows the sound itself
    view.wave = lambda: ()                                  # a station whose sound is out of reach: a gentle roll
    rolled = set()
    for view.steps in range(0, 60, 6):
        rolled.add(tuple(view.parts(view.look)["mouth"]))
    assert len(rolled) > 4


def test_his_mouth_follows_the_radio_while_he_listens_too():
    quiet, _ = face_view(him.Look(him.LISTENING))
    view, _now = face_view(him.Look(him.LISTENING), "98.8 MHz WFM", (1.0, .5) * 6)
    playing = view.squares["mouth"]
    assert playing != quiet.squares["mouth"] and {square[4] for square in playing} == {square[4] for square in quiet.squares["mouth"]}
    assert view.parts(him.Look(him.LISTENING, level=1.0))["mouth"] != playing            # and a voice in the room still shows


def test_the_plate_says_when_the_receiver_is_not_answering():
    engine = SimpleNamespace(audio_enabled=True, pending_freq=None, freq_mhz=98.8, modulation="WFM", link_state="ok")
    window = SimpleNamespace(pages={"SDR": SimpleNamespace(sdr=engine)})
    words = {}
    for engine.link_state in ("ok", "retrying", "lost"):
        words[engine.link_state] = sv.on_air(window)
    assert "98.8" in words["ok"] and words["retrying"].endswith("waiting for the SDR") and words["lost"].endswith("SDR not answering")


def test_every_lip_shape_is_its_own_with_or_without_a_radio():
    from ops_gui import squelch_head as head
    seen = set()
    for name in (*him.MOUTHS, "never heard of"):
        view, _ = face_view(him.Look(him.TALKING, 5, name), "98.8 MHz WFM", (1.0,) * 12)
        seen.add(tuple(view.squares["mouth"]))
        area = view.mouth_rect()
        assert all(area.contains(QRect(*square[:4])) for square in view.squares["mouth"]), name
    assert len(seen) == len(him.MOUTHS) and set(head.MOUTHS) | {"rest"} == set(him.MOUTHS)


def test_the_brain_stays_dim_lights_now_and_then_and_never_meets_his_eyes(monkeypatch):
    from PyQt6.QtGui import QColor
    from ops_gui import squelch_head as head
    view, _ = face_view(him.Look())
    lit = []
    for view.steps in range(1750):
        lit += view.flashes(view.look)[:1]
    assert 60 <= len(lit) <= 150 and len({fold for fold, _ in lit}) >= 4      # about ten short ones in 70 seconds
    assert view.flashes(him.Look(still=True)) == [] == view.flashes(him.Look(him.ASLEEP))
    for theme in ("dark", "light"):
        monkeypatch.setattr(style, "_MODE", theme)
        for state in (him.READY, him.THINKING, him.LISTENING, him.ERROR):
            view.flashes = lambda look: [(n, 1.0) for n in range(6)]
            eye = style.TOKENS[theme]["text"]
            view.ink = him.colours(style.TOKENS[theme], style.MUTED[theme])
            for *_square, ink in view.parts(him.Look(state))["brain"]:
                assert abs(QColor(eye).lightness() - QColor.fromRgba(ink).lightness()) > 90
            view.ink = view.inks()
    assert head.REST < head.FLASH <= .6


def test_the_hollow_only_ever_gets_darker_with_no_edge_round_it(monkeypatch):
    for theme in ("dark", "light"):
        monkeypatch.setattr(style, "_MODE", theme)
        view, _ = face_view(him.Look())
        image, case, u = view.grab().toImage(), view.case(), view.unit()
        page = image.pixelColor(case.left() + 2, case.bottom() - 2).lightness()
        column = [image.pixelColor(x, y).lightness() for x in (case.left() + 15 * u, case.left() + 83 * u) for y in range(case.top() + 4 * u, case.top() + 33 * u)]
        assert max(column) <= page + 1 and min(column) < page


def features(look):
    """{ink: the squares of it} of his whole face at one pixel a unit."""
    inks = him.colours(style.TOKENS["dark"], style.MUTED["dark"])
    pen = him.List(0, 0, 10, inks)
    him.face(pen, look)
    return {name: [QRect(*square[:4]) for square in pen.kept if square[4] == ink.rgba()] for name, ink in inks.items()}


def test_his_nose_is_between_his_eyes_and_mouth_and_moves_with_his_mood():
    seen = {}
    for state in him.WORDS:
        for tick in range(0, 120):
            for mouth in him.MOUTHS if state == him.TALKING else ("rest",):
                pen = him.List(0, 0, 10, him.colours(style.TOKENS["dark"], style.MUTED["dark"]))
                him.nose(pen, him.Look(state, tick, mouth), him.MOUTH_X + .5, 26)
                box = QRect()
                for square in pen.kept:
                    box = box.united(QRect(*square[:4]))
                assert box.top() >= 240 and box.bottom() < 340 and 420 < box.left() and box.right() < 570, state
                seen.setdefault(state, set()).add(tuple(pen.kept))
    assert all(len(seen[state]) > 1 for state in (him.READY, him.HEARD, him.THINKING, him.TALKING, him.ASLEEP))
    assert len({frozenset(poses) for poses in seen.values()}) == len(him.WORDS)


def test_his_eyes_blink_wander_and_spring_but_a_pupil_never_leaves_its_eye():
    for state in (him.READY, him.TALKING, him.LISTENING, him.STOPPED):
        for tick in range(800):
            drawn = features(him.Look(state, tick, "mid"))
            eyes = [QRect(left * 10, 0, him.EYE_W * 10, 300) for left in him.EYES]
            pupils = [part for part in drawn["screen"] if part.width() == 10 and any(eye.contains(part) for eye in eyes)]
            whites = [part for part in drawn["text"] if part.width() == 10]
            assert all(any(white.contains(part) for white in whites) for part in pupils), (state, tick)
            assert pupils or him.lid(him.Look(state, tick, "mid"), 0) == 2, (state, tick)
    assert len({him.pupil(him.Look(tick=tick), 0) for tick in range(200)}) == 4
    assert him.pupil(him.Look(tick=19 * 7), 0) != him.pupil(him.Look(tick=19 * 7), 1)            # cross-eyed for a moment
    lids = [(him.lid(him.Look(tick=tick), 0), him.lid(him.Look(tick=tick), 1)) for tick in range(47)]
    assert lids[43:47] == [(1, 1), (2, 2), (2, 2), (1, 2)] and set(lids[:43]) == {(0, 0)}
    assert [him.spring(him.Look(him.STOPPED, tick)) for tick in range(4)] == [-3, 2, 1, 0]
    still = him.Look(him.STOPPED, 0, "rest", 0, True)
    assert him.spring(still) == 0 == him.lid(still, 0) and not him.grinning(him.Look(tick=65, still=True))


def test_a_tooth_shows_in_his_grin_and_stays_inside_his_mouth():
    from ops_gui import squelch_head as head
    assert him.grinning(him.Look(tick=65)) and not him.grinning(him.Look(tick=20))
    inks = him.colours(style.TOKENS["dark"], style.MUTED["dark"])
    for name in head.MOUTHS:
        pen = him.List(0, 0, 10, inks)
        head.lip_mouth(pen, name, 3)
        lips = {}
        for x, y, wide, high, ink in pen.kept:
            if ink == inks["accent"].rgba() and wide > 10:
                lips[y] = QRect(x, y, wide, high)
        teeth = [QRect(*square[:4]) for square in pen.kept if square[4] == inks["text"].rgba()]
        assert all(lips[y].left() < part.left() and part.right() < lips[y].right() for part in teeth for y in range(part.top(), part.bottom(), 10)), name


def test_the_small_face_has_a_nose_clear_of_its_eyes_and_mouth():
    from ops_gui import kit_face
    for mood in kit_face.WORDS:
        for tick in range(80):
            cells = kit_face.cells(mood, tick)
            assert sum(part == "nose" for part in cells.values()) == 2, (mood, tick)
            assert all(10 <= y <= kit_face.ROWS - 3 for (_x, y), part in cells.items() if part == "mouth")
            assert sum(part == "eye" for part in cells.values()) >= 4


def test_reduce_motion_holds_the_whole_face_still():
    for state in him.WORDS:
        view, _ = face_view(him.Look(state, 0, "mid", 0, True), "Radio", ())
        first = view.parts(view.look)
        view.steps += 77
        assert view.parts(view.look) == first, state


def test_the_waterfall_follows_the_radio():
    from ops_gui import squelch_head as head
    air, now = ["", None], [0.0]
    view = head.Head(None, lambda: him.Look(), signal=lambda: air[0], spectrum=lambda: air[1])
    view.clock = lambda: now[0]
    view.resize(1280, 720)
    quiet = view.grab().toImage()
    air[:] = ["98.8 MHz WFM", [-90.0] * 100 + [-30.0] * 10 + [-90.0] * 100]
    assert view.receive() and view.fall[0].max() == 255 and not view.receive()      # the same line is drawn once
    view.steps = 1
    view.step()
    assert view.words == "98.8 MHz WFM" and view.grab().toImage() != quiet
    now[0] = head.GONE_S + 1
    assert view.receive() and view.fall is None
    for bad in (None, [], "no", [float("nan")] * 50):
        assert head.line_of(bad) is None


def test_two_requests_in_one_breath_are_both_done(win, chat):  # noqa: F811
    say(chat, "Can you turn on the SDR and tune to channel 19 please?")
    assert settle(lambda: len(win.did) == 2 and chat.phase == "idle")
    assert win.did == [("rail", {"name": "SDR", "on": True}), ("cb", {"channel": 19})] and chat.lines[-1].text() == "Did cb."


def test_an_answer_given_as_he_finishes_is_read_from_the_plain_microphone():
    listener, talking = ears.Ears(lambda: talking[0]), [True]
    listener.clear, listener.plain = True, __import__("collections").deque(maxlen=2000)
    sound = np.concatenate([room(1), speech(1), room(1.5)])
    marked = np.concatenate([np.full(16000, 900), speech(1, 1999), np.zeros(24000)]).astype("<i2")
    for at in range(0, len(sound) - ears.FRAME, ears.FRAME):
        listener.plain.append(marked[at:at + ears.FRAME])
        listener._take(sound[at:at + ears.FRAME])
        talking[0] = talking[0] and listener.heard.empty()                # he stops as soon as somebody speaks
    assert listener.heard.get()[0] == "start"
    samples = listener.heard.get()[1]
    assert not (samples == 900).any() and np.abs(samples).max() > 1500


def test_a_film_has_room_between_the_cards_and_the_keys(win, chat):  # noqa: F811
    for size in ((1280, 720), (1280, 480)):
        win.resize(*size)
        QApplication.processEvents()
        room = chat.film_room()
        assert chat.rect().contains(room) and room.top() > 82 and room.height() >= 280 and room.bottom() < chat.height() - 84
