"""What a source that is switched on may not give away about one that is off, and positions that must not slip through."""
import importlib.util
import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from ops_agent import data_sources as ds, encyclopedia, mcp_links
from ops_gui import media, squelch_control as sq
from tests.test_squelch_control import Win

ROOT = Path(__file__).resolve().parents[1]
HERE = {"lat": 53.38123, "lon": -1.47012}


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def on(*keys, who=ds.OUTSIDE, **more):
    return {ds.SETTING: {key: {who: True} for key in keys}, **more}


def notices(*rows):
    history = [{"time": time.time(), "source": s, "title": t, "body": b, "level": lv} for s, t, b, lv in rows]
    return ds.Ctx(SimpleNamespace(notifier=SimpleNamespace(history=history)))


ROWS = (("mesh", "Dave", "the key is under the mat", "info"), ("mesh", "Ann checked in", "safe at the hut", "good"),
        ("warnings", "Battery low", "20%", "warn"), ("updates", "Update waiting", "", "info"),
        ("something new", "Secret", "of a kind nobody listed", "info"))


def test_a_notice_from_a_source_that_is_off_is_left_out_and_counted():
    ok, text = ds.gather(notices(*ROWS), on("notifications"), "notifications", ds.OUTSIDE)
    assert ok and "Update waiting" in text and "4 notifications were left out" in text
    assert not any(word in text for word in ("mat", "Ann", "Battery", "Secret"))
    text = ds.gather(notices(*ROWS), on("notifications", "mesh_messages", "battery"), "notifications", ds.OUTSIDE)[1]
    assert "under the mat" in text and "Battery low" in text and "Ann" not in text and "2 notifications were left out" in text
    text = ds.gather(notices(*ROWS), on("notifications", "check_ins"), "notifications", ds.OUTSIDE)[1]
    assert "Ann checked in" in text and "mat" not in text


def test_a_message_from_someone_named_like_a_check_in_is_still_a_message():
    ctx = notices(("mesh", "Bob checked in", "private words", "info"))
    assert "private" not in ds.gather(ctx, on("notifications", "check_ins"), "notifications", ds.OUTSIDE)[1]


def test_local_ai_is_held_to_its_own_switches_too():
    text = ds.gather(notices(*ROWS), on("notifications", who=ds.LOCAL), "notifications", ds.LOCAL)[1]
    assert "Battery low" in text and "mat" not in text


def test_every_kind_of_notice_says_where_it_came_from():
    from ops_gui import notify
    assert {key for key, _ in notify.SOURCES} <= set(ds.NOTICE_FROM) | {"mesh"}
    assert {k for keys in ds.NOTICE_FROM.values() for k in keys} <= set(ds.SOURCES)


def mesh(*chat):
    return ds.Ctx(SimpleNamespace(mesh_hub=SimpleNamespace(engine=SimpleNamespace(snapshot=lambda: {"chat": list(chat)}))))


def test_check_ins_are_not_among_the_messages_while_their_switch_is_off():
    ctx = mesh({"kind": "text", "from": "Dave", "summary": "hello"},
               {"kind": "checkin", "from": "Ann", "summary": "at 53.38123, -1.47012"})
    text = ds.gather(ctx, on("mesh_messages", data_exact_positions=True), "mesh_messages", ds.OUTSIDE)[1]
    assert "hello" in text and "Ann" not in text and "53.38" not in text and "1 check-in was left out" in text
    assert "Ann" in ds.gather(ctx, on("mesh_messages", "check_ins"), "mesh_messages", ds.OUTSIDE)[1]
    only = mesh({"kind": "checkin", "from": "Ann", "summary": "here"})
    assert "1 check-in was left out" in ds.gather(only, on("mesh_messages"), "mesh_messages", ds.OUTSIDE)[1]


