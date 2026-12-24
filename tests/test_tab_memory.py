"""Ordinary tabs retain their place through optional rail changes and failed saves."""
import json
from unittest.mock import Mock

from ops_gui import data


def test_hide_move_and_restore():
    saved = ["Home", "Radio", "GPS", "Power"]
    visible = ["Power", "Home", "Settings"]
    remembered = data.remember_order(visible, saved)
    assert remembered == ["Power", "Radio", "GPS", "Home", "Settings"]
    assert data.apply_order(visible, remembered) == visible
    assert data.apply_order(["Home", "Settings", "Radio", "Power", "GPS"], remembered) == remembered


def test_damaged_order_does_not_duplicate_slots():
    visible = ["Files", "Power", "Home"]
    assert data.remember_order(visible, None) == visible
    bad = [None, "Home", "Files", "Home", {}, "GPS", "GPS", "Power"]
    assert data.remember_order(visible, bad) == ["Files", "Power", "GPS", "Home"]


def test_a_renamed_tab_keeps_its_place_and_its_shortcut(tmp_path):
    from ops_gui import local_chat, shortcuts_panel

    path = tmp_path / "settings.json"
    slots = ["GPS", "Local chat", "", "Map", "Radio", "Files", "Media", "Apps", "Settings"]
    old = {"tab_order": ["Home", "Local chat", "GPS", None], "shortcut_slots": slots, "note": ["Local chat"]}
    path.write_text(json.dumps(old))
    got = data.load_settings(path)
    assert got["tab_order"] == ["Home", local_chat.TAB, "GPS", None]
    assert got["note"] == ["Local chat"] and old["tab_order"][1] == "Local chat"
    names = ["Home", "GPS", "Local AI"]
    assert data.apply_order(names, got["tab_order"]) == ["Home", "Local AI", "GPS"]
    assert shortcuts_panel.slots(got, names) == ["GPS", "Local AI", *slots[2:]]
    path.write_text("damaged")                              # the recovery copy still has the old name
    assert data.load_settings(path) == got


def test_failed_move_warns_and_keeps_selection_and_saved_layout(offline_layout, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from ops_gui import app

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    saved = ["Home", "Radio", "Power", "Settings", "Help"]
    assert data.save_settings({"tab_order": saved, "guided_tour_seen": True, "theme": "dark", "radio_tab": False})
    qt = QApplication.instance() or QApplication([])
    win = app.build_window()
    try:
        win.show()
        qt.processEvents()
        current = win.tabs.currentWidget()
        assert "Radio" not in win.names
        order = list(win.names)
        win.say = Mock()
        with monkeypatch.context() as patch:
            patch.setattr(data, "save_settings", Mock(return_value=False))
            win.tabs.tabBar().moveTab(1, 2)
        assert any("tab order" in call.args[0] for call in win.say.call_args_list)
        assert win.tabs.currentWidget() is current
        assert win.names[2] == order[1] and win.names[1] == order[2]
        assert data.load_settings()["tab_order"] == saved
        win.tabs.tabBar().moveTab(2, 1)
        assert win.names == order
        assert data.load_settings()["tab_order"][1] == "Radio"
    finally:
        offline_layout(win)
