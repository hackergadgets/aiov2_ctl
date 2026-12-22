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
