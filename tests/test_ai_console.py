"""Offscreen console checks, including a real PTY round trip without an AI account."""
from collections import defaultdict
from types import SimpleNamespace
import time

import pytest

from ops_gui import ai_console, terminal


def test_available_assistants(monkeypatch):
    paths = {"claude": "/opt/bin/claude", "codex": "/usr/bin/codex"}
    monkeypatch.setattr(ai_console.assistants, "path", paths.get)
    assert ai_console.available_assistants() == paths
    assert ai_console.available_assistants(lambda name: paths.get(name) if name == "codex" else None) == {
        "codex": paths["codex"]}
    assert ai_console.available_assistants(lambda name: None) == {}


@pytest.fixture(params=[(None, False), ("orbiter", False), (None, True), ("orbiter", True)])
def skinned_app(request):
    from PyQt6.QtWidgets import QApplication
    from ops_gui import style

    app = QApplication.instance() or QApplication([])
    previous = style.SPECTRAL, style.DEPTH_CONTROLS, style.theme()
    try:
        skin, depth = request.param
        style.set_depth_controls(depth)
        style.switch(app, skin, save=False)
        yield app
    finally:
        style.set_depth_controls(previous[1])
        style.switch(app, previous[0], mode=previous[2], save=False)


def fake_backend():
    """pyte, or enough of it for the page to run where pyte is not installed."""
    backend = terminal._load_backends()
    if backend is not None:
        return backend

    class HistoryScreen:
        def __init__(self, cols, rows, **kwargs):
            self.columns, self.lines = cols, rows
            blank = SimpleNamespace(data=" ", fg="default", bg="default", bold=False, reverse=False)
            self.buffer = defaultdict(lambda: defaultdict(lambda: blank))
            self.cursor = SimpleNamespace(hidden=True, x=0, y=0)

        def resize(self, rows, cols):
            self.columns, self.lines = cols, rows

    return SimpleNamespace(HistoryScreen=HistoryScreen, ByteStream=lambda screen: SimpleNamespace(feed=lambda data: None))


def wait_for(predicate):
    from PyQt6.QtTest import QTest

    deadline = time.monotonic() + 8
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(20)
    assert predicate()


@pytest.fixture
def console(skinned_app, monkeypatch):
    """A console page whose assistants, settings and questions are all pretend."""
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QLabel
    from ops_gui import ace_controls, data, dialogs

    backend = fake_backend()
    monkeypatch.setattr(terminal, "_load_backends", lambda: backend)
    it = SimpleNamespace(states={"claude": "missing", "codex": "missing"}, settings={}, asked=[], answer=True)
    monkeypatch.setattr(ai_console.assistants, "state", lambda name: it.states[name])
    monkeypatch.setattr(ai_console.assistants, "path", lambda name: "/bin/" + name)
    monkeypatch.setattr(data, "load_settings", lambda: dict(it.settings))
    monkeypatch.setattr(data, "save_settings", lambda new: it.settings.update(new) or True)

    def confirm(parent, text, title=None, **kwargs):
        it.asked.append((title, text))
        return it.answer
    monkeypatch.setattr(dialogs, "confirm", confirm)
    it.page = ai_console.build(SimpleNamespace(theme="dark", settings=it.settings))
    it.page.resize(1280, 480)
    it.labels = lambda: [label.text() for label in it.page.findChildren(QLabel)]
    it.says = lambda words: any(words in text for text in it.labels())
    it.button = lambda text: next((b for b in it.page.findChildren(ace_controls.DepthButton) if b.text() == text), None)
    it.usable = lambda text: it.button(text) is not None and it.button(text).isEnabled()

    def recheck():
        it.page.hide()
        it.page.show()
    it.recheck = recheck
    monkeypatch.setattr(ai_console, "RECHECK_SECONDS", -1)
    it.page.show()
    yield it
    it.page.stop()
    it.page.close()
    it.page.deleteLater()
    QTest.qWait(10)


def test_install_shows_its_plan_and_asks_first(console, monkeypatch):
    ran = []

    def install(name, progress):
        ran.append(name)
        progress("Half way")
        console.states[name] = "signed-out"
    monkeypatch.setattr(ai_console.assistants, "install", install)
    wait_for(lambda: console.usable("Install Claude Code"))
    assert console.usable("Install ChatGPT / Codex")
    console.answer = False
    console.button("Install Claude Code").click()
    assert not ran and "https://claude.ai/install.sh" in console.asked[-1][1]
    console.answer = True
    console.button("Install Claude Code").click()
    wait_for(lambda: console.usable("Sign in to Claude Code"))
    assert ran == ["claude"] and console.says("Claude Code is installed")
    assert len(console.asked) == 3                     # the big download is asked about by itself


