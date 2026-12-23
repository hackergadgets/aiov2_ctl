"""Squelch's voice, his ears, his drawing, and a conversation with him in the real window with a made-up microphone."""
import io
import json
import queue
import threading
import time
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

    def __init__(self, talking):
        self.talking, self.heard, self.on = talking, queue.Queue(), False
        Ears.made.append(self)

    def start(self):
        self.on = True

    def loud(self):
        return .5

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
        assert QApplication.focusWidget() in (view.big_talk, view.big_chat, view.to_chat, view.big_close)
    sv.close(win)
    assert sv.opened(win) is None and sv.open(win).stage.isVisible()
    press(win, Qt.Key.Key_H, "h")                                         # typing brings the words back
    assert view.chat.isVisible() and not view.stage.isVisible() and view.field.text() == "h"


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
    assert went == ["claude", "local", "local"] and [title for title, _ in asked] == ["Set up Claude Code?", "Set up the local model?"]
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
