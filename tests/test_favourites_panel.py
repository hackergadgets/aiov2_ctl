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
        assert calls == ["SDR", 145.5]
        panel.list.selectRow(2)
        panel.list.itemActivated.emit(panel.list.item(2, 0))
        assert calls[-2:] == ["Radio", 98.0]

        panel.groups.setCurrentIndex(panel.groups.findData("places"))
        assert panel.list.rowCount() == 1
        panel.refresh()
        buttons["Open"].click()
        assert calls[-2:] == ["Map", (53.38, -1.47)]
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
    before_depth, before_skin = style.DEPTH_CONTROLS, style.SPECTRAL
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
                    # Apply the live skin to this panel and its children only. Other
                    # modules can leave closed windows awaiting Qt deletion.
                    panel.setStyleSheet(style.stylesheet(theme))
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


def test_import_button_saves_bookmarks_and_preserves_existing_items(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtWidgets import QFileDialog, QPushButton

    path = tmp_path / "favourites.json"
    source = tmp_path / "local.csv"
    source.write_text("Location,Name,Frequency,Mode\n1,Local repeater,145.725,NFM\n")
    doc = _fresh_doc()
    fp.add_favourite(doc, "Calling", 145500000)
    favourites.save(doc, path=path)
    monkeypatch.setattr(favourites, "FAVOURITES_PATH", str(path))
    monkeypatch.setattr(favourites, "FM_FAVOURITES_PATH", str(tmp_path / "old-fm.json"))
    monkeypatch.setattr(favourites, "STATIONS_PATH", str(tmp_path / "old-sdr.json"))
    panel, activate, deactivate = fp.build_panel(SimpleNamespace())
    button = next(b for b in panel.findChildren(QPushButton) if b.text() == "Import")
    try:
        activate()
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(source), ""))
        button.click()
        assert panel.list.rowCount() == 1
        assert panel.list.item(0, 0).text() == "Local repeater"
        assert panel.list.item(0, 1).text() == "145.725 MHz  NFM"
        assert "Imported 1" in panel.note.text()
        saved = favourites.load()
        assert favourites.group(saved, "fav")["items"][0]["n"] == "Calling"
        assert favourites.group(saved, "chirp")["items"][0]["f"] == 145725000

        before = path.read_bytes()
        button.click()  # the existing importer recognises covered channels
        assert "No new groups" in panel.note.text()
        assert path.read_bytes() == before
        source.write_text('{"lists": []}')
        button.click()
        assert path.read_bytes() == before
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: ("", ""))
        button.click()
        assert path.read_bytes() == before
    finally:
        deactivate()
        panel.close()


def test_scan_range_button_navigates_and_starts_existing_seeker():
    from types import SimpleNamespace

    from ops_gui.sdr_panel import Seeker
    from tests._settle import settle

    calls = []
    engine = SimpleNamespace(tune_limits=lambda: (24, 1700), modulations=["AM"],
                             sample_rate=2400000, if_bw_khz=8,
                             request_tune=lambda mhz, **kw: calls.append(mhz))
    page = SimpleNamespace(sdr=None, starting=True, _activation=1,
                           bias_busy=False, seeker=Seeker(), halt=lambda: calls.append("halt"),
                           set_mode=lambda mode: calls.append(mode), say=calls.append)
    win = SimpleNamespace(names=["Favourites", "SDR"], pages={"SDR": page},
                          current_name=lambda: "SDR" if calls else "Favourites",
                          goto=lambda index: calls.append(index))
    panel, _, _ = fp.build_panel(win)
    panel._doc = _fresh_doc()
    fp.add_favourite(panel._doc, "Calling", 145500000)
    ok, _, extra = favourites.change(panel._doc, "range_new", {
        "n": "Air test", "start": 118000000, "stop": 118050000, "step": 25000, "m": "am"})
    assert ok
    try:
        panel.refresh()
        assert not panel.scan_button.isEnabled()
        panel.groups.setCurrentIndex(panel.groups.findData(extra["g"]))
        assert panel.scan_button.isEnabled()
        panel.scan_button.click()
        assert calls == [1]
        assert not page.seeker.active
        page.sdr = engine
        page.starting = False
        assert settle(until=lambda: page.seeker.active)         # it looks again every 100 ms, later when the machine is busy
        assert calls[:4] == [1, "halt", "AM", 118.0]
        assert page.seeker.active and page.seeker.scanning
        assert (page.seeker.low, page.seeker.high) == (118.0, 118.05)
        assert [c["freq_mhz"] for c in page.seeker.channels] == [118.0, 118.025, 118.05]
        assert "Scanning Air test" in calls[-1]
    finally:
        panel.close()


def test_stale_and_failed_edits_reload_disk_without_claiming_success(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QInputDialog

    path = tmp_path / "favourites.json"
    monkeypatch.setattr(favourites, "FAVOURITES_PATH", path)
    monkeypatch.setattr(favourites, "migrate_legacy", lambda *_: False)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("Renamed", True))
    doc = _fresh_doc()
    fp.add_favourite(doc, "Calling", 145500000)
    favourites.save(doc)
    panel, activate, deactivate = fp.build_panel(SimpleNamespace())
    try:
        activate()
        panel.list.selectRow(0)
        favourites.group(doc, "fav")["items"].append(favourites.place("Camp", 52, 0))
        favourites.save(doc)
        panel._rename()
        assert "changed elsewhere" in panel.note.text()
        assert panel.list.rowCount() == 2
        assert panel.list.item(0, 0).text() == "Calling"
        assert panel.list.item(1, 0).text() == "Camp"

        def fail(*a, **kw):
            raise OSError("disk full")

        monkeypatch.setattr(favourites, "atomic_write_text", fail)
        panel.list.selectRow(1)
        panel._remove()
        assert "disk full" in panel.note.text()
        assert panel.list.rowCount() == 2
        assert favourites.load() == doc
    finally:
        deactivate()
        panel.close()
