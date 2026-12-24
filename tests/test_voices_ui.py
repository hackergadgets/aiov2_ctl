"""The Voice row in Settings and the page that adds more voices, at both sizes. Nothing is downloaded."""
import json

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QPushButton, QSlider

from ops_agent import voice, voice_setup, voices
from ops_gui import data, dialogs, voices_ui as ui
from tests.test_squelch_view import press, settle, win  # noqa: F401 (win is a fixture)

KEY = "sekrit-key-0123456789"


@pytest.fixture(autouse=True)
def here(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_setup, "ROOT", tmp_path / "voices")
    monkeypatch.setattr(voice_setup.platform, "machine", lambda: "aarch64")
    voices.FAULTS.clear()
    yield
    voices.FAULTS.clear()


@pytest.fixture
def panel(win):  # noqa: F811
    made = ui.build(win)
    made.show()
    QApplication.processEvents()
    yield made
    made.close()
    made.deleteLater()


def row(win):  # noqa: F811
    win.goto_settings("Accessibility")
    QApplication.processEvents()
    return next(box for box in win.findChildren(QComboBox) if box.accessibleName() == "Voice")


def sliders(win):  # noqa: F811
    return {s.accessibleName(): s for s in win.findChildren(QSlider) if s.accessibleName().startswith("Voice ")}


def test_the_row_starts_on_the_usual_voice_and_lists_only_what_is_there(win):  # noqa: F811
    box = row(win)
    assert [box.itemText(i) for i in range(box.count())] == ["The usual voice (On this device)"]
    assert "squelch_voice_id" not in data.load_settings() and all(s.isEnabled() for s in sliders(win).values())
    assert any(b.text() == "Get more voices" for b in win.findChildren(QPushButton))


def test_picking_a_voice_saves_it_turns_off_what_it_cannot_do_and_says_what_leaves(win, monkeypatch):  # noqa: F811
    monkeypatch.setattr(voice_setup, "installed", lambda name: name in ("piper-cori", "google"))
    box = row(win)
    assert box.count() == 3
    box.setCurrentIndex(box.findData("piper-cori"))
    assert data.load_settings()["squelch_voice_id"] == "piper-cori" and data.load_settings().get("squelch_voice") is None
    now = sliders(win)
    assert not now["Voice pitch"].isEnabled() and not now["Voice expression"].isEnabled() and now["Voice speed"].isEnabled()
    said = [label.text() for label in win.findChildren(QLabel)]
    assert "Cori has no pitch control." in said and not any("sends what he says" in text for text in said)
    box.setCurrentIndex(box.findData("google"))
    said = [label.text() for label in win.findChildren(QLabel)]
    assert any(text.startswith("Online, sends what he says to Google.") for text in said) and "Google Translate has no speed control." in said
    box.setCurrentIndex(box.findData("espeak"))
    assert all(s.isEnabled() for s in sliders(win).values())
    assert "Lower on the left, higher on the right." in [label.text() for label in win.findChildren(QLabel)]


def test_a_voice_that_failed_is_said_in_the_card_after_listen(win, monkeypatch):  # noqa: F811
    monkeypatch.setattr(voice_setup, "installed", lambda name: name == "piper-cori")
    box = row(win)
    box.setCurrentIndex(box.findData("piper-cori"))
    monkeypatch.setattr(voice.Voice, "say", lambda _self, _text: voices.failed(voices.VOICES["piper-cori"], "it took too long"), raising=False)
    next(b for b in win.findChildren(QPushButton) if b.text() == "Listen").click()
    assert settle(lambda: any(label.text().startswith("Cori did not speak: it took too long.") for label in win.findChildren(QLabel)), 60)


def test_the_page_names_every_voice_its_maker_licence_and_size(panel):
    said = " ".join(label.text() for label in panel.findChildren(QLabel))
    for made in voices.VOICES.values():
        assert made.name in said and made.maker in said and made.licence in said
        if made.sends_to:
            assert f"sends what he says to {made.sends_to}" in said
    assert said.count(voices.UNOFFICIAL) == 2 and "EXPERIMENTAL" in said
    assert panel.states["piper-cori"].text() == f"Not installed. {voice_setup.megabytes(voice_setup.size('piper-cori'))} to download."


