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


@pytest.mark.parametrize("busy", [False, True])
def test_launcher_distinguishes_profile_write_failure_from_busy_window(tmp_path, monkeypatch, busy):
    from PyQt6.QtCore import QLockFile

    # Exercise a real Qt lock without running the browser or connecting to a desktop session.
    folder = tmp_path / "iga"
    if busy:
        folder.mkdir()
        owner = QLockFile(str(folder / "standalone.lock"))
        assert owner.tryLock(0)
    else:
        folder.write_text("not a directory")
    app = Mock()
    messages = Mock()
    signal = Mock(return_value=False)
    monkeypatch.setattr(widgets, "QApplication", app)
    monkeypatch.setattr(widgets, "QMessageBox", messages)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(iga, "wanted", lambda: True)
    monkeypatch.setattr(iga, "prepare_app", lambda: None)
    monkeypatch.setattr(iga, "user_folder", lambda: str(folder))
    monkeypatch.setattr(iga_window.single_instance, "signal_existing", signal)
    monkeypatch.setattr(iga_window.single_instance, "start_server", lambda name: pytest.fail("server started"))
    assert iga_window.main([]) == 1
    if busy:
        assert signal.call_count == 2
        assert "starting" in messages.information.call_args.args[2]
        messages.warning.assert_not_called()
        owner.unlock()
    else:
        assert signal.call_count == 1
        assert "writable" in messages.warning.call_args.args[2]
        messages.information.assert_not_called()


@pytest.mark.parametrize("standalone", [False, True])
def test_engine_failure_names_the_right_window_to_restart(browser, monkeypatch, standalone):
    window, _, _ = browser
    monkeypatch.setattr(iga.browser, "load_engine", Mock(side_effect=ImportError("missing engine")))
    page = iga.build(window, standalone=standalone)
    window.layout().addWidget(page)
    page.show()
    widgets.QApplication.processEvents()
    text = page.findChild(widgets.QLabel).text()
    assert "missing engine" in text
    assert iga.FIX_COMMAND in text
    if standalone:
        assert "reopen IGA" in text
        assert "ops app" not in text.lower()
        assert "open the link again" in text
    else:
        assert "restart the ops app" in text


def test_selected_iga_never_hands_links_to_another_browser_on_failure(monkeypatch):
    from PyQt6.QtCore import QProcess, QUrl
    from PyQt6.QtGui import QDesktopServices
    from ops_gui import data

    external = Mock(return_value=True)
    launch = Mock(return_value=(False, 0))
    forward = Mock(return_value=False)
    monkeypatch.setattr(iga_window.single_instance, "signal_existing", forward)
    monkeypatch.setattr(QDesktopServices, "openUrl", external)
    monkeypatch.setattr(QProcess, "startDetached", launch)
    monkeypatch.setattr(iga, "wanted", lambda: True)
    monkeypatch.setattr(data, "load_settings", lambda: {"iga_open_links": True})

    url = QUrl("https://example.invalid/test%20page?q=a%20b")
    assert not iga.open_link(url)
    external.assert_not_called()
    assert launch.call_args.args[1][-1] == "https://example.invalid/test%20page?q=a%20b"
    launch.return_value = (True, 123)
    assert iga.open_link(url)
    assert not iga.open_link(QUrl("https://user@example.invalid/"))
    assert launch.call_count == 2
    # A running IGA already owns its profile. Reuse it without starting
    # a new Python interpreter and Qt application per link.
    forward.reset_mock()
    forward.return_value = True
    for _ in range(3):
        assert iga.open_link(url)
    assert launch.call_count == 2
    assert forward.call_count == 3
    assert forward.call_args.args == (iga_window.single_instance.server_name() + "_iga",)
    assert forward.call_args.kwargs["message"] == b"url https://example.invalid/test%20page?q=a%20b\n"
    assert forward.call_args.kwargs["require_write"]
    assert 0 < forward.call_args.kwargs["timeout_ms"] <= 50
    assert not iga.open_link(QUrl("file:///tmp/private"))
    assert forward.call_count == 3
    external.assert_not_called()

    monkeypatch.setattr(data, "load_settings", lambda: {})
    assert iga.open_link(url)
    external.assert_called_once_with(url)
    assert forward.call_count == 3


