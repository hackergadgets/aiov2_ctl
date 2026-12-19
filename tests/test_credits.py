import os

import pytest

from ops_agent import credits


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
        "Tool index", "Alternative skin look",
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
    assert "Alternative skin look" not in radio
    assert "ADS-B" not in details("Shane Rounce", {"core", "sdr"})

    app = details("Stephen Paul", {"core", "app"})
    assert "Alternative skin look" in app
    assert "AIS and APRS" not in app
    assert "MeshCore" not in app
    assert credits.credits_for(None) == credits.CREDITS
    assert details("Stephen Paul") == stephen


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
    for who in ("Shane Rounce", "Hacker Gadgets", "Vileer, Hacker Gadgets",
                "p35h0z", "Jing Dong (j1n6)", "phutur1st", "Vileer"):
        assert who in got


def test_installed_keys():
    rep = {"features": [{"key": "app", "installed": True}, {"key": "sdr", "installed": False}]}
    assert credits.installed_keys(rep) == {"app"}
    assert credits.installed_keys(None) is None


def test_no_dashes_in_text():
    text = "".join(credits.roll_lines(credits.CREDITS))
    assert "–" not in text and "—" not in text
    assert "spectral" not in text.lower()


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
    from PyQt6.QtWidgets import QApplication, QPushButton
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(credits, "start_tune", lambda run=None: None)
    from ops_gui import credits_panel, style
    original_skin = style.SPECTRAL
    assert style.set_spectral(skin) == skin
    style.set_depth_controls(depth)
    app.setStyleSheet(style.stylesheet("dark"))
    monkeypatch.setattr(credits_panel, "load_installed", lambda run=None: None)

    def scroll_to_end(elapsed, view_h, content_h):
        # The long feature lines must add height to the roll at this width.
        assert content_h > len(credits.roll_lines(credits.CREDITS)) * 22
        return view_h - content_h

    monkeypatch.setattr(credits, "scroll_offset", scroll_to_end)

    class Win:
        theme = "dark"
    w, on, off = credits_panel.build_panel(Win())
    try:
        on()
        w.resize(300, 300)
        assert not w.grab().isNull()
        buttons = {button.text(): button for button in w.findChildren(QPushButton)}
        timer = w.findChild(QTimer)
        buttons["Play"].click()
        assert timer.isActive()
        assert not w.grab().isNull()
        buttons["Stop"].click()
        assert not timer.isActive()
        buttons["Play"].click()
        off()
        assert not timer.isActive()
        assert app is not None
    finally:
        off()
        style.set_depth_controls(False)
        style.set_spectral(original_skin)
        app.setStyleSheet(style.stylesheet("dark"))
