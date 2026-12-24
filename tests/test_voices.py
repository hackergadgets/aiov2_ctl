"""Squelch's choice of voices: the list, the warm worker, and the usual voice stepping in. No sound, engine or network is used."""
import io
import json
import os
import stat
import struct
import sys
import threading
import time
import urllib.error

import pytest

from ops_agent import data_sources as ds, voice, voice_setup, voices

KEY = "sekrit-key-0123456789"
FAKE = """
import json, os, sys, time
how = sys.argv[1]
for line in sys.stdin.buffer:
    asked = json.loads(line)
    if how == "crash" or "CRASH" in asked["text"]:
        os._exit(3)
    if how == "hang":
        time.sleep(600)
    if how == "slow":
        time.sleep(.4)
    if how == "error":
        head, sound = {"id": asked["id"], "error": "ValueError"}, b""
    else:
        sound = b"" if how == "empty" else (b"\\x00\\x10" * 800)
        head = {"id": asked["id"], "rate": 16000 + os.getpid() % 2, "bytes": len(sound), "pid": os.getpid()}
    sys.stdout.buffer.write(json.dumps(head).encode() + b"\\n" + sound)
    sys.stdout.buffer.flush()
"""


def settle(until, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if until():
            return True
        time.sleep(.01)
    return until()


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(voice_setup, "ROOT", tmp_path / "voices")
    monkeypatch.setattr(voices, "KEEPER", voices.Keeper())
    voices.FAULTS.clear()
    yield
    voices.KEEPER.end()
    voices.FAULTS.clear()


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """Makes Cori "installed" with a made-up engine that behaves as told."""
    script = tmp_path / "fake.py"
    script.write_text(FAKE)

    def use(how="good"):
        argv = [sys.executable, "-I", str(script), how]
        monkeypatch.setattr(voice_setup, "command", lambda name: argv if name == "piper-cori" else None)
        return argv
    return use


class Player:
    """A sound player that keeps what it is given."""
    made = []

    def __init__(self, argv, **_):
        self.argv, self.heard, self.returncode, self.stdin = argv, bytearray(), None, self
        Player.made.append(self)

    def write(self, data):
        self.heard += data

    def flush(self):
        pass

    def close(self):
        pass

    def wait(self, timeout=None):
        self.returncode = self.returncode or 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15

    kill = terminate


def speaker(saved, usual=None):
    """A Voice with fake players. `usual` collects what espeak-ng was asked to say."""
    Player.made = []
    said = usual if usual is not None else []

    def make(line, _sound):
        said.append(line)
        return 22050, [], b"\0\0" * 100
    made = voice.Voice(which=lambda name: "/usr/bin/" + name, popen=Player, make=make)
    made.saved = lambda: saved
    return made


CORI = {voices.SETTING: "piper-cori"}


def test_the_usual_voice_is_the_default_and_nothing_switches_by_itself(monkeypatch):
    assert voices.saved_id({}) == voices.saved_id(None) == voices.saved_id({voices.SETTING: "nobody"}) == voices.USUAL == "espeak"
    assert voices.chosen({}) is None and [v.id for v in voices.installed({})] == ["espeak"]
    monkeypatch.setattr(voice_setup, "installed", lambda _name: True)
    assert voices.chosen({}) is None                                       # installed is not the same as picked
    assert voices.chosen(CORI).id == "piper-cori"
    assert voices.chosen({"squelch_voice": "piper-cori"}) is None          # the on and off switch is another setting


def test_every_voice_says_who_made_it_its_licence_and_where_it_speaks():
    for made in voices.VOICES.values():
        assert made.maker and made.licence and made.about and set(made.sliders) <= set(voices.ALL_SLIDERS)
        assert made.where in (voices.DEVICE, voices.NETWORK, voices.ONLINE)
        assert bool(made.sends_to) == (made.where != voices.DEVICE) == bool(voices.leaves(made, {}))
    assert voices.VOICES["edge"].about == voices.VOICES["google"].about == voices.UNOFFICIAL
    assert set(voice_setup.VOICES) == {v.id for v in voices.VOICES.values() if v.kind == "package"}
    assert voices.VOICES["supertonic"].group == "Experimental" and "500,000" in voices.VOICES["azure"].about


def test_a_picked_voice_that_is_not_there_leaves_the_usual_one_speaking():
    said = []
    made = speaker(CORI, said)
    assert made.ready and made.say("Hello there.")
    assert settle(lambda: not made.busy()) and said == ["Hello there."]
    made.close()


def test_another_voice_speaks_even_without_espeak(engine):
    engine()
    made = speaker(CORI)
    made.tool = None
    assert made.ready and made.say("Hello there.") and settle(lambda: not made.busy())
    assert len(Player.made) == 1 and Player.made[0].heard and not made.fault
    made.saved = dict
    assert not made.ready
    made.close()


def test_one_worker_stays_warm_and_ends_when_idle_or_changed(engine):
    argv = engine()
    keeper = voices.Keeper(idle_s=.3)
    first = keeper.ask(argv, {"text": "one"})
    worker = keeper.worker
    assert keeper.ask(argv, {"text": "two"})[1] == first[1] and keeper.worker is worker
    assert settle(lambda: keeper.worker is None) and settle(lambda: worker.proc.poll() is not None)
    keeper.ask(argv, {"text": "three"})
    again = keeper.worker
    keeper.ask([*argv, "other"], {"text": "four"})
    assert again is not worker and keeper.worker is not again and settle(lambda: again.proc.poll() is not None)
    last = keeper.worker
    keeper.end()
    assert keeper.worker is None and settle(lambda: last.proc.poll() is not None)


@pytest.mark.parametrize("how, why", [("crash", "stopped"), ("hang", "too long"), ("error", "could not make"), ("empty", "no sound")])
def test_a_worker_that_fails_gives_way_to_the_usual_voice_and_it_is_said_once(engine, monkeypatch, how, why):
    monkeypatch.setattr(voices, "FIRST_S", .5)
    engine(how)
    said = []
    made = speaker(CORI, said)
    made.say("This is the first sentence. This is the second sentence.")
    assert settle(lambda: not made.busy()) and said == ["This is the first sentence. This is the second sentence."]
    told = voices.fault(voices.VOICES["piper-cori"])
    assert why in told and told.startswith("Cori did not speak") and "sentence" not in told
    asked = []
    monkeypatch.setattr(voices.KEEPER, "ask", lambda *_, **__: asked.append(1))
    made.say("And another line here.")                                     # it is not asked again straight away
    assert settle(lambda: not made.busy()) and said[-1] == "And another line here." and not asked
    made.close()


def test_a_failure_half_way_only_hands_over_the_rest(engine):
    engine()
    said = []
    made = speaker(CORI, said)
    made.say("This one goes well. This one will CRASH it. This one is last.")
    assert settle(lambda: not made.busy()) and said == ["This one will CRASH it. This one is last."]
    assert len(Player.made) == 2
    made.close()


def test_a_good_line_clears_an_old_failure(engine):
    engine()
    cori = voices.VOICES["piper-cori"]
    voices.failed(cori, "it took too long")
    assert voices.resting(cori) and not voices.resting(cori, time.monotonic() + voices.REST_S + 1)
    voices.FAULTS[cori.id] = ("it took too long", time.monotonic() - voices.REST_S - 1)
    made = speaker(CORI)
    made.say("Hello again there.")
    assert settle(lambda: not made.busy()) and voices.fault(cori) == ""
    made.close()


def test_hush_stops_a_sentence_and_drops_the_rest(engine, monkeypatch):
    engine()
    monkeypatch.setattr(voices.voice_synth, "finish", lambda samples, *_: samples * 40)      # two seconds a sentence
    made = speaker(CORI)
    made.say("This is the first sentence. This is the second sentence. This is the third sentence.")
    assert settle(lambda: Player.made and len(Player.made[0].heard) > 3000 and made.mouth() != "rest")
    made.hush()
    assert settle(lambda: not made.busy())
    assert len(Player.made) == 1 and len(Player.made[0].heard) < 64000 and made.mouth() == "rest" and made.words == ""
    assert not voices.FAULTS                                               # being told to stop is not a failure
    made.close()


def test_hush_while_a_sentence_is_made_keeps_the_worker_and_passes_its_answer_over(engine):
    argv = engine("slow")
    until = time.monotonic() + .1
    with pytest.raises(voices.Hushed):
        voices.KEEPER.ask(argv, {"text": "one"}, stop=lambda: time.monotonic() > until)
    worker = voices.KEEPER.worker
    assert worker is not None and voices.KEEPER.ask(argv, {"text": "two"})[1] and voices.KEEPER.worker is worker


def test_a_hush_does_not_wait_for_a_slow_voice(engine, monkeypatch):
    monkeypatch.setattr(voices, "FIRST_S", 300)
    engine("hang")
    made = speaker(CORI)
    made.say("A sentence that never comes.")
    time.sleep(.2)
    made.hush()
    assert settle(lambda: not made.busy(), 30) and not voices.FAULTS
    made.close()


def test_lines_are_cut_into_sentences_without_losing_a_word():
    cut = voices.sentences
    assert cut("Hello there friend. How are you today? Fine.") == ["Hello there friend.", "How are you today?", "Fine."]
    assert cut("Yes. The radio is on now.") == ["Yes. The radio is on now."]
    long = "word " * 100
    assert " ".join(cut(long)).split() == long.split() and max(map(len, cut(long))) <= voices.LONGEST_PIECE + 1


def test_the_speed_slider_is_even_about_its_start():
    assert voices.pace({}) == 1 and voices.pace({"squelch_speed": 100}) == 2 and .5 < voices.pace({"squelch_speed": 0}) < .6


# ---- voices on a network

def wav(samples=b"\1\0" * 50, rate=24000, channels=1, size=None):
    return (b"RIFF" + struct.pack("<I", 0xffffffff) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * 2 * channels,
            2 * channels, 16) + b"data" + struct.pack("<I", len(samples) if size is None else size) + samples)


