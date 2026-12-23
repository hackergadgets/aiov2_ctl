"""The Security page and the terminal's typing entry point, offscreen, with a real shell for the never run rule."""
import os
import time
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QTabWidget

from ops_agent import sectools
from ops_gui import dialogs, sectools_panel, terminal

NMAP = {"nmap": ("nmap", "/usr/bin/nmap"), "ip": ("ip", "/usr/bin/ip")}


def settle(until, seconds=8):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.instance().processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def win(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(sectools, "installed_tools", lambda: dict(NMAP))
    monkeypatch.setattr(sectools_panel, "read_kit", lambda: ("", ""))
    w = SimpleNamespace(typed=[], opened=[], said=[], shown=[], on=True, theme="dark", names=["Terminal"])
    w.pages = {"Terminal": SimpleNamespace(type_text=lambda t: w.typed.append(t) or True, open_with=w.opened.append)}
    w.open_tab = lambda name: name in w.names
    w.say = lambda text, *_a: w.said.append(text)
    w.show_decoder_feature = w.shown.append
    w.flag = lambda key: w.on and key == "security_tools"
    return w


def choose(page, key):
    tree = page.tools
    tree.setCurrentItem(next(tree.topLevelItem(i) for i in range(tree.topLevelItemCount())
                             if tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) == key))


def preset_button(page, title):
    return next(b for p, b in page.presets if p.title == title)


def test_the_page_follows_its_switch(win):
    tabs = QTabWidget()
    win.on = False
    sectools_panel.sync(win, tabs)
    assert tabs.count() == 0 and not hasattr(win, "sectools_page")          # off: not even built
    win.on = True
    sectools_panel.sync(win, tabs)
    sectools_panel.sync(win, tabs)
    assert [tabs.tabText(i) for i in range(tabs.count())] == ["Security"]
    assert sectools.NOTICE in win.sectools_page.notice.text()
    win.on = False
    sectools_panel.sync(win, tabs)
    assert tabs.count() == 0
    win.sectools_page.deleteLater()


def test_a_missing_tool_offers_its_group_and_cannot_be_used(win):
    page = sectools_panel.build(win)
    choose(page, "nikto")
    assert page.help_b.isHidden() and not page.add_b.isHidden()
    assert not any(button.isEnabled() for _p, button in page.presets)
    page.add_b.click()
    assert win.shown == ["webtools"]
    choose(page, "aireplay-ng")
    assert page.presets == []
    page.deleteLater()


def test_a_preset_asks_for_its_field_then_types_one_line(win, monkeypatch):
    page = sectools_panel.build(win)
    choose(page, "nmap")
    answers = iter(["not a network", "192.168.4.9/24"])
    asked = []
    monkeypatch.setattr(dialogs, "prompt", lambda _p, text, *a, **k: asked.append(text) or next(answers))
    preset_button(page, "Who is on my network").click()
    assert win.typed == ["nmap -sn 192.168.4.0/24"] and win.opened == []
    assert "not a network" in asked[1]                                      # says why it asked again
    # Next time it is suggested, and backing out types nothing.
    seen = []
    monkeypatch.setattr(dialogs, "menu", lambda _p, options, *a, **k: seen.extend(options))
    preset_button(page, "Who is on my network").click()
    assert seen[0].value == "192.168.4.0/24" and len(win.typed) == 1
    assert not page.forget_b.isHidden()
    page.forget_b.click()
    assert page.forget_b.isHidden() and not os.path.exists(sectools_panel.recent_path())
    page.deleteLater()


def test_without_the_terminal_it_offers_to_add_it(win, monkeypatch):
    page = sectools_panel.build(win)
    win.names = []
    monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_k: True)
    choose(page, "ip")
    page.help_b.click()
    preset_button(page, "This kit's own addresses").click()
    assert win.shown == ["terminal", "terminal"] and win.typed == win.opened == []
    page.deleteLater()


def test_help_opens_in_a_terminal(win):
    page = sectools_panel.build(win)
    choose(page, "nmap")
    page.help_b.click()
    assert win.opened[0][-2:] == ["/usr/bin/nmap", "--help"] and win.typed == []
    page.deleteLater()


