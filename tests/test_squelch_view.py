"""The small face, the full view and its cards, in the real window with made-up controls, microphone and voice."""
import sys
import time
import types

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QDialog

from ops_agent import dictate, squelch_agent, voice
from ops_gui import app, data, dialogs, kit_face, squelch_cards, squelch_view as sv, watchlist
from tests._settle import close_window


class Voice:
    def __init__(self, sound=None):
        self.said, self.hushed, self.closed = [], 0, False

    def say(self, text):
        self.said.append(text)

    def busy(self):
        return False

    def mouth(self):
        return "open"

    def hush(self):
        self.hushed += 1

    def close(self):
        self.closed = True


class Mic:
    made = []

    def __init__(self):
        self.on = False
        Mic.made.append(self)

    def start(self):
        self.on = True

    def alive(self):
        return self.on

    def discard(self):
        self.on = False

    def text(self):
        self.on = False
        return "tune to 98.8"


def settle(until=lambda: False, seconds=8):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if until():
            return True
        time.sleep(.005)
    return until()


@pytest.fixture
def win(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(watchlist, "WATCHLIST_PATH", str(tmp_path / "watchlist.json"))
    data.save_settings({"theme": "dark", "guided_tour_seen": True, "reduce_motion": True})
    done, cards = [], {"tune": {"kind": "sdr", "title": "98.8 MHz", "detail": "WFM", "port": "sdr"},
                       "rail": {"kind": "rail", "title": "GPS", "detail": "On", "port": "gps"},
                       "open_tab": {"kind": "tab", "title": "Tools", "detail": "", "port": None}}
    control = types.ModuleType("ops_gui.squelch_control")
    control.ACTIONS = dict.fromkeys(("tune", "cb", "rail", "open_tab", "stop_sdr", "stop_audio", "status"), {})

    def run_async(_win, name, args, tell):
        done.append((name, args))
        tell({"ok": True, "text": f"Did {name}.", "card": cards.get(name)})
    control.run_async = run_async
    import ops_gui
    monkeypatch.setitem(sys.modules, "ops_gui.squelch_control", control)
    monkeypatch.setattr(ops_gui, "squelch_control", control, raising=False)
    monkeypatch.setattr(voice, "Voice", Voice)
    monkeypatch.setattr(dictate, "Recorder", Mic)
    monkeypatch.setattr(dictate, "engine", lambda: ("tool", "model"))
    Mic.made = []
    w = app.build_window()
    w.did = done
    w.resize(1280, 480)
    w.show()
    w.activateWindow()
    QApplication.processEvents()
    try:
        yield w
    finally:
        close_window(w)                                     # really gone: a hundred of these is too much to keep


def press(win, key, text=""):
    target = QApplication.focusWidget() or win
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(target, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier, text))


def test_the_face_is_off_until_asked_for_and_covers_nothing(win):
    assert getattr(win, "squelch_face", None) is None
    win.set_flag("squelch_on", True)
    face = win.squelch_face
    settle(lambda: face.isVisible(), 2)
    row = face.parentWidget()
    assert face.isVisible() and row is win.theme_btn.parentWidget()
    assert not [w for w in (win.term_btn, win.full_btn, win.theme_btn) if w.geometry().intersects(face.geometry())]
    assert not win.tabs.tabBar().geometry().intersects(row.geometry())
    face.click()
    assert sv.opened(win) and win.squelch.geometry() == win.rect()
    assert not isinstance(win.squelch, QDialog) and QApplication.activeModalWidget() is None and win.tour_overlay is None
    win.set_flag("squelch_on", False)
    assert win.squelch_face is None and sv.opened(win) is None


def test_glows_and_cards_stay_above_the_view(win):
    view = sv.open(win)
    view.submit("tune to 98.8")
    assert settle(lambda: win.squelch_deck.cards)
    view.submit("turn on GPS")
    assert settle(lambda: len(win.squelch_deck.cards) == 2)
    kids, cards = win.children(), win.squelch_deck.cards
    assert kids.index(view) < min(map(kids.index, cards)) and max(map(kids.index, cards)) < kids.index(win.edge_overlay)
    assert not cards[0].rest.intersects(cards[1].rest) and all(win.rect().contains(c.rest) for c in cards)
    assert squelch_cards.anchor(win, "sdr")[0] == "top"
    assert cards[0].pos() == cards[0].rest.topLeft()                            # no sliding with Reduce motion
    settle(seconds=.1)
    assert all(not c.geometry().intersects(view.close_key.geometry()) for c in cards)
    cards[0].stop_key.click()
    assert win.did[-1] == ("stop_sdr", {}) and len(win.squelch_deck.cards) == 1