def test_open_standalone_respects_revoked_history_and_search(tmp_path, monkeypatch):
    from ops_gui import data

    # Simulate the browser's preference reads without loading WebEngine or opening a socket.
    app = Mock()
    app.palette.return_value.base.return_value.color.return_value.lightness.return_value = 128
    monkeypatch.setattr(widgets, "QApplication", Mock(return_value=app))
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(iga, "wanted", lambda: True)
    monkeypatch.setattr(iga, "prepare_app", lambda: None)
    monkeypatch.setattr(iga, "user_folder", lambda: str(tmp_path))
    monkeypatch.setattr(iga_window.single_instance, "signal_existing", lambda *a, **k: False)
    monkeypatch.setattr(iga_window.single_instance, "start_server", lambda *a: Mock())
    monkeypatch.setattr(iga_window, "serve_addresses", lambda *a: None)
    monkeypatch.setattr(iga_window, "connect_gamepad", lambda *a: None)
    monkeypatch.setattr(widgets.QWidget, "show", lambda *_: None)
    saved = {"iga_history": True, "iga_search": "duckduckgo"}
    monkeypatch.setattr(data, "load_settings", lambda: dict(saved))

    def simulate(window, standalone, initial_url):
        assert standalone and initial_url is None
        assert iga.settings_from(window.settings)["iga_history"]
        saved.update(iga_history=False, iga_search="none", iga_clear_on_close=True)
        current = iga.settings_from(window.settings)
        assert not current["iga_history"]
        assert current["iga_clear_on_close"]
        search = iga.search_template(current["iga_search"], current["iga_search_custom"])
        assert iga.to_url("private question", search)[0] == "refuse"
        return widgets.QWidget(window)

    monkeypatch.setattr(iga, "build", simulate)
    app.exec.return_value = 0
    assert iga_window.main([]) == 0


@pytest.mark.parametrize("buffered", [False, True])
def test_existing_browser_handoff_bounds_the_local_wait(monkeypatch, buffered):
    network = pytest.importorskip("PyQt6.QtNetwork")
    socket = Mock()
    socket.waitForConnected.return_value = True
    socket.bytesToWrite.return_value = int(buffered)
    monkeypatch.setattr(network, "QLocalSocket", lambda: socket)
    monkeypatch.setattr(iga_window.single_instance, "ours", lambda _conn: True)     # a stand-in has no user behind it
    name, message = iga_window.launcher_request("https://example.invalid/")
    assert iga_window.single_instance.signal_existing(name, timeout_ms=25, message=message)
    socket.waitForConnected.assert_called_once_with(25)
    socket.write.assert_called_once_with(b"url https://example.invalid/\n")
    if buffered:
        socket.waitForBytesWritten.assert_called_once_with(25)
    else:
        socket.waitForBytesWritten.assert_not_called()
    socket.disconnectFromServer.assert_called_once()


@pytest.mark.parametrize("partial", [True, False])
def test_direct_link_retries_if_browser_write_is_incomplete(monkeypatch, partial):
    network = pytest.importorskip("PyQt6.QtNetwork")
    socket = Mock()
    monkeypatch.setattr(network, "QLocalSocket", lambda: socket)
    monkeypatch.setattr(iga_window.single_instance, "ours", lambda _conn: True)     # a stand-in has no user behind it
    name, message = iga_window.launcher_request("https://example.invalid/")
    socket.write.return_value = len(message) - int(partial)
    socket.bytesToWrite.return_value = 1
    assert not iga_window.single_instance.signal_existing(name, 25, message, require_write=True)
    socket.abort.assert_called_once()
