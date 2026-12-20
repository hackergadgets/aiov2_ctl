"""Global controls reuse the current playback owners and keep the drawer on screen."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtWidgets import QApplication, QWidget
from ops_gui import app, style
from ops_gui.nowplaying import NowPlayingDrawer


def test_radio_lifecycle_keeps_audio_between_tabs():
    import ast
    from pathlib import Path
    tree = ast.parse(Path(app.__file__).read_text())
    method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "radio_sync")
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), app.__file__, "exec"), namespace)
    sync = namespace["radio_sync"]
    win = SimpleNamespace(names=["Radio", "Home", "SDR"], current_name=lambda: "Radio",
                          radio_on=Mock(), radio_off=Mock())
    sync(win)
    win.current_name = lambda: "Home"
    sync(win)
    win.current_name = lambda: "SDR"
    sync(win)
    win.radio_on.assert_called_once()
    win.radio_off.assert_not_called()
    win.names.remove("Radio")
    sync(win)
    win.radio_off.assert_called_once()


@pytest.mark.parametrize("depth", [False, True])
def test_drawer_state_controls_and_auto_pip(depth):
    old = style.DEPTH_CONTROLS
    style.set_depth_controls(depth)
    win = QWidget()
    win.theme = "dark"
    win.settings = {"reduce_motion": True}
    win.resize(1280, 480)
    drawer = NowPlayingDrawer(win)
    win.show()
    try:
        state = {"kind": "radio", "playing": True, "station": "Test FM", "frequency": 98.7}
        radio = SimpleNamespace(now_playing_state=lambda: state, toggle=Mock(),
                                stop_playback=Mock(), play_next=Mock())
        drawer.sync(None, radio, "Home")
        assert drawer.title.text() == "Test FM"
        assert "98.70 MHz" in drawer.detail.text()
        drawer.tab.click()
        assert drawer.x() == 0 and drawer.geometry().bottom() < 480
        for action in ("toggle", "stop_playback", "play_next"):
            drawer.buttons[action].click()
            getattr(radio, action).assert_called_once()
        video = {"kind": "video", "path": "/film.mp4", "playing": True}
        page = SimpleNamespace(now_playing_state=lambda: video, pip_active=Mock(return_value=False),
                               pip_start=Mock(), pip_stop=Mock(), pip_reposition=Mock())
        drawer.sync(page, radio, "Media")
        page.pip_start.assert_not_called()
        drawer.sync(page, radio, "Home")
        page.pip_start.assert_called_once()
        drawer.sync(page, radio, "Home")
        page.pip_start.assert_called_once()
        page.pip_active.return_value = True
        drawer.sync(page, radio, "Media")
        page.pip_stop.assert_called_once()
        QApplication.processEvents()
        assert not drawer.grab().isNull()
        drawer.tab.click()
        assert drawer.x() == -drawer.WIDTH
    finally:
        win.close()
        style.set_depth_controls(old)


def test_real_radio_panel_transport_keeps_same_receiver(monkeypatch, tmp_path):
    from ops_agent import fmradio
    from ops_gui import radio_tuner
    from tests.test_fmradio import FakeSDR

    receiver = FakeSDR()
    receiver.audio_enabled = False
    receiver.start_audio = Mock(side_effect=lambda _: setattr(receiver, "audio_enabled", True))
    receiver.stop_audio = Mock(side_effect=lambda: setattr(receiver, "audio_enabled", False))
    store = fmradio.FavouritesStore(path=str(tmp_path / "presets.json"), defaults=[])
    monkeypatch.setattr(fmradio, "FavouritesStore", lambda: store)
    win = SimpleNamespace(sdr=receiver, theme="dark", current_name=lambda: "Radio")
    panel, activate, deactivate = radio_tuner.build_panel(win)
    try:
        activate()
        assert panel.now_playing_state()["playing"]
        win.current_name = lambda: "Home"
        panel.tick()
        assert panel.now_playing_state()["station"] == "BBC R1"
        panel.toggle()
        panel.tick()
        assert not panel.now_playing_state()["playing"]
        receiver.start_audio.assert_called_once()
        panel.toggle()
        assert panel.now_playing_state()["playing"]
        receiver._candidates = [{"freq_mhz": 99.0, "db": 30}]
        panel.play_next()
        assert panel.now_playing_state()["frequency"] == 99.0
        panel.stop_playback()
        assert panel.now_playing_state()["status"] == "Stopped"
        panel.tick()
        assert not receiver.audio_enabled
    finally:
        deactivate()
        panel.close()


def test_drawer_reads_album_art_and_latest_playing_source():
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QImage

    image = QImage(16, 16, QImage.Format.Format_RGB32)
    image.fill(0xff427890)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    track = {"kind": "audio", "path": "/song.mp3", "playing": False,
             "tags": {"title": "Song", "artist": "Band", "art": bytes(buffer.data())}}
    radio = {"kind": "radio", "frequency": 98.7, "playing": True}
    win = QWidget()
    drawer = NowPlayingDrawer(win)
    win.show()
    try:
        media_page = SimpleNamespace(now_playing_state=lambda: track)
        radio_page = SimpleNamespace(now_playing_state=lambda: radio)
        drawer.sync(media_page, radio_page, "Home")
        assert drawer.source == "Radio"
        track["playing"] = True
        drawer.sync(media_page, radio_page, "Home")
        assert drawer.source == "Media"
        assert drawer.title.text() == "Song - Band"
        assert not drawer.art.pixmap().isNull()
        drawer.switch_source()
        drawer.sync(media_page, radio_page, "Home")
        assert drawer.source == "Radio"
        assert drawer.art.isHidden()
    finally:
        win.close()


@pytest.mark.parametrize("theme,motion", [("light", False), ("dark", True)])
def test_edge_extends_on_hover_and_opens_on_activation(theme, motion):
    from PyQt6.QtCore import Qt, QPoint
    from PyQt6.QtTest import QSignalSpy, QTest

    def settled(animation):
        if animation.state() == animation.State.Running:
            assert motion and QSignalSpy(animation.finished).wait(2000)

    win = QWidget()
    win.resize(1280, 720)
    win.theme = theme
    win.settings = {"reduce_motion": not motion}
    drawer = NowPlayingDrawer(win)
    win.show()
    try:
        edge = drawer.tab
        QTest.mouseMove(win, QPoint(550, 400))
        QApplication.processEvents()
        assert not drawer.expanded and not edge.isChecked()
        centre = edge.mapTo(win, edge.rect().center())
        assert win.childAt(centre) is edge
        assert win.childAt(centre + QPoint(drawer.TAB, 0)) is not edge
        QTest.mouseMove(edge, edge.rect().center())
        settled(edge.slide)
        assert edge.width() - 2 == drawer.PEEK and not drawer.panel.isVisible()
        assert win.childAt(centre + QPoint(drawer.TAB, 0)) is edge
        QTest.mouseMove(win, QPoint(550, 400))
        settled(edge.slide)
        assert edge.width() - 2 == drawer.TAB
        QTest.mouseClick(edge, Qt.MouseButton.LeftButton)
        settled(drawer.animation)
        assert drawer.x() == 0 and edge.isChecked() and drawer.panel.isVisible()
        # The grip is part of the panel. No line or button face splits their surfaces.
        image = drawer.grab().toImage()
        for x in range(drawer.WIDTH - 3, drawer.WIDTH + 2):
            assert image.pixelColor(x, edge.geometry().center().y()).name() == style.TOKENS[theme]["panel"]
        win.settings["reduce_motion"] = True
        edge.setFocus()
        QTest.keyClick(edge, Qt.Key.Key_Return)
        assert not edge.isChecked() and not drawer.panel.isVisible()
        QTest.keyClick(edge, Qt.Key.Key_Space)
        assert drawer.expanded and edge.isChecked()
        drawer.sync(SimpleNamespace(fullscreen_active=lambda: True), None, "Media")
        assert not edge.isVisible()
    finally:
        win.close()
        win.deleteLater()


def test_controller_can_reach_edge_activate_and_back_out():
    """Use real navigation methods with just a tab strip and the drawer, no app services."""
    import ast
    from pathlib import Path
    from PyQt6 import QtWidgets
    from PyQt6.QtCore import Qt
    from ops_gui import focusnav

    tree = ast.parse(Path(app.__file__).read_text())
    methods = {"nav_widgets", "nav_kind", "nav", "nav_press", "back", "nav_focus", "nav_in_page"}
    body = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in methods]
    scope = dict(vars(QtWidgets), Qt=Qt, focusnav=focusnav)
    exec(compile(ast.Module(body=body, type_ignores=[]), app.__file__, "exec"), scope)
    Window = type("Window", (QWidget,), {name: scope[name] for name in methods})
    win = Window()
    win.resize(1280, 720)
    win.settings = {"reduce_motion": True}
    win.tabs = QtWidgets.QTabWidget(win)
    win.tabs.addTab(QWidget(), "Home")
    win.pages = {"Home": win.tabs.widget(0)}
    win.names = ["Home"]
    win.current_name = lambda: "Home"
    win.drawer = QWidget(win)
    win.drawer.hide()
    win.nowplaying = NowPlayingDrawer(win)
    win.nav_to = lambda control: control.setFocus()
    win.nav_on = True
    win.show()
    try:
        win.activateWindow()
        win.tabs.tabBar().setFocus()
        QApplication.processEvents()
        assert win.nav("left") and win.nowplaying.tab.hasFocus()
        assert win.nav_press() and win.nowplaying.expanded
        win.back()
        assert not win.nowplaying.expanded and win.nowplaying.tab.hasFocus()
    finally:
        win.close()
        win.deleteLater()


@pytest.mark.parametrize("height", [480, 720])
def test_tucked_activity_clears_upper_left_and_usb(height):
    win = QWidget()
    win.resize(1280, height)
    win.settings = {}
    drawer = NowPlayingDrawer(win)
    win.show()
    try:
        edge = drawer.tab
        top = edge.mapTo(win, edge.rect().topLeft()).y()
        assert top > 162 and top + edge.height() < round(282 * height / 480)
        # Keep the hover lip above the first SDR caption on short screens.
        edge.set_extent(drawer.PEEK)
        assert top + edge.height() <= height - 238
        state = {"frequency": 98.0, "playing": True}
        radio = SimpleNamespace(now_playing_state=lambda: state)
        drawer.sync(None, radio, "Home")
        assert edge.beat.isActive()
        before = edge.grab().toImage()
        edge.advance()
        assert before != edge.grab().toImage()
        drawer.toggle()
        assert not edge.beat.isActive()
        win.settings["reduce_motion"] = True
        drawer.toggle()
        assert not edge.beat.isActive()
        win.settings.clear()
        drawer.sync(None, radio, "Home")
        assert edge.beat.isActive()
        drawer.hide()
        assert not edge.beat.isActive()
        state["playing"] = False
        drawer.sync(None, radio, "Home")
        assert not edge.beat.isActive()
    finally:
        win.close()


def test_edge_menu_follows_current_source_and_ignores_obsolete_actions():
    from ops_gui.clicks import context_menu_items

    win = QWidget()
    win.settings = {"reduce_motion": True}
    drawer = NowPlayingDrawer(win)
    edge = drawer.tab
    win.show()

    def menu():
        return dict(context_menu_items(*edge.menu_target()))

    track = {"path": "/one.mp3", "kind": "audio", "playing": True}
    media = SimpleNamespace(now_playing_state=lambda: track, toggle=Mock(), stop_playback=Mock(), play_next=Mock())
    station = {"frequency": 98.7, "playing": False, "status": "Stopped"}
    radio = SimpleNamespace(now_playing_state=lambda: station, toggle=Mock(), stop_playback=Mock())
    try:
        assert menu() == {"drawer": "Open now playing"}
        edge.menu_do("drawer")
        assert drawer.expanded and menu() == {"drawer": "Close now playing"}
        edge.menu_do("drawer")
        drawer.sync(media, radio, "Home")
        assert menu() == {"toggle": "Pause media", "stop_playback": "Stop media", "play_next": "Next item",
                          "switch": "Switch to Radio", "drawer": "Open now playing"}
        track["position"] = 1
        edge.menu_do("toggle")
        media.toggle.assert_called_once()
        assert not drawer.expanded
        menu()
        track["playing"] = False
        edge.menu_do("toggle")
        media.toggle.assert_called_once()
        drawer.sync(media, radio, "Home")
        assert menu()["toggle"] == "Play media"
        track["path"] = "/two.mp3"
        edge.menu_do("stop_playback")
        media.stop_playback.assert_not_called()
        drawer.sync(media, radio, "Home")
        menu()
        edge.menu_do("play_next")
        media.play_next.assert_called_once()
        menu()
        edge.menu_do("switch")
        assert drawer.source == "Radio"
        assert menu() == {"toggle": "Play radio", "switch": "Switch to Media", "drawer": "Open now playing"}
        track["playing"] = True
        drawer.sync(media, radio, "Home")
        edge.menu_do("toggle")
        radio.toggle.assert_not_called()
        media.toggle.assert_called_once()
        menu()
        edge.menu_do("stop_playback")
        media.stop_playback.assert_called_once()
    finally:
        win.close()
        win.deleteLater()


def test_right_click_router_offers_radio_actions_without_opening_drawer(monkeypatch):
    import ast
    from pathlib import Path
    from PyQt6 import QtWidgets
    from PyQt6.QtCore import Qt
    from ops_gui import clicks

    methods = {"open_context_menu", "_show_context_menu"}
    tree = ast.parse(Path(app.__file__).read_text())
    body = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in methods]
    scope = dict(vars(QtWidgets), Qt=Qt, clicks=clicks, style=style)
    exec(compile(ast.Module(body=body, type_ignores=[]), app.__file__, "exec"), scope)
    Window = type("Window", (QWidget,), {name: scope[name] for name in methods})
    win = Window()
    win.resize(1280, 480)
    win.settings = {"reduce_motion": True}
    drawer = NowPlayingDrawer(win)
    win.show()
    radio = SimpleNamespace(now_playing_state=lambda: {"frequency": 98.7, "playing": True},
                            toggle=Mock(), play_next=Mock())
    offered = []

    def choose(menu, pos):
        offered.extend(item.text() for item in menu.actions())
        return menu.actions()[0]

    try:
        drawer.sync(None, radio, "Home")
        QApplication.processEvents()
        edge = drawer.tab
        point = edge.mapToGlobal(edge.rect().center())
        monkeypatch.setattr(QApplication, "widgetAt", lambda pos: edge)
        monkeypatch.setattr(QtWidgets.QMenu, "exec", choose)
        assert win.open_context_menu(point)
        assert offered == ["Pause radio", "Next station", "Open now playing"]
        radio.toggle.assert_called_once()
        assert not drawer.expanded
    finally:
        win.close()
        win.deleteLater()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_edge_states_progress_and_audio_fallback(theme):
    win = QWidget()
    win.theme = theme
    win.settings = {"reduce_motion": True}
    win.resize(1280, 720)
    drawer = NowPlayingDrawer(win)
    win.show()
    try:
        edge = drawer.tab
        idle = edge.grab().toImage()
        state = dict(path="/song.mp3", kind="audio", playing=True, position=1250, duration=5000)
        page = SimpleNamespace(now_playing_state=lambda: state)
        drawer.sync(page, None, "Home")
        active = edge.grab().toImage()
        assert active != idle and not edge.beat.isActive()
        assert "song" in edge.accessibleDescription()
        edge.peek(True)
        assert edge.width() == drawer.PEEK + 2
        state.update(playing=False, status="Paused")
        drawer.sync(page, None, "Home")
        edge.peek(False)
        paused = edge.grab().toImage()
        assert paused != idle and paused != active
        state.update(status="Stopped")
        drawer.sync(page, None, "Home")
        assert edge.grab().toImage() != paused
        edge.click()
        QApplication.processEvents()
        assert drawer.art.isVisible() and drawer.art.pixmap().isNull()
        assert drawer.progress == 0.25
        state.update(duration=0)
        drawer.sync(page, None, "Home")
        assert drawer.progress is None
        drawer.sync(None, None, "Home")
        assert drawer.art.isHidden()
    finally:
        win.close()
        win.deleteLater()


def test_drawer_settles_at_resized_position_after_slide():
    win = QWidget()
    win.resize(1280, 720)
    drawer = NowPlayingDrawer(win)
    win.show()
    try:
        drawer.toggle()
        win.resize(1280, 480)
        drawer.reposition()
        drawer.animation.setCurrentTime(drawer.animation.duration())
        assert drawer.pos() == drawer.target()
        assert drawer.geometry().bottom() < win.height()
    finally:
        win.close()
        win.deleteLater()


@pytest.mark.parametrize("with_radio", [False, True])
def test_tucked_menu_updates_motion_and_source_before_next_poll(with_radio):
    win = QWidget()
    win.settings = {}
    drawer = NowPlayingDrawer(win)
    edge = drawer.tab
    win.show()
    track = {"path": "/one.mp3", "playing": True}
    media = SimpleNamespace(now_playing_state=lambda: dict(track) or None,
                            toggle=lambda: track.update(playing=not track["playing"]),
                            stop_playback=track.clear)
    station = {"frequency": 98.7, "station": "Test FM", "playing": False, "status": "Stopped"}
    radio = SimpleNamespace(now_playing_state=lambda: station) if with_radio else None
    try:
        drawer.sync(media, radio, "Home")
        assert edge.beat.isActive()
        edge.menu_target()
        edge.menu_do("toggle")
        assert not edge.beat.isActive() and not drawer.playing_sources
        edge.menu_target()
        edge.menu_do("toggle")
        assert edge.beat.isActive() and drawer.playing_sources == {"Media"}
        edge.menu_target()
        edge.menu_do("stop_playback")
        assert not edge.beat.isActive() and "Media" not in drawer.sources
        assert drawer.source == ("Radio" if with_radio else None)
        assert drawer.title.text() == ("Test FM" if with_radio else "Nothing playing")
        assert not drawer.expanded and not drawer.buttons["stop_playback"].isEnabled()
    finally:
        win.close()
        win.deleteLater()