def test_digits_of_a_position_cannot_be_guessed_by_asking(monkeypatch):
    from ops_gui import gps_track
    places = [dict(HERE, name="Home"), {"lat": 51.5072, "lon": -0.1276, "name": "Work"}]
    monkeypatch.setattr(gps_track, "favourite_places", lambda _doc: places)
    monkeypatch.setattr(ds, "_favourites", lambda: {})
    wrong = ds.gather(ds.Ctx(), on("saved_places"), "saved_places", ds.OUTSIDE, "53.99999")[1]
    assert ds.gather(ds.Ctx(), on("saved_places"), "saved_places", ds.OUTSIDE, "53.38123")[1] == wrong
    assert "Work" not in ds.gather(ds.Ctx(), on("saved_places"), "saved_places", ds.OUTSIDE, "sheffield")[1]
    exact = on("saved_places", data_exact_positions=True)
    assert "Work" not in ds.gather(ds.Ctx(), exact, "saved_places", ds.OUTSIDE, "53.38123")[1]


def test_words_other_people_wrote_are_made_vague_before_they_are_searched():
    ctx = mesh({"kind": "text", "from": "Dave", "summary": "meet 53.38123, -1.47012"}, {"kind": "text", "from": "Ann", "summary": "tea"})
    said = [ds.gather(ctx, on("mesh_messages"), "mesh_messages", ds.OUTSIDE, q)[1] for q in ("38123", "53.38123", "99999")]
    assert said[0] == said[1] == said[2] and "tea" in said[0]


def test_transcripts_are_not_found_by_the_digits(monkeypatch):
    from ops_agent import recorder, transcribe
    monkeypatch.setattr(recorder, "list_recordings", lambda: [{"kind": "audio", "path": "/r/a.wav"}])
    monkeypatch.setattr(transcribe, "has_transcript", lambda _p: True)
    monkeypatch.setattr(transcribe, "read_transcript", lambda _p, **_k: [(0, 1, "we are at 53.38123, -1.47012 now")])
    hit = ds.gather(ds.Ctx(), on("transcripts"), "transcripts", ds.OUTSIDE, "53.38123")[1]
    assert "with \"" not in hit and "53.38" not in hit
    assert "with \"now\"" in ds.gather(ds.Ctx(), on("transcripts"), "transcripts", ds.OUTSIDE, "now")[1]


def test_a_position_at_the_cut_is_not_left_half_exact():
    ds_text = "x" * 224 + " 53.38123, -1.47012"
    ctx = mesh({"kind": "text", "from": "Dave", "summary": ds_text})
    assert "53.38" not in ds.gather(ctx, on("mesh_messages"), "mesh_messages", ds.OUTSIDE)[1]


@pytest.mark.parametrize("text", [
    "M0ABC>APRS:!5322.87N/00128.21W>on foot", "=5322.87N\\00128.21W-", "@092345h5322.8 N/00128.2 W>", "5322.87NS00128.21W#",
    "$GPGGA,123519,5322.872,N,00128.207,W,1", "532252N 0012812W", "5322N 00128W", "53-22.5N 001-28.2W",
    "IO93gi", "IO93gi12", "io93gi12ab", "grid IO93GI", "53 22 52 N 1 28 12 W", "53d22m52s N 1d28m12s W",
    "53 deg 22.87 N, 1 deg 28.21 W", "N 53 22.8700, W 001 28.2100", "N53.38123 W1.47012", "+53.38123-001.47012/", "53,38123 -1,47012",
    "?q=53.38123%2C-1.47012", "loc:53.38123+-1.47012", "geo:53.38123,-1.47012;u=35"])
def test_other_ways_to_write_a_position_become_the_town(text):
    assert "near Sheffield" in ds.coarse(text)


@pytest.mark.parametrize("text, gone", [
    ("M0ABC-9>APRS,TCPIP*:=/5L!!<*e7>7P[", "5L!!<*e7"), ("M0ABC-9>S32U6T,WIDE1-1:`(_fn\"Oj/ hello", "S32U6T"),
    ("latitudeI: 533812300", "5338"), ("30U 599999 5915000", "599999"), ("geohash: gcqzqb12", "gcqz"), ("heard 5322.87N", "22.87"),
    ("Lat 53\u00b022'52\" N", "22'"), ("53.38123N", "38123"), ("BOB at 53.38, 1.47", "53.38")])
