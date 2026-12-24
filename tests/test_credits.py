import os

import pytest

from ops_agent import credits
from tests._settle import restyle


def names(entries):
    return [n for e in entries for n in e["names"]]


def test_no_report_shows_everyone():
    assert credits.credits_for(None) == credits.CREDITS


def test_stephen_only_when_his_features_installed():
    assert "Stephen Paul" not in names(credits.credits_for({"core", "tray"}))
    assert "Stephen Paul" in names(credits.credits_for({"core", "sdr"}))
    assert "Stephen Paul" not in names(credits.credits_for({"core", "adsb", "flipper", "wifi-active"}))


def test_feature_credits_are_specific_and_filtered():
    def details(who, installed=None):
        entry = next(e for e in credits.credits_for(installed) if who in e["names"])
        return " ".join(line for _, lines in entry["groups"] for line in lines)

    stephen = details("Stephen Paul")
    for feature in (
        "AIS and APRS", "VOR bearings", "fox hunt", "RDS and Morse",
        "I/Q and audio recording", "rigctl", "rtl_433", "ACARS", "VDL2",
        "radiosondes", "pagers", "406 MHz", "P25", "TETRA", "SAME",
        "Sub-GHz survey", "remotes", "gated transmit builders",
        "satellite passes", "MeshCore", "Bluetooth advert decode and names",
        "MAC vendor lookup", "Wi-Fi CSI", "WiGLE wardrive", "Flock camera",
        "Presence scope", "Network scans", "Passive traffic monitor",
        "Offline map tiles", "Phone web access", "Favourites", "files and notes",
        "Self-check", "alert tones", "iPhone charge control", "tether keeper",
        "Tool index", "alternative skin look",
    ):
        assert feature in stephen

    shane = details("Shane Rounce")
    for feature in (
        "DAB", "NAVTEX", "HFDL", "ADS-B", "Remote ID", "GNSS warnings",
        "Automatic PPM", "band plan", "MQTT bridge", "GPS time",
        "Clean-room DMR", "Retro FM radio", "command line",
        "Contextual notifications", "Three-skin system", "Ace Controls depth skin",
        "Wiring and integration",
    ):
        assert feature in shane
        assert feature not in stephen

    radio = details("Stephen Paul", {"core", "sdr"})
    assert "AIS and APRS" in radio
    assert "MeshCore" not in radio
    assert "WiGLE" not in radio
    assert "alternative skin look" not in radio
    assert "ADS-B" not in details("Shane Rounce", {"core", "sdr"})

    app = details("Stephen Paul", {"core", "app"})
    assert "alternative skin look" in app
    assert "AIS and APRS" not in app
    assert "MeshCore" not in app
    assert credits.credits_for(None) == credits.CREDITS
    assert details("Stephen Paul") == stephen


def test_original_creator_credited_first():
    entries = credits.credits_for(None)
    assert [entry["names"] for entry in entries[:3]] == [
        ["Vileer, Hacker Gadgets"], ["Shane Rounce"], ["Stephen Paul"],
    ]
    assert credits.credits_for(set())[0] == entries[0]
    assert "uConsole AIO v2 hardware" in entries[0]["detail"]
    assert "aiov2_ctl code and tooling" in entries[0]["detail"]
    assert entries[3]["role"] == "Contributors"


def test_dependencies_roll_last_and_follow_features():
    entries = credits.credits_for(None)
    assert entries[-1]["role"] == "Dependencies"
    lines = credits.roll_lines(entries)
    assert lines.index("DEPENDENCIES") > lines.index("CONTRIBUTORS")
    text = " ".join(lines[lines.index("DEPENDENCIES"):])
    for dependency in (
        "PyQt6 / Qt", "NumPy", "SciPy", "Pillow", "paho-mqtt",
        "Spleen bitmap font by Frederic Cambus (BSD-2-Clause)",
        "Press Start 2P by CodeMan38 (Cody Boisclair) (SIL Open Font Licence)",
        "Terminus by Dimitar Toshkov Zhekov (SIL Open Font Licence)",
        "bluetooth-numbers (MIT licence)", "Bluetooth company and service names",
        "IEEE OUI vendor registry", "OpenStreetMap map data (ODbL)",
        "rtl_433", "rtl-sdr", "AIS-catcher", "direwolf", "readsb",
        "dumphfdl", "welle.io", "gpsd", "meshtasticd",
    ):
        assert dependency in text
    radio = credits.roll_lines(credits.credits_for({"core", "sdr"}))
    assert "DEPENDENCIES" in radio
    assert "readsb" not in radio
    assert "gpsd" not in radio
    assert "meshtasticd" not in radio
    assert any("AIS-catcher" in line for line in radio)
    app = credits.roll_lines(credits.credits_for({"core", "app"}))
    for font in ("Spleen bitmap font", "Press Start 2P", "Terminus"):
        assert any(font in line for line in app)
        assert not any(font in line for line in radio)
    assert radio[-1] == "Thanks for installing!"


