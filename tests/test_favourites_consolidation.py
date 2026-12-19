"""The one saved-items store (consolidation): typed items (frequency, station, place), the filtered
views, and the migration that folds the older FM-favourites and SDR-stations files in once.

These lock in that the Favourites tab, the SDR stations store and the retro Radio all read and write the
single ops_agent.favourites document, that no user data is lost on the way, and that migration is
idempotent. No Qt and no dongle: everything here is the pure store behind the three tabs.
"""
import json
import os

import pytest

from ops_agent import favourites as fav
from ops_agent import fmradio
from ops_gui import sdr_stations as ss
from ops_gui import gps_track


@pytest.fixture
def shared(tmp_path, monkeypatch):
    """Point the one shared store and the two legacy files at a temp directory."""
    favourites_path = str(tmp_path / "favourites.json")
    fm_path = str(tmp_path / "fm_favourites.json")
    stations_path = str(tmp_path / "sdr_stations.json")
    monkeypatch.setattr(fav, "FAVOURITES_PATH", favourites_path)
    monkeypatch.setattr(fav, "FM_FAVOURITES_PATH", fm_path)
    monkeypatch.setattr(fav, "STATIONS_PATH", stations_path)
    monkeypatch.setattr(fmradio, "FM_FAVOURITES_PATH", fm_path)
    return {"fav": favourites_path, "fm": fm_path, "stations": stations_path}


# ---- typed items -------------------------------------------------------------------------------

def test_place_item_round_trips_through_the_store():
    doc = fav.valid({"groups": [{"id": "fav", "name": "Favourites", "kind": "list",
                                 "items": [fav.place("Home", 53.38, -1.47),
                                           {"n": "Calling", "f": 145500000, "m": "nfm"}]}]})
    items = fav.group(doc, "fav")["items"]
    assert any(fav.is_place(i) and i["n"] == "Home" for i in items)
    assert any(i.get("f") == 145500000 for i in items)


def test_place_rejects_bad_coordinates():
    assert fav.place("x", 200.0, 0.0) is None
    assert fav.place("x", 0.0, "nope") is None


def test_frequencies_and_places_views():
    doc = fav.valid({"groups": [{"id": "fav", "name": "F", "kind": "list",
                                 "items": [fav.place("Home", 53.38, -1.47),
                                           {"n": "A", "f": 145500000, "m": "nfm"}]}]})
    assert [p["n"] for p in fav.places(doc)] == ["Home"]
    assert [f["f"] for f in fav.frequencies(doc)] == [145500000]


def test_stations_group_is_kept_whole():
    rows = [{"id": "x", "mhz": 145.5, "name": "Repeater", "favourite": True, "note": "dusk",
             "heard": 5, "count": 3, "modulation": "NFM", "band": "2m"}]
    doc = fav.valid({"groups": [{"id": "fav", "name": "F", "kind": "list", "items": []},
                                {"id": "stations", "name": "Heard", "kind": "stations",
                                 "stations": rows}]})
    kept = fav.stations_of(doc)[0]
    assert (kept["note"], kept["favourite"], kept["count"], kept["modulation"]) == ("dusk", True, 3, "NFM")
    # And it shows up in the flat frequency view for the Favourites tab.
    assert any(f["f"] == 145500000 for f in fav.frequencies(doc))


# ---- migration ---------------------------------------------------------------------------------

def test_migration_folds_legacy_files_in_once(shared):
    json.dump({"v": 1, "stations": [{"f": 95.8, "n": "Legacy FM"}]}, open(shared["fm"], "w"))
    json.dump({"version": 1, "stations": [{"id": "x", "mhz": 145.5, "name": "Rep", "favourite": True,
                                           "note": "n", "heard": 5, "count": 2, "modulation": "NFM"}]},
              open(shared["stations"], "w"))

    doc = fav.load()
    assert fav.fm_presets(doc) == [{"n": "Legacy FM", "f": 95800000, "m": "wfm"}]
    assert fav.stations_of(doc)[0]["favourite"] is True
    assert doc["migrated"] == ["fm", "stations"]

    # Idempotent: a second load does not duplicate, and the legacy files are left in place.
    again = fav.load()
    assert len(fav.fm_presets(again)) == 1
    assert len(fav.stations_of(again)) == 1
    assert os.path.exists(shared["fm"]) and os.path.exists(shared["stations"])


def test_migration_is_a_no_op_with_no_legacy_files(shared):
    doc = fav.load()
    assert fav.fm_presets(doc) == []
    assert fav.stations_of(doc) == []
    assert doc["migrated"] == ["fm", "stations"]


# ---- the three tabs now share the one store ----------------------------------------------------

def test_sdr_stations_default_load_and_save_use_the_shared_store(shared):
    stations, entry = ss.remember([], 99.7, name="New", modulation="WFM", band="FM BC", when=10)
    stations = ss.set_note(stations, entry["id"], "clear")
    stations = ss.toggle_favourite(stations, entry["id"])
    assert ss.save(stations)                      # no path -> the shared store

    loaded = ss.load()                            # no path -> the shared store
    assert len(loaded) == 1
    assert (loaded[0]["name"], loaded[0]["note"], loaded[0]["favourite"]) == ("New", "clear", True)

    # The same rows are visible through the one document.
    assert fav.stations_of(fav.load())[0]["name"] == "New"


def test_radio_favourites_use_the_shared_store(shared):
    store = fmradio.FavouritesStore(defaults=[])
    assert store._shared
    store.add(98.8, "Radio 1")
    # A fresh store, and the one document, both see it.
    assert fmradio.FavouritesStore(defaults=[]).load() == [{"f": 98.8, "n": "Radio 1"}]
    assert any(i["f"] == 98800000 for i in fav.fm_presets(fav.load()))


def test_radio_seeds_defaults_into_the_shared_store_on_first_use(shared):
    store = fmradio.FavouritesStore()                 # defaults to the UK starter set
    seeded = store.load()
    assert {"f": 98.8, "n": "Radio 1"} in seeded
    assert any(i["m"] == "wfm" for i in fav.fm_presets(fav.load()))


def test_explicit_paths_keep_the_old_formats(tmp_path):
    # An explicit path is still a stand-alone file in the old shape, so old files and tools still read.
    sp = str(tmp_path / "sdr_stations.json")
    ss.save([{"mhz": 90.0, "name": "X"}], sp)
    assert json.load(open(sp))["stations"][0]["mhz"] == 90.0
    fp = str(tmp_path / "fm_favourites.json")
    fmradio.FavouritesStore(path=fp, defaults=[]).add(98.8, "R1")
    assert json.load(open(fp))["stations"] == [{"f": 98.8, "n": "R1"}]


def test_gps_surfaces_saved_places_from_the_shared_store():
    doc = fav.valid({"groups": [{"id": "fav", "name": "F", "kind": "list",
                                 "items": [fav.place("Summit", 54.1, -2.2)]}]})
    rows = gps_track.favourite_places(doc)
    assert rows == [{"time": "", "name": "Summit", "lat": 54.1, "lon": -2.2, "alt": ""}]
