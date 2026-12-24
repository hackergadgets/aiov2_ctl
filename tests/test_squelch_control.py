"""What Squelch can do in the app, and what it never can (ops_gui/squelch_control.py)."""
import ast
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from ops_agent import together, toolbox
from ops_gui import data, kit_test, sdr_panel, single_instance, squelch_control as sq

ROOT = Path(__file__).resolve().parents[1]
SENDS = ("transmit_panel", "local_tx", "remotes_tx", "cli_tx", "rdstx", "txguard", "txmodes", "txstream", "lora_panel",
         "meshcore", "mesh_hub", "flipper", "terminal", "ai_console", "system_settings", "settings_ui", "subprocess")


class Engine:
    def __init__(self):
        self.freq_mhz, self.pending_freq, self.modulation, self.audio_enabled = 98.8, None, "WFM", False
        self.iq_recorder = self.audio_recorder = None
        self.asked, self.lands = [], True

    def tune_limits(self):
        return 24.0, 1766.0

    def stop_seek(self):
        self.asked.append("stop_seek")

    def request_tune(self, mhz, recenter=True):
        self.asked.append(mhz)
        self.freq_mhz, self.pending_freq = (mhz, None) if self.lands else (self.freq_mhz, mhz)

    def tune_cb_plan(self, plan, number):
        from ops_agent.sdr import SDR
        engine = SDR.__new__(SDR)
        engine.active, engine.set_modulation, engine.request_tune = True, Mock(), Mock()
        got = engine.tune_cb_plan(plan, number)
        self.modulation = engine.set_modulation.call_args.args[0]
        self.request_tune(got["freq_mhz"])
        return got

    def start_audio(self, _mhz=None):
        self.audio_enabled = True

    def stop_audio(self):
        self.audio_enabled = False


class Win:
    """The parts of the window the actions use, with the real rail switch from the app."""

    def __init__(self, sdr=True, answer=True):
        self.names = ["Home", "SDR", "Media", "Together", "Settings", "Transmit"]
        self.now, self.said, self.asked, self.answer, self.switched = "Home", [], [], answer, []
        self.settings, self.which, self.which_answer = {}, [], "once"
        self.snap = {"rails": {"SDR": "on", "GPS": "off", "LORA": "off", "USB": "on"},
                     "power": {"capacity": 80, "status": "Discharging"}}
        self.rail_busy, self.media_on, self.res_held, self.tour_overlay = False, True, {"sdr": "SDR"}, None
        self.sdr_off = Mock()
        panel = SimpleNamespace(sdr=Engine() if sdr else None, starting=False, bias_busy=False, halt=Mock(),
                                capture_runner=SimpleNamespace(meteor=None), view=SimpleNamespace(message=""),
                                band_test=SimpleNamespace(active=False), hunt=SimpleNamespace(active=False))
        panel.set_mode = lambda mode: setattr(panel.sdr, "modulation", mode)
        panel.activate = Mock()
        self.playing = None
        player = SimpleNamespace(Error=SimpleNamespace(NoError=0), error=lambda: 0, position=lambda: 5)
        page = SimpleNamespace(player=player, now_playing_state=lambda: self.playing)
        page.play_stream = lambda url, name: setattr(
            self, "playing", {"path": url, "tags": {"title": name}, "playing": True})
        page.stop_playback = lambda: self.playing.update(playing=False)
        self.pages = {"SDR": panel, "Media": page}

    def radio_rails(self):
        return self.snap["rails"]

    def current_name(self):
        return self.now

    def goto(self, index):
        self.now = self.names[index]

    def open_tab(self, name):
        self.now = name
        return True

    def say(self, text, *_):
        self.said.append(text)

    def ask(self, text):
        self.asked.append(text)
        return self.answer(self) if callable(self.answer) else self.answer

    def ask_which(self, text, title, options):
        self.which.append((text, title, options))
        return self.which_answer

    def toggle_rail(self, name, *, agreed=False):
        assert agreed and self.asked                    # never without the question
        self.switched.append(name)
        self.rail_busy = True


@pytest.fixture(scope="module")
def qt():
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def settle(qt, held, seconds=5):
    end = time.monotonic() + seconds
    while not held and time.monotonic() < end:
        qt.processEvents()
        time.sleep(0.01)
    assert held, "no answer came"
    return held[0]


