"""The local encyclopedia: what is kept, what makes room, and how it is searched. Nothing reaches the network."""
import json
import os
import stat
import subprocess
import sys

import pytest

from ops_agent import encyclopedia as ency
from tests.test_library import fake_libzim


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(ency, "silenced", lambda: False)
    monkeypatch.setattr(ency, "search_kiwix", lambda words, most: [])
    tick = iter(range(1000, 10 ** 6))
    monkeypatch.setattr(ency.time, "time", lambda: float(next(tick)))


def titles(saved=None):
    return [e["title"] for e in ency.entries(saved)]


def test_a_recent_entry_can_be_kept_and_forgotten():
    assert ency.get("Lima") is None and ency.summary() == "0 saved, 0 recent, 0 KB" and ency.size() == 0
    ency.remember("Lima, Peru", "Weather: mist")
    assert titles(False) == ["Lima, Peru"] and titles(True) == []
    assert ency.keep("lima, peru") and titles(True) == ["Lima, Peru"]
    assert not ency.keep("Nowhere")
    ency.save("Knots", "A bowline makes a loop.", "note", "https://example.org/k")
    assert ency.get("KNOTS") == {"title": "Knots", "text": "A bowline makes a loop.", "source": "note",
                                 "url": "https://example.org/k", "saved": True, "when": 1001.0}
    assert ency.summary() == "2 saved, 0 recent, 1 KB" and 0 < ency.size() < 1024
    assert ency.forget("Lima, Peru") and not ency.forget("Lima, Peru") and titles() == ["Knots"]


def test_the_files_are_private():
    ency.save("Knots", "A loop.", "note")
    assert stat.S_IMODE(os.stat(ency.folder()).st_mode) == 0o700
    names = os.listdir(ency.folder())
    assert len(names) == 1 and stat.S_IMODE(os.stat(os.path.join(ency.folder(), names[0])).st_mode) == 0o600


def test_recent_entries_make_room_and_saved_ones_never_do(monkeypatch):
    ency.save("Kept", "for good", "note")
    monkeypatch.setattr(ency, "RECENT", 3)
    for n in range(5):
        ency.remember(f"Place {n}", "words")
    assert titles(False) == ["Place 4", "Place 3", "Place 2"] and titles(True) == ["Kept"]
    monkeypatch.setattr(ency, "RECENT_BYTES", 2500)
    ency.remember("Big", "x" * 2000)
    assert titles(False)[0] == "Big" and len(titles(False)) < 4 and titles(True) == ["Kept"]
    assert ency.clear_recent() == len({"Big", "Place 4", "Place 3"}) and titles() == ["Kept"]


def test_delete_local_data_takes_the_recent_ones_and_leaves_the_saved(tmp_path, monkeypatch):
    from ops_gui import reports
    for name in ("STATE", "CONFIG"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name))
    monkeypatch.setenv("HOME", str(tmp_path))
    ency.save("Kept", "for good", "note")
    ency.remember("Lima", "words")
    assert reports.clear_all() >= 1 and titles() == ["Kept"]


def test_a_saved_entry_is_not_replaced_by_what_is_shown_later():
    ency.save("Lima, Peru", "as I saved it", "together")
    ency.remember("Lima, Peru", "newer")
    assert ency.get("Lima, Peru")["text"] == "as I saved it" and len(ency.entries()) == 1
    ency.save("Lima, Peru", "saved again", "together")
    assert ency.get("Lima, Peru")["text"] == "saved again"
    ency.save("Lima, Peru", "from elsewhere", "wikipedia")      # another source has its own entry
    assert len(ency.entries()) == 2


def test_words_from_others_are_cleaned_and_cut():
    got = ency.save("A\x1b[31m\u202e title\n", "one\x00\r\ntwo\u202e\tthree\x07" + "y" * 50000, "odd", "javascript:x")
    assert got["title"] == "A[31m title" and got["text"].startswith("one\ntwo threeyy")
    assert len(got["text"]) == ency.TEXT and got["source"] == "note" and got["url"] == ""
    assert ency.save("", "x", "note") is None and ency.save("x", None, "note") is None


def test_damaged_and_strange_files_are_passed_over(tmp_path):
    ency.save("Good", "words", "note")
    for name, text in (("0" * 32, "{"), ("1" * 32, "[]"), ("2" * 32, '{"title": 5}'), ("3" * 32, "[" * 9000)):
        with open(os.path.join(ency.folder(), name + ".json"), "w") as f:
            f.write(text)
    (tmp_path / "secret").write_text(json.dumps({"title": "Secret", "text": "no", "source": "note"}))
    os.symlink(tmp_path / "secret", os.path.join(ency.folder(), "4" * 32 + ".json"))
    assert titles() == ["Good"]


def test_a_full_disk_is_said_by_none(monkeypatch):
    def full(*a, **k):
        raise OSError("full")
    monkeypatch.setattr(ency, "atomic_write_text", full)
    assert ency.save("a", "b", "note") is None and ency.remember("a", "b") is None