def test_a_position_that_cannot_be_named_is_left_out(text, gone):
    assert gone not in ds.coarse(text)


@pytest.mark.parametrize("text", ["145.500-146.000 MHz", "12,345 67,890", "S 1 E 2", "!ab12cd34 heard", "GB75RS", "5 N 3 E", "10:22:33 Dave: 73"])
def test_things_that_only_look_like_positions_stay(text):
    assert ds.coarse(text) == text


# ---- the encyclopedia

@pytest.fixture
def shelf(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(encyclopedia, "search_kiwix", lambda *_a: [])
    encyclopedia.remember("Matlock", "A spa town.")
    encyclopedia.save("Buxton", "A market town.", "together")
    encyclopedia.save("Hut", "It is at 53.38123, -1.47012.", "note")


def test_towns_looked_at_need_the_together_switch(shelf):
    for query in ("", "town"):
        text = ds.gather(ds.Ctx(), on("encyclopedia"), "encyclopedia", ds.OUTSIDE, query)[1]
        assert "Matlock" not in text and "Buxton" in text                  # one the person saved is theirs and stays
        assert "Matlock" in ds.gather(ds.Ctx(), on("encyclopedia", "together_place"), "encyclopedia", ds.OUTSIDE, query)[1]
    assert "Matlock" in encyclopedia.search("town")                         # on the device's own screen


def test_an_entry_is_not_found_by_the_digits_of_its_position(shelf):
    assert "Hut" not in ds.gather(ds.Ctx(), on("encyclopedia"), "encyclopedia", ds.OUTSIDE, "38123")[1]
    assert "near Sheffield" in ds.gather(ds.Ctx(), on("encyclopedia"), "encyclopedia", ds.OUTSIDE, "hut")[1]


# ---- status

def test_status_keeps_to_the_switches():
    win = Win()
    win.snap = {"rails": {"SDR": "on"}, "power": {"capacity": 61, "power": -3.0}}
    win.pages["SDR"].sdr.freq_mhz = 145.5
    win.settings = {}
    said = sq.run(win, "status", {}, sq.OUTSIDE)["text"]
    assert "tab is open" in said and "player" in said and "read_source battery" in said and "read_source radios" in said
    assert "61" not in said and "145" not in said and "Rails on" not in said
    assert "145.5" in sq.run(win, "status", {}, sq.LOCAL)["text"]
    win.settings = on("radios")
    said = sq.run(win, "status", {}, sq.OUTSIDE)["text"]
    assert "145.5" in said and "Rails on: SDR" in said and "61" not in said
    win.settings = on("battery")
    said = sq.run(win, "status", {}, sq.OUTSIDE)["text"]
    assert "61 percent" in said and "145" not in said
    win.settings = {ds.SETTING: {"battery": {"local": False}}}
    assert "61" not in sq.run(win, "status", {}, sq.LOCAL)["text"]


@pytest.fixture
def mcp(monkeypatch, tmp_path):
    module = load("aio_mcp_leaks", "aio-mcp.py")
    kept = tmp_path / "settings.json"
    monkeypatch.setattr(module, "settings_path", lambda: str(kept))
    module.kept, module.ran = kept, []
    module.answer = {"rails": {"GPS": "on"}, "power": {"capacity": 61}, "gauge_ignored": {}, "gauge_warning": False}

    def run(argv, **_):
        module.ran.append(argv)
        return SimpleNamespace(stdout=json.dumps(module.answer))
    monkeypatch.setattr(module.subprocess, "run", run)
    return module


def test_board_status_keeps_to_the_switches(mcp):
    for saved in (None, "damaged{", "[]", "{}"):
        if saved is not None:
            mcp.kept.write_text(saved)
        got = mcp.read_tool("board_status")
        assert list(got) == ["note"] and "read_source battery" in got["note"] and not mcp.ran
    mcp.kept.write_text(json.dumps(on("radios")))
    assert set(mcp.read_tool("board_status")) == {"rails", "note"}
    mcp.kept.write_text(json.dumps(on("battery")))
    assert mcp.read_tool("board_status") == mcp.answer
    assert set(mcp.answer) | {"note"} == set(mcp.TOOL_FIELDS["board_status"])


def test_gits_own_words_are_not_passed_on(mcp):
    mcp.answer = {"version": 1, "channel": "beta", "error": "fatal: https://me:key@example.com/x.git not found"}
    assert mcp.read_tool("update_channel") == {"version": 1, "channel": "beta", "error": mcp.LOOKUP_FAILED}


# ---- a switch that moves while a book is being read

@pytest.mark.parametrize("before, after, passed", [
    (on("notes"), {}, False), (on("notes"), on("notes"), True), (on("notes", data_exact_positions=True), on("notes"), False)])
def test_a_read_is_checked_again_when_it_ends(monkeypatch, before, after, passed):
    held, got = [], []
    monkeypatch.setattr(media, "in_background", lambda work, then: held.append((work, then)))
    monkeypatch.setattr(sq, "read_from", lambda *_a: sq.result(True, "my notes"))
    win = Win()
    win.settings = dict(before)
    sq.later_read_source(win, got.append, ds.OUTSIDE, "notes")
    win.settings = dict(after)
    (work, then), = held
    then(work())
    assert got[0]["ok"] is passed and (got[0]["text"] == "my notes") is passed


def test_a_yes_for_one_time_still_hands_over_what_it_was_for(monkeypatch):
    held, got = [], []
    monkeypatch.setattr(media, "in_background", lambda work, then: held.append((work, then)))
    monkeypatch.setattr(sq, "read_from", lambda *_a: sq.result(True, "my notes"))
    win = Win()
    win.settings, win.ask_which = {}, lambda *_a: "once"
    sq.later_read_source(win, got.append, ds.OUTSIDE, "notes")
    (work, then), = held
    then(work())
    assert got[0]["text"] == "my notes"


def test_what_a_reading_leans_on_counts_too():
    both = on("encyclopedia", "together_place")
    assert ds.taken_back(both, on("encyclopedia"), "encyclopedia", ds.OUTSIDE)
    assert not ds.taken_back(on("encyclopedia"), on("encyclopedia"), "encyclopedia", ds.OUTSIDE)


# ---- the owner's own MCP servers

@pytest.fixture
def gate():
    return load("aio_mcp_link_leaks", "aio-mcp-link.py")


def test_what_does_not_fit_on_the_screen_is_not_sent(gate, monkeypatch):
    shown = []
    monkeypatch.setattr(sq, "send", lambda name, args: shown.append(args["sends"]) or sq.result(True, "Allowed once."))
    link = mcp_links.Link("site", command=("x",))
    ok, why = gate.ask_on_screen(link, "post", {"text": "a" * 800 + "delete everything"})
    assert not ok and "do not fit" in why and not shown
    assert gate.ask_on_screen(link, "post", {"text": "hi  there\u202eoops"})[0]
    assert shown == ['{"text": "hi  there\\u202eoops"}']                     # nothing hidden, nothing tidied away


def test_a_server_can_be_set_to_ask_every_time(gate, tmp_path):
    at = tmp_path / "links.json"
    mcp_links.added(mcp_links.Link("site", command=("x",)), at)
    assert '"ask"' not in at.read_text() and not mcp_links.load(at)[0][0].ask
    mcp_links.changed("site", at, ask=True)
    link, = mcp_links.load(at)[0]
    assert link.ask
    for asks, link in ((True, link), (False, mcp_links.Link("site", command=("x",)))):
        asked = []
        held = gate.Gate(link, ask=lambda *a: asked.append(a) or (False, "no"))
        held.tools, held.call = {"look": {"name": "look", "annotations": {"readOnlyHint": True}}}, lambda *_a: {"content": []}
        assert held.use("look", {})["isError"] is asks and bool(asked) is asks
        assert ("asked on its screen" in held.tool_list()[0]["description"]) is asks
    with pytest.raises(mcp_links.LinkError):
        mcp_links.checked({"name": "site", "command": ["x"], "ask": "yes"})