def ask(qt, win, action, /, **args):
    held = []
    sq.run_async(win, action, args, held.append)
    got = settle(qt, held)
    assert set(got) == {"ok", "text", "card"} and len(held) == 1 and not getattr(win, "_squelch_busy", False)
    return got


# ---- what it is allowed to be

def test_no_name_schema_or_code_path_reaches_anything_that_sends():
    assert set(sq.ACTIONS) == {"status", "open_tab", "list_tabs", "find_stations", "play_station", "play_media", "stop_audio", "tune",
                               "cb", "stop_sdr", "rail", "radios", "nearby", "sources", "read_source", "source_switch",
                               "voices", "voice", "audio_devices", "audio_switch"}
    for name, action in sq.ACTIONS.items():
        assert action.schema["additionalProperties"] is False
        assert not re.search(r"transmit|send|\btx\b|shell|command|delete|path|file", json.dumps([name, action.about, action.schema]), re.I)
    source = (ROOT / "ops_gui" / "squelch_control.py").read_text()
    used = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            used |= {getattr(node, "module", None) or ""} | {alias.name for alias in node.names}
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
    assert not [name for name in used for bad in SENDS if bad in name.lower()]
    assert not {"os", "system", "Popen", "eval", "exec", "remove", "unlink", "open"} & used
    assert not {"Transmit", "Settings", "Terminal", "AI Console", "Wi-Fi+", "Web access"} & set(sq.TABS)


def test_the_actions_run_without_loading_a_module_that_sends(tmp_path):
    code = """
import sys
class Stop:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[-1] in {"transmit_panel", "local_tx", "remotes_tx", "cli_tx", "rdstx", "txguard",
                                   "txmodes", "txstream"}:
            raise SystemExit("loaded " + name)
sys.meta_path.insert(0, Stop())
sys.path.insert(0, "tests")
import test_squelch_control as t
from PyQt6.QtWidgets import QApplication
qt = QApplication([])
for name, args in t.EVERY:
    win = t.Win()
    held = []
    t.sq.run(win, name, args)
    win = t.Win(answer=False)
    t.sq.run_async(win, name, args, held.append)
    t.settle(qt, held, 15)
print("clean")
"""
    env = {**os.environ, "PYTHONPATH": str(ROOT), "no_proxy": "", "https_proxy": "http://127.0.0.1:9",
           "XDG_STATE_HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config")}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=ROOT, env=env)
    assert done.stdout.strip().endswith("clean"), done.stdout + done.stderr[-800:]


EVERY = [("status", {}), ("list_tabs", {}), ("open_tab", {"tab": "SDR"}), ("find_stations", {"query": "Near FM"}),
         ("play_station", {"query": "Near FM"}), ("stop_audio", {}), ("tune", {"mhz": 145.5, "mode": "NFM"}),
         ("cb", {"channel": 19, "band": "uk"}), ("stop_sdr", {}), ("rail", {"name": "GPS", "on": True}),
         ("radios", {}), ("nearby", {"what": "bluetooth"}), ("play_media", {"what": "next"}),
         ("sources", {}), ("read_source", {"source": "saved_places"}), ("source_switch", {"source": "saved_places", "who": "local", "on": True}),
         ("voices", {}), ("voice", {"voice": "espeak"}), ("audio_devices", {}), ("audio_switch", {"output": "hdmi"})]


def test_the_names_it_copies_are_the_apps_own():
    assert toolbox.MODES == sdr_panel.MODES and toolbox.RAILS == tuple(data.RAILS) and toolbox.BANDS == tuple(sq.CB)
    assert {name for name, _ in EVERY} == set(sq.ACTIONS)


def test_the_list_of_actions_needs_no_qt_or_numpy(tmp_path):
    code = ("import sys; sys.modules['PyQt6'] = sys.modules['numpy'] = None; from ops_gui import squelch_control as s; "
            "print(s.send('status', {}, 'aio_nobody_here')['text'])")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, cwd=ROOT,
                          env={**os.environ, "XDG_STATE_HOME": str(tmp_path)})
    assert "not running" in done.stdout, done.stderr[-500:]


