"""Exercise the IGA settings card without a browser or a real profile."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import data, iga, settings_sections


@pytest.fixture
def card(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QCheckBox, QLabel, QPushButton, QVBoxLayout, QWidget

    monkeypatch.setattr(iga, "user_folder", lambda: str(tmp_path))
    saved = {"iga_history": True, "iga_keep_site_data": True}
    monkeypatch.setattr(data, "load_settings", lambda: dict(saved))
    write = Mock(return_value=False)
    monkeypatch.setattr(data, "save_settings", write)
    win = SimpleNamespace(settings=dict(saved), say=Mock())
    page = QWidget()
    layout = QVBoxLayout(page)
    controls = {}

    def switch(changed):
        widget = QCheckBox(page)
        widget.clicked.connect(changed)
        return widget

    def choices(items, callback):
        return QWidget(page), {k: QPushButton(page) for k, _ in items}

    settings_sections.build_iga(win, lambda: (page, layout), lambda *_: layout, choices, switch,
                               lambda _, title, hint, widget: controls.update({title: widget}),
                               lambda text, *_: QLabel(text, page), lambda text: QPushButton(text, page))
    write.assert_not_called()
    yield controls, win, saved, write
    page.close()
    page.deleteLater()


@pytest.mark.parametrize("title,key", [("Remember visited pages", "iga_history"),
                                        ("Keep site logins and data", "iga_keep_site_data"),
                                        ("Clear the session on exit", "iga_clear_on_close")])
def test_failed_privacy_change_shows_stored_value(card, title, key):
    controls, win, saved, write = card
    previous = controls[title].isChecked()
    controls[title].click()
    write.assert_called_once()
    assert controls[title].isChecked() == win.settings[key] == previous
    assert "Could not confirm" in win.say.call_args.args[0]


def test_uncertain_write_uses_readback_without_rewriting(card):
    controls, win, saved, write = card
    write.side_effect = lambda settings: saved.update(settings) or False
    controls["Remember visited pages"].click()
    write.assert_called_once()
    assert not win.settings["iga_history"] and not controls["Remember visited pages"].isChecked()
    assert "Could not confirm" in win.say.call_args.args[0]


def test_each_action_clears_only_its_own_history(card, tmp_path):
    controls, win, _, _ = card
    standalone = tmp_path / "standalone"
    standalone.mkdir()
    for folder in (tmp_path, standalone):
        (folder / "history.json").write_text("[]")
        (folder / "bookmarks.json").write_text("[]")
    controls["IGA tab history"].click()
    assert not (tmp_path / "history.json").exists() and (standalone / "history.json").exists()
    controls["Standalone IGA history"].click()
    assert not (standalone / "history.json").exists()
    assert all((folder / "bookmarks.json").exists() for folder in (tmp_path, standalone))
    assert "Cleared" in win.say.call_args.args[0]


def test_linked_standalone_directory_cannot_clear_tab_history(card, tmp_path):
    controls, win, _, _ = card
    (tmp_path / "standalone").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / "history.json").write_text("[]")
    controls["Standalone IGA history"].click()
    assert (tmp_path / "history.json").exists()
    assert "Could not clear" in win.say.call_args.args[0]
