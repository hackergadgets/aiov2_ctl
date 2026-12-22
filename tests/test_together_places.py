"""The offline list of places (ops_agent/together_places.py): nearest, by name, and the optional towns file."""
import hashlib
import json
import math
import random
import threading
from pathlib import Path

import pytest

from ops_agent import together_places as tp

ROWS = [(1, "Kingston upon Hull", "GB", 53.744, -0.334, 5000, "Europe/London"),
        (2, "Årnes", "NO", 60.122, 11.465, 4300, "Europe/Oslo"),
        (3, "King's Lynn", "GB", 52.753, 0.395, 46093, "Europe/London"),
        (4, "Kings", "US", 40.0, -90.0, 600, "America/Chicago"),
        (5, "West of the line", "FJ", -17.0, 179.95, 700, "Pacific/Fiji"),
        (6, "East of the line", "FJ", -17.0, -179.7, 700, "Pacific/Fiji"),
        (7, "Kingsley", "GB", 53.0, -2.0, 1500, "Europe/London")]


def towns_doc(rows=ROWS, **changes):
    cells = {"a": [list(r) for r in rows[:3]], "b": [list(r) for r in rows[3:]]}
    return dict({"version": 2, "attribution": "Place data from GeoNames (geonames.org), CC BY 4.0",
                 "fields": tp.TOWNS_FIELDS, "cell_degrees": 5, "cells": cells}, **changes)


def written(path, doc, **style):
    raw = (doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False, **style)).encode()
    path.write_bytes(raw)
    return {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}


def cities_file(path):
    path.write_text(json.dumps({
        "version": 1, "attribution": "x", "fields": tp.CITIES_FIELDS,
        "countries": {"GB": ["United Kingdom", 51.5, -0.1, "Europe/London"]},
        "cities": [[1, "Sheffield", "GB", "England", 53.38, -1.47, "Europe/London"],
                   [2, "Suva", "FJ", None, -18.14, 178.44, "Pacific/Fiji"]]}))
    return path


@pytest.fixture
def places(tmp_path):
    source = tmp_path / "in.json"
    tp.install_towns(source, tmp_path, **written(source, towns_doc()))
    out = tp.Places(tmp_path, cities_file(tmp_path / "cities.json"))
    assert out.load() and not out.error and not out.towns_error
    return out


@pytest.fixture(scope="module")
def shipped():
    out = tp.Places("/nowhere at all")
    assert out.load() and not out.error and not out.towns_error and out.towns is None
    return out


def test_nearest_is_the_same_as_measuring_every_place():
    rng = random.Random(5)
    points = [(math.degrees(math.asin(rng.uniform(-1, 1))), rng.uniform(-180, 180)) for _ in range(3000)]
    points += [(89.999, 10), (89.999, -170), (-89.999, 0), (0, 180), (0, -180), (0, 0), (0, 0)]
    table = tp.Table(tp.pack([(str(i), "", "GB", *p, i) for i, p in enumerate(points)], {"list": "towns"}))
    asks = [(math.degrees(math.asin(rng.uniform(-1, 1))), rng.uniform(-180, 180)) for _ in range(150)]
    asks += [(90, 0), (-90, 0), (90, 180), (12, 180), (12, -180), (-45, 179.999), (0.001, -179.999), (0, 0)]
    stored = [(table.lat[i] / 1000, table.lon[i] / 1000) for i in range(table.rows)]
    for ask in asks:
        i = table.nearest(*ask)
        assert tp.distance_m(*ask, *stored[i]) == pytest.approx(min(tp.distance_m(*ask, *p) for p in stored), abs=0.01)


def test_a_place_over_the_date_line_is_near(places):
    row = places.nearest(-17.0, -179.95)
    assert row["name"] == "West of the line" and row["distance"] == pytest.approx(10633, rel=0.01)
    assert row["bearing"] == pytest.approx(270, abs=0.1)
    assert places.nearest(-17.0, 180)["name"] == places.nearest(-17.0, -180)["name"] == "West of the line"


def test_nearest_takes_the_closer_of_the_two_lists(places):
    assert places.nearest(53.38, -1.47) == {
        "name": "Sheffield", "region": "England", "code": "GB", "country": "United Kingdom", "lat": 53.38, "lon": -1.47,
        "population": None, "list": "cities", "distance": pytest.approx(0, abs=0.01), "bearing": None}
    town = places.nearest(53.0, -1.99)
    assert (town["name"], town["list"], town["population"]) == ("Kingsley", "towns", 1500)
    assert places.nearest(53.0, -1.99, cities_only=True)["name"] == "Sheffield"
    assert places.nearest(60, 11)["country"] == "NO"         # a country with no name keeps its code


def test_a_position_that_makes_no_sense_finds_nothing(places):
    for bad in ((91, 0), (0, 181), (float("nan"), 0), (None, 0), ("1", 2), (True, 0)):
        assert places.nearest(*bad) is None


def test_search_puts_whole_names_first_then_starts_then_later_words(places):
    assert [r["name"] for r in places.search("kings")] == ["Kings", "King's Lynn", "Kingston upon Hull", "Kingsley"]
    assert [r["name"] for r in places.search("KING")] == ["King's Lynn", "Kingston upon Hull", "Kingsley", "Kings"]
    assert [r["name"] for r in places.search("hull")] == ["Kingston upon Hull"]
    assert [r["name"] for r in places.search("arnes")] == [r["name"] for r in places.search("Årnes")] == ["Årnes"]
    assert [r["name"] for r in places.search("king", limit=2)] == ["King's Lynn", "Kingston upon Hull"]
    assert places.search("k") == places.search("") == places.search("?!") == places.search("zzz") == []
    assert places.search("king", limit=0) == []