@pytest.mark.parametrize("name,args", [
    ("transmit", {}), (None, {}), ([], {}), ("tune", None), ("tune", {}), ("tune", {"mhz": "98.8"}),
    ("tune", {"mhz": True}), ("tune", {"mhz": float("nan")}), ("tune", {"mhz": 98.8, "mode": "TX"}), ("tune", {"mhz": 98.8, "gain": 1}),
    ("cb", {"channel": 0}), ("cb", {"channel": 41}), ("cb", {"channel": 19.0}), ("cb", {"channel": 1, "band": "us"}),
    ("rail", {"name": "GPS", "on": "yes"}), ("rail", {"name": "gps", "on": True}), ("open_tab", {"tab": ""}),
    ("open_tab", {"tab": "A\nB"}), ("find_stations", {"query": "x"}), ("find_stations", {"query": "x" * 61})])
def test_wrong_requests_are_refused_and_never_raise(qt, name, args):
    win, held = Win(), []
    got = sq.run(win, name, args)
    sq.run_async(win, name, args, held.append)
    assert held == [got] and got["ok"] is False and got["text"].endswith(".")
    assert not win.asked and not win.pages["SDR"].sdr.asked


# ---- tabs and status

def test_tabs(qt):
    win = Win()
    assert sq.run(win, "list_tabs", {})["text"] == "Tabs: Home, SDR, Media, Together."
    got = sq.run(win, "open_tab", {"tab": "sdr"})
    assert got["ok"] and win.now == "SDR" and got["card"]["port"] == "sdr"
    for shut in ("Settings", "Transmit", "Terminal"):
        assert not sq.run(win, "open_tab", {"tab": shut})["ok"] and win.now == "SDR"
    assert "GPS rail is off" in sq.run(win, "open_tab", {"tab": "GPS"})["text"]
    assert "not here" in sq.run(win, "open_tab", {"tab": "Map"})["text"]


def test_status_names_no_file(qt):
    win = Win()
    win.playing = {"path": "/home/me/private song.mp3", "tags": {"title": "Secret"}, "playing": True}
    text = sq.run(win, "status", {})["text"]
    assert "Home tab" in text and "SDR, USB" in text and "98.8 MHz WFM" in text and "playing a file" in text
    assert "Secret" not in text and "private" not in text


def test_it_waits_for_a_guide_a_question_and_its_own_last_action(qt):
    win = Win()
    win.tour_overlay = SimpleNamespace(phase="test")
    assert "guide" in sq.run(win, "stop_audio", {})["text"]
    win.tour_overlay, win._squelch_busy = None, True
    assert not sq.run(win, "tune", {"mhz": 100})["ok"] and sq.run(win, "status", {})["ok"] and win._squelch_busy
    assert not sq.run(None, "status", {})["ok"]


# ---- the receiver

def test_tune_and_cb(qt):
    win = Win()
    engine = win.pages["SDR"].sdr
    win.playing = {"path": "https://a.example.com/x", "tags": {"title": "A"}, "playing": True}
    got = ask(qt, win, "tune", mhz=27.60125, mode="AM")
    assert got["ok"] and got["text"] == "Tuned to 27.60125 MHz AM."
    assert engine.audio_enabled and not win.playing["playing"]
    assert got["card"] == {"kind": "sdr", "title": "27.60125 MHz", "detail": "AM", "port": "sdr"} and win.now == "Home"
    assert ask(qt, win, "tune", mhz=98.8)["text"] == "Tuned to 98.8 MHz WFM."
    assert ask(qt, win, "cb", channel=19)["text"] == "Tuned to UK CB channel 19."
    assert ask(qt, win, "cb", channel=19, band="eu")["text"] == "Tuned to EU CB channel 19."
    assert "only tune from 24" in ask(qt, win, "tune", mhz=7.1)["text"]


def test_a_tune_the_receiver_has_not_confirmed_says_so(qt, monkeypatch):
    win = Win()
    win.pages["SDR"].sdr.lands = False
    real = sq.wait
    monkeypatch.setattr(sq, "wait", lambda w, ready, then, seconds: real(w, ready, then, 0.1, 20))
    assert "not confirmed" in ask(qt, win, "tune", mhz=100.0)["text"]


