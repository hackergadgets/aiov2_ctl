"""The mini player: what it shows, what its keys do, and that it can never sit on a glowing mark or a bar."""
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLabel, QTabWidget, QWidget

from ops_gui import data, edge_glow, mini_place, nowplaying, style, volume
from ops_gui.nowplaying import NowPlayingDrawer
from tests._settle import restyle, settle
from tests.test_volume import Server


@pytest.fixture
def window(tmp_path, monkeypatch):
    """A window with tabs, a status bar and the glowing marks, and the player on it."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    server = Server(level=70)
    monkeypatch.setattr(volume, "_shared", server.sound())
    made = []

    def build(height=720, **settings):
        win = QWidget()
        win.theme, win.settings, win.server = "dark", dict({"reduce_motion": True}, **settings), server
        win.resize(1280, height)
        win.tabs = QTabWidget(win)
        win.tabs.setGeometry(0, 0, 1280, height - 24)
        win.names = ["Home", "Media", "SDR"]
        for name in win.names:
            win.tabs.addTab(QWidget(), name)
        win.tabs.tabBar().setFixedHeight(52)
        win.tabs.setCornerWidget(QLabel("keys"), Qt.Corner.TopRightCorner)
        win.status_frame = QLabel("status", win)
        win.status_frame.setGeometry(0, height - 24, 1280, 24)
        win.edge_overlay = edge_glow.build(win)
        win.edge_overlay._ports += edge_glow.top_ports.ports(edge_glow.top_ports.DEFAULT) + edge_glow.left_ports(["wifi", 100])
        win.nowplaying = NowPlayingDrawer(win)
        win.show()
        QApplication.processEvents()
        win.nowplaying.reposition()
        made.append(win)
        return win
    yield build
    for win in made:
        win.close()
        win.deleteLater()


def song(**more):
    state = dict(dict(path="/m/a.mp3", kind="audio", playing=True, position=60000, duration=240000,
                      tags={"title": "A song with a title too long for its line", "artist": "The Band"}), **more)
    return SimpleNamespace(state=state, now_playing_state=lambda: state, toggle=Mock(), stop_playback=Mock(), play_next=Mock(), play_prev=Mock())


def on_screen(drawer, part):
    return QRect(part.mapTo(drawer.parentWidget(), QPoint(0, 0)), part.size())


def bars_above(win):
    """The tabs and the keys in their corner, which a style sheet can make reach lower than the tabs."""
    return [on_screen(win.nowplaying, bar) for bar in (win.tabs.tabBar(), win.tabs.cornerWidget(Qt.Corner.TopRightCorner))]


def assert_clear(win):
    """Neither the tab nor the open player touches a mark, the tabs, the corner keys or the status bar."""
    drawer = win.nowplaying
    marks = [rect for _edge, rect in win.edge_overlay.marks()]
    bars = [QRect(0, 0, 1280, win.tabs.tabBar().height()), *bars_above(win), win.status_frame.geometry()]
    parts = [drawer.tab, *([drawer.panel] if drawer.panel.isVisible() else [])]
    for part in parts:
        box = on_screen(drawer, part)
        assert win.rect().contains(box), (drawer.place, box)
        for other in marks + bars:
            assert not box.intersects(other), (drawer.place, box, other)
    # Along its own edge it also keeps off the stretch a mark has, even where a bar covers the glow.
    tab, upright = on_screen(drawer, drawer.tab), mini_place.upright(drawer.side)
    for edge, mark in win.edge_overlay.marks():
        if edge == drawer.side:
            assert tab.bottom() < mark.top() or tab.top() > mark.bottom() if upright else tab.right() < mark.left() or tab.left() > mark.right()


@pytest.mark.parametrize("height", [720, 480])
def test_no_drop_point_puts_it_on_a_mark_or_a_bar(window, height):
    win = window(height)
    drawer, pick, seen = win.nowplaying, random.Random(7), set()
    assert len(win.edge_overlay.marks()) == 13
    points = [(pick.randrange(1280), pick.randrange(height)) for _ in range(300)]
    points += [(x, y) for x in range(0, 1281, 40) for y in (0, height)] + [(x, y) for y in range(0, height + 1, 24) for x in (0, 1280)]
    for at, (x, y) in enumerate(points):
        drawer.drag_to(win.mapToGlobal(QPoint(x, y)))
        seen.add(drawer.side)
        assert_clear(win)
        if at % 3 == 0:
            drawer.toggle()
            assert drawer.panel.isVisible()
            assert_clear(win)
            drawer.toggle()
    assert seen == set(mini_place.EDGES)


@pytest.fixture(params=["plain", "app sheet"])
def sheet(request):
    """The app's own style sheet, or none. Set here, as an earlier test in the same process may have left either."""
    app, before = QApplication.instance(), QApplication.instance().styleSheet()
    restyle(app, sheet=style.stylesheet("dark") if request.param == "app sheet" else "")
    yield request.param
    restyle(app, sheet=before)


