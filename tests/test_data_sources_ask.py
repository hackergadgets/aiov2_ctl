"""Local AI asks before it reads a source that is switched off: on the screen, or out loud in a conversation."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from ops_agent import data_sources as ds, mcp_links, squelch_agent as sa
from ops_gui import data, squelch_control as sq, squelch_view as sv
from tests.test_squelch_control import Win
from tests.test_squelch_face import Ears, chat, say  # noqa: F401 (chat is a fixture)
from tests.test_squelch_view import settle, win  # noqa: F401 (win is a fixture)

QUESTION, KEY = "who is in my comms plan", "comms_plan"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(ds, "_NO", set())
    monkeypatch.setattr(ds, "_GRANTS", {})
    monkeypatch.setattr(sa, "silenced", lambda: False)
    monkeypatch.setattr(sa, "local_model", lambda: ("llama.cpp", "/no/model.gguf"))
    monkeypatch.setattr(mcp_links, "active", lambda: ())
    monkeypatch.setattr(sa, "warm_local", lambda *_args: None)


@pytest.fixture
def kit(win, monkeypatch):  # noqa: F811
    """The view with the real questions, a made-up answer on the screen, and what Local AI was given."""
    import ops_gui.squelch_control as fake                  # the stand-in that `win` puts there
    for name in ("to_ask_about", "ask_to_read"):
        monkeypatch.setattr(fake, name, getattr(sq, name), raising=False)
    made = SimpleNamespace(win=win, which=[], answer="once", given=[])

    def ask_which(text, _title, options):
        made.which.append((text, [label for label, _value in options]))
        return made.answer() if callable(made.answer) else made.answer
    monkeypatch.setattr(win, "ask_which", ask_which, raising=False)
    monkeypatch.setitem(ds.SOURCES, KEY, replace(ds.SOURCES[KEY], read=lambda _ctx, _query="": "Sam is on channel 3."))

    def ask(_text, _choice, job, *_rest):
        made.given.append(dict(job.readings))
        return sa.Reply(True, "Sam.", sa.LOCAL, private=bool(job.readings))
    monkeypatch.setattr(sa, "ask", ask)
    monkeypatch.setattr(sv.View, "power_block", lambda _self: "")
    made.view = getattr(win, "squelch", None) or sv.open(win)

    def put(question=QUESTION):
        before = len(made.given)
        made.view.submit(question)
        assert settle(lambda: len(made.given) > before and made.view.phase == "idle")
        return made.given[-1]
    made.put = put
    return made


def test_once_reads_it_for_that_question_and_asks_again(kit):
    assert kit.put()[KEY] == "Sam is on channel 3." and len(kit.which) == 1
    text, answers = kit.which[0]
    assert "Local AI wants to read Comms plan" in text and "stays on this uConsole" in text and answers == ["Once", "Always"]
    assert not ds.allowed(kit.win.settings, KEY, ds.LOCAL) and not ds.spend(KEY, ds.LOCAL)
    assert kit.put()[KEY] and len(kit.which) == 2


def test_always_flips_the_switch_and_never_asks_again(kit):
    kit.answer = "always"
    assert kit.put()[KEY] and kit.put()[KEY] and len(kit.which) == 1
    for saved in (kit.win.settings, data.load_settings()):
        assert ds.allowed(saved, KEY, ds.LOCAL) and not ds.allowed(saved, KEY, ds.OUTSIDE)


def test_no_answers_without_it_and_is_remembered(kit):
    kit.answer = None
    assert KEY not in kit.put() and KEY not in kit.put() and len(kit.which) == 1
    assert ds.said_no(KEY, ds.LOCAL) and not ds.said_no(KEY, ds.OUTSIDE) and kit.view.lines[-1].text() == "Sam."


def test_one_question_on_the_screen_at_most(kit):
    kit.answer = None
    kit.put("compare my comms plan with my mesh messages and my waypoints and my notes")
    assert len(kit.which) == 1


def test_a_book_or_saved_file_let_in_once_is_read_too(kit, monkeypatch):
    monkeypatch.setitem(ds.SOURCES, "notes", replace(ds.SOURCES["notes"], read=lambda _ctx, _query="": "Buy string."))
    assert kit.put("what is in my notes")["notes"] == "Buy string." and "Notes" in kit.which[0][0]


def test_nothing_is_asked_when_there_is_no_need(kit, monkeypatch):
    kit.put("how is the battery charge")                                             # on already
    kit.put("sing me a song")                                                        # fits nothing
    kit.view.submit("tune to 98.8")                                                  # never reaches a model
    assert settle(lambda: kit.win.did == [("tune", {"mhz": 98.8})] and kit.view.phase == "idle")
    for choice in (sa.CLAUDE, sa.CODEX):                                             # they ask through read_source
        kit.win.settings[sv.AGENT] = choice
        assert kit.put() == {}
    kit.win.settings[sv.AGENT] = sa.AUTO
    monkeypatch.setattr(mcp_links, "meant", lambda *_args: True)                     # goes past Local AI
    kit.put()
    monkeypatch.setattr(mcp_links, "meant", lambda *_args: False)
    monkeypatch.setattr(sv.View, "power_block", lambda _self: "The battery is low.")
    kit.put()
    assert not kit.which


def test_nobody_is_asked_during_radio_silence_with_no_model_or_with_a_question_open(monkeypatch):
    here = Win()
    assert sq.to_ask_about(here, QUESTION) == KEY
    here._squelch_busy = True
    assert sq.to_ask_about(here, QUESTION) == ""
    here._squelch_busy = False
    monkeypatch.setattr(sa, "silenced", lambda: True)
    assert sq.to_ask_about(here, QUESTION) == ""
    monkeypatch.setattr(sa, "silenced", lambda: False)
    monkeypatch.setattr(sa, "local_model", lambda: None)
    assert sq.to_ask_about(here, QUESTION) == "" and not here.which


def test_a_question_stopped_while_the_screen_asks_goes_nowhere(kit):
    kit.answer = lambda: kit.view.stop() or "once"
    kit.view.submit(QUESTION)
    settle(seconds=.2)
    assert len(kit.which) == 1 and not kit.given and kit.view.phase == "idle"


def test_a_misheard_request_is_not_held_up_by_a_question(kit):
    kit.view.instead = "I could not find that station."
    kit.view.ask(QUESTION)
    assert settle(lambda: kit.given) and not kit.which


# ---- in a conversation

@pytest.mark.parametrize(("words", "want"), [("Once", "once"), ("Yes", "once"), ("Just this once, please", "once"), ("Always.", "always"),
                                             ("Yes, always", "always"), ("No", "no"), ("Not always", "no"),
                                             ("it is always raining here", None)])
def test_the_three_answers_as_they_are_said(words, want):
    assert sv.View.once_always_no("".join(c for c in words.lower() if c.isalpha() or c in "' ")) == want


@pytest.mark.parametrize(("words", "read", "on", "no"), [("once", True, False, False), ("always", True, True, False),
                                                         ("no", False, False, True)])
def test_a_conversation_asks_and_is_answered_by_voice(chat, kit, words, read, on, no):  # noqa: F811
    view = kit.view
    assert view is chat and view.ears is not None
    say(view, QUESTION)
    assert settle(lambda: view.pending is not None) and view.voice.said[-1].endswith("Once, always or no?") and not kit.given
    assert "stays on this uConsole" in view.voice.said[-1] and kit.win._squelch_busy
    say(view, words)
    assert settle(lambda: kit.given and view.phase == "idle") and (KEY in kit.given[0]) == read and not kit.which
    assert ds.allowed(kit.win.settings, KEY, ds.LOCAL) == on and ds.said_no(KEY, ds.LOCAL) == no and not kit.win._squelch_busy


def test_an_unclear_word_is_asked_once_more_and_is_no_lasting_no(chat, kit):  # noqa: F811
    say(chat, QUESTION)
    assert settle(lambda: chat.pending is not None)
    say(chat, "the news at ten")
    assert settle(lambda: chat.voice.said[-1] == "Was that once, always or no?") and not kit.given
    say(chat, "and the weather")
    assert settle(lambda: kit.given) and KEY not in kit.given[0] and not ds.said_no(KEY, ds.LOCAL)


def test_stop_while_he_waits_drops_the_question(chat, kit):  # noqa: F811
    say(chat, QUESTION)
    assert settle(lambda: chat.pending is not None)
    chat.stop()
    settle(seconds=.2)
    assert not kit.given and chat.pending is None and not kit.win._squelch_busy and Ears.made