def test_the_receiver_is_started_and_waited_for(qt):
    win = Win(sdr=False)
    panel = win.pages["SDR"]
    win.open_tab = lambda name: setattr(win, "now", name) or setattr(panel, "starting", True) or True
    held = []
    sq.run_async(win, "tune", {"mhz": 100.0}, held.append)
    assert not held and win.now == "SDR"
    assert "still doing" in sq.run(win, "stop_sdr", {})["text"]
    panel.sdr, panel.starting = Engine(), False
    assert settle(qt, held)["ok"]
    win = Win(sdr=False)
    win.pages["SDR"].view.message = "The dongle is busy\n\nClose it."
    assert ask(qt, win, "tune", mhz=100.0)["text"] == "The SDR did not start. The dongle is busy."


@pytest.mark.parametrize("spoil,says", [
    (lambda w: (w.names.remove("SDR"), w.snap["rails"].update(SDR="off")), "rail is off"),
    (lambda w: setattr(w.pages["SDR"].sdr, "audio_recorder", 1), "recording"),
    (lambda w: setattr(w.pages["SDR"].capture_runner, "meteor", 1), "scheduled capture"),
    (lambda w: setattr(w.pages["SDR"].band_test, "active", True), "test or a hunt"),
    (lambda w: w.pages.update({"Ghost hunt": SimpleNamespace(ghost_sweeping=lambda: True)}), "Ghost hunt"),
    (lambda w: w.pages.update(Satellites=SimpleNamespace(_follow=1)), "following a satellite")])
def test_a_receiver_in_use_is_left_alone(qt, spoil, says):
    win = Win()
    spoil(win)
    engine = win.pages["SDR"].sdr
    for name, args in (("tune", {"mhz": 100.0}), ("cb", {"channel": 1})):
        got = ask(qt, win, name, **args)
        assert not got["ok"] and says in got["text"] and engine.asked == []


def test_stopping(qt):
    win = Win()
    engine = win.pages["SDR"].sdr
    engine.audio_enabled = True
    assert sq.run(win, "stop_audio", {})["ok"] and not engine.audio_enabled
    assert sq.run(win, "stop_audio", {})["text"] == "Nothing was playing."
    engine.audio_enabled, win.now = True, "SDR"
    assert "still on" in sq.run(win, "stop_sdr", {})["text"] and not engine.audio_enabled and not win.sdr_off.called
    win.now = "Home"
    assert sq.run(win, "stop_sdr", {})["text"] == "The SDR has stopped."
    assert win.sdr_off.called and win.res_held == {}


# ---- rails

def test_a_no_leaves_the_rail_alone(qt):
    win = Win(answer=False)
    got = ask(qt, win, "rail", name="GPS", on=True)
    assert not got["ok"] and "You said no" in got["text"] and win.switched == [] and len(win.asked) == 1
    assert win.asked[0] == "Squelch wants to turn the GPS rail on. Allow it?"


def test_a_yes_switches_it_and_waits_for_the_board(qt):
    win, held = Win(), []
    sq.run_async(win, "rail", {"name": "GPS", "on": True}, held.append)
    assert win.switched == ["GPS"] and not held
    win.snap["rails"]["GPS"], win.rail_busy = "on", False
    assert settle(qt, held)["text"] == "The GPS rail is on."
    assert ask(qt, win, "rail", name="GPS", on=True)["text"].endswith("already on.") and len(win.asked) == 1


def test_rails_that_are_refused_without_asking(qt, monkeypatch):
    win = Win()
    assert "sends by itself" in ask(qt, win, "rail", name="LORA", on=True)["text"]
    win.snap["power"]["capacity"] = 9
    assert "battery is too low" in ask(qt, win, "rail", name="GPS", on=True)["text"]
    win.snap["power"]["capacity"], win.snap["rails"]["USB"] = 80, "off"
    monkeypatch.setattr(data.usb_guard, "is_affected", lambda: True)
    assert "brown-out" in ask(qt, win, "rail", name="USB", on=True)["text"]
    win.rail_busy = True
    assert "Another rail" in sq.run(win, "rail", {"name": "GPS", "on": True})["text"]
    assert win.asked == [] and win.switched == []


def test_a_rail_that_changed_under_the_question_is_not_switched(qt):
    win = Win(answer=lambda w: w.snap["rails"].update(GPS="on") or True)
    assert "changed while" in ask(qt, win, "rail", name="GPS", on=True)["text"] and win.switched == []