def test_a_no_changes_nothing(panel, monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(dialogs, "confirm", lambda _parent, text, **_: asked.append(text) or False)
    monkeypatch.setattr(voice_setup, "install", lambda *_a, **_k: pytest.fail("a no is a no"))
    panel.keys["piper-cori"].click()
    assert panel.job is None and not (tmp_path / "voices").exists() and data.load_settings().get("squelch_voice_id") is None
    for part in (voice_setup.megabytes(voice_setup.size("piper-cori")), "Piper", "GPL-3.0", "CC BY 4.0", "Free space"):
        assert part in asked[0]
    panel.keys["edge"].click()
    assert voices.UNOFFICIAL in asked[1] and "sends what he says to Microsoft" in asked[1]


@pytest.mark.parametrize("trouble, told", [(None, "Added."), (ValueError("A voice file is incomplete."), "Not added: A voice file is incomplete."),
                                           (OSError("disk"), "Not added: the files could not be written.")])
def test_a_yes_downloads_and_says_how_it_ended(panel, win, monkeypatch, trouble, told):  # noqa: F811
    there = []

    def install(name, moved, stop):
        moved(100)
        if trouble:
            raise trouble
        there.append(name)
    monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_k: True)
    monkeypatch.setattr(voice_setup, "install", install)
    monkeypatch.setattr(voice_setup, "installed", lambda name: name in there)
    panel.keys["piper-cori"].click()
    assert panel.keys["piper-alba"].isEnabled() is False                    # one at a time
    assert settle(lambda: panel.job is None, 60) and panel.states["piper-cori"].text().startswith(told)
    assert panel.keys["piper-cori"].text() == ("Get" if trouble else "Remove") and panel.keys["piper-alba"].isEnabled()
    assert voices.saved_id(win.settings) == "espeak"                        # adding is not picking


def test_removing_the_voice_in_use_goes_back_to_the_usual_one(panel, win, monkeypatch):  # noqa: F811
    gone = []
    win.settings[voices.SETTING] = "piper-cori"
    monkeypatch.setattr(voice_setup, "installed", lambda name: name == "piper-cori" and not gone)
    monkeypatch.setattr(voice_setup, "remove", gone.append)
    monkeypatch.setattr(dialogs, "confirm", lambda *_a, **_k: True)
    panel.show_states()
    panel.keys["piper-cori"].click()
    assert gone == ["piper-cori"] and data.load_settings()["squelch_voice_id"] == "espeak"


def test_azure_is_set_up_with_a_key_that_is_never_shown_or_put_with_the_settings(panel, win):  # noqa: F811
    panel.boxes["azure", "key"].setText(KEY)
    panel.boxes["azure", "region"].setText("not a region!")
    panel.keys["azure"].click()
    assert "not a region" in panel.states["azure"].text() and not voices.has_key("azure")
    panel.boxes["azure", "region"].setText("uksouth")
    assert panel.boxes["azure", "key"].echoMode() == QLineEdit.EchoMode.Password
    panel.keys["azure"].click()
    assert voices.VOICES["azure"].installed(win.settings) and panel.boxes["azure", "key"].text() == ""
    assert KEY not in json.dumps(data.load_settings()) and KEY not in open(data.settings_path()).read()
    again = ui.build(win)
    assert again.boxes["azure", "key"].text() == "" and "Saved" in again.boxes["azure", "key"].placeholderText()
    again.deleteLater()
    panel.boxes["azure", "region"].setText("")
    panel.keys["azure"].click()
    assert not voices.has_key("azure") and not voices.VOICES["azure"].installed(win.settings)


def test_a_server_of_your_own_is_set_up_and_a_bad_address_refused(panel, win):  # noqa: F811
    panel.boxes["server", "url"].setText("http://speech.example.com")
    panel.keys["server"].click()
    assert "cannot be used" in panel.states["server"].text() and not voices.VOICES["server"].installed(win.settings)
    panel.boxes["server", "url"].setText("192.168.1.20:8880")
    panel.keys["server"].click()
    assert voices.VOICES["server"].installed(data.load_settings())
    assert ("server", "My own speech server (Your network)") in ui.choices(win.settings)


@pytest.mark.parametrize("height", [720, 480])
def test_the_keys_reach_everything_and_it_fits(win, height):  # noqa: F811
    win.resize(1280, height)
    QApplication.processEvents()
    panel = ui.build(win)
    panel.show()
    QApplication.processEvents()
    try:
        assert panel.height() < height and panel.width() < 1280 and panel.scroll.horizontalScrollBar().maximum() == 0
        seen = {QApplication.focusWidget()}
        for _ in range(len(panel.rows) + 2):
            press(win, Qt.Key.Key_Down)
            QApplication.processEvents()
            focus = QApplication.focusWidget()
            seen.add(focus)
            if focus is not panel.close_key:
                at = QRect(focus.mapTo(panel.scroll.viewport(), QPoint(0, 0)), focus.size())
                assert panel.scroll.viewport().rect().contains(at)
        assert seen == {w for held in panel.rows for w in held} and QApplication.focusWidget() is panel.close_key
        for label in panel.findChildren(QLabel):
            assert label.width() <= panel.width()
    finally:
        panel.close()
        panel.deleteLater()
    box = row(win)
    assert box.width() < 400