def test_it_moves_off_a_mark_that_appears_and_follows_the_window(sheet, window):
    win = window()
    drawer = win.nowplaying
    drawer.place = ("right", .74)
    drawer.reposition()
    before = drawer.geometry()
    middle = round(before.center().y() * 480 / 720)
    win.edge_overlay._ports += ({"id": "new", "edge": "right", "offset": middle - 10, "length": 20, "role": "data-in", "colour": "#ffffff"},)
    drawer.reposition()
    assert drawer.geometry() != before
    assert_clear(win)
    win.edge_overlay._ports = win.edge_overlay._ports[:-1]
    drawer.reposition()
    assert drawer.geometry() == before                      # it goes back to where it was put
    win.edge_overlay.hide()                                 # with no glows only the bars are in its way
    drawer.place = ("left", 0.0)
    drawer.reposition()
    lowest = max(bar.y() + bar.height() for bar in bars_above(win))
    assert lowest >= 52 and drawer.geometry() == QRect(0, lowest, mini_place.THICK, mini_place.LONG)


def test_the_open_player_leaves_homes_keys_alone_when_there_is_room():
    for edge, part in (("left", .8), ("right", .74), ("bottom", .5)):
        room = mini_place.Room(1280, 720, top=60, bottom=24, floor=624)
        side, start = room.start((edge, part))
        x, y, wide, high = room.panel(side, start, 300, 212)
        assert (side, y + high) == (edge, 624)
    assert mini_place.Room(1280, 300, top=60, bottom=24, floor=200).panel("left", 100, 300, 212)[1] == 60      # no room above them