def test_a_failed_install_says_why_and_can_be_tried_again(console, monkeypatch):
    def install(name, progress):
        raise RuntimeError("No room left.")
    monkeypatch.setattr(ai_console.assistants, "install", install)
    wait_for(lambda: console.usable("Install ChatGPT / Codex"))
    console.button("Install ChatGPT / Codex").click()
    wait_for(lambda: console.says("No room left."))
    wait_for(lambda: console.usable("Install ChatGPT / Codex"))


def test_sign_in_runs_here_then_offers_the_controls_once(console, monkeypatch, tmp_path):
    pytest.importorskip("pty")
    connected = []
    done = tmp_path / "done"
    monkeypatch.setattr(ai_console.assistants, "sign_in_command",
                        lambda name, with_code=False: ["/bin/sh", "-c", f"echo signed; touch {done}"])
    monkeypatch.setattr(ai_console.assistants, "state",
                        lambda name: "ready" if name == "claude" and done.exists() else "signed-out")
    monkeypatch.setattr(ai_console.assistants, "connect", connected.append)
    console.recheck()
    wait_for(lambda: console.usable("Sign in to Claude Code"))
    console.button("Sign in to Claude Code").click()
    wait_for(lambda: connected == ["claude"])
    assert [title for title, _ in console.asked] == ["Connect the uConsole's controls?"]
    assert "claude mcp remove aio" in console.asked[0][1]
    assert console.settings[ai_console.OFFERED] == ["claude"]
    wait_for(lambda: console.usable("Start Claude Code"))
    console.button("Start Claude Code").click()        # not a sign-in, so nothing more is asked
    console.button("Stop").click()
    wait_for(lambda: console.usable("Start Claude Code"))
    assert len(console.asked) == 1


def test_a_sign_in_that_did_not_finish_is_not_offered_anything(console, monkeypatch):
    pytest.importorskip("pty")
    console.states.update(codex="signed-out")
    calls = []
    monkeypatch.setattr(ai_console.assistants, "sign_in_command",
                        lambda name, with_code=False: calls.append((name, with_code)) or ["/bin/true"])
    console.recheck()
    wait_for(lambda: console.usable("Use a code"))
    console.button("Use a code").click()
    wait_for(lambda: console.says("is not signed in yet"))
    assert calls == [("codex", True)] and console.asked == []


def test_should_offer():
    assert ai_console.should_offer("claude", "ready", None)
    assert not ai_console.should_offer("claude", "ready", ["claude"])
    assert not ai_console.should_offer("claude", "signed-out", [])