def test_turning_usb_off_says_what_it_drops(qt):
    win = Win(answer=False)
    ask(qt, win, "rail", name="USB", on=False)
    assert "drops" in win.asked[0] and "keyboard" in win.asked[0]


# ---- stations

ROWS = [["a", "BBC Radio Sheffield", 53.4, -1.5, "GB", "United Kingdom", "AAC", "https://near.example.com/live"],
        ["b", "Radio Sheffield Hallam", 53.4, -1.5, "GB", "United Kingdom", "MP3", "https://two.example.com/live"]]


class Client:
    def __init__(self, everywhere=ROWS, near=(), note=""):
        self.everywhere, self.around, self.note, self.asked = everywhere, near, note, []

    def listing(self, name, lat=None, lon=None):
        self.asked.append((name, lat))
        rows = self.everywhere if lat is None else self.around
        data = {"stations": list(rows), "source": {"name": "Radio Browser"}}
        return together.Answer(None if self.note else data, self.note)

    def search(self, text):
        self.asked.append(text)
        places = [{"key": "city:1", "label": "Lima", "lat": -12, "lon": -77}] if text == "Lima" else []
        return together.Answer({"places": places}, "")


def with_client(monkeypatch, client, refused=""):
    win = Win()
    win.together = SimpleNamespace(client=client)
    monkeypatch.setattr(together, "reaches_public", lambda url: refused)
    return win


def test_finding_stations(qt, monkeypatch):
    win = with_client(monkeypatch, Client())
    text = ask(qt, win, "find_stations", query="radio sheffield")["text"]
    assert text.startswith("Found 2: Radio Sheffield Hallam") and "Radio Browser" in text and win.now == "Home"
    client = Client(everywhere=(), near=ROWS)
    assert "Found 2" in ask(qt, with_client(monkeypatch, client), "find_stations", query="Lima")["text"]
    assert "Found 1: BBC" in ask(qt, with_client(monkeypatch, client), "find_stations", query="bbc Lima")["text"]
    none = with_client(monkeypatch, Client())
    assert ask(qt, none, "find_stations", query="zz top")["text"] == "No station matches that."
    gone = Client(note=together.UNREACHABLE)
    assert ask(qt, with_client(monkeypatch, gone), "find_stations", query="Lima")["text"] == together.UNREACHABLE
    assert len(gone.asked) == 1


def test_playing_a_station(qt, monkeypatch):
    win = with_client(monkeypatch, Client())
    win.pages["SDR"].sdr.audio_enabled = True
    got = ask(qt, win, "play_station", query="BBC Radio Sheffield")
    assert got["text"] == "Playing BBC Radio Sheffield." and got["card"]["port"] == "audio"
    assert win.now == "Media" and win.playing["path"] == ROWS[0][-1] and not win.pages["SDR"].sdr.audio_enabled
    win = with_client(monkeypatch, Client(), refused="That address was refused.")
    assert ask(qt, win, "play_station", query="BBC")["text"] == "That address was refused." and win.playing is None
    win.media_on = False
    assert "Media tab" in ask(qt, win, "play_station", query="BBC")["text"]
    win.names.remove("Together")
    assert "Together tab is off" in ask(qt, win, "find_stations", query="BBC")["text"]
    assert not sq.run(Win(), "play_station", {"query": "BBC"})["ok"]


def test_a_step_that_breaks_later_still_answers(qt, monkeypatch, capsys):
    win = with_client(monkeypatch, Client())
    win.pages["Media"].play_stream = Mock(side_effect=RuntimeError("gone"))
    assert ask(qt, win, "play_station", query="BBC")["text"] == "That did not work."


# ---- the socket

