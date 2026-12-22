"""The Together tab's pages that need no network (#557)."""
import io
import types

import pytest

from ops_agent import together, together_places
from ops_gui import together_panel, together_views as tv

pytest.importorskip("PyQt6")


@pytest.fixture(scope="module")
def places():
    lists = together_places.Places(folder="/nonexistent")
    assert lists.load()
    return lists


@pytest.fixture
def qt():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win():
    return types.SimpleNamespace(theme="dark", settings={}, snap=None, pages={})


def wait(qt, done):
    import time
    end = time.monotonic() + 5
    while not done() and time.monotonic() < end:
        qt.processEvents()
        time.sleep(0.005)
    assert done()


def test_the_nearest_place_in_words(places):
    assert tv.near_text(places.nearest(53.40, -1.47)).startswith("Sheffield, England, United Kingdom")
    assert tv.near_text(None) == "No place found."
    assert tv.near_text({"name": "A", "region": "A", "country": "B", "bearing": None, "distance": 0}) == "At A, B"
    assert tv.near_text({"name": "A", "region": "", "country": "B", "bearing": 359, "distance": 1500}) == "A, B, 1.5 km N"


def test_near_me_and_search_ask_nothing_of_the_network(qt, win, places, monkeypatch):
    monkeypatch.setattr(together, "fetch", lambda *a, **k: pytest.fail("a request was made"))
    monkeypatch.setattr(together, "fetch_file", lambda *a, **k: pytest.fail("a download was made"))
    at = [None]
    page = tv.nearby_page(win, places=places, where=lambda: at[0])
    page.near_me()
    wait(qt, lambda: page.words.text() == tv.NO_FIX)
    at[0] = (53.40, -1.47)
    page.near_me()
    wait(qt, lambda: page.words.text().startswith("Sheffield"))
    page.query.setText("sheffield")
    page.search()
    assert page.list.item(0).text() == "Sheffield, England, United Kingdom"


def test_the_towns_are_only_fetched_after_a_yes(qt, win, places):
    asked, got = [], []
    page = tv.nearby_page(win, places=places, confirm=lambda text: asked.append(text), towns=lambda: got.append(1))
    page.fetch()
    assert "12 MB" in asked[0] and not got

    def refuse():
        raise OSError("no network")
    page = tv.nearby_page(win, places=places, confirm=lambda text: True, towns=refuse)
    page.fetch()
    wait(qt, lambda: "could not be downloaded" in page.words.text())
    assert not page.busy


def test_the_download_is_removed_whatever_happens(tmp_path, monkeypatch):
    monkeypatch.setattr(tv.tempfile, "tempdir", str(tmp_path))
    seen = []
    assert tv.get_towns(fetch=lambda path, f, size: f.write(b"x") and None,
                        install=lambda path, folder: seen.append(open(path, "rb").read()) or "done") == "done"
    assert seen == [b"x"]
    with pytest.raises(OSError):
        tv.get_towns(fetch=lambda *a: (_ for _ in ()).throw(OSError()), install=None)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("sent,good", [(b"abcd", True), (b"abc", False), (b"abcde", False)])
def test_a_file_must_be_the_size_expected(monkeypatch, sent, good):
    class Answer(io.BytesIO):
        pass
    monkeypatch.setattr(together.urllib.request, "build_opener",
                        lambda *_: types.SimpleNamespace(open=lambda request, timeout: Answer(sent)))
    out = io.BytesIO()
    if good:
        together.fetch_file("/data/x", out, 4)
        assert out.getvalue() == sent
    else:
        with pytest.raises(OSError):
            together.fetch_file("/data/x", out, 4)


def test_the_sky_and_globe_follow_the_open_place(qt, win):
    for make in (tv.sky_page, tv.globe_page):
        page = make(win)
        page.set_place({"key": "city:1", "label": "Sheffield, United Kingdom", "lat": 53.38, "lon": -1.47})
        assert page.where.text() == "Sheffield, United Kingdom"
        page.show_mine(None)
        assert page.where.text() == tv.NO_FIX
        page.show_mine((1.0, 2.0))
        assert page.where.text() == "My position"
        page.resize(1000, 300)
        assert not page.grab().isNull()


def test_the_tab_has_every_section():
    assert [key for key, _, _ in together_panel.VIEWS] == ["nearby", "sky", "globe"]


def test_a_place_beside_a_position_only_while_together_is_on(qt, win, places):
    win.together_places = places
    assert tv.beside(win, 53.40, -1.47) == ""
    win.together_on = True
    assert tv.beside(win, 53.40, -1.47).startswith("Sheffield, England")
    assert tv.beside(win, None, None) == ""


def test_off_loads_nothing(win):
    tv.beside(win, 53.40, -1.47)
    assert getattr(win, "together_places", None) is None


def test_while_loading_the_page_is_asked_again(qt, win, places):
    from PyQt6.QtCore import QObject
    win.together_on, win.together_places = True, types.SimpleNamespace(ready=False, error="")

    class Page(QObject):
        calls = 0

        def again(self):
            self.calls += 1

    page = Page()
    assert tv.beside(win, 53.40, -1.47, page.again) == ""
    wait(qt, lambda: page.calls == 1)
    win.together_places.error = "The list of cities could not be read."
    assert tv.beside(win, 53.40, -1.47, page.again) == ""
    from PyQt6.QtTest import QTest
    QTest.qWait(600)
    assert page.calls == 1


@pytest.mark.parametrize("on", (True, False))
def test_saved_waypoints_show_the_nearest_place(qt, win, places, on, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QCheckBox
    from ops_gui import gps_track

    class Switch(QCheckBox):
        def show_state(self, state):
            self.setChecked(state)

    monkeypatch.setattr(gps_track.favourites, "load", lambda: {})
    monkeypatch.setattr(gps_track, "favourite_places", lambda doc: [])
    monkeypatch.setattr(gps_track, "_waypoint_report",
                        lambda path: ([{"time": "2026-12-22T10:00:00Z", "lat": 53.40, "lon": -1.47}], "ok", 0))
    win.together_on, win.together_places, win.gps_format = on, places, "decimal"
    page = gps_track.build_page(win, Switch, lambda: str(tmp_path / "w"))
    assert page.near.isHidden()
    page.table.selectRow(0)
    assert page.near.isHidden() is not on and page.near.text().startswith("Sheffield, England" if on else "")
    page.copy()
    assert "Sheffield" not in qt.clipboard().text() and "53.4" in qt.clipboard().text()