@pytest.mark.parametrize("kind", ["console", "terminal"])
def test_links_open_by_tap_and_key_even_when_wrapped(skinned_app, monkeypatch, kind):
    pytest.importorskip("pty")
    pytest.importorskip("pyte")
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QWidget
    from ops_gui import link_overlay

    url = "https://example.com/authorize?" + "&".join(f"part{i}=0123456789" for i in range(24))
    script = f"stty -echo; echo '{url}'; echo; read line; echo got:$line; sleep 20"
    opened = []
    monkeypatch.setattr(link_overlay, "open_link", lambda win, parent, link: opened.append(link))
    win = SimpleNamespace(theme="dark", settings={})
    if kind == "console":
        monkeypatch.setattr(ai_console.assistants, "state", lambda name: "signed-out")
        monkeypatch.setattr(ai_console.assistants, "sign_in_command", lambda *a, **k: ["/bin/sh", "-c", script])
        page = ai_console.build(win)
    else:
        monkeypatch.setattr(terminal, "shell_command", lambda: ["/bin/sh", "sh", "-c", script])
        page = terminal.build(win)
    page.resize(640, 480)
    page.show()
    try:
        if kind == "console":
            from ops_gui import ace_controls
            find = lambda: next((b for b in page.findChildren(ace_controls.DepthButton)  # noqa: E731
                                 if b.text() == "Sign in to Claude Code" and b.isEnabled()), None)
            wait_for(find)
            find().click()
        view = next(w for w in page.findChildren(QWidget) if w.property("typing_zone"))
        text = lambda: "\n".join(link.url for link in (view.links() if kind == "console" else  # noqa: E731
                                                       terminal.screen_links(view.screen)))
        wait_for(lambda: text() == url)
        page.grab()
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(12, view.fontMetrics().height() + 4))
        QTest.keyClick(view, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        assert opened == [url, url]
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(12, view.height() - 6))
        assert len(opened) == 2
        put = []
        monkeypatch.setattr(link_overlay.terminal, "typable", lambda text: put.append(text) or b"code#1")
        QApplication.clipboard().setText(" code#1\n")
        QTest.keyClick(view, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        assert put == ["code#1"]
    finally:
        page.stop()
        page.close()
        page.deleteLater()
        QTest.qWait(10)


def test_missing_terminal_backend(skinned_app, monkeypatch):
    from PyQt6.QtWidgets import QLabel

    monkeypatch.setattr(terminal, "_load_backends", lambda: None)
    page = ai_console.build(SimpleNamespace(theme="dark"))
    assert "pyte" in page.findChild(QLabel).text()
    page.stop()
    page.close()


def test_launch_switch_and_stop(skinned_app, monkeypatch, tmp_path):
    pytest.importorskip("pty")
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QLabel, QWidget
    from ops_gui import ace_controls

    paths = {}
    for name in ai_console.ASSISTANTS:
        script = tmp_path / name
        script.write_text(f'#!/bin/sh\ntest -t 0 && test -t 1 || exit 1\necho "{name} ready"\nread line\necho "{name} got $line"\n')
        script.chmod(0o755)
        paths[name] = str(script)
    monkeypatch.setattr(ai_console.assistants, "path", paths.get)
    monkeypatch.setattr(ai_console.assistants, "state", lambda name: "ready")

    received = bytearray()
    backend = fake_backend()
    original_stream = backend.ByteStream

    class RecordingStream:
        def __init__(self, screen):
            self.stream = original_stream(screen)

        def feed(self, data):
            received.extend(data)
            if self.stream is not None:
                self.stream.feed(data)

    monkeypatch.setattr(terminal, "_load_backends", lambda: SimpleNamespace(
        HistoryScreen=backend.HistoryScreen, ByteStream=RecordingStream))

    page = ai_console.build(SimpleNamespace(theme="dark"))
    page.resize(1280, 480)
    page.show()
    skinned_app.processEvents()
    named = lambda: {button.text(): button for button in page.findChildren(ace_controls.DepthButton)}  # noqa: E731
    wait_for(lambda: "Start Claude Code" in named() and named()["Start Claude Code"].isEnabled())
    buttons = named()
    said = lambda words: any(words in label.text() for label in page.findChildren(QLabel))  # noqa: E731
    screen = next(widget for widget in page.findChildren(QWidget) if widget.property("typing_zone"))
    try:
        assert page.width() == 1280 and page.height() == 480
        assert screen.height() > 300
        assert set(buttons) == {"Start Claude Code", "Start ChatGPT / Codex", "Connect controls", "Links", "Paste",
                                "Stop"}
        assert not buttons["Stop"].isEnabled()
        assert not received
        buttons["Start Claude Code"].click()
        wait_for(lambda: b"claude ready" in received)
        assert not buttons["Start ChatGPT / Codex"].isEnabled()
        page.hide()
        QTest.keyClicks(screen, "hello")
        QTest.keyClick(screen, Qt.Key.Key_Return)
        wait_for(lambda: b"claude got hello" in received)
        wait_for(lambda: said("Session ended"))
        page.show()
        buttons["Start ChatGPT / Codex"].click()
        wait_for(lambda: b"codex ready" in received)
        buttons["Stop"].click()
        assert buttons["Start Claude Code"].isEnabled()
        assert not buttons["Stop"].isEnabled()
        assert said("Session stopped.")
        page.recolour()
        page.grab()
    finally:
        page.stop()
        page.close()
        page.deleteLater()
        QTest.qWait(10)


def test_a_page_that_is_thrown_away_ends_without_a_fault(skinned_app, monkeypatch):
    import gc
    import traceback
    import weakref

    from PyQt6.QtTest import QTest
    faults, pages = [], []
    backend = fake_backend()
    monkeypatch.setattr(terminal, "_load_backends", lambda: backend)

    def fault(*what):
        """Only this page's own: a late answer to some window of an earlier test may fail here too."""
        said = "".join(traceback.format_exception(*what))
        if "ai_console" in said:
            faults.append(said)

    monkeypatch.setattr("sys.excepthook", fault)
    for _ in range(20):
        page = ai_console.build(SimpleNamespace(theme="dark", settings={}))
        # Watched with a weak reference, not a function connected to destroyed. One that only the page holds is collected
        # with it: by the order that happens in, Qt then calls it, calls nothing, or calls what is left of it and crashes.
        pages.append(weakref.ref(page))
        del page
        gc.collect()
    QTest.qWait(10)
    gc.collect()
    assert not faults
    assert not any(page() for page in pages)