def test_a_real_drag_snaps_keeps_its_place_and_is_not_a_press(window):
    win = window()
    drawer = win.nowplaying
    centre = drawer.tab.rect().center()
    QTest.mousePress(drawer.tab, Qt.MouseButton.LeftButton, pos=centre)

    def move(x, y):
        from PyQt6.QtCore import QEvent, QPointF
        from PyQt6.QtGui import QMouseEvent
        there = win.mapToGlobal(QPoint(x, y))
        QApplication.sendEvent(drawer.tab, QMouseEvent(QEvent.Type.MouseMove, QPointF(drawer.tab.mapFromGlobal(there)), QPointF(there),
                                                       Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    move(400, 200)
    move(700, 640)
    QTest.mouseRelease(drawer.tab, Qt.MouseButton.LeftButton)
    assert drawer.side == "bottom" and not drawer.expanded and not drawer.tab.isDown()
    assert abs(on_screen(drawer, drawer.tab).center().x() - 700) <= 1
    kept = data.load_settings()[nowplaying.PLACE]
    assert kept == win.settings[nowplaying.PLACE] and kept["edge"] == "bottom"
    again = window(**{nowplaying.PLACE: kept})
    assert again.nowplaying.geometry() == drawer.geometry()
    QTest.mouseClick(drawer.tab, Qt.MouseButton.LeftButton)
    assert drawer.expanded                                  # a press that stays put still opens it


def test_the_title_bar_drags_the_open_player(window):
    win = window()
    drawer = win.nowplaying
    drawer.toggle()
    drawer.drag_start(drawer.bar)
    drawer.drag_to(win.mapToGlobal(QPoint(1270, 340)))
    drawer.drag_end()
    assert drawer.expanded and drawer.side == "right" and win.settings[nowplaying.PLACE]["edge"] == "right"
    assert_clear(win)


def test_a_broken_saved_place_is_ignored():
    for bad in (None, "left", {}, {"edge": "middle", "at": .5}, {"edge": "top", "at": "far"}, {"edge": "top", "at": 7}, {"edge": "top", "at": True}):
        assert mini_place.saved(bad) == mini_place.HOME
    assert mini_place.saved({"edge": "top", "at": .5}) == ("top", .5)
    assert mini_place.Room(60, 60).start(("left", .5)) is None      # no room at all


def test_the_arrows_move_it_right_round_the_window(window):
    win = window()
    drawer = win.nowplaying
    drawer.toggle()
    drawer.mover.click()
    assert drawer.moving and not drawer.expanded and QApplication.focusWidget() is drawer.tab
    seen = [drawer.side]
    for way in ("down", "right", "up", "left", "down"):
        for _ in range(80):
            assert drawer.tab.nav_move(way)
            assert_clear(win)
            if drawer.side != seen[-1]:
                seen.append(drawer.side)
                break
    assert seen == ["left", "bottom", "right", "top", "left", "bottom"]
    assert nowplaying.PLACE not in win.settings             # not kept until it is put down
    drawer.tab.click()
    assert not drawer.moving and not drawer.expanded and win.settings[nowplaying.PLACE]["edge"] == "bottom"
    assert not drawer.tab.nav_move("up")                    # the arrows are the app's again
    drawer.place = ("left", .42)
    drawer.start_move()
    QTest.keyClick(drawer.tab, Qt.Key.Key_Right)            # straight across
    assert drawer.side == "right"
    QTest.keyClick(drawer.tab, Qt.Key.Key_Escape)
    assert not drawer.moving


def test_it_shows_the_title_and_its_keys_work_the_player(window):
    win = window()
    drawer, page = win.nowplaying, song()
    drawer.sync(page, None, "Home")
    assert drawer.width() == mini_place.THICK and drawer.height() == mini_place.LONG
    drawer.toggle()
    assert drawer.panel.size().width() == drawer.WIDTH and drawer.panel.height() == drawer.HEIGHT
    assert drawer.title.text() == "A song with a title too long for its line - The Band" and "1:00 / 4:00" in drawer.detail.text()
    assert drawer.progress == .25 and drawer.levels.playing
    for action in ("play_prev", "toggle", "stop_playback", "play_next"):
        assert drawer.buttons[action].isVisible()
        drawer.buttons[action].click()
        getattr(page, action).assert_called_once()
    drawer.volume.less.click()
    assert win.server.level == 65 and drawer.volume.share.text() == "65%"
    drawer.volume.mute_key.click()
    assert win.server.muted
    drawer.opener.click()
    assert win.tabs.currentIndex() == 1 and not drawer.expanded


def test_a_long_title_rolls_unless_motion_is_reduced(window):
    win = window()
    drawer = win.nowplaying
    drawer.sync(song(), None, "Home")
    drawer.toggle()
    assert not drawer.beat.isActive() and not drawer.title.rolling
    drawer.toggle()
    win.settings["reduce_motion"] = False
    drawer.toggle()
    drawer.animation.setCurrentTime(drawer.animation.duration())
    assert drawer.beat.isActive() and drawer.title.rolling
    for _ in range(20):
        drawer.advance()
    assert drawer.title.along > 0
    drawer.sync(song(tags={"title": "Short"}), None, "Home")
    drawer.advance()
    assert drawer.title.along == 0


def test_a_station_shows_only_the_time_so_far(window):
    drawer = window().nowplaying
    drawer.sync(song(path="https://radio.example/live", duration=0, tags={"title": "Night Radio"}), None, "Home")
    assert drawer.title.text() == "Night Radio" and drawer.detail.text() == "1:00 | Playing" and drawer.progress is None


def test_the_sdr_is_shown_by_its_frequency_and_has_no_next(window):
    win = window()
    engine = SimpleNamespace(active=True, audio_enabled=True, freq_mhz=145.5, pending_freq=None, modulation="NFM")

    def listen():
        engine.audio_enabled = not engine.audio_enabled
    page, drawer = SimpleNamespace(sdr=engine, toggle_listen=listen), win.nowplaying
    drawer.sync(None, None, "Home", page)
    drawer.toggle()
    assert (drawer.source, drawer.title.text(), drawer.detail.text()) == ("SDR", "145.50 MHz", "NFM | Playing")
    assert not drawer.buttons["play_next"].isVisible() and not drawer.buttons["play_prev"].isVisible()
    drawer.buttons["toggle"].click()
    assert not engine.audio_enabled and drawer.detail.text() == "NFM | Paused"
    drawer.sync(None, None, "Home", page)
    drawer.buttons["toggle"].click()                        # paused from here, so it goes on from here
    assert engine.audio_enabled
    drawer.buttons["stop_playback"].click()
    assert not engine.audio_enabled and drawer.source is None
    engine.freq_mhz, engine.audio_enabled = 27.18125, True
    drawer.sync(None, None, "Home", page)
    assert drawer.title.text() == "27.18125 MHz"
    fm = SimpleNamespace(now_playing_state=lambda: {"frequency": 98.8, "playing": True})
    drawer.sync(None, fm, "Home", page)
    assert list(drawer.sources) == ["Radio"]                # one receiver is never shown twice


def test_it_closes_by_itself_and_gives_the_highlight_back(window, monkeypatch):
    monkeypatch.setattr(nowplaying, "IDLE_MS", 40)
    win = window()
    win.activateWindow()
    drawer = win.nowplaying
    drawer.sync(song(), None, "Home")
    drawer.toggle()
    drawer.buttons["toggle"].setFocus()
    drawer.volume.strip.setSliderDown(True)
    QTest.qWait(120)
    assert drawer.expanded                                  # not while the volume is being held
    drawer.volume.strip.setSliderDown(False)
    assert settle(until=lambda: not drawer.expanded)
    assert QApplication.focusWidget() is drawer.tab
    QTest.qWait(60)
    assert not drawer.expanded                              # having the highlight back does not open it again


def test_the_highlight_opens_it_and_a_quick_press_only_once(window, monkeypatch):
    monkeypatch.setattr(nowplaying, "FOCUS_MS", 0)
    win = window()
    win.activateWindow()
    drawer = win.nowplaying
    drawer.tab.setFocus(Qt.FocusReason.TabFocusReason)
    assert settle(until=lambda: drawer.expanded)
    assert not drawer.pinned
    drawer.tab.click()
    assert drawer.expanded and drawer.pinned
    drawer.tab.click()
    assert not drawer.expanded