def test_folding():
    assert tp.fold("  Stoke-on-Trent ") == "stoke on trent"
    assert tp.fold("Łódź") == "lodz" and tp.fold("Tromsø") == "tromso" and tp.fold("Xi’an") == "xian"
    assert tp.fold("Straße") == "strasse" and tp.fold("a\nb") == "a b"


def test_a_file_that_is_not_the_one_expected_is_refused_and_the_old_one_kept(tmp_path, places):
    before = tp.towns_file(tmp_path).read_bytes()
    source = tmp_path / "in.json"
    good = written(source, towns_doc())
    for change, words in (({"sha256": "0" * 64}, "checksum"), ({"size": good["size"] + 1}, "wrong size"),
                          ({"size": good["size"] - 1}, "wrong size")):
        with pytest.raises(ValueError, match=words):
            tp.convert_towns(source, tp.towns_file(tmp_path), **dict(good, **change))
    with pytest.raises(ValueError, match="wrong size"):
        tp.install_towns(source, tmp_path)                    # the real file's checks are the default
    with pytest.raises(ValueError, match="not there"):
        tp.install_towns(tmp_path / "absent", tmp_path)
    with pytest.raises(ValueError, match="not there"):
        tp.install_towns(tmp_path, tmp_path)                  # a folder
    assert tp.towns_file(tmp_path).read_bytes() == before and not list(tmp_path.glob(".towns-*"))


def bad_row(at, value):
    row = list(ROWS[0])
    row[at] = value
    return towns_doc([row])


GOOD = json.dumps(towns_doc())
@pytest.mark.parametrize("doc", [
    "", "{}", "[1]", GOOD[:-1], GOOD[:-20], GOOD + "x", GOOD.replace('"b"', '"b'), '{"version":2,"cells":',
    towns_doc(version=1), towns_doc(fields=["id"]), towns_doc(cells={}), towns_doc(cells={"a": 4}),
    towns_doc(cells={"a": "text"}), towns_doc(cells={"a": [[1, 2]]}), towns_doc(cells={"a": []}),
    bad_row(1, ""), bad_row(1, 7), bad_row(1, "a\nb"), bad_row(1, "x" * 300), bad_row(2, "GBR"), bad_row(2, None),
    bad_row(3, 91), bad_row(3, "53"), bad_row(3, float("nan")), bad_row(4, -181), bad_row(5, -1), bad_row(5, 1.5)])
def test_a_damaged_towns_file_is_refused_in_plain_words(tmp_path, doc):
    source = tmp_path / "in.json"
    with pytest.raises(ValueError, match="^The towns file |^The list of places has a row"):
        tp.convert_towns(source, tmp_path / "towns.bin", **written(source, doc))
    assert not (tmp_path / "towns.bin").exists()


def test_a_towns_file_laid_out_with_spaces_is_read_too(tmp_path):
    source = tmp_path / "in.json"
    tp.convert_towns(source, tmp_path / "towns.bin", **written(source, towns_doc(), indent=2))
    assert tp.Table((tmp_path / "towns.bin").read_bytes()).rows == len(ROWS)


def test_a_damaged_installed_list_is_left_out_and_said_so(tmp_path, places):
    path = tp.towns_file(tmp_path)
    good = path.read_bytes()
    for damaged in (b"", b"short", good[:-1], good + b"x", good[:200] + b"\xff" + good[201:], b"X" + good[1:]):
        path.write_bytes(damaged)
        places.load()
        assert places.towns is None and "damaged" in places.towns_error
        assert places.nearest(53, -2)["name"] == "Sheffield"
    assert tp.remove_towns(tmp_path) and not tp.remove_towns(tmp_path)
    places.load()
    assert places.towns_error == ""


def test_damaged_or_missing_cities(tmp_path):
    path = cities_file(tmp_path / "cities.json")
    good = path.read_text()
    for text in ("", "{}", "[]", good[:-3], good.replace("53.38", "530.38"),
                 good.replace('"version": 1', '"version": 9'),
                 good.replace("Suva", "Su\\nva")):
        path.write_text(text)
        out = tp.Places(tmp_path, path)
        assert not out.load() and out.error and out.nearest(0, 0) is None and out.search("suva") == []
    assert not tp.Places(tmp_path, tmp_path / "absent").load()


def test_it_loads_on_its_own_thread_and_answers_nothing_before(tmp_path):
    out, done, seen = tp.Places(tmp_path), threading.Event(), []
    assert not out.ready and out.nearest(0, 0) is None and out.search("london") == []
    out.load_in_background(lambda: (seen.append(threading.current_thread()), done.set()))
    assert done.wait(30) and out.ready and seen[0] is not threading.main_thread()


def test_the_data_folder_follows_the_desktop_setting(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert tp.towns_file() == tmp_path / "aiov2_ctl/together/towns.bin"


def test_the_shipped_cities(shipped):
    row = shipped.nearest(53.40, -1.50)
    assert (row["name"], row["region"], row["country"]) == ("Sheffield", "England", "United Kingdom")
    assert [r["country"] for r in shipped.search("birmingham")] == ["United Kingdom", "United States"]
    assert shipped.search("zurich")[0]["name"] == "Zürich"
    assert shipped.nearest(90, 0) and shipped.nearest(-90, 0)
    doc = json.loads(tp.CITIES_FILE.read_text(encoding="utf-8"))
    assert shipped.cities.rows == len(doc["cities"]) > 6000
    assert not [code for code in shipped.cities.about["codes"] if code not in shipped.countries]
    assert doc["attribution"] == tp.credit()


def test_no_network_code():
    source = Path(tp.__file__).read_text(encoding="utf-8")
    assert not any(word in source for word in ("urllib", "http.client", "requests", "socket"))
