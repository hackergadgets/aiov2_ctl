"""The Together tab (#557). Every answer here is made up and nothing reaches the network."""
import json
import os
import stat
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ops_agent import encyclopedia, together as tg


@pytest.fixture(autouse=True)
def private_encyclopedia(tmp_path, monkeypatch):
    """What a test opens is never remembered in the encyclopedia of whoever runs it."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(encyclopedia, "silenced", lambda: False)
    yield
    written()


def written():
    """Wait for anything still being remembered, before its folder is the real one again."""
    for thread in threading.enumerate():
        if thread.name.startswith("remember "):
            thread.join(10)


NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
SOURCE = {"name": "Together", "attribution": "Compiled by Together", "datasets": [
    {"name": "GeoNames", "attribution": "Place data from GeoNames"}, {"name": "Odd", "url": "u", "licence": "CC0"}]}


def place(key="city:1", label="Sheffield, United Kingdom", tz="Europe/London", lat=53.38, lon=-1.47, **more):
    return {"key": key, "label": label, "country": label.split(", ")[-1], "tz": tz, "lat": lat, "lon": lon,
            "population": 560000, **more}


PLACES = {"city:1": place(), "city:2": place("city:2", "Lima, Peru", "America/Lima", -12.05, -77.04)}
LAND = {"cldr": {"languages": {"en": {"name": "English", "share": 98, "official": True},
                               "fr": {"name": "French", "share": 17, "official": False}},
                 "currency": {"name": "British pound", "code": "GBP"}},
        "geonames": {"continent": "Europe", "capital": "London"},
        "birds": {"birds": [["robin", 1], ["mallard", 2]]},
        "holidays": {"days": [["2026-01-01", "New Year's Day"], ["2026-12-25", "Christmas Day"]]}}
TOWN = {"climate": {"t": [3, 3, 5, 8, 11, 14, 16, 15, 13, 10, 6, 4], "rain": 740, "kg": "Cfb"},
        "links": {"twins": {"2": None}, "clubs": [{"name": "Sheffield F.C."}]}, "geonames": {"elev": 80}}
STATIONS = {"source": {"name": "Radio Browser", "licence": "Free"}, "stations": [
    ["b", "Far <b>FM</b>", -12, -77, "PE", "Peru", "MP3", "https://far.example.com/live"],
    ["a", "Near\x00 FM\u202e", 53.4, -1.5, "GB", "United Kingdom", "AAC", "https://near.example.com:8000/live"],
    ["c", "Inside", 53.4, -1.5, "GB", "", "MP3", "http://192.168.1.1/admin"], ["d", "Short"], 7]}
RECEIVERS = {"receivers": [{"name": "Kiwi", "lat": 51, "lon": 0, "url": "http://kiwi.example.org:8073", "users": 2,
                            "max": 8, "antenna": "Dipole"}]}
MOMENTS = {"source": SOURCE, "now": [{"type": "moon", "text": "The Moon is full.", "at": "2026-06-01T12:00:00Z"}],
           "moments": [{"at": "2026-06-01T11:30:00Z", "text": "Sunset reached <i>Lima</i>.\n",
                        "places": [{"key": "city:2", "label": "Lima, Peru"}]}, {"text": 5}, None]}
LIVE = {"source": SOURCE, "people": 5, "places": [place(count=5), place("bad key", count=3)]}


class Site:
    """Stands in for the network. `answers` maps a path to (status, headers, body), or to None for no answer."""

    def __init__(self, **changes):
        self.asked, self.clock, self.answers = [], 1000.0, {}
        public = tg.PUBLIC
        self.good(public + "/places", {"places": list(PLACES.values()), "source": SOURCE})
        self.good(public + "/places/near", {"places": [PLACES["city:1"]], "source": SOURCE})
        for key, spot in PLACES.items():
            self.good(f"{public}/places/{key}", {"place": spot, "facts": {"place": TOWN, "country": LAND},
                                                 "source": SOURCE})
            self.good(f"{public}/sky/{key}", {"sky": {"solar_state": "day", "day_length_minutes": 990, "moon": {
                "phase": "full moon", "illumination": 0.97}}, "source": SOURCE})
            self.good(f"{public}/weather/{key}", {"weather": {"words": "light rain", "temperature_c": 11},
                                                  "source": {"attribution": "Weather from MET Norway"}})
        self.good(public + "/moments", MOMENTS)
        self.good(public + "/live/summary", LIVE)
        self.good("/api/v1/radio", STATIONS)
        self.good("/api/v1/receivers", RECEIVERS)
        self.answers.update(changes)

    def good(self, path, data, **headers):
        self.answers[path] = (200, {"cache-control": "public, max-age=30", **headers}, json.dumps(data).encode())

    def __call__(self, method, url, headers, body=None):
        assert url.startswith("https://to.gether.earth/") and headers["User-Agent"] == "aiov2_ctl"
        self.asked.append((method, url, headers, body))
        got = self.answers.get(urllib.parse.urlsplit(url).path, (404, {}, b"{}"))
        if got is None:
            raise OSError("no network")
        return got

    def client(self):
        return tg.Client(self, clock=lambda: self.clock)

    def urls(self):
        return [url for _, url, _, _ in self.asked]


# ---- the client

def test_a_position_never_leaves_finer_than_two_decimals():
    site = Site()
    found, note = site.client().nearest(53.381234567, -0.001234)
    assert found["key"] == "city:1" and note == ""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(site.urls()[0]).query)
    assert query["lat"] == ["53.38"] and query["lon"] == ["0.00"]
    assert "381234" not in repr(site.asked) and "1234" not in repr(site.asked)


def test_bad_and_oversized_answers_become_a_note():
    path = tg.PUBLIC + "/moments"
    for raw, note in ((b"<html>", tg.UNREADABLE), (b"[1]", tg.UNREADABLE), (b"[" * 200000, tg.UNREADABLE),
                      (b'{"a": NaN}', tg.UNREADABLE), (b"\xff{}", tg.UNREADABLE),
                      (b" " * (tg.MAX_BYTES + 1), tg.TOO_LARGE)):
        assert Site(**{path: (200, {}, raw)}).client().moments() == (None, note)
    assert Site(**{path: None}).client().moments() == (None, tg.UNREACHABLE)
    assert "500" in Site(**{path: (500, {}, b"")}).client().moments().note
    assert "302" in Site(**{path: (302, {"location": "http://10.0.0.1/"}, b"")}).client().moments().note


def test_answers_are_kept_for_as_long_as_they_allow_then_checked_by_etag():
    site = Site()
    path = tg.PUBLIC + "/places/city:1"
    site.good(path, {"place": PLACES["city:1"]}, etag='W/"one"')
    client = site.client()
    assert client.get(path).data == client.get(path).data and len(site.asked) == 1
    site.clock += 31
    site.answers[path] = (304, {"cache-control": "max-age=30"}, b"")
    assert client.get(path).data["place"]["key"] == "city:1"
    assert site.asked[-1][2]["If-None-Match"] == 'W/"one"'
    client.get(path)
    assert len(site.asked) == 2
    site.clock += 31
    site.answers[path] = None                               # the old answer is still shown, and it says why
    assert client.get(path).data and client.get(path).note == tg.UNREACHABLE
    site.answers["/x"] = (200, {"cache-control": "no-store"}, b"{}")
    client.get("/x")
    assert not any("/x" in address for address in client.held)


def test_a_rate_limit_stops_every_request_until_it_is_over():
    site = Site(**{tg.PUBLIC + "/places": (429, {"retry-after": "30"}, b"{}")})
    client = site.client()
    assert "30 seconds" in client.search("sheffield").note
    assert client.moments().data is None and client.card("city:1").data is None and len(site.asked) == 1
    site.clock += 31
    assert client.moments().data
    assert (tg.retry_after({"retry-after": "999999"}), tg.retry_after({"retry-after": "x"}),
            tg.retry_after({"retry-after": "0"})) == (3600, 60, 1)


def test_moments_and_live_are_never_asked_for_twice_in_a_minute():
    for broken in (False, True):
        site = Site(**({tg.PUBLIC + "/moments": None} if broken else {}))
        client = site.client()
        for _ in range(3):
            client.moments()
            site.clock += 19
        assert len(site.asked) == 1
        site.clock += 5
        client.moments()
        assert len(site.asked) == 2


def test_lists_try_the_public_address_first_and_remember_the_old_one():
    site = Site()
    client = site.client()
    assert client.listing("radio").data["stations"]
    assert [urllib.parse.urlsplit(u).path for u in site.urls()] == ["/api/v1/public/radio", "/api/v1/radio"]
    site.clock += 40
    client.listing("radio")
    assert site.urls()[-1].endswith("/api/v1/radio") and len(site.asked) == 3
    site.good(tg.PUBLIC + "/receivers", RECEIVERS)
    client.listing("receivers")
    assert site.urls()[-1].endswith("/public/receivers")
    assert client.listing("../etc").data is None and len(site.asked) == 4


def test_the_public_lists_are_asked_for_near_the_chosen_place():
    site = Site()
    named = {"note": "A sample.", "source": {"attribution": "Radio Browser", "licence": "Not published"}, "stations": [
        {"name": "Near", "lat": 53.4, "lon": -1.5, "distance_km": 3.2, "url": "https://a.example.com/s", "codec": "MP3",
         "country": "United Kingdom"}]}
    site.good(tg.PUBLIC + "/radio", named)
    data = site.client().listing("radio", 53.38, -1.47).data
    assert site.urls() == ["https://to.gether.earth/api/v1/public/radio?lat=53.38&lon=-1.47&limit=80"]
    row = tg.listed("radio", data, 53.38, -1.47)[0]
    assert (row["km"], row["about"]) == (3.2, "United Kingdom, MP3")
    assert tg.list_credits(data) == ["Radio Browser", "Not published", "A sample."] and tg.list_credits(None) == []


def test_only_place_keys_go_into_an_address():
    site = Site()
    for key in ("", None, "../moments", "city:1/x", "city:1?q", "country:gb", "city:1\n"):
        assert not isinstance(site.client().card(key), tg.Card)
    assert site.asked == []


def test_fetch_goes_to_together_only():
    with pytest.raises(OSError):
        tg.fetch("GET", "https://to.gether.earth.example.com/", {})
    with pytest.raises(OSError):
        tg.fetch("GET", "http://to.gether.earth/", {})
    assert tg._Stay().redirect_request(None, None, 302, "", {}, "https://elsewhere.example/") is None


# ---- words

def test_words_are_plain():
    assert tg.words("a\x1b[31m\x00b\u202ec\r\nd\u2028e") == "a[31mbc d e"
    assert tg.words("<b>x</b>") == "<b>x</b>" and tg.words({"a": 1}) == "" and len(tg.words("x" * 999)) == 300
    assert tg.credit_lines({"source": SOURCE}) == ["Compiled by Together", "Place data from GeoNames", "Odd, u, CC0"]
    assert tg.credit_lines(None) == tg.credit_lines({"source": 4}) == []


def test_the_card_says_what_is_held_and_survives_nonsense():
    card = Site().client().card("city:1")
    text = tg.card_text(card, NOW)
    for part in ("Local time: 13:00 on Monday 01 June", "Day, 16 h 30 min of daylight", "Full moon, 97% lit",
                 "light rain, 11°C", "in July", "English, French", "British pound", "Next holiday: Christmas Day",
                 "Place data from GeoNames", "Weather from MET Norway"):
        assert part in text, part
    for junk in ({}, {"facts": 3}, {"facts": {"place": {"climate": {"t": ["a"] * 12}, "links": []}, "country": {
            "cldr": {"languages": {"en": 4}}, "holidays": {"days": [[1, 2]]}, "birds": {"birds": [[]]}}}}):
        broken = tg.Card("city:1", "X", {"place": {"key": "city:1", "tz": "../../etc/passwd"}, **junk}, {"sky": []},
                         None, [])
        assert tg.card_text(broken, NOW).startswith("X\n")
        assert "Nothing in what" in tg.compare_text(broken, broken, NOW) or "Köppen" not in tg.card_text(broken, NOW)


def test_two_places_are_compared_from_their_answers():
    client = Site().client()
    text = tg.compare_text(client.card("city:1"), client.card("city:2"), NOW)
    assert "13:00 Mon in Sheffield, 07:00 Mon in Lima (Lima is 6 h 00 min behind)" in text
    assert "14:00 to 22:00 in Sheffield, 08:00 to 16:00 in Lima" in text
    assert "They are twin towns" in text and "robin, mallard" in text and "about 10," in text.replace("9,", "10,")
    from zoneinfo import ZoneInfo
    assert tg.awake_together(ZoneInfo("Europe/London"), ZoneInfo("Pacific/Auckland"), NOW)      # two short spans
    far = datetime(2026, 1, 1, tzinfo=timezone.utc)
    spans = tg.awake_together(timezone.utc, ZoneInfo("Pacific/Auckland"), far)
    assert [(f"{a:%H:%M}", f"{b:%H:%M}") for a, b, _, _ in spans] == [("08:00", "09:00"), ("19:00", "22:00")]


def test_moments_and_marks_are_read_as_text():
    found = tg.moment_rows(MOMENTS)
    assert [r["text"] for r in found] == ["The Moon is full.", "Sunset reached <i>Lima</i>."]
    assert found[1]["key"] == "city:2" and tg.latest_moment(MOMENTS)[1] == "Sunset reached <i>Lima</i>."
    assert tg.latest_moment({}) is None and tg.moment_rows({"now": "x"}) == []
    assert tg.live_marks(LIVE) == ("5", [(53.38, -1.47, "Sheffield 5")])
    assert tg.live_marks({"people": "a few"}) == ("a few", []) and tg.live_marks(None) == ("0", [])


def test_only_public_web_addresses_are_offered():
    for url in ("http://kiwi.example.org:8073", "https://a.example.com/x?y=1", "http://8.8.8.8:8000/"):
        assert tg.web_address(url) == url
    for url in ("file:///etc/passwd", "javascript:alert(1)", "http://localhost/", "http://uconsole.local/",
                "http://127.0.0.1/", "http://10.1.1.1/", "http://[::1]/", "http://[::ffff:10.0.0.1]/", "http://2130706433/",
                "http://0x7f.1/", "http://user:pw@example.com/", "http://router/", "http://a.example.com:0/",
                "http://a.example.com:99999/", "http://exa mple.com/", "http://169.254.1.1/", "ftp://example.com/", "", None):
        assert tg.web_address(url) is None, url

    def names(*found):
        return lambda host, port: [(2, 1, 6, "", (a, 0)) for a in found]
    assert tg.reaches_public("http://a.example.com/", names("93.184.216.34")) == ""
    assert "private network" in tg.reaches_public("http://a.example.com/", names("93.184.216.34", "192.168.0.1"))
    assert "private network" in tg.reaches_public("http://a.example.com/", names("fe80::1%eth0"))
    assert "could not be found" in tg.reaches_public("http://a.example.com/", lambda *a: (_ for _ in ()).throw(OSError()))


def test_lists_are_nearest_first_and_drop_what_cannot_be_used():
    rows = tg.listed("radio", STATIONS, 53.38, -1.47)
    assert [r["name"] for r in rows] == ["Near FM", "Far <b>FM</b>"] and rows[0]["km"] < 10
    kiwi = tg.listed("receivers", RECEIVERS, 53.38, -1.47)[0]
    assert kiwi["about"] == "Dipole, 2 of 8 places in use"
    assert tg.listed("radio", {"stations": "x"}) == tg.listed("receivers", None) == []


# ---- signals and the private file

def signal_set(tmp_path, status=200, headers=None):
    site = Site(**{tg.PUBLIC + "/signals": status and (status, headers or {}, b"{}")})
    keep = tg.Keep(str(tmp_path / "private" / "p.json"))
    return site, keep, tg.Signals(site.client(), keep)


def test_a_signal_holds_counts_and_nothing_else():
    body = tg.signal_body("t" * 32, "city:2638077", {
        "mesh": {"nodes": 12, "names": ["SECRET"]}, "gps": {"fix": True, "satellites": 9, "lat": 53.381234},
        "aircraft": {"count": 30.0, "hex": "SECRET"}, "ships": {"count": -4}, "extra": {"message": "SECRET"}})
    assert body == {"v": 1, "token": "t" * 32, "place": "city:2638077", "mesh": {"nodes": 12},
                    "gps": {"fix": True, "satellites": 9}, "aircraft": {"count": 30}, "ships": {"count": 0}}
    assert tg.signal_body("t", "city:1", {"mesh": {"nodes": None}, "gps": {"fix": True, "satellites": None}}) == {
        "v": 1, "token": "t", "place": "city:1"}
    most = tg.signal_body("t", "city:1", {"mesh": {"nodes": 1e9}, "gps": {"fix": False, "satellites": 1e9},
                                          "aircraft": {"count": 1e9}, "ships": {"count": 1e9}})
    assert (most["mesh"], most["gps"], most["aircraft"], most["ships"]) == (
        {"nodes": 2000}, {"fix": False, "satellites": 100}, {"count": 2000}, {"count": 5000})


def test_a_signal_is_sent_and_then_removed_with_its_own_token(tmp_path):
    site, keep, signals = signal_set(tmp_path)
    assert signals.send("{}", 0) == "" and site.asked == []           # off until switched on
    token = signals.token()
    assert tg.TOKEN.fullmatch(token)
    text = json.dumps(tg.signal_body(token, "city:1", {"mesh": {"nodes": 1}}))
    assert signals.send(text, signals.switch_on()).startswith("Sent at")
    assert site.asked[0][0] == "POST" and site.asked[0][3] == text.encode()
    assert keep.read()["token"] == token
    assert stat.S_IMODE(os.stat(keep.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(keep.path)).st_mode) == 0o700
    signals.switch_off()
    assert "removed" in signals.remove()
    assert site.asked[1][0] == "DELETE" and json.loads(site.asked[1][3]) == {"token": token}
    assert keep.read()["token"] == "" and signals.token() != token
    signals.remove()
    assert len(site.asked) == 2


@pytest.mark.parametrize("status", [404, 503])
def test_a_site_that_takes_no_signals_is_not_asked_again(tmp_path, status):
    site, _, signals = signal_set(tmp_path, status)
    turn = signals.switch_on()
    assert signals.send("{}", turn) == "Together is not taking signals at the moment."
    assert not signals.on and signals.send("{}", turn) == "" and signals.remove() == "Sending is off."
    assert len(site.asked) == 1


def test_a_signal_waits_when_asked_and_is_removed_after_a_lost_answer(tmp_path):
    site, _, signals = signal_set(tmp_path, 429, {"retry-after": "900"})
    turn = signals.switch_on()
    assert "pause" in signals.send("{}", turn) and "pause" in signals.send("{}", turn)
    assert signals.on and len(site.asked) == 1
    site.clock += 901
    site.answers[tg.PUBLIC + "/signals"] = None
    assert tg.UNREACHABLE in signals.send("{}", turn)
    signals.switch_off()
    assert "within 15 minutes" in signals.remove() and site.asked[-1][0] == "DELETE"


def test_what_together_says_is_shown_as_plain_text_and_its_pause_is_kept(tmp_path):
    site, _, signals = signal_set(tmp_path)
    path = tg.PUBLIC + "/signals"
    site.answers[path] = (422, {}, b'{"error": "bad", "message": "No <b>such</b>\\u0000 field."}')
    assert signals.send("{}", signals.switch_on()).endswith("sending is off. No <b>such</b> field.") and not signals.on
    site.answers[path] = (503, {"retry-after": "120"}, b"{}")
    assert signals.send("{}", signals.switch_on()) == tg.NOT_TAKING and not signals.on
    assert "120 seconds" in signals.send("{}", signals.switch_on()) and len(site.asked) == 2
    site.clock += 121
    site.answers[path] = (429, {"retry-after": "5"}, b'{"error": "too_many_signals", "message": "Two at once."}')
    assert signals.send("{}", signals.turn).startswith("Two at once.") and signals.on


def test_a_request_from_before_the_last_press_is_dropped(tmp_path):
    site, _, signals = signal_set(tmp_path)
    old = signals.switch_on()
    signals.switch_off()
    signals.switch_on()
    assert signals.send("{}", old) == "" and site.asked == []


def test_nothing_is_sent_when_the_token_cannot_be_kept(tmp_path, monkeypatch):
    site, keep, signals = signal_set(tmp_path)
    monkeypatch.setattr(keep, "write", lambda **_: False)
    assert "nothing was sent" in signals.send("{}", signals.switch_on()) and site.asked == [] and not signals.on


def test_a_damaged_private_file_is_an_empty_one(tmp_path):
    path = tmp_path / "p.json"
    keep = tg.Keep(str(path))
    empty = {"place": None, "signal_place": None, "share": [], "token": ""}
    assert keep.read() == empty
    for text in ("no", "[]", '{"share": 4, "token": "short", "place": {"key": "../x"}}'):
        path.write_text(text)
        assert keep.read() == empty


# ---- the installer and the app's lists

def test_the_feature_is_off_until_asked_for():
    from aio_controller import install
    from ops_gui import data, together_panel
    row = install.feature_row("together")
    assert row["default"] is False and row["apt"] == () and "together" not in install.default_features()
    state = {"installed": set(), "user": "u", "home": "/home/u", "present": set()}
    step = install.install_plan(["together"], {}, state)
    step = next(s for s in step if s["feature"] == "together")
    assert step["path"] == together_panel.user_folder("/home/u") == install.together_home("/home/u")
    assert not step["root"] and install.step_action(step) is install._act_together_on
    assert install.feature_installed("together", {**state, "present": {"together-on"}}) == "yes"
    gone = next(s for s in install.uninstall_plan(["together"], state) if s["feature"] == "together")
    assert gone["paths"] == ("/home/u/.local/share/aiov2_ctl/together/enabled",)
    assert "Together" not in data.tab_names({}, False) and "Together" in data.tab_names({}, False, together=True)
    assert not together_panel.wanted("/nowhere")


def test_the_home_tile_shows_only_what_was_already_fetched():
    from ops_gui import home_tiles
    tile = home_tiles.Extra()
    assert "World" not in home_tiles.shown(("Home", "Together"), {})
    assert home_tiles.shown(("Home",), {home_tiles.SHOWN_KEY: ["World"]}) == ()
    assert home_tiles.shown(("Together",), {home_tiles.SHOWN_KEY: ["World"]}) == ("World",)
    assert tile.read("World", SimpleNamespace(), {}, 0) == ("Idle", "Open World in Together")
    win = SimpleNamespace(together=SimpleNamespace(latest=("11:30", "Sunset reached Lima.")))
    assert tile.read("World", win, {}, 0) == ("Moment", "11:30 Sunset reached Lima.")


# ---- the page

@pytest.fixture
def app():
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def wait(app, test):
    end = time.monotonic() + 10
    while not test():
        assert time.monotonic() < end, "nothing happened"
        app.processEvents()
        time.sleep(0.005)


@pytest.fixture
def made(app, tmp_path):
    from ops_gui import together_panel
    site = Site(**{tg.PUBLIC + "/signals": (200, {}, b"{}")})
    win = SimpleNamespace(names=["Media"], pages={}, media_on=True, snap={}, went=[])
    win.goto = win.went.append
    win.together = together_panel.Service(site.client(), tg.Keep(str(tmp_path / "p.json")))
    said, yes, opened, wiki = [], [True], [], {}

    def wikipedia(url):
        wiki.setdefault("asked", []).append(urllib.parse.unquote(url.rsplit("/", 1)[1]))
        return json.dumps(wiki[wiki["asked"][-1]]).encode()          # a KeyError stands for no such page
    page = together_panel.build(
        win, confirm=lambda text: said.append(text) or yes[0], open_link=lambda url: opened.append(url.toString()) or True,
        where=lambda: (53.381234567, -1.471234567), resolve=lambda *a: [(2, 1, 6, "", ("93.184.216.34", 0))],
        wikipedia=wikipedia)
    page.resize(1240, 400)
    page.show()
    app.processEvents()
    yield SimpleNamespace(page=page, win=win, site=site, said=said, yes=yes, opened=opened, wiki=wiki,
                          wait=lambda test: wait(app, test))
    page.stop()
    page.close()
    page.deleteLater()
    app.processEvents()


def open_sheffield(made):
    made.page.query.setText("sheff")
    made.page.search_b.click()
    made.wait(lambda: made.page.found.count() == 2)
    made.page.open_b.click()
    made.wait(lambda: made.page.card is not None)


def test_an_opened_place_is_remembered_and_can_be_saved(made):
    made.page.save_b.click()
    assert "Open a place first" in made.page.note.text() and encyclopedia.entries() == []
    open_sheffield(made)
    made.wait(lambda: encyclopedia.entries(False))
    entry = encyclopedia.get("Sheffield, United Kingdom")
    assert entry["source"] == "together" and "light rain" in entry["text"] and "Weather from MET Norway" in entry["text"]
    made.page.save_b.click()
    made.wait(lambda: "is saved" in made.page.note.text())
    assert [e["title"] for e in encyclopedia.entries(True)] == ["Sheffield, United Kingdom"]


def test_the_kit_test_and_a_failed_answer_are_not_remembered(made):
    made.page.visit()
    made.page.open_place(PLACES["city:2"])
    made.wait(lambda: made.page.card is not None)
    made.page.show_section("world")
    made.wait(lambda: made.page.world.count())
    made.page.leave()
    assert encyclopedia.entries() == [] and not any(name.startswith("remember") for name in made.page.jobs.turns)


def test_world_moments_are_remembered_by_day(made):
    made.page.show_section("world")
    made.wait(lambda: encyclopedia.entries())
    entry, = encyclopedia.entries()
    assert entry["title"].startswith("World moments, ") and "The Moon is full." in entry["text"]


def test_a_place_is_looked_up_on_wikipedia_shown_and_saved(made, monkeypatch):
    page = made.page
    open_sheffield(made)
    page.wiki_b.click()
    made.wait(lambda: page.note.text() and not page.note.text().endswith("..."))
    assert "gave no page" in page.note.text() and made.wiki["asked"] == ["Sheffield", "Sheffield,_United_Kingdom"]
    made.wiki["Sheffield"] = {"title": "Sheffield", "extract": "A town in Alabama.", "coordinates": {"lat": 34.8, "lon": -87.7}}
    made.wiki["Sheffield,_United_Kingdom"] = {"title": "Sheffield", "extract": "A city\x07 in South Yorkshire.",
                                              "coordinates": {"lat": 53.38, "lon": -1.47}}
    page.wiki_b.click()
    made.wait(lambda: "is saved" in page.note.text())
    text = page.words.toPlainText()
    assert text.startswith("Sheffield\n\nA city in South Yorkshire.") and "https://en.wikipedia.org/wiki/Sheffield" in text
    assert "light rain" in text and "Alabama" not in text
    assert encyclopedia.get("Sheffield")["saved"] and "wikipedia" not in "".join(made.site.urls())
    monkeypatch.setattr(encyclopedia, "silenced", lambda: True)
    before = len(made.wiki["asked"])
    page.wiki_b.click()
    assert "Radio silence" in page.note.text() and len(made.wiki["asked"]) == before


def test_a_country_is_looked_up_by_its_own_name():
    from ops_gui import together_panel
    assert together_panel.wikipedia_names({"key": "country:PE", "label": "Peru"}) == ["Peru"]


def test_opening_the_page_asks_for_nothing(made):
    assert made.site.asked == [] and not made.page.world_timer.isActive() and not made.page.signal_timer.isActive()


def test_find_me_sends_only_a_rounded_position(made):
    made.page.find_b.click()
    made.wait(lambda: made.page.card is not None)
    assert "lat=53.38&lon=-1.47" in made.site.urls()[0]
    assert "381234" not in repr(made.site.asked) and "471234" not in repr(made.site.asked)
    assert "Sheffield" in made.page.words.toPlainText()
    assert "53." not in open(made.win.together.keep.path).read()


def test_find_me_can_use_another_lookup_and_says_when_there_is_no_fix(app, made):
    from ops_gui import together_panel
    given = []
    page = together_panel.build(made.win, where=lambda: (53.389, -1.479),
                                nearest=lambda *at: given.append(at) or ({"key": "city:2", "label": "Lima"}, ""))
    page.find_me()
    made.wait(lambda: page.card is not None)
    assert given == [(53.39, -1.48)] and page.card.key == "city:2"
    page.deleteLater()
    page = together_panel.build(made.win, where=lambda: None)
    before = len(made.site.asked)
    page.find_me()
    made.wait(lambda: "no GPS position" in page.note.text())
    assert len(made.site.asked) == before
    page.deleteLater()


def test_the_rail_being_off_means_no_position_is_asked_for(monkeypatch):
    from ops_gui import position, together_panel
    monkeypatch.setattr(position, "shared", lambda win: pytest.fail("asked"))
    assert together_panel.held_position(SimpleNamespace(snap={"rails": {"GPS": "off"}})) is None


def test_another_view_gets_a_button_and_the_open_place(made):
    from PyQt6.QtWidgets import QWidget
    from ops_gui import together_panel
    given = []

    def make(win):
        view = QWidget()
        view.set_place = given.append
        return view
    page = together_panel.build(made.win, views=[("sky", "Night sky", make)])
    page.section_buttons["sky"].click()
    assert page.stack.currentWidget() is page.views[0]
    page.open_place({"key": "city:2", "label": "Lima"})
    made.wait(lambda: given)
    assert given[0]["tz"] == "America/Lima" and given[0]["lat"] == -12.05
    page.deleteLater()


def test_two_places_side_by_side(made):
    page = made.page
    page.compare_b.click()
    assert "Open a place first" in page.both.toPlainText()
    open_sheffield(made)
    page.found.setCurrentRow(1)
    page.compare_b.click()
    made.wait(lambda: page.other is not None)
    assert page.section == "compare" and "Lima is" in page.both.toPlainText()


def test_world_refreshes_only_while_it_is_showing(app, made):
    page = made.page
    page.show_section("world")
    made.wait(lambda: page.world.count() == 2)
    assert page.world.item(1).text().endswith("Sunset reached <i>Lima</i>.")
    assert "GeoNames" in page.world_credit.text() and page.world_timer.interval() >= 60000
    assert made.win.together.latest[1] == "Sunset reached <i>Lima</i>."
    page.hide()
    assert not page.world_timer.isActive()
    page.show()
    app.processEvents()
    assert page.world_timer.isActive() and len(made.site.asked) == 1       # still under a minute old
    page.show_section("place")
    assert not page.world_timer.isActive()


def test_a_station_or_receiver_opens_only_after_a_yes(made):
    page = made.page
    open_sheffield(made)
    page.show_section("listen")
    page.radio_b.click()
    made.wait(lambda: page.list.count() == 2)
    assert "Radio Browser" in page.list_credit.text()
    played = []
    made.win.pages["Media"] = SimpleNamespace(play_stream=lambda *a: played.append(a))
    made.yes[0] = False
    page.play_b.click()
    assert "directly" in made.said[0] and "near.example.com" in made.said[0] and not played
    made.yes[0] = True
    page.play_b.click()
    made.wait(lambda: played)
    assert played == [("https://near.example.com:8000/live", "Near FM")] and made.win.went == [0]
    made.win.media_on = False
    page.play_b.click()
    assert "Media tab" in page.note.text() and len(made.said) == 2
    page.receivers_b.click()
    made.wait(lambda: page.list.count() == 1)
    assert "KiwiSDR" in page.list_credit.text()
    page.play_b.click()
    made.wait(lambda: made.opened)
    assert made.opened == ["http://kiwi.example.org:8073"]
    page.use_listed({"name": "x", "url": "file:///etc/passwd"})
    assert len(made.said) == 3


def test_signals_need_a_place_a_tick_and_a_yes(made, monkeypatch):
    from ops_gui import together_panel
    held = {"mesh": {"nodes": 12}, "gps": {"fix": True, "satellites": 9}}
    monkeypatch.setattr(together_panel, "signal_readings", lambda win, share: {k: held[k] for k in share if k in held})
    page = made.page
    open_sheffield(made)
    page.show_section("signals")
    assert not any(box.isChecked() for box in page.ticks.values())
    start = len(made.site.asked)
    page.send_b.click()
    page.use_b.click()
    page.send_b.click()
    assert len(made.site.asked) == start and made.said == []            # nothing is ticked yet
    page.ticks["mesh"].setChecked(True)
    shown = json.loads(page.preview.toPlainText())
    assert shown == {"v": 1, "token": shown["token"], "place": "city:1", "mesh": {"nodes": 12}}
    made.yes[0] = False
    page.send_b.click()
    assert len(made.site.asked) == start and not made.win.together.signals.on
    made.yes[0] = True
    page.send_b.click()
    made.wait(lambda: "Sent at" in page.note.text())
    method, _, _, body = made.site.asked[-1]
    assert method == "POST" and body.decode() in made.said[-1] and page.signal_timer.interval() == 600000
    assert page.signal_timer.isActive() and shown["token"] not in page.note.text()
    held["mesh"]["nodes"] = 13
    page.send_again()
    made.wait(lambda: made.site.asked[-1][3] != body)
    assert json.loads(made.site.asked[-1][3])["mesh"] == {"nodes": 13}
    page.ticks["gps"].setChecked(True)                                  # a change has not been seen yet
    made.wait(lambda: made.site.asked[-1][0] == "DELETE")
    assert not page.signal_timer.isActive() and page.send_b.text() == "Start sending"
    assert json.loads(made.site.asked[-1][3]) == {"token": shown["token"]}


def test_a_refused_signal_says_so_and_stops(made, monkeypatch):
    from ops_gui import together_panel
    monkeypatch.setattr(together_panel, "signal_readings", lambda win, share: {"mesh": {"nodes": 1}} if share else {})
    made.site.answers[tg.PUBLIC + "/signals"] = (503, {}, b"")
    page = made.page
    open_sheffield(made)
    page.show_section("signals")
    page.use_b.click()
    page.ticks["mesh"].setChecked(True)
    page.send_b.click()
    made.wait(lambda: page.note.text() == "Together is not taking signals at the moment.")
    assert not page.signal_timer.isActive() and page.send_b.text() == "Start sending"


def test_closing_the_app_removes_the_signal(made, monkeypatch):
    from ops_gui import app as ops_app
    signals = made.win.together.signals
    signals.send("{}", signals.switch_on())
    made.win.pages["Together"], made.win._closing = made.page, True
    assert made.page in ops_app.closing_listeners(made.win)
    made.page.stop()
    assert made.site.asked[-1][0] == "DELETE" and not signals.on


def test_signal_readings_come_only_from_what_is_already_held(monkeypatch):
    from ops_agent import maplayer
    from ops_gui import everything, radio_snapshot, together_panel
    asked = []

    def capture(win, include):
        asked.append(list(include))
        ready = {"mesh": {"state": "active", "data": {"node_info": {"!a": {"name": "SECRET"}, "!b": {}}}},
                 "gps": {"state": "active", "data": {"fix": {"lat": 1.23456, "lon": 2, "mode": 3}, "used": 9}}}
        return {k: ready[k] for k in include}
    monkeypatch.setattr(radio_snapshot, "capture", capture)
    monkeypatch.setattr(everything, "read_aircraft", lambda: {"heard": 30, "pos": 4})
    store = maplayer.TrackStore()
    store.update("ais:1", {"source": "ais", "kind": "vessel", "lat": 1, "lon": 2, "label": "SECRET"})
    store.update("ais:2", {"source": "ais", "kind": "base station", "lat": 1, "lon": 2})
    win = SimpleNamespace(pages={"Map": SimpleNamespace(store=store)})
    assert together_panel.signal_readings(win, []) == {} and asked == [[]]
    assert together_panel.signal_readings(win, ["mesh", "gps", "aircraft", "ships"]) == {
        "mesh": {"nodes": 2}, "gps": {"fix": True, "satellites": 9}, "aircraft": {"count": 30}, "ships": {"count": 1}}
    assert together_panel.signal_readings(SimpleNamespace(), ["ships"]) == {}


def test_the_map_layer_is_off_until_ticked_and_goes_with_the_tab(app, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QWidget
    from ops_gui import data, mapview, together_panel
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(mapview.tiles.TileCache, "get", lambda *a: None)
    site = Site()
    win = QWidget()
    win.settings, win.theme, win.pages = {"map_cache_dir": str(tmp_path / "tiles")}, "dark", {}
    win.together_on = False
    page = mapview.build(win)
    try:
        page.show()
        page.live_box.setChecked(True)                              # the Together tab is off, so nothing is asked
        assert page.live_box.isHidden() and getattr(win, "together", None) is None
        page.live_box.setChecked(False)
        win.together_on, win.together = True, together_panel.Service(site.client(), tg.Keep(str(tmp_path / "p")))
        page.live_tick()
        assert not page.live_box.isHidden() and site.asked == []
        page.live_box.setChecked(True)
        wait(app, lambda: page.canvas.live)
        assert page.canvas.live == [(53.38, -1.47, "Sheffield 5")] and "Compiled by Together" in page.live_note.text()
        assert data.load_settings()["map_live_now"] is True
        page.grab()
        page.live_tick()
        assert len(site.asked) == 1
        win.together_on = False
        page.live_tick()
        assert page.canvas.live == [] and page.live_note.isHidden()
    finally:
        # The map's timers must go with it, or one fires into another test after this page has been collected.
        from PyQt6 import sip
        from PyQt6.QtCore import QCoreApplication, QEvent, QTimer
        for timer in page.findChildren(QTimer):
            timer.stop()
        page.close()
        page.canvas.shutdown()
        for widget in (page, win):
            widget.deleteLater()
            QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(page)


@pytest.mark.parametrize("height", [720, 480])
def test_the_real_window_from_the_d_pad(tmp_path, monkeypatch, app, height):
    from PyQt6.QtCore import QEvent
    from ops_gui import app as ops_app, data, together_panel
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    on = [False]
    monkeypatch.setattr(together_panel, "wanted", lambda *a: on[0])
    data.save_settings({"theme": "dark", "guided_tour_seen": True})
    win = ops_app.build_window()
    try:
        win.resize(1280, height)
        win.show()
        app.processEvents()
        assert "Together" not in win.names and getattr(win, "together", None) is None
        site = Site()
        win.together = together_panel.Service(site.client(), tg.Keep(str(tmp_path / "p.json")))
        on[0] = True
        win.sync_optional_tabs()
        win.goto(win.names.index("Together"))
        app.processEvents()
        page = win.pages["Together"]
        assert site.asked == [] and win.size().height() == height
        win.activateWindow()
        page.section_buttons["place"].setFocus()
        app.processEvents()
        for _ in range(4):
            win.nav("right")
        assert app.focusWidget() is page.section_buttons["signals"]
        assert win.nav_press() and page.section == "signals"        # the A button
        win.nav("down")
        assert app.focusWidget() in page.ticks.values()
        for _ in range(3):
            if app.focusWidget() is not page.ticks["mesh"]:
                win.nav("left")
        assert app.focusWidget() is page.ticks["mesh"]
        for wanted in ("gps", "aircraft", "ships"):
            win.nav("right")
            assert app.focusWidget() is page.ticks[wanted]
        win.nav("right")
        assert app.focusWidget() is page.use_b
        win.nav("right")
        assert app.focusWidget() is page.send_b
        win.nav("down")
        assert app.focusWidget() is page.preview
        page.show_section("place")
        page.query.setText("sheff")
        page.search_b.setFocus()
        assert win.nav_press()
        wait(app, lambda: page.found.count() == 2)
        assert app.focusWidget() is page.found
        win.nav("down")
        assert page.found.currentRow() == 1
        page.open_b.setFocus()
        assert win.nav_press()
        wait(app, lambda: page.card is not None)
        shot = os.environ.get("TOGETHER_SHOT")
        for section in ("place", "compare", "world", "listen", "signals"):
            page.show_section(section)
            if section == "listen":
                page.fetch_list("receivers")
                wait(app, lambda: page.list.count())
            app.processEvents()
            for button in page.findChildren(type(page.search_b)):
                if button.isVisible():
                    spot = button.mapTo(win, button.rect().bottomRight())
                    assert spot.x() < 1280 and spot.y() < height, button.text()
                    assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()), button.text()
            box = {"place": page.words, "compare": page.both, "world": page.world, "listen": page.list,
                   "signals": page.preview}[section]
            assert box.height() >= 60, (section, box.height())
            if shot:
                win.grab().save(f"{shot}-{height}-{section}.png")
        on[0] = False
        asked = len(site.asked)
        win.sync_optional_tabs()
        assert "Together" not in win.names and not page.world_timer.isActive()
        assert len(site.asked) == asked
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)      # its timers must not run on into other tests
        app.processEvents()