def test_a_card_without_a_glow_uses_the_corner_and_a_stopped_one_has_no_stop_key(win):
    card = squelch_cards.show(win, {"kind": "tab", "title": "Tools", "detail": "", "port": None})
    assert card.edge == "right" and card.rest.top() > win.height() // 2 and win.rect().contains(card.rest)
    assert card.stop_key is None
    assert squelch_cards.show(win, {"kind": "sdr", "title": "SDR", "detail": "Stopped", "port": "sdr"}).stop_key is None
    assert squelch_cards.show(win, None) is None
    win.resize(1280, 720)
    settle(seconds=.1)
    rests = [c.rest for c in win.squelch_deck.cards]
    assert all(win.rect().contains(r) for r in rests) and not rests[0].intersects(rests[1])


def test_the_microphone_is_open_only_between_two_presses(win):
    view = sv.open(win)
    settle(seconds=.2)
    assert not Mic.made and view.mood() == kit_face.IDLE
    press(win, Qt.Key.Key_F7)
    assert Mic.made[0].on and view.mood() == kit_face.LISTENING
    press(win, Qt.Key.Key_F7)
    assert settle(lambda: win.did) and not Mic.made[0].on
    assert win.did == [("tune", {"mhz": 98.8})]
    assert settle(lambda: view.phase == "idle") and view.voice.said == ["Did tune."]
    view.act("x")
    assert Mic.made[1].on
    press(win, Qt.Key.Key_Escape)
    assert not Mic.made[1].on and sv.opened(win) is None and view.voice.hushed and not view.timer.isActive()


def test_keys_stay_in_the_view(win):
    before = win.current_name()
    view = sv.open(win)
    for key, text in ((Qt.Key.Key_Q, "q"), (Qt.Key.Key_G, "g"), (Qt.Key.Key_2, "2")):
        press(win, key, text)
    assert view.field.text() == "qg2" and win.current_name() == before and win.isVisible()
    press(win, Qt.Key.Key_Up)
    assert QApplication.focusWidget() is view.scroll
    for way in ("up", "right", "left", "left", "down", "right", "up"):
        view.act(way)
        assert view.isAncestorOf(QApplication.focusWidget())
    view.act("b")
    assert sv.opened(win) is None


def test_opening_a_tab_gets_out_of_its_way(win):
    view = sv.open(win)
    view.submit("open tools")
    assert settle(lambda: sv.opened(win) is None) and win.did == [("open_tab", {"tab": "Tools"})]


def test_a_remote_question_needs_a_yes_once_and_late_answers_are_dropped(win, monkeypatch):
    asked, sent = [], []

    def ask(text, choice, job, session, told, block, tabs, skip_local):
        if "claude" not in told:
            return squelch_agent.Reply(False, "", "claude", consent="claude")
        sent.append((text, session))
        return squelch_agent.Reply(True, "<b>Because.</b>", "claude", session="s1")

    def confirm(_parent, text, title, **_keys):
        asked.append(title + text)
        return len(asked) > 1
    monkeypatch.setattr(squelch_agent, "ask", ask)
    monkeypatch.setattr(dialogs, "confirm", confirm)
    view = sv.open(win)
    view.submit("why is the sky blue")
    assert settle(lambda: view.phase == "idle") and not sent and view.lines[-1].text() == "Nothing was sent."
    assert "Anthropic" in asked[0]
    view.submit("why is the sky blue")
    assert settle(lambda: sent and view.phase == "idle") and len(asked) == 2
    assert view.lines[-1].text() == "<b>Because.</b>" and view.lines[-1].textFormat() == Qt.TextFormat.PlainText
    view.submit("and at night")
    assert settle(lambda: len(sent) == 2 and view.phase == "idle") and sent[1] == ("and at night", "s1") and len(asked) == 2
    assert data.load_settings()["squelch_told"] == ["claude"]
    count = len(view.lines)
    view.found.put(("reply", view.turn - 1, squelch_agent.Reply(True, "late")))
    settle(seconds=.3)
    assert len(view.lines) == count


def test_missing_controls_are_said_politely_and_quiet_stays_quiet(win, monkeypatch):
    import ops_gui
    monkeypatch.setitem(sys.modules, "ops_gui.squelch_control", None)
    monkeypatch.delattr(ops_gui, "squelch_control", raising=False)
    win.settings["squelch_voice"] = False
    view = sv.open(win)
    view.submit("tune to 98.8")
    assert settle(lambda: view.phase == "idle") and view.lines[-1].text() == sv.NO_CONTROLS and view.voice is None