def test_always_on_entries():
    got = names(credits.credits_for(set()))
    for who in ("Shane Rounce", "Vileer, Hacker Gadgets",
                "p35h0z (petardenev)", "Jing Dong (j1n6)", "phutur1st", "Vileer"):
        assert who in got


def test_installed_keys():
    rep = {"features": [{"key": "app", "installed": True}, {"key": "sdr", "installed": False}]}
    assert credits.installed_keys(rep) == {"app"}
    assert credits.installed_keys(None) is None


def test_no_dashes_in_text():
    text = "".join(credits.roll_lines(credits.CREDITS))
    assert "–" not in text and "—" not in text
    assert "Spectral design" in text


def test_scroll_starts_below_and_rises_then_wraps():
    assert credits.scroll_offset(0, 200, 400) == 200
    assert credits.scroll_offset(1000, 200, 400, px_per_s=40) == 160
    assert credits.scroll_offset(15000, 200, 400, px_per_s=40) == 200   # 600px travel wraps exactly


def test_tune_wav_and_midi():
    assert round(credits.midi_hz(69)) == 440
    data = credits.tune_wav()
    assert data[:4] == b"RIFF" and len(data) > 10000


def test_start_tune_fails_silent():
    def boom(*a, **k):
        raise OSError("no aplay")
    assert credits.start_tune(run=boom) is None
    credits.stop_tune(None)


@pytest.mark.parametrize("skin,depth", [(None, False), ("orbiter", False), (None, True)])
def test_panel_builds_and_plays(monkeypatch, skin, depth):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication, QPushButton, QWidget, QVBoxLayout
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(credits, "start_tune", lambda run=None: None)
    from ops_gui import credits_panel, style
    original_skin = style.SPECTRAL
    assert style.set_spectral(skin) == skin
    style.set_depth_controls(depth)
    restyle(app, sheet=style.stylesheet("dark"))
    monkeypatch.setattr(credits_panel, "load_installed", lambda run=None: None)

    def scroll_to_end(elapsed, view_h, content_h):
        # The roll must reserve at least one line of height for every credit.
        assert content_h >= len(credits.roll_lines(credits.CREDITS)) * 22
        return view_h - content_h

    monkeypatch.setattr(credits, "scroll_offset", scroll_to_end)

    class Win(QWidget):
        theme = "dark"
    win = Win()
    w, on, off = credits_panel.build_panel(win)
    QVBoxLayout(win).addWidget(w)
    win.resize(300, 300)
    win.show()
    try:
        on()
        assert not w.grab().isNull()
        buttons = {button.text(): button for button in w.findChildren(QPushButton)}
        timer = w.findChild(QTimer)
        buttons["Play"].click()
        assert timer.isActive()
        assert win.isFullScreen()
        overlay = win.findChild(QWidget, "creditsFullscreen")
        assert overlay.isVisible()
        app.processEvents()
        timer.timeout.emit()
        assert overlay.geometry() == win.rect()
        assert not overlay.grab().isNull()
        overlay.findChild(QPushButton).click()
        assert not win.isFullScreen()
        assert not overlay.isVisible()
        assert not timer.isActive()
        buttons["Play"].click()
        off()
        assert not timer.isActive()
        assert not win.isFullScreen()
        assert app is not None
    finally:
        off()
        win.close()
        style.set_depth_controls(False)
        style.set_spectral(original_skin)
        restyle(app, sheet=style.stylesheet("dark"))


