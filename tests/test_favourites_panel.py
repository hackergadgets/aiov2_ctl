"""Pure-helper tests for the Favourites tab: list rendering, routing and add/remove on a temp store.

No Qt here, so these run headless. The store is a temporary favourites.json so nothing touches the
real preferences.
"""
import os

from ops_agent import favourites
from ops_gui import favourites_panel as fp


def _fresh_doc():
    """A valid document with only the empty Favourites list, so rows are easy to count."""
    return favourites.valid({"groups": [{"id": "fav", "name": "Favourites", "kind": "list", "items": []}]})


def test_item_kind_and_label():
    freq = {"n": "Calling", "f": 145500000, "m": "nfm"}
    place = {"n": "Home", "lat": 53.38, "lon": -1.47}
    assert fp.item_kind(freq) == "frequency"
    assert fp.item_kind(place) == "place"
    assert fp.item_label(freq) == "Calling"
    assert fp.item_label(place) == "Home"
    # No name falls back to a sensible string, never an empty one.
    assert fp.item_label({"f": 145500000, "m": "nfm"})
    assert fp.item_label({"lat": 53.38, "lon": -1.47})


def test_route_target():
    assert fp.route_target({"f": 98000000, "m": "wfm"}) == "Radio"      # broadcast FM
    assert fp.route_target({"f": 145500000, "m": "nfm"}) == "SDR"       # any other frequency
    assert fp.route_target({"f": 98000000, "m": "nfm"}) == "SDR"        # FM band but not wide FM
    assert fp.route_target({"lat": 53.38, "lon": -1.47}) == "Map"       # a place


def test_display_rows_flattens_groups():
    doc = _fresh_doc()
    ok, _, _ = fp.add_favourite(doc, "Calling", 145500000, "nfm")
    assert ok
    rows = fp.display_rows(doc)
    labels = [r["label"] for r in rows]
    assert "Calling" in labels
    row = next(r for r in rows if r["label"] == "Calling")
    assert row["gid"] == "fav"
    assert row["target"] == "SDR"
    assert row["range"] is False


def test_add_and_remove_round_trip(tmp_path):
    path = os.path.join(str(tmp_path), "favourites.json")

    doc = favourites.load(path=path)                       # seeds UK defaults on first load
    before = len(favourites.group(doc, "fav")["items"])

    ok, _, extra = fp.add_favourite(doc, "Local repeater", 145725000, "nfm")
    assert ok
    favourites.save(doc, path=path)

    reloaded = favourites.load(path=path)
    items = favourites.group(reloaded, "fav")["items"]
    assert len(items) == before + 1
    assert any(i["n"] == "Local repeater" and i["f"] == 145725000 for i in items)

    # Remove the item we just added (its index came back in extra).
    ok, _, _ = fp.remove_favourite(reloaded, "fav", extra["i"])
    assert ok
    favourites.save(reloaded, path=path)

    again = favourites.load(path=path)
    assert len(favourites.group(again, "fav")["items"]) == before
    assert not any(i["n"] == "Local repeater" for i in favourites.group(again, "fav")["items"])


def test_rename_round_trip(tmp_path):
    path = os.path.join(str(tmp_path), "favourites.json")
    doc = favourites.load(path=path)
    ok, _, extra = fp.add_favourite(doc, "Old name", 433500000, "nfm")
    assert ok
    ok, _, _ = fp.rename_favourite(doc, "fav", extra["i"], "New name")
    assert ok
    favourites.save(doc, path=path)
    reloaded = favourites.load(path=path)
    assert any(i["n"] == "New name" for i in favourites.group(reloaded, "fav")["items"])
    assert not any(i["n"] == "Old name" for i in favourites.group(reloaded, "fav")["items"])