@pytest.fixture
def web(monkeypatch):
    """The HTTP layer: `asked` holds each request, and `answer` is what comes back, or is raised."""
    class Web:
        asked, answer = [], wav()

        def open(self, request):
            self.asked.append(request)
            if isinstance(self.answer, Exception):
                raise self.answer
            return io.BytesIO(self.answer)
    made = Web()
    made.asked = []
    monkeypatch.setattr(voices, "_open", made.open)
    return made


SERVER = {voices.SETTING: "server", voices.SERVICES: {"server": {"url": "192.168.1.20:8880", "voice": "bf_emma"}}}
AZURE = {voices.SETTING: "azure", voices.SERVICES: {"azure": {"region": "UK South"}}}


@pytest.mark.parametrize("typed, full", [
    ("192.168.1.20:8880", "http://192.168.1.20:8880/v1/audio/speech"), ("nas.local/v1/", "http://nas.local/v1/audio/speech"),
    ("https://speech.example.com/v1/audio/speech", "https://speech.example.com/v1/audio/speech"), ("http://[fd00::5]:80", "http://[fd00::5]:80/v1/audio/speech"),
    ("http://speech.example.com", ""), ("8.8.8.8", ""), ("ftp://nas", ""), ("http://me:pass@nas", ""), ("http://nas/?key=1", ""), ("nas:port", ""),
    ("two words", ""), ("", ""), (None, "")])