def test_the_socket_answers_later_and_leaves_the_window_alone(qt, monkeypatch, tmp_path):
    monkeypatch.setenv("TMPDIR", "/tmp")
    name = f"aio_sq_{os.getpid()}"
    win, raised, held = Win(), [], []
    monkeypatch.setattr(single_instance, "raise_window", raised.append)
    server = single_instance.start_server(name)
    single_instance.serve_raise_requests(server, lambda: win,
                                         lambda text: sq.request(win, text) or kit_test.request(win, text))

    def from_outside(*request):
        held.clear()
        threading.Thread(target=lambda: held.append(sq.send(*request, server=name, wait_s=5)), daemon=True).start()
    try:
        from_outside("rail", {"name": "GPS", "on": True})
        end = time.monotonic() + 3
        while not win.switched and time.monotonic() < end:
            qt.processEvents()
        for _ in range(20):
            qt.processEvents()
        assert win.switched == ["GPS"] and not held                 # asked and switched, still waiting for the board
        win.snap["rails"]["GPS"], win.rail_busy = "on", False
        assert settle(qt, held)["text"] == "The GPS rail is on." and win.said == ["Squelch: The GPS rail is on."]
        from_outside("status", {})
        assert settle(qt, held)["ok"] and len(win.said) == 1
        for _ in range(20):
            qt.processEvents()
        assert raised == []
        held.clear()
        threading.Thread(target=lambda: held.append(kit_test.send("kit-test nonsense", name)), daemon=True).start()
        assert settle(qt, held) == "no: unknown test"
        for _ in range(20):
            qt.processEvents()
        assert raised                                               # the other messages still bring it forward
    finally:
        server.close()


def test_requests_that_are_not_ours_or_not_readable(qt):
    assert sq.request(Win(), "raise") is None and sq.request(Win(), "kit-test all") is None
    for body in ("", "nonsense", "[]", '{"action": "status"}', '{"action": "status", "args": {}, "run": "id"}',
                 '{"action": "status", "args": {}}' + " " * sq.MAX_REQUEST):
        assert "could not be read" in sq.request(Win(), "squelch " + body).text



# ---- the real window

def test_in_the_real_window(qt, offline_layout, tmp_path, monkeypatch):
    from ops_gui import app
    from tests.sdr_helpers import make_sdr
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    monkeypatch.setattr("ops_gui.usb_guard.is_affected", lambda path=None: False)
    assert data.save_settings({"guided_tour_seen": True, "theme": "dark", "home_tab": True, "start_screen": "Home"})
    snap = {"rails": {"GPS": "off", "SDR": "on", "LORA": "off", "USB": "off"},
            "power": {"capacity": 80, "status": "Full"}}
    monkeypatch.setattr(data, "fetch_snapshot", lambda **kw: data.SnapshotResult(snap, None, ""))

    def set_rail(name, on, runner=None):
        snap["rails"][name] = "on" if on else "off"
        return True, ""
    monkeypatch.setattr(data, "set_rail", set_rail)
    win = app.build_window()
    asked, engine, panel = [], make_sdr(), win.pages["SDR"]
    try:
        win.show()
        end = time.monotonic() + 10
        while "SDR" not in win.names and time.monotonic() < end:        # the first reading of the board
            qt.processEvents()
        engine.active = True
        engine.request_tune = Mock(side_effect=lambda mhz, recenter: setattr(engine, "freq_mhz", mhz))
        engine.start_audio = lambda mhz: setattr(engine, "audio_enabled", True)
        engine.stop_audio = lambda: setattr(engine, "audio_enabled", False)
        panel.sdr = win.sdr = engine
        win.res_held["sdr"] = "SDR"
        assert ask(qt, win, "cb", channel=1, band="eu")["text"] == "Tuned to EU CB channel 1."
        assert ask(qt, win, "tune", mhz=118.5)["text"] == "Tuned to 118.5 MHz AM."
        assert "118.5 MHz AM with its sound on" in sq.run(win, "status", {})["text"]
        assert sq.run(win, "open_tab", {"tab": "help"})["ok"] and win.current_name() == "Help"
        for answer, says in ((False, "You said no"), (True, "rail is on.")):
            monkeypatch.setattr(win, "ask", lambda text: asked.append(text) or answer)
            assert says in ask(qt, win, "rail", name="GPS", on=True)["text"]
            assert snap["rails"]["GPS"] == ("on" if answer else "off")
        assert len(asked) == 2                              # the app's own switch does not ask again
        assert ask(qt, win, "stop_sdr")["text"] == "The SDR has stopped." and panel.sdr is None
    finally:
        panel.sdr = win.sdr = None
        win.close()
        offline_layout(win)