def test_closing_the_app_stops_everything(win):
    view = sv.open(win)
    view.speak("hello")
    voice, job = view.voice, squelch_agent.Job()
    view.talk()
    view.job = job
    win.close()
    assert voice.closed and job.stopped.is_set() and not Mic.made[-1].on and not view.timer.isActive()


def test_it_does_not_repeat_itself_and_only_speaks_up_when_slow(monkeypatch):
    from types import SimpleNamespace
    said, clock = [], [100.0]
    monkeypatch.setattr(sv.time, "monotonic", lambda: clock[0])
    me = SimpleNamespace(win=SimpleNamespace(settings={sv.VOICE: True}), isVisible=lambda: True, phase="idle", job=None,
                         voice=SimpleNamespace(say=said.append), last_said=("", 0.0), asking_since=None, updates=0, pending=None,
                         choosing=False)
    me.speak = lambda text: sv.View.speak(me, text)

    def at(when):
        clock[0] = when
        sv.View.progress(me)
    for _ in range(10):
        me.speak("A guide is running.")
    assert said == ["A guide is running."]
    clock[0] += sv.REPEAT_S + 1
    me.speak("A guide is running.")
    assert len(said) == 2
    said.clear()
    me.phase, me.choosing = "asking", True                  # a question on the screen is not him being slow
    for second in range(270, 300):
        at(float(second))
    assert said == []
    me.choosing = False
    for second in range(300, 480):
        at(float(second))
    assert said == ["Still working on it.", "Still waiting for an answer.", "This one is taking a while. Press Stop to give up."]
    me.phase = "idle"
    at(500.0)
    me.phase = "asking"
    at(501.0)
    at(505.0)
    assert len(said) == 3                                   # a quick one says nothing extra


def test_an_assistant_gets_a_second_try_at_a_station_and_the_first_answer_is_kept():
    from types import SimpleNamespace
    log = []
    me = SimpleNamespace(remember=lambda text: None, asked="play radio shefeeld", instead="", job=None, session="", ask=lambda t: log.append(("ask", t)),
                         answer=lambda text, agent="": log.append(("say", text)),
                         perform=lambda name, args, agent="": log.append((name, args, agent)))
    missed = {"ok": False, "text": "No station matches that."}
    sv.View.did(me, missed, "play_station", "")
    assert log == [("ask", "play radio shefeeld")]
    sv.View.replied(me, squelch_agent.Reply(False, "", "claude", consent="claude"))
    assert log[-1] == ("say", "No station matches that.")
    sv.View.replied(me, squelch_agent.Reply(True, "", "local", ("play_station", {"query": "x"})))
    assert log[-1] == ("play_station", {"query": "x"}, "local")
    count = len(log)
    sv.View.did(me, missed, "play_station", "local")        # an assistant's own miss is final
    assert log[count:] == [("say", "No station matches that.")]


def test_the_words_on_every_key_are_one_size(win, monkeypatch):
    """A tall key used to get larger words than its neighbours in the raised looks."""
    from ops_gui import ace_controls, style
    monkeypatch.setattr(style, "DEPTH_CONTROLS", True)
    sizes, real = {}, ace_controls._label_font

    def label_font(font, text, *args):
        got = real(font, text, *args)
        sizes[text] = got[0].pixelSize()
        return got
    monkeypatch.setattr(ace_controls, "_label_font", label_font)
    monkeypatch.setattr(ace_controls, "FACE_CACHE", False)
    win.resize(1280, 720)
    win.set_flag("squelch_on", True)
    sv.open(win)
    for whole in (False, True):
        win.squelch.fill(whole)
        settle(seconds=.2)
        sizes.clear()
        win.squelch.grab()
        keys = {k.text() for k in win.squelch.findChildren(ace_controls.DepthButton) if k.isVisible() and k.text()}
        assert len(keys) >= 3 and len({sizes[text] for text in keys if text in sizes}) == 1, sizes


def test_a_card_goes_when_what_it_stops_has_ended(win):
    playing = [True]
    sys.modules["ops_gui.squelch_control"].still_on = lambda _win, _kind: playing[0]
    view = sv.open(win)
    view.submit("tune to 98.8")
    assert settle(lambda: win.squelch_deck.cards)
    for _ in range(12):
        win.squelch_deck.tick()
    assert win.squelch_deck.cards
    playing[0] = False
    win.squelch_deck.tick()
    assert not win.squelch_deck.cards