def test_an_address_is_made_whole_or_refused(typed, full):
    assert voices.address(typed) == full


def test_a_server_of_your_own_is_asked_in_the_usual_way(web):
    assert voices.save_key("server", KEY)
    rate, mouth, samples = voices.VOICES["server"].make("Hello there.", dict(SERVER, squelch_speed=100))
    assert rate == 24000 and mouth == [] and len(samples) == 100
    sent = json.loads(web.asked[0].data)
    assert sent == {"model": "tts-1", "input": "Hello there.", "voice": "bf_emma", "response_format": "wav", "speed": 2.0}
    assert web.asked[0].get_header("Authorization") == "Bearer " + KEY and web.asked[0].full_url.startswith("http://192.168.1.20:8880/v1/")
    server = voices.VOICES["server"]
    assert voices.place(server, SERVER) == "Your network"
    public = {voices.SERVICES: {"server": {"url": "https://speech.example.com"}}}
    assert voices.place(server, public) == "Online" and voices.leaves(server, public).startswith("Online, sends what he says to")


def test_azure_gets_the_key_the_region_and_safe_text(web):
    assert not voices.VOICES["azure"].installed(AZURE)
    assert voices.save_key("azure", KEY) and voices.VOICES["azure"].installed(AZURE)
    web.answer = b"\1\0" * 50
    assert voices.VOICES["azure"].make("Fish & chips <now>", dict(AZURE, squelch_pitch=95))[0] == 24000
    request = web.asked[0]
    assert request.full_url == "https://uksouth.tts.speech.microsoft.com/cognitiveservices/v1"
    assert request.get_header("Ocp-apim-subscription-key") == KEY and b"Fish &amp; chips &lt;now&gt;" in request.data and b"pitch='+30%'" in request.data
    for odd in ("evil.example/", "uk.south", "a b/c", "", "@x"):
        assert voices.azure_region({voices.SERVICES: {"azure": {"region": odd}}}) == ""