def test_an_action_from_outside_shows_its_card_and_uncovers_the_tab(monkeypatch):
    from types import SimpleNamespace
    from ops_gui import squelch_cards, squelch_view
    seen = []
    monkeypatch.setattr(squelch_cards, "show", lambda win, card: seen.append(card))
    monkeypatch.setattr(squelch_view, "close", lambda win: seen.append("closed"))
    win = SimpleNamespace()
    sq.show_off(win, "tune", {"kind": "sdr"})
    sq.show_off(win, "open_tab", None)
    assert seen == [{"kind": "sdr"}, "closed", None]
    monkeypatch.setattr(squelch_cards, "show", lambda win, card: 1 / 0)
    sq.show_off(win, "tune", {"kind": "sdr"})                   # a card that fails never loses the answer


@pytest.fixture(autouse=True)
def no_radio_browser(monkeypatch):
    monkeypatch.setattr(together, "fetch", lambda *_a, **_k: (404, {}, b""))


def test_a_station_with_no_place_is_found_in_radio_browser(monkeypatch):
    asked = []

    def fetch(method, url, headers, body=None, site=None):
        asked.append((url, site))
        return 200, {}, json.dumps([
            {"name": "BBC Radio Sheffield", "url_resolved": "https://example.org/a.m3u8", "country": "UK"},
            {"name": "Radio Leeds", "url_resolved": "https://example.org/b"}, {"name": "Bad", "url": "file:///x"}, 3]).encode()
    nothing = Client(everywhere=(), near=())
    assert sq.look_up(nothing, "nothing here")[0] == []
    monkeypatch.setattr(together, "fetch", fetch)
    found, credit, note = sq.look_up(nothing, "bbc radio sheffield")
    assert [r["name"] for r in found] == ["BBC Radio Sheffield"] and credit == "Radio Browser" and not note
    assert len(asked) == 1 and asked[0][0].startswith(asked[0][1] + "/") and asked[0][1] == sq.BROWSER
    monkeypatch.undo()
    with pytest.raises(OSError):                            # each address is fetched for its own site only
        together.fetch("GET", sq.BROWSER + "/x", {})


# ---- a question answered by voice

class Talking:
    """Squelch's view with its microphone open."""
    ears = object()

    def __init__(self, win, answer):
        self.answer, self.heard = answer, []
        win.squelch, self.isVisible = self, lambda: True

    def ask_aloud(self, question, then):
        self.heard.append(question)
        if self.answer != "later":
            then(self.answer)
        self.then = then


@pytest.mark.parametrize(("answer", "says"), [(False, "You said no"), (None, "There was no answer")])
def test_a_spoken_no_or_silence_leaves_the_rail_alone(qt, answer, says):
    win = Win()
    view = Talking(win, answer)
    got = ask(qt, win, "rail", name="GPS", on=True)
    assert not got["ok"] and says in got["text"] and win.switched == [] == win.asked
    assert view.heard == ["Shall I turn the GPS rail on?"]


def test_a_spoken_yes_switches_the_rail_and_warnings_are_said(qt):
    win, held = Win(), []
    win.asked = ["by voice"]
    view = Talking(win, True)
    sq.run_async(win, "rail", {"name": "USB", "on": False}, held.append)
    assert win.switched == ["USB"] and "keyboard" in view.heard[0] and view.heard[0].endswith("Shall I turn the USB rail off?")
    win.snap["rails"]["USB"], win.rail_busy = "off", False
    assert settle(qt, held)["text"] == "The USB rail is off." and win.asked == ["by voice"]
    assert "sends by itself" in ask(qt, win, "rail", name="LORA", on=True)["text"] and len(view.heard) == 1


def test_a_late_yes_is_checked_again(qt):
    win, held = Win(), []
    view = Talking(win, "later")
    sq.run_async(win, "rail", {"name": "GPS", "on": True}, held.append)
    assert not held and win.switched == []
    win.snap["power"]["capacity"] = 9
    view.then(True)
    assert "battery is too low" in settle(qt, held)["text"] and win.switched == []


def test_tuning_with_the_rail_off_offers_to_switch_it_on(qt, monkeypatch):
    monkeypatch.setattr(sq, "WAKE_S", 0)
    win, held = Win(), []
    win.snap["rails"]["SDR"] = "off"
    win.names.remove("SDR")
    assert "Switch it on first" in ask(qt, win, "tune", mhz=98.8)["text"]         # with no conversation, as before
    win.asked = ["by voice"]
    view = Talking(win, True)
    sq.run_async(win, "tune", {"mhz": 98.8}, held.append)
    assert view.heard == ["Shall I turn the SDR rail on?"] and win.switched == ["SDR"] and not held
    win.snap["rails"]["SDR"], win.rail_busy = "on", False
    win.names.append("SDR")
    assert settle(qt, held)["text"].startswith("Tuned to 98.8 MHz") and win.pages["SDR"].sdr.audio_enabled


