"""Finding web links on a terminal screen, and the ways of opening one. No engine, browser or network is used."""
from types import SimpleNamespace

import pytest

from ops_gui import dialogs, iga, link_overlay, terminal

WIDE = 40


def found(*rows, columns=WIDE):
    return [link.url for link in terminal.links_in([row.ljust(columns) for row in rows], columns)]


def fold(url, columns, indent=""):
    size = columns - len(indent)
    return [indent + url[i:i + size] for i in range(0, len(url), size)]


def test_links_in_text():
    assert found("See https://example.com/a. Then", "(http://b.example/x_(1)) end") == [
        "https://example.com/a", "http://b.example/x_(1)"]
    assert found("ftp://example.com file:///etc/passwd", "javascript:alert(1) https://") == []


def test_wrapped_links_are_joined():
    url = "https://example.com/oauth?" + "abcdefghij" * 9
    assert found("Visit:", *fold(url, WIDE), "", "Paste code here") == [url]
    assert found(*fold(url, WIDE - 2, "  "), "", "next") == [url]          # folded by the program inside a margin
    links = terminal.links_in([row.ljust(WIDE) for row in fold(url, WIDE)], WIDE)
    assert terminal.link_at(links, 2, 0) == url and terminal.link_at(links, 3, WIDE - 1) is None


def test_ordinary_text_is_not_joined():
    assert found("https://example.com/short", "words") == ["https://example.com/short"]
    near = "https://example.com/" + "a" * 18
    assert found(near, "more words here") == [near]
    full = "https://example.com/" + "a" * 20
    assert found(full, "https://two.example/") == [full, "https://two.example/"]


def test_screen_links_reads_a_real_screen():
    pyte = pytest.importorskip("pyte")
    screen = pyte.HistoryScreen(WIDE, 8, history=50)
    url = "https://example.com/" + "b" * 70
    pyte.ByteStream(screen).feed(("\u65e5 open\r\n" + url + "\r\n").encode())
    assert [link.url for link in terminal.screen_links(screen)] == [url]


def test_what_may_be_opened_and_what_is_shown():
    for bad in ("file:///x", "javascript:1", "https://me:pw@example.com/", "https://", "", None, "https://a.b/ c"):
        assert not link_overlay.good_link(bad)
    assert link_overlay.host_of("https://claude.ai/oauth?x=https://evil.example") == "claude.ai"
    assert link_overlay.host_of("http://localhost:1455/x") == "localhost:1455"
    assert link_overlay.host_of("https://\u0430pple.com/").startswith("xn--")


def test_engine_ready_needs_iga_and_the_engine(monkeypatch):
    monkeypatch.setattr(iga, "wanted", lambda: True)
    assert link_overlay.engine_ready(lambda name: object())
    assert not link_overlay.engine_ready(lambda name: None)
    monkeypatch.setattr(iga, "wanted", lambda: False)
    assert not link_overlay.engine_ready(lambda name: object())


@pytest.fixture
def desk(monkeypatch):
    it = SimpleNamespace(outside=[], shown=[], told=[], asked=[], pick=None, engine=True, browser=True)
    monkeypatch.setattr(link_overlay, "engine_ready", lambda: it.engine)
    monkeypatch.setattr(link_overlay, "open_outside", lambda url: it.outside.append(url) or it.browser)
    monkeypatch.setattr(link_overlay, "show", lambda win, parent, url: it.shown.append(url) or "panel")
    monkeypatch.setattr(dialogs, "info", lambda parent, text, title=None, **k: it.told.append(text))

    def menu(parent, options, title=None, text="", **kwargs):
        it.asked.append((text, [option.value for option in options]))
        return it.pick
    monkeypatch.setattr(dialogs, "menu", menu)
    monkeypatch.setattr(dialogs, "confirm", lambda parent, text, *a, **k: it.asked.append((text, None)) or it.pick)
    return it


def test_the_site_is_shown_and_the_real_browser_comes_first(desk):
    url = "https://example.com/sign-in"
    assert link_overlay.open_link(None, None, url) is None
    assert "example.com" in desk.asked[0][0] and desk.asked[0][1][0] == link_overlay.BROWSER
    assert not desk.outside and not desk.shown
    desk.pick = link_overlay.BROWSER
    link_overlay.open_link(None, None, url)
    assert desk.outside == [url]
    desk.pick = link_overlay.HERE
    assert link_overlay.open_link(None, None, url) == "panel" and desk.shown == [url]


def test_without_the_engine_it_goes_to_the_real_browser(desk):
    from PyQt6.QtWidgets import QApplication
    desk.engine, desk.pick, desk.browser = False, True, False
    link_overlay.open_link(None, None, "https://example.com/")
    assert desk.outside == ["https://example.com/"] and not desk.shown
    assert QApplication.clipboard().text() == "https://example.com/" and "copied" in desk.told[0]


def test_open_from_picks_among_several(desk):
    link_overlay.open_from(None, None, [])
    assert "no web links" in desk.told[0]
    desk.pick = "https://new.example/"
    link_overlay.open_from(None, None, ["https://old.example/", "https://new.example/", "https://old.example/"])
    assert desk.asked[0][1] == ["https://old.example/", "https://new.example/"]
    assert "new.example" in desk.asked[1][0]


def test_paste_is_one_plain_line_and_never_enter(desk):
    from PyQt6.QtWidgets import QApplication
    put = []
    QApplication.clipboard().setText("abc#def\n")
    assert link_overlay.paste_line(None, put.append) and put == [b"abc#def"]
    QApplication.clipboard().setText("one\ntwo")
    assert not link_overlay.paste_line(None, put.append) and len(put) == 1


def test_the_panel(monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget

    url, calls = "https://example.com/x", []

    def build(host, standalone=False, initial_url=None):
        page = QWidget()
        page.field = QLineEdit()
        QVBoxLayout(page).addWidget(page.field)
        page.escape_plan, page.escape_do = lambda: None, calls.append
        page.arrive = page.field.setFocus
        page.stop, page.shutdown_engine = lambda: calls.append("stop"), lambda: calls.append("engine")
        calls.append((host.settings, initial_url))
        build.page = page
        return page
    monkeypatch.setattr(iga, "build", build)
    monkeypatch.setattr(link_overlay, "open_outside", lambda link: calls.append(link) or True)
    win = QWidget()
    win.resize(1280, 480)
    win.settings = {"iga_keep_site_data": True, "iga_history": True}
    win.show()

    def open_panel():
        calls.clear()
        panel = link_overlay.show(win, win, url)
        panel.activateWindow()
        QTest.qWait(30)
        return panel
    panel = open_panel()
    prefs, address = calls[0]
    assert address == url and not prefs["iga_keep_site_data"] and not prefs["iga_history"]
    assert win.settings["iga_keep_site_data"] is True                      # the person's own choice is untouched
    assert panel.width() <= 1240 and panel.height() <= 456
    assert "example.com" in panel.where.text() and panel.outside.hasFocus()
    panel.copy_link.click()
    assert QApplication.clipboard().text() == url
    QTest.keyClick(panel.outside, Qt.Key.Key_Down)
    assert build.page.field.hasFocus()
    QTest.keyClick(build.page.field, Qt.Key.Key_Escape)
    assert panel.outside.hasFocus() and panel.isVisible()
    QTest.keyClick(panel.outside, Qt.Key.Key_Escape)
    assert calls[-2:] == ["stop", "engine"]
    panel = open_panel()
    panel.outside.click()
    assert calls[1:] == [url, "stop", "engine"]
    win.close()
    QTest.qWait(10)