def test_a_streamed_or_stereo_wav_is_read_and_anything_else_refused():
    assert voices.from_wav(wav(size=0xffffffff)) == (24000, b"\1\0" * 50)
    assert voices.from_wav(wav(b"\1\0\2\0" * 5, channels=2)) == (24000, b"\1\0" * 5)
    for bad in (b"", b"ID3 an mp3", wav()[:30], b"RIFF1234WAVEdata"):
        with pytest.raises(voices.Failed):
            voices.from_wav(bad)


ERRORS = [(urllib.error.URLError(OSError("no route to 192.168.1.20 " + KEY)), "could not be reached"), (TimeoutError(KEY), "too long"),
          (urllib.error.HTTPError("http://x/" + KEY, 401, KEY, {}, io.BytesIO(b"")), "key was refused"),
          (urllib.error.HTTPError("http://x", 429, "", {}, io.BytesIO(b"")), "limit"), (ValueError("Invalid header value " + KEY), "could not be reached")]


@pytest.mark.parametrize("saved", [SERVER, AZURE], ids=["server", "azure"])
@pytest.mark.parametrize("answer, why", ERRORS)
def test_an_online_voice_that_cannot_be_reached_falls_back_at_once(web, saved, answer, why):
    for name in ("server", "azure"):
        voices.save_key(name, KEY)
    web.answer = answer
    said = []
    made = speaker(saved, said)
    made.say("One sentence here. Another sentence here.")
    assert settle(lambda: not made.busy()) and said == ["One sentence here. Another sentence here."] and len(web.asked) == 1
    told = voices.fault(voices.VOICES[saved[voices.SETTING]])
    assert why in told and KEY not in told and "192.168" not in told
    made.close()


@pytest.mark.parametrize("name", ["edge", "google"])
def test_an_unofficial_voice_that_is_offline_falls_back(engine, monkeypatch, name):
    argv = engine("error")
    monkeypatch.setattr(voice_setup, "command", lambda asked: argv if asked == name else None)
    said = []
    made = speaker({voices.SETTING: name}, said)
    made.say("Are you there now?")
    assert settle(lambda: not made.busy()) and said == ["Are you there now?"] and voices.fault(voices.VOICES[name])
    made.close()


def test_an_answer_that_will_not_end_is_given_up(web, monkeypatch):
    monkeypatch.setattr(voices, "LARGEST", 100000)
    web.answer = wav(b"\1\0" * 200000)
    with pytest.raises(voices.Failed, match="too much"):
        voices.VOICES["server"].make("Hello there.", SERVER)
    with pytest.raises(voices.Hushed):
        voices.VOICES["server"].make("Hello there.", SERVER, lambda: True)