def test_the_persons_own_music(qt):
    win, did = Win(), []
    page = win.pages["Media"]
    page.toggle = lambda: did.append("toggle") or win.playing.update(playing=not win.playing["playing"])
    page.play_next = lambda: did.append("next") or setattr(win, "playing", {"path": "/home/me/Private song.flac", "tags": {}, "playing": True})
    win.pages["SDR"].sdr.audio_enabled = True
    got = ask(qt, win, "play_media")
    assert got["ok"] and did == ["next"] and "Private" not in json.dumps(got) and not win.pages["SDR"].sdr.audio_enabled
    assert "already" in ask(qt, win, "play_media")["text"] and did == ["next"]
    assert ask(qt, win, "play_media", what="pause")["text"] == "Paused." and did == ["next", "toggle"]
    assert ask(qt, win, "play_media")["ok"] and did[-1] == "toggle" and win.playing["playing"]
    assert ask(qt, win, "play_media", what="next")["ok"] and did[-1] == "next"
    page.play_next = lambda: None
    win.playing = None
    assert "no music" in ask(qt, win, "play_media")["text"]


def test_the_sound_is_turned_down_and_back_up_without_saving_it():
    win, set_to = Win(), []
    win.pages["Media"].duck = set_to.append
    sq.duck(win, .1)
    sq.duck(win, 1.0)
    assert set_to == [.1, 1.0] and win.pages["SDR"].sdr.duck == 1.0


def test_one_of_the_persons_videos_plays_over_him_or_in_its_tab(qt):
    for talking in (False, True):
        win, did = Win(), []
        page = win.pages["Media"]
        page.play_next = lambda: None
        page.play_video = lambda w=win: setattr(w, "playing", {"path": "/home/me/Private film.mp4", "tags": None, "playing": True}) or True
        page.pip_use, page.pip_start, page.pip_stop = did.append, lambda d=did: d.append("out"), lambda d=did: d.append("in")
        if talking:
            view = Talking(win, True)
            view.film_room, view.stay_on_top = lambda: "room", lambda force: None
        got = ask(qt, win, "play_media", what="video")
        assert got["text"] == "Playing your video." and "Private" not in json.dumps(got)
        if talking:
            assert win.now == "Home" and did[1] == "out" and did[0]() == "room"
        else:
            assert win.now == "Media" and did == []
        assert sq.still_on(win, "radio") and sq.run(win, "stop_audio", {})["ok"] and did[-1] == "in" and not sq.still_on(win, "radio")
    page.play_video = lambda: False
    assert "no videos" in ask(qt, win, "play_media", what="video")["text"]


def test_hiss_is_turned_down_further_than_a_station():
    win = Win()
    engine = win.pages["SDR"].sdr
    for heard, want in ((0, sq.HISS), (.5, .15)):
        engine.heard_level = lambda level=heard: level
        sq.duck(win, .15)
        assert engine.duck == want
    engine.heard_level = lambda: 0
    sq.duck(win, 1.0)
    assert engine.duck == 1.0


def test_how_loud_the_kit_is_follows_the_station_the_volume_and_the_duck():
    win = Win()
    engine = win.pages["SDR"].sdr
    engine.heard_level, engine.duck = lambda: 0.0, 1.0
    assert sq.sounding(win) == 0
    engine.heard_level = lambda: (.1 * 5) ** .6                          # what the SDR gives for a tenth of full scale
    assert abs(sq.sounding(win) - .1) < 1e-6
    engine.duck = .5
    win.pages["Media"].heard_volume = lambda: .4
    assert abs(sq.sounding(win) - (.05 + .4 * sq.MEDIA_LOUDNESS)) < 1e-6


def test_switching_the_sdr_off_is_a_short_question(qt):
    win = Win()
    view = Talking(win, False)
    ask(qt, win, "rail", name="SDR", on=False)
    assert view.heard == ["Shall I turn the SDR rail off?"]