def test_the_best_match_comes_first():
    assert ency.search("") == ency.EMPTY and ency.search("dipole") == ency.EMPTY
    ency.save("Dipole", "Dipole. An antenna with two arms.", "wikipedia")
    ency.save("Coax", "Cable that feeds a dipole or another antenna. " + "z" * 400, "note")
    ency.remember("Lima, Peru", "Weather: mist")
    lines = ency.search("What is a dipole?").split("\n")
    assert lines[0] == "Dipole (wikipedia): An antenna with two arms."
    assert lines[1].startswith("Coax (note): Cable") and lines[1].endswith("...") and len(lines) == 2
    assert len(lines[1]) < 330
    assert ency.search("antenna", most=1).count("\n") == 0
    assert ency.search("walrus") == ency.NO_MATCH
    assert ency.search("").split("\n") == ["Lima, Peru (together)", "Coax (note)", "Dipole (wikipedia)"]


def test_a_search_never_raises(monkeypatch):
    def broken(*a):
        raise RuntimeError("no")
    assert ency.search(None) == ency.EMPTY
    assert "could not be read" in ency.search("x", kiwix=broken)


def test_kiwix_books_are_searched_too(tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    shelf = tmp_path / "Kiwix"
    shelf.mkdir()
    (shelf / "survival.zim").write_text("x")

    def look(words, most):
        return ency.search_kiwix(words, most, folders=[str(shelf)], load=fake_libzim)
    from tests.test_library import ARTICLES
    title = ARTICLES["home"][0]
    found = look(title, 5)
    assert found and found[0][0] == title and "<" not in found[0][1]
    assert f"{title} (kiwix): " in ency.search(title, kiwix=look)
    assert ency.search_kiwix(title, 5, folders=[str(shelf)], load=lambda: None) == []
    assert ency.search_kiwix(title, 5, folders=[str(tmp_path / "none")], load=fake_libzim) == []


SUMMARY = {"type": "standard", "title": "Lima", "extract": "Lima is the capital of Peru.",
           "coordinates": {"lat": -12.06, "lon": -77.03}}


def answer(data, asked=None):
    def get(url):
        if asked is not None:
            asked.append(url)
        return json.dumps(data).encode()
    return get


def test_a_wikipedia_summary_is_saved_with_its_address():
    asked = []
    got = ency.fetch_wikipedia("Lima / Peru?", get=answer(SUMMARY, asked))
    assert asked == ["https://en.wikipedia.org/api/rest_v1/page/summary/Lima_%2F_Peru%3F"]
    assert got["url"] == "https://en.wikipedia.org/wiki/Lima" and got["source"] == "wikipedia" and got["saved"]
    assert ency.get("Lima") == got


def test_what_wikipedia_cannot_give_saves_nothing(monkeypatch):
    def none(url):
        raise OSError("404")
    assert ency.fetch_wikipedia("x", get=none) is None
    assert ency.fetch_wikipedia("x", get=lambda url: b"\xff") is None
    assert ency.fetch_wikipedia("x", get=lambda url: b"[]") is None
    assert ency.fetch_wikipedia("x", get=lambda url: b" " * (ency.MAX_BYTES + 1)) is None
    assert ency.fetch_wikipedia("x", get=answer({**SUMMARY, "type": "disambiguation"})) is None
    assert ency.fetch_wikipedia("Lima", get=answer(SUMMARY), near=(40.7, -84.1)) is None     # Lima in Ohio
    assert ency.fetch_wikipedia("Lima", get=answer({"title": "Lima", "extract": "A bean."}), near=(-12, -77)) is None
    monkeypatch.setattr(ency, "silenced", lambda: True)
    asked = []
    assert ency.fetch_wikipedia("Lima", get=answer(SUMMARY, asked)) is None and asked == []
    assert ency.entries() == []


def test_radio_silence_is_read_from_the_app(monkeypatch):
    from ops_agent import txguard
    monkeypatch.undo()
    monkeypatch.setattr(txguard, "radio_silenced", lambda: True)
    assert ency.silenced()
    monkeypatch.setattr(txguard, "radio_silenced", lambda: False)
    assert not ency.silenced()


def test_a_redirect_stays_on_wikipedia():
    import urllib.request
    ask = urllib.request.Request(ency.WIKI + "/api/rest_v1/page/summary/lima")
    go = ency._SameSite().redirect_request
    assert go(ask, None, 302, "", {}, ency.WIKI + "/api/rest_v1/page/summary/Lima") is not None
    assert go(ask, None, 302, "", {}, "https://en.wikipedia.org.evil.example/api/rest_v1/page/summary/Lima") is None


def test_it_needs_neither_qt_nor_numpy():
    code = "import sys, ops_agent.encyclopedia; sys.exit(any(m in sys.modules for m in ('PyQt6', 'numpy')))"
    assert subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(os.path.dirname(__file__))).returncode == 0