def test_the_real_window_has_the_page_and_the_dpad_reaches_it(offline_layout, monkeypatch, tmp_path):
    from ops_gui import app, data
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark", "guided_tour_seen": True})
    qt = QApplication.instance()
    w = app.build_window()
    try:
        w.resize(1280, 720)
        w.show()
        tools = w.pages["Tools"]
        assert tools.count() == 3                                           # off by default
        w.set_flag("security_tools", True)
        assert tools.tabText(3) == "Security"
        w.goto(w.names.index("Tools"))
        tools.setCurrentIndex(3)
        qt.processEvents()
        page = w.sectools_page
        page.installed = dict(NMAP)
        page.fill()
        choose(page, "nmap")
        qt.processEvents()
        widgets = w.nav_widgets()
        assert {page.search, page.tools, page.help_b, preset_button(page, "Who is on my network")} <= set(widgets)
        w.nav_to(page.tools)
        w.nav("right")
        assert qt.focusWidget() in [page.help_b] + [button for _p, button in page.presets]
        w.nav_to(page.tools)
        for _ in range(4):
            w.nav("up")
        assert qt.focusWidget() is not page.tools                           # the group heading does not trap it
        assert w.width() == 1280
        w.set_flag("security_tools", False)
        assert tools.count() == 3
    finally:
        offline_layout(w)


# ---- the terminal's side of the rule

@pytest.mark.parametrize("text", ["ls\n", "ls\r", "a\nb", "\x1b", "\x03", "a\tb", "\x04", "a\u2028b", "", None, b"ls"])
def test_text_that_could_press_a_key_is_not_typable(text):
    assert terminal.typable(text) is None


def test_plain_text_is_typed_as_it_is():
    assert terminal.typable("nmap -sn 'a b'") == b"nmap -sn 'a b'"


@pytest.fixture
def term(monkeypatch, tmp_path):
    pytest.importorskip("pyte")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".hushlogin").touch()                       # no daily welcome message from the computer running this
    monkeypatch.setenv("SHELL", "/bin/bash")
    page = terminal.build(SimpleNamespace(theme="dark"))
    page.resize(900, 400)
    page.show()
    yield page
    page.stop()
    page.deleteLater()


def current(page):
    return page.currentWidget().screen


def shown(page):
    return "\n".join(current(page).screen.display)


def press_enter(screen, repeat=False):
    none = Qt.KeyboardModifier.NoModifier
    screen.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, none, "\r", repeat))


def test_a_typed_line_waits_for_the_person(term, tmp_path):
    ran = tmp_path / "ran"
    assert not term.type_text(f"touch {ran}\n") and term.count() == 1
    sent = []
    line = f"touch {ran.name}"
    assert term.type_text(line) and term.count() == 2                       # a new terminal, not the busy one
    screen = current(term)
    write = screen.write_pty
    screen.write_pty = lambda data: (sent.append(data), write(data))
    press_enter(screen)                                                     # still opening: goes nowhere
    assert settle(lambda: line in shown(term)), shown(term)
    press_enter(screen)                                                     # too soon to have read it
    press_enter(screen, repeat=True)                                        # and the button's Enter still held
    assert sent == [line.encode()]
    settle(lambda: False, terminal.ENTER_GUARD_MS / 1000 + 0.3)
    press_enter(screen, repeat=True)
    assert sent == [line.encode()] and not ran.exists()
    press_enter(screen)                                                     # the person's own press
    assert settle(ran.exists)


def test_help_shows_and_leaves_a_shell(term, tmp_path):
    tool = sectools.BY_KEY["ip"]._replace(help=("--version",))
    term.open_with(sectools.help_argv(tool, ("bash", "/bin/bash"), "/bin/bash"))
    assert settle(lambda: "GNU bash" in shown(term)), shown(term)
    settle(lambda: False, 1)
    current(term).write_pty(b"q\x15touch still-here\r")
    assert settle((tmp_path / "still-here").exists), shown(term)