@pytest.mark.parametrize("finish", ["stop", "complete", "leave", "silent"])
def test_fullscreen_audio_duck_and_restore(monkeypatch, finish):
    import threading
    from types import SimpleNamespace
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication, QPushButton, QWidget, QVBoxLayout
    from ops_gui import credits_panel

    app = QApplication.instance() or QApplication([])
    class Audio:
        level = 0.8

        def volume(self):
            return self.level

        def setVolume(self, value):
            self.level = value

    audio = Audio()
    playing = object()
    media = SimpleNamespace(player=SimpleNamespace(
        PlaybackState=SimpleNamespace(PlayingState=playing),
        playbackState=lambda: playing,
        audioOutput=lambda: audio,
    ))
    win = QWidget()
    win.sdr = SimpleNamespace(audio_enabled=True, audio_gain=16)
    win.media_page = lambda: media
    ended = threading.Event()

    class Tune:
        def wait(self):
            ended.wait(2)
            return 1

        def poll(self):
            return 1 if ended.is_set() else None

        def terminate(self):
            ended.set()

    monkeypatch.setattr(credits, "start_tune", lambda: Tune())
    now = [100.0]
    monkeypatch.setattr(credits_panel.time, "monotonic", lambda: now[0])
    w, _, off = credits_panel.build_panel(win)
    QVBoxLayout(win).addWidget(w)
    win.show()
    try:
        w.findChildren(QPushButton)[0].click()
        assert win.isFullScreen()
        assert win.sdr.audio_gain == -4
        assert audio.volume() == pytest.approx(0.08)
        overlay = win.findChild(QWidget, "creditsFullscreen")
        timer = w.findChild(QTimer)
        app.processEvents()
        overlay.grab()
        if finish == "stop":
            overlay.findChild(QPushButton).click()
        elif finish == "complete":
            now[0] += 10000
            timer.timeout.emit()
        elif finish == "silent":
            ended.set()
            from PyQt6.QtTest import QTest
            for _ in range(500):                                # by count, as this test holds the clock still
                if win.sdr.audio_gain == 16:
                    break
                QTest.qWait(20)                                 # the tune ends on a thread, and the next tick sees it
            assert win.isFullScreen()
        else:
            off()
        assert win.sdr.audio_gain == 16
        assert audio.volume() == pytest.approx(0.8)
        if finish == "complete":
            # The film is over: sound is back, and the picture rests on the end card until it is dismissed.
            assert win.isFullScreen() and overlay.isVisible()
            assert not overlay.findChild(QPushButton).isVisible()
            assert not overlay.grab().isNull()
            now[0] += 60
            timer.timeout.emit()
            assert win.isFullScreen()
            overlay.findChild(QPushButton).click()
        if finish != "silent":
            assert not win.isFullScreen()
            assert not timer.isActive()
    finally:
        off()
        ended.set()
        win.close()


def test_shane_is_credited_for_the_app_and_its_long_list():
    entry = next(e for e in credits.CREDITS if e["names"] == ["Shane Rounce"])
    assert "began as its own program" in entry["detail"]
    lines = [line for _, group in entry["groups"] for line in group]
    assert len(lines) >= 45 and len(lines) == len(set(lines))
    for line in ("The Ops app: its design, layout and tabs", "The Ops console", "Feature installer, plans and repair",
                 "Tests, continuous integration and releases", "Screensavers and the desktop idle service"):
        assert line in lines
    # Nobody else's credit was taken away to make it longer.
    roles = [e["role"] for e in credits.CREDITS]
    assert roles == ["Original hardware and software", "Software", "Contributed features", "Contributors",
                     "Ideas from Openseason", "Covered ground idea", "4G modem", "Together", "Amateur radio list",
                     "Battery size and calibration", "Local AI model", "Voices for Squelch", "Screensaver art", "Dependencies"]
    others = [line for e in credits.CREDITS if e["names"] != ["Shane Rounce"] for _, g in e.get("groups", ()) for line in g]
    assert not set(lines) & set(others)


def test_credits_only_show_what_is_installed_for_the_new_lines():
    lines = credits.roll_lines(credits.credits_for({"core"}))
    assert "Design, architecture and direction" in lines
    assert "The Ops console" not in lines and "Network tools" not in lines
    assert "Network tools" in credits.roll_lines(credits.credits_for({"core", "nettools"}))


def test_roll_is_finished_once_it_has_left_the_top():
    assert not credits.roll_finished(0, 200, 400)
    assert not credits.roll_finished(14999, 200, 400, px_per_s=40)
    assert credits.roll_finished(15000, 200, 400, px_per_s=40)
    assert not credits.roll_finished(-5, 0, 10)


