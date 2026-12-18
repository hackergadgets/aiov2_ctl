import os

from ops_agent import credits


def names(entries):
    return [n for e in entries for n in e["names"]]


def test_no_report_shows_everyone():
    assert credits.credits_for(None) == credits.CREDITS


def test_spectral_only_when_its_features_installed():
    assert "Stephen Paul" not in names(credits.credits_for({"core", "tray"}))
    assert "Stephen Paul" in names(credits.credits_for({"core", "sdr"}))


def test_always_on_entries():
    got = names(credits.credits_for(set()))
    for who in ("Shane Rounce", "Hacker Gadgets", "Vileer, Hacker Gadgets"):
        assert who in got


def test_installed_keys():
    rep = {"features": [{"key": "app", "installed": True}, {"key": "sdr", "installed": False}]}
    assert credits.installed_keys(rep) == {"app"}
    assert credits.installed_keys(None) is None


def test_no_dashes_in_text():
    text = "".join(credits.roll_lines(credits.CREDITS))
    assert "–" not in text and "—" not in text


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


def test_panel_builds_and_plays(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(credits, "start_tune", lambda run=None: None)
    from ops_gui import credits_panel
    monkeypatch.setattr(credits_panel, "load_installed", lambda run=None: {"core"})

    class Win:
        theme = "dark"
    w, on, off = credits_panel.build_panel(Win())
    on()
    w.resize(300, 300)
    w.grab()
    off()
    assert app is not None
