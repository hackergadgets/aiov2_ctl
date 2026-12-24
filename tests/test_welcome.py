"""The page after a first install and the card after an update: each once, and never over anything else."""
import json
import re

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtWidgets import QApplication

from ops_gui import data, kit_works_page, squelch_view as sv, welcome
from tests.test_squelch_view import press, settle, win  # noqa: F401 (win is a fixture)

VERSION = welcome.news()[0]


def test_the_headlines_file_is_whole():
    held = json.loads(welcome.NEWS.read_text(encoding="utf-8"))
    assert re.fullmatch(r"v\d+\.\d+\.\d+(-beta\.\d+)?", held["version"]) and 1 <= len(held["headlines"]) <= welcome.MOST
    assert welcome.news() == (held["version"], [(line["title"], line["text"]) for line in held["headlines"]])
    assert "whats_new.json" in {path.name for path in welcome.NEWS.parent.glob("*.json")}


@pytest.mark.parametrize("text", ["", "[]", "{", '{"version": "v1"}', '{"version": "", "headlines": [{"title": "a", "text": "b"}]}'])
def test_a_broken_headlines_file_shows_nothing(tmp_path, text):
    path = tmp_path / "news.json"
    path.write_text(text)
    assert welcome.news(path) == ("", []) == welcome.news(tmp_path / "none")
    assert welcome.due({}, "") == ""


def test_the_changelog_is_read_as_plain_text(tmp_path):
    path = tmp_path / "log.md"
    path.write_text("# Changelog\n\n## Unreleased\n\n- **One** has `code` and a [link](https://x.y).\n\n- Two\n## Old\n- Three\n")
    assert welcome.changes(path) == ["One has code and a link.", "Two"] and welcome.changes(path, 1) == ["One has code and a link."]
    assert welcome.changes(tmp_path / "none") == [] and welcome.changes()


def test_what_is_due():
    assert welcome.first_run({}) and welcome.first_run({"debug_log": True}) and not welcome.first_run({"theme": "dark"})
    assert welcome.due({"kit_works_seen": False, "whats_new_seen": "v2"}, "v2") == "works"
    assert welcome.due({"guided_tour_seen": True}, "v2") == "news" == welcome.due({"whats_new_seen": "v1"}, "v2")
    assert welcome.due({"kit_works_seen": True, "whats_new_seen": "v2"}, "v2") == ""
    assert data.coerce_settings({"kit_works_seen": "no", "whats_new_seen": 4}) == {"kit_works_seen": False}


@pytest.fixture
def shown(win, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(kit_works_page, "open", lambda _win: seen.append("works"))
    monkeypatch.setattr(welcome, "show_news", lambda _win: seen.append("news"))
    monkeypatch.setattr(win, "isActiveWindow", lambda: True)
    return seen


def test_after_an_update_the_card_shows_once(win, shown):  # noqa: F811
    asked = welcome.build(win)
    asked.look()
    asked.look()
    assert shown == ["news"] and data.load_settings()["whats_new_seen"] == VERSION
    welcome.build(win).look()                               # the next start
    assert shown == ["news"]
    later = welcome.build(win)
    later.version = "v9.0.0"
    later.look()
    assert shown == ["news", "news"]


def test_after_a_first_install_the_kit_page_shows_once_and_nothing_is_new(win, shown):  # noqa: F811
    asked = welcome.build(win)
    asked.first = True
    win.settings["guided_tour_seen"] = False                # the tour comes first
    asked.look()
    assert shown == [] and data.load_settings()["kit_works_seen"] is False
    welcome.build(win).look()                               # closed before the tour was done: still owed
    assert shown == []
    win.settings["guided_tour_seen"] = True
    asked.look()
    asked.look()
    welcome.build(win).look()
    assert shown == ["works"] and data.load_settings()["kit_works_seen"] is True


def test_it_waits_for_anything_that_has_the_screen(win, shown, monkeypatch):  # noqa: F811
    asked = welcome.build(win)
    for name, value in (("tour_overlay", object()), ("rail_busy", True), ("_closing", True), ("saver_showing", lambda: True),
                        ("typing", lambda: True), ("isActiveWindow", lambda: False)):
        with monkeypatch.context() as patch:
            patch.setattr(win, name, value)
            asked.look()
            assert shown == [], name
    with monkeypatch.context() as patch:
        patch.setattr(win.device_offers, "shown", "flipper")
        asked.look()
    view = sv.open(win)
    asked.look()
    assert shown == [] and view.isVisible() and "whats_new_seen" not in data.load_settings()
    sv.close(win)
    settle(seconds=.1)
    sheet = kit_works_page.show(win, kit_works_page.make_sheet()(win, "A question", (("Close", None),)))
    asked.look()
    assert shown == []
    sheet.reject()
    asked.look()
    assert shown == ["news"]


@pytest.mark.parametrize("height", [720, 480])
def test_the_card_fits_and_both_keys_are_reached(win, height):  # noqa: F811
    win.resize(1280, height)
    QApplication.processEvents()
    sheet = welcome.show_news(win)
    QApplication.processEvents()
    assert [key.text() for key in sheet.keys] == ["Read more", "Close"] and QApplication.focusWidget() is sheet.keys[1]
    assert sheet.height() < height and len(sheet.stops) == len(welcome.news()[1])
    for line in reversed(sheet.lines):
        press(win, Qt.Key.Key_Up)
        QApplication.processEvents()
        assert sheet.scroll.viewport().rect().contains(QRect(line.mapTo(sheet.scroll.viewport(), QPoint(0, 0)), line.size()))
    sheet.keys[1].setFocus()
    press(win, Qt.Key.Key_Left)
    assert QApplication.focusWidget() is sheet.keys[0]
    press(win, Qt.Key.Key_Return)
    QApplication.processEvents()
    changes = win.sheet
    assert changes is not sheet and changes.windowTitle() == "Changes" and len(changes.stops) == len(welcome.changes())
    press(win, Qt.Key.Key_Escape)
    assert win.sheet is None


def test_with_no_changelog_read_more_opens_the_wiki(win, monkeypatch):  # noqa: F811
    went = []
    monkeypatch.setattr(welcome, "changes", lambda: [])
    monkeypatch.setattr(win, "open_tab", went.append)
    assert welcome.show_changes(win) is None and went == ["Wiki"]
