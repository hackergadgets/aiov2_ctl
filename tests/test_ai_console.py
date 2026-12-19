"""Offscreen console checks, including a real PTY round trip without an AI account."""
from collections import defaultdict
from types import SimpleNamespace
import time

import pytest

from ops_gui import ai_console, terminal


def test_available_assistants(monkeypatch):
    paths = {"claude": "/opt/bin/claude", "codex": "/usr/bin/codex"}
    monkeypatch.setattr(ai_console.shutil, "which", paths.get)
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


def test_missing_cli_hints(skinned_app, monkeypatch):
    from PyQt6.QtWidgets import QLabel

    monkeypatch.setattr(ai_console.shutil, "which", lambda name: None)
    page = ai_console.build(SimpleNamespace(theme="dark"))
    page.resize(1280, 480)
    page.show()
    skinned_app.processEvents()
    try:
        text = page.findChild(QLabel).text()
        assert "@anthropic-ai/claude-code" in text
        assert "@openai/codex" in text
        assert page.size().width() == 1280 and page.size().height() == 480
    finally:
        page.stop()
        page.close()


def test_missing_terminal_backend(skinned_app, monkeypatch):
    from PyQt6.QtWidgets import QLabel

    monkeypatch.setattr(ai_console.shutil, "which", lambda name: "/bin/" + name)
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
    monkeypatch.setattr(ai_console.shutil, "which", paths.get)

    received = bytearray()
    backend = terminal._load_backends()
    if backend is None:
        # CI need not install pyte. Keep the real PTY, notifier and key path under test.
        class HistoryScreen:
            def __init__(self, cols, rows, **kwargs):
                self.columns, self.lines = cols, rows
                blank = SimpleNamespace(data=" ", fg="default", bg="default", bold=False, reverse=False)
                self.buffer = defaultdict(lambda: defaultdict(lambda: blank))
                self.cursor = SimpleNamespace(hidden=True, x=0, y=0)

            def resize(self, rows, cols):
                self.columns, self.lines = cols, rows

        backend = SimpleNamespace(HistoryScreen=HistoryScreen, ByteStream=lambda screen: None)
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

    def wait_for(predicate):
        deadline = time.monotonic() + 4
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(20)
        assert predicate()

    page = ai_console.build(SimpleNamespace(theme="dark"))
    page.resize(1280, 480)
    page.show()
    skinned_app.processEvents()
    buttons = {button.text(): button for button in page.findChildren(ace_controls.DepthButton)}
    status = page.findChild(QLabel)
    screen = next(widget for widget in page.findChildren(QWidget) if widget.property("typing_zone"))
    try:
        assert page.width() == 1280 and page.height() == 480
        assert screen.height() > 300
        assert set(buttons) == {"Claude Code", "ChatGPT / Codex", "Stop"}
        assert not buttons["Stop"].isEnabled()
        assert not received
        buttons["Claude Code"].click()
        wait_for(lambda: b"claude ready" in received)
        assert not buttons["ChatGPT / Codex"].isEnabled()
        page.hide()
        QTest.keyClicks(screen, "hello")
        QTest.keyClick(screen, Qt.Key.Key_Return)
        wait_for(lambda: b"claude got hello" in received)
        wait_for(lambda: "Session ended" in status.text())
        page.show()
        buttons["ChatGPT / Codex"].click()
        wait_for(lambda: b"codex ready" in received)
        buttons["Stop"].click()
        assert buttons["Claude Code"].isEnabled()
        assert not buttons["Stop"].isEnabled()
        assert status.text() == "Session stopped."
        page.recolour()
        page.grab()
    finally:
        page.stop()
        page.close()
        page.deleteLater()
        QTest.qWait(10)
