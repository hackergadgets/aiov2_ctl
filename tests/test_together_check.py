"""The kit test's Together steps (#556, #557): they read only, and give the page back as it was."""
import json

import pytest

from ops_agent import together as tg
from ops_gui import kit_test as kt, together_check as tc
from tests.test_kit_test import window  # noqa: F401
from tests.test_together import PLACES, Site, written

pytest.importorskip("PyQt6")


@pytest.fixture
def tab_on(monkeypatch):
    """Before the window is built, which is when it takes its list of optional tabs."""
    from ops_gui import together_panel
    monkeypatch.setattr(together_panel, "wanted", lambda *a: True)


@pytest.fixture
def ready(tab_on, window, tmp_path, monkeypatch):  # noqa: F811
    """The real window with the Together tab on and a stand-in for the site."""
    from ops_gui import together_panel
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))         # an opened place is remembered there
    site = Site()
    cities = [dict(PLACES["city:1"], key=c["key"], label=c["label"]) for c in tc.CITIES]
    for city in cities:
        for kind in ("places", "sky", "weather"):
            status, headers, body = site.answers[f"{tg.PUBLIC}/{kind}/city:1"]
            data = json.loads(body)
            if kind == "places":
                data["place"] = city
            site.answers[f"{tg.PUBLIC}/{kind}/{city['key']}"] = (status, headers, json.dumps(data).encode())
    window.site, window.kept = site, tmp_path / "p.json"
    window.win.together = together_panel.Service(site.client(), tg.Keep(str(window.kept)))
    window.win.sync_optional_tabs()
    yield window
    page = window.win.pages.get("Together")
    if hasattr(page, "stop"):
        page.stop()
    written()


def run(window, group="TOGETHER"):  # noqa: F811
    overlay = window.begin(group)
    window.until(lambda: overlay.phase == "done", step=0.5)
    return overlay, {r["key"][len("together-"):]: r for r in overlay.results}


def test_every_part_passes_and_nothing_is_sent_kept_or_switched(ready):
    overlay, results = run(ready)
    assert {k: r["state"] for k, r in results.items()} == dict.fromkeys(
        ("place", "compare", "world", "listen", "nearby", "sky", "globe", "signals"), "pass"), results
    assert {method for method, *_ in ready.site.asked} == {"GET"}
    assert not any("places/near" in url for url in ready.site.urls())      # no position was asked about
    assert ready.moves == [] and not ready.win.together.signals.on
    assert not ready.kept.exists() or not json.loads(ready.kept.read_text()).get("place")
    said = str(overlay.results)
    assert "London" not in said and "Sheffield" not in said


def test_the_place_that_was_open_comes_back_and_stays_saved(ready):
    ready.win.goto(ready.win.names.index("Together"))
    ready.win.tour_overlay = None
    from PyQt6.QtWidgets import QApplication
    import time
    page = ready.win.pages["Together"]
    page.open_place(PLACES["city:1"])
    end = time.monotonic() + 5
    while page.card is None and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    page.show_section("world")
    mine, saved = page.card, ready.kept.read_text()
    run(ready)
    assert page.card is mine and page.other is None and page.section == "world" and page.aside is None
    assert mine.label in page.words.toPlainText() and ready.kept.read_text() == saved


def test_ending_early_gives_the_page_back(ready):
    overlay = ready.begin("TOGETHER")
    page_there = lambda: getattr(ready.win.pages.get("Together"), "aside", None) is not None  # noqa: E731
    ready.until(page_there, step=0.1)
    page = ready.win.pages["Together"]
    overlay.act("b")
    assert page.aside is None
    ready.until(lambda: overlay.phase == "done")
    assert page.section == "place"
    assert not ready.kept.exists() or not json.loads(ready.kept.read_text()).get("place")


def test_no_network_skips_what_needs_it(ready):
    ready.site.answers = dict.fromkeys(ready.site.answers)
    _, results = run(ready)
    assert {k: r["state"] for k, r in results.items()} == {
        "place": "skip", "compare": "skip", "world": "skip", "listen": "skip",
        "nearby": "pass", "sky": "pass", "globe": "pass", "signals": "pass"}, results


def test_an_answer_after_the_end_is_not_shown(ready):
    ready.win.goto(ready.win.names.index("Together"))
    page = ready.win.pages["Together"]
    jobs = []
    page.jobs.start = lambda name, work, then: jobs.append((work, then))
    page.visit()
    page.open_place(tc.CITIES[0])
    page.leave()
    for work, then in jobs:
        then(work())
    assert page.card is None and not ready.kept.exists()


def test_a_pause_is_a_skip():
    from types import SimpleNamespace
    note = tg.PAUSE + " Try again in 40 seconds."
    assert tc.trouble(SimpleNamespace(note=SimpleNamespace(text=lambda: note))) == ("skip", note)


def test_a_strange_answer_is_a_failure(ready):
    for path in list(ready.site.answers):
        ready.site.answers[path] = (200, {}, b"<html>")
    _, results = run(ready)
    assert results["place"]["state"] == "fail" and results["world"]["state"] == "fail"


def test_without_the_tab_it_says_so_once_and_everything_leaves_it_out(window):  # noqa: F811
    assert "Together" not in window.win.names
    assert not any(c.tab == "Together" for c in kt.checks_for(window.win, "all"))
    _, results = run(window)
    assert list(results) == ["place"] and results["place"]["state"] == "skip" and "Settings > Features" in results["place"]["detail"]


def test_a_blank_picture_is_not_a_drawing(ready):
    from PyQt6.QtWidgets import QWidget
    blank = QWidget()
    blank.resize(300, 200)
    assert not tc.drawn(blank)
