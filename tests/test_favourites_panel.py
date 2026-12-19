"""Favourites helpers, shared-store actions and offscreen layout checks.

Store changes use temporary favourites.json files so nothing touches the real preferences.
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


def test_grouped_table_actions_use_the_shared_store(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QInputDialog, QPushButton

    path = str(tmp_path / "favourites.json")
    doc = _fresh_doc()
    fp.add_favourite(doc, "Calling", 145500000)
    doc["groups"].append({"id": "places", "name": "Places", "kind": "list",
                          "items": [favourites.place("Home", 53.38, -1.47)]})
    doc["groups"].append({"id": "fm", "name": "Broadcast", "kind": "list",
                          "items": [{"n": "Radio station", "f": 98000000, "m": "wfm"}]})
    favourites.save(doc, path=path)
    monkeypatch.setattr(favourites, "FAVOURITES_PATH", path)
    monkeypatch.setattr(favourites, "FM_FAVOURITES_PATH", str(tmp_path / "old-fm.json"))
    monkeypatch.setattr(favourites, "STATIONS_PATH", str(tmp_path / "old-sdr.json"))

    calls = []
    win = SimpleNamespace(
        pages={"Map": SimpleNamespace(go_to=lambda *args: calls.append(args)),
               "Radio": SimpleNamespace(tune_ghost_fm=lambda mhz: calls.append(mhz)),
               "SDR": SimpleNamespace(jump_to=lambda mhz: calls.append(mhz))},
        show_page=lambda target: calls.append(target))
    panel, activate, deactivate = fp.build_panel(win)
    buttons = {b.text(): b for b in panel.findChildren(QPushButton)}
    try:
        activate()
        assert panel.timer.isActive()
        assert panel.list.rowCount() == 3
        assert panel.list.item(0, 1).text() == "145.5 MHz  NFM"
        assert panel.list.item(1, 1).text() == "53.38000, -1.47000"
        assert panel.list.item(2, 3).text() == "Radio"
        panel.list.selectRow(0)
        buttons["Open"].click()
        assert calls == [145.5, "SDR"]
        panel.list.selectRow(2)
        panel.list.itemActivated.emit(panel.list.item(2, 0))
        assert calls[-2:] == [98.0, "Radio"]

        panel.groups.setCurrentIndex(panel.groups.findData("places"))
        assert panel.list.rowCount() == 1
        panel.refresh()
        buttons["Open"].click()
        assert calls[-2:] == [(53.38, -1.47), "Map"]
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("New home", True))
        buttons["Rename"].click()
        assert panel.list.item(0, 0).text() == "New home"
        assert favourites.group(favourites.load(path=path), "places")["items"][0]["n"] == "New home"
        buttons["Remove"].click()
        assert not favourites.group(favourites.load(path=path), "places")["items"]

        panel.groups.setCurrentIndex(panel.groups.findData("fm"))
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("433.5 Local", True))
        buttons["Add frequency"].click()
        assert panel.groups.currentData() is None
        assert any(item["n"] == "Local" for item in favourites.group(favourites.load(path=path), "fav")["items"])
    finally:
        deactivate()
        assert not panel.timer.isActive()
        panel.close()


def test_compact_layout_and_live_skin_at_short_screen():
    from itertools import combinations
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QApplication, QPushButton

    from ops_gui import spectral_style, style
    from tests.test_text_fit_short_screen import assert_full_depth_label

    qt = QApplication.instance()
    before_depth, before_skin, before_sheet = style.DEPTH_CONTROLS, style.SPECTRAL, qt.styleSheet()
    win = SimpleNamespace(theme="dark")
    panel, _, _ = fp.build_panel(win)
    panel._doc = _fresh_doc()
    fp.add_favourite(panel._doc, "Calling", 145500000)
    try:
        for skin in (None, spectral_style.look_ids()[0]):
            style.set_spectral(skin)
            for depth in (False, True):
                style.set_depth_controls(depth)
                for theme in ("dark", "light"):
                    win.theme = theme
                    qt.setStyleSheet(style.stylesheet(theme))
                    panel.refresh()
                    panel.resize(1280, 320)
                    panel.show()
                    qt.processEvents()
                    assert panel.size().width() == 1280
                    assert panel.size().height() == 320
                    buttons = panel.findChildren(QPushButton)
                    controls = [panel.heading, panel.groups, panel.list, panel.note, *buttons]
                    assert panel.list.height() >= 100
                    for control in controls:
                        assert panel.rect().contains(control.geometry())
                    for a, b in combinations(controls, 2):
                        assert not a.geometry().intersects(b.geometry())
                    for button in buttons:
                        assert button.property("aceCompact")
                        if depth:
                            assert_full_depth_label(button)
                    assert style.TOKENS[theme]["field"] in panel.list.styleSheet()
                    assert style.TOKENS[theme]["muted"] in panel.note.styleSheet()
        panel._doc = _fresh_doc()
        panel.refresh()
        assert panel.list.rowCount() == 0
        assert "Nothing saved yet" in panel.note.text()
    finally:
        panel.close()
        style.set_depth_controls(before_depth)
        style.set_spectral(before_skin)
        qt.setStyleSheet(before_sheet)
