"""IGA input with real Qt focus and joystick packets, without a physical pad or WebEngine."""
import os
from unittest.mock import Mock

import pytest

from ops_gui import controls, iga, iga_window

widgets = pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtTest import QTest


@pytest.fixture
def browser():
    app = widgets.QApplication.instance() or widgets.QApplication([])
    window = widgets.QWidget()
    layout = widgets.QVBoxLayout(window)
    page = widgets.QWidget()
    layout.addWidget(page)
    field = widgets.QLineEdit()
    widgets.QVBoxLayout(page).addWidget(field)
    window.show()
    window.activateWindow()
    field.setFocus()
    app.processEvents()
    try:
        yield window, page, field
    finally:
        window.close()
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_web_focus_proxy_gets_link_keys_and_scroll_only_while_active(browser):
    window, page, field = browser
    events = []

    class Proxy(widgets.QWidget):
        def event(self, event):
            if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                events.append((event.type(), event.key(), event.modifiers()))
                return True
            return super().event(event)

    view = widgets.QWidget(page)
    view.setProperty("typing_zone", True)
    proxy = Proxy(view)
    view.show()
    proxy.setFocus()
    for action, key, mods in [
        ("right", Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier),
        ("left", Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier),
        ("down", Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier),
        ("up", Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier),
        ("a", Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
    ]:
        assert iga.pad_action(page, action, None, None)
        assert events == [(kind, key, mods) for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease)]
        events.clear()
    field.setText("abc")
    field.setFocus()
    assert iga.pad_action(page, "left", None, None)
    assert field.cursorPosition() == 2
    outside = widgets.QLineEdit(window)
    outside.show()
    outside.setFocus()
    assert not iga.pad_action(page, "a", None, None)
    window.hide()
    assert not iga.pad_action(page, "a", None, None)


def test_down_enters_the_page_from_the_tab_strip(browser):
    window, page, field = browser
    bar = widgets.QTabBar(page)
    bar.addTab("Example")
    bar.show()
    bar.setFocus()
    page.arrive = field.setFocus
    assert iga.pad_action(page, "down", None, None)
    assert field.hasFocus()


def test_standalone_joystick_reads_split_packets_and_stops_on_disconnect(browser, monkeypatch):
    window, page, field = browser
    actions = []
    window.back = lambda: actions.append("back")
    window.toggle_fullscreen = lambda: actions.append("fullscreen")
    page.key_act = actions.append
    field.returnPressed.connect(lambda: actions.append("open"))
    # Another Qt callback can reopen the descriptor number before qWait returns.
    # Observe the real close in the window module without patching global os.
    window_os = Mock(wraps=os)
    monkeypatch.setattr(iga_window, "os", window_os)
    reader, writer = os.pipe()
    monkeypatch.setattr(controls, "open_device", lambda: reader)
    iga_window.connect_gamepad(window, page)
    packet = controls.JS_EVENT.pack
    data = b"".join(packet(0, value, controls.JS_BUTTON, button)
                    for button in (1, 2, 0, 3) for value in (1, 0))
    try:
        os.write(writer, data[:3])
        QTest.qWait(10)
        assert not actions
        os.write(writer, data[3:] + packet(0, 32000, controls.JS_AXIS, 0))
        QTest.qWait(10)
        assert actions == ["open", "back", "reload", "fullscreen"]
        assert window.findChild(QTimer).isActive()
    finally:
        os.close(writer)
    QTest.qWait(10)
    assert not window.findChild(QTimer).isActive()
    window_os.close.assert_called_once_with(reader)


def test_disabled_browser_never_starts_engine_or_gamepad(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(iga, "wanted", lambda: False)
    monkeypatch.setattr(iga, "prepare_app", lambda: pytest.fail("engine preparation"))
    monkeypatch.setattr(controls, "open_device", lambda: pytest.fail("gamepad access"))
    assert iga_window.main([]) == 1
    assert iga_window.main(["https://example.org"]) == 1
    assert iga_window.main(["file:///tmp/demo"]) == 2


def test_modal_dialog_keeps_gamepad_input(browser):
    window, page, field = browser
    dialog = widgets.QDialog(window)
    dialog.setModal(True)
    dialog.show()
    widgets.QApplication.processEvents()
    try:
        assert not iga.pad_action(page, "a", None, None)
    finally:
        dialog.close()
