import json
import os

from ops_gui import notify, watchlist as w


def ev(source="adsb", kind="position", fields=None, text=""):
    return {"source": source, "kind": kind, "fields": fields or {}, "text": text}


def test_normalise_each_type():
    assert w.normalise("icao", "~4ca2d1") == "4CA2D1"
    assert w.normalise("icao", "4CA2") == ""
    assert w.normalise("mmsi", "235012345") == "235012345"
    assert w.normalise("mmsi", "23501") == ""
    assert w.normalise("pager", "0012345") == "12345"
    assert w.normalise("node", "!A1B2C3D4") == "!a1b2c3d4"
    assert w.normalise("node", str(0xa1b2c3d4)) == "!a1b2c3d4"
    assert w.normalise("callsign", "g4 abc") == "G4ABC"
    assert w.make_rule("bogus", "x") is None


def test_typed_rules_only_match_their_fields():
    rules = w.clean_rules([{"type": "icao", "value": "4ca2d1"}, {"type": "mmsi", "value": "235012345"}])
    hits = w.match(rules, ev(fields={"icao": "4CA2D1", "mmsi": "999999999"}))
    assert [h["rule"]["type"] for h in hits] == ["icao"]
    assert w.match(rules, ev(text="4CA2D1 in text only")) == []
    assert w.match(rules, ev("ais", fields={"mmsi": 235012345}))[0]["field"] == "mmsi"


def test_pager_node_and_callsign():
    rules = w.clean_rules([{"type": "pager", "value": "1234567"}, {"type": "node", "value": "!deadbeef"},
                           {"type": "callsign", "value": "M0XYZ"}])
    assert w.match(rules, ev("pocsag", fields={"address": "01234567"}))
    assert w.match(rules, ev("mesh", fields={"from_id": 0xdeadbeef}))
    hit = w.match(rules, ev("aprs", text="M0XYZ-9>APRS:hello"))
    assert hit and hit[0]["field"] == "text"


def test_word_boundaries_and_case():
    rules = w.clean_rules([{"type": "word", "value": "Fire Alarm"}])
    assert w.match(rules, ev("pocsag", text="FIRE  ALARM at block 3"))
    assert not w.match(rules, ev(text="firealarms"))
    assert w.match(rules, ev(fields={"message": "fire alarm"}))[0]["field"] == "message"


def test_disabled_and_duplicates():
    rules = w.clean_rules([{"type": "word", "value": "x"}, {"type": "word", "value": "X"},
                           {"type": "word", "value": "y", "enabled": False}, "junk"])
    assert len(rules) == 2
    assert [h["rule"]["value"] for h in w.match(rules, ev(text="x y"))] == ["x"]


def test_dedupe_window():
    now = [1000.0]
    wl = w.WatchList([{"type": "icao", "value": "4CA2D1"}], window=60, clock=lambda: now[0])
    e = ev(fields={"icao": "4ca2d1"})
    assert len(wl.check(e)) == 1
    assert wl.check(e) == []
    assert len(wl.check(dict(e, source="mlat"))) == 1          # another decoder is a separate hit
    now[0] += 61
    assert len(wl.check(e)) == 1


def test_payload_feeds_notify_center():
    wl = w.WatchList()
    wl.add("mmsi", "235012345", note="Ferry")
    p = wl.check(ev("ais", "report", {"mmsi": "235012345"}))[0]
    assert set(p) == {"source", "title", "body", "level"} and p["source"] == "watch"
    assert "Ferry" in p["title"] and "ais" in p["body"]
    c = notify.Center(cfg=notify.DEFAULTS, clock=lambda: 5.0)
    assert c.add(**p) is not None


def test_add_remove():
    wl = w.WatchList()
    assert wl.add("icao", "4ca2d1") and wl.add("icao", "4CA2D1") is None
    assert wl.add("icao", "zz") is None
    assert wl.remove("icao", "4ca2d1") and wl.rules == []


def test_save_load_atomic(tmp_path):
    path = str(tmp_path / "sub" / "watch.json")
    wl = w.WatchList([{"type": "node", "value": "!1"}])
    wl.save(path)
    assert not os.path.exists(path + ".tmp")
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert json.load(open(path))["rules"][0]["value"] == "!00000001"
    other = w.WatchList()
    other.load(path)
    assert other.rules == wl.rules
    open(path, "w").write("{broken")
    other.load(path)
    assert other.rules == wl.rules