def test_a_redirect_is_not_followed():
    assert voices._Stay().redirect_request(None, None, 302, "", {}, "https://elsewhere.example") is None


# ---- keys

def test_a_key_is_private_and_never_shown(capsys, web, caplog):
    assert voices.save_key("azure", f"  {KEY} ") and voices.has_key("azure") and not voices.has_key("server")
    path = voices.keys_path()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    web.answer = OSError(KEY)
    with pytest.raises(voices.Failed) as caught:
        voices.VOICES["azure"].make("Hello there.", AZURE)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    out = capsys.readouterr()
    shown = [out.out, out.err, caplog.text, str(caught.value), repr(voices.VOICES["azure"]), voices.listing(AZURE), voices.leaves(voices.VOICES["azure"], AZURE)]
    ctx = ds.Ctx(None, AZURE)
    for key in ds.SOURCES:
        try:
            shown.append(str(ds.SOURCES[key].read(ctx, "azure key voice")))
        except Exception as exc:
            shown.append(repr(exc))
    assert not any(KEY in text for text in shown) and KEY not in json.dumps(AZURE)
    assert voices.save_key("azure", "") and not voices.has_key("azure")


def test_a_key_file_others_can_read_is_not_used_and_an_odd_key_not_kept():
    voices.save_key("azure", KEY)
    os.chmod(voices.keys_path(), 0o644)
    assert not voices.has_key("azure")
    for odd in ("two words", "line\nbreak", "x" * 501, "caf\u00e9"):
        assert not voices.save_key("azure", odd)


# ---- what an assistant may do

def test_an_assistant_sees_and_switches_only_what_is_on_the_device(engine, monkeypatch):
    from types import SimpleNamespace

    from ops_gui import squelch_control as sq, squelch_view
    engine()
    voices.save_key("azure", KEY)
    win = SimpleNamespace(settings=dict(AZURE, **{voices.SETTING: "espeak"}))
    monkeypatch.setattr(squelch_view, "save", lambda w, key, value: w.settings.update({key: value}))
    told = sq.do_voices(win)["text"]
    assert "piper-cori: Cori. On this device." in told and "azure" not in told.lower() and "In use now" in told and KEY not in told
    for name in ("azure", "Azure Speech", "piper-alba", "nobody"):
        assert not sq.do_voice(win, name)["ok"] and win.settings[voices.SETTING] == "espeak"
    got = sq.do_voice(win, "cori")
    assert got["ok"] and win.settings[voices.SETTING] == "piper-cori" and "Cori" in got["text"]
    assert sq.do_voice(win, "the usual voice")["ok"] and win.settings[voices.SETTING] == "espeak"


def test_the_worker_answers_each_line_and_keeps_an_engines_chatter_out(tmp_path):
    """The real worker, with a made-up engine in place of Piper's package."""
    import subprocess
    probe = tmp_path / "probe.py"
    probe.write_text("import runpy, sys\nm = runpy.run_path(%r)\ndef engine(_folder):\n    print('chatter')\n"
                     "    def speak(asked):\n        print('more')\n        assert asked['text'] != 'bad'\n        return 22050, b'ab' * asked['speed']\n"
                     "    return speak\nm['ENGINES']['piper'] = engine\nm['main'](['', 'piper'])\n" % str(voice_setup.WORKER))
    asked = [{"id": 1, "text": "x", "speed": 3}, {"id": 2, "text": "bad", "speed": 1}, {"id": 3, "check": True}]
    done = subprocess.run([sys.executable, "-I", str(probe)], input="".join(json.dumps(a) + "\n" for a in asked).encode(), capture_output=True, timeout=30)
    assert done.stdout == (b'{"id": 1, "rate": 22050, "bytes": 6}\nababab{"id": 2, "error": "AssertionError"}\n{"id": 3, "rate": 24000, "bytes": 0}\n')
    assert threading.active_count() < 50