def test_block_letters_are_five_even_rows_for_both_names():
    for name in credits.END_NAMES:
        rows = credits.banner_rows(name)
        assert len(rows) == 5 and len({len(row) for row in rows}) == 1
        assert set("".join(rows)) <= {"#", " "} and all("#" in row for row in rows)
        assert all(ch in credits.BLOCK_LETTERS for ch in name)
    for letter, rows in credits.BLOCK_LETTERS.items():
        assert len(rows) == 5 and len({len(row) for row in rows}) == 1, letter
    assert len(credits.banner_rows("ACE MEDIA")[0]) == 8 * 5 + 3 + 8
    assert credits.banner_rows("a?c") == credits.banner_rows("AC")


def test_end_card_thanks_and_names_both():
    card = credits.end_card()
    assert card["thanks"] == "THANK YOU FOR WATCHING"
    assert [name for name, _ in card["names"]] == ["ACE MEDIA", "HACKER GADGETS"]
    assert "uConsole" in card["note"]


def test_close_button_waits_for_a_real_move_of_the_pointer():
    assert not credits.controls_due(50, 0.2)          # things moving under the pointer as it appears
    assert not credits.controls_due(3, 5.0)           # a nudge
    assert credits.controls_due(6, 0.7)
    assert credits.controls_due(40, 2.0)


def test_nothing_is_on_the_roll_until_the_pointer_moves(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QApplication, QPushButton, QVBoxLayout, QWidget
    from ops_gui import credits_panel
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(credits, "start_tune", lambda run=None: None)
    monkeypatch.setattr(credits_panel, "load_installed", lambda run=None: None)
    now = [500.0]
    monkeypatch.setattr(credits_panel.time, "monotonic", lambda: now[0])

    class Win(QWidget):
        theme = "dark"
    win = Win()
    w, _on, off = credits_panel.build_panel(win)
    QVBoxLayout(win).addWidget(w)
    win.resize(640, 480)
    win.show()

    def move(overlay, x, y):
        event = QMouseEvent(QEvent.Type.MouseMove, QPointF(x, y), QPointF(x, y), Qt.MouseButton.NoButton,
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        overlay.mouseMoveEvent(event)
    try:
        next(b for b in w.findChildren(QPushButton) if b.text() == "Play").click()
        overlay = win.findChild(QWidget, "creditsFullscreen")
        close = overlay.findChild(QPushButton)
        assert [b.text() for b in overlay.findChildren(QPushButton)] == ["X"]
        assert not close.isVisible() and overlay.cursor().shape() == Qt.CursorShape.BlankCursor
        move(overlay, 100, 100)
        move(overlay, 160, 100)
        assert not close.isVisible()                       # too soon after it appeared
        now[0] += 2
        move(overlay, 161, 100)
        assert close.isVisible() and overlay.cursor().shape() == Qt.CursorShape.ArrowCursor
        app.processEvents()
        assert close.geometry().right() <= overlay.width() and close.geometry().top() == 12
        assert close.pos() == QPoint(overlay.width() - close.width() - 12, 12)
        overlay.hide_controls()
        assert not close.isVisible() and overlay.cursor().shape() == Qt.CursorShape.BlankCursor
        close.click()
        assert win.findChild(QWidget, "creditsFullscreen") is None or not overlay.isVisible()
    finally:
        off()
        win.close()


def test_openseason_ideas_and_the_reef_are_credited_to_their_people():
    by_role = {e["role"]: e for e in credits.CREDITS}
    ideas = by_role["Ideas from Openseason"]
    assert ideas["names"] == ["Stephen Paul"]
    lines = [line for _, group in ideas["groups"] for line in group]
    assert lines == ["Comms plan", "Alert watch", "Open windows", "Presets that are typed and never run",
                     "Offline library and reader"]
    assert by_role["Screensaver art"]["names"] == ["a0s"] and "MIT" in by_role["Screensaver art"]["detail"]
    # The library line only shows where the library is installed.
    assert "Offline library and reader" not in credits.roll_lines(credits.credits_for({"core", "app"}))
    assert "Offline library and reader" in credits.roll_lines(credits.credits_for({"core", "app", "library"}))
