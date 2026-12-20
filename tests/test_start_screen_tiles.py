"""#15: a chosen start screen and a chosen set of Home tiles."""
from ops_gui import app, home_panel


def test_start_screen_defaults_to_first_tab():
    names = ["Home", "Wi-Fi", "Settings"]
    assert app.start_screen_index(names, None) is None
    assert app.start_screen_index(names, "Wi-Fi") == 1
    assert app.start_screen_index(names, "Settings") == 2


def test_start_screen_falls_back_when_tab_missing():
    assert app.start_screen_index(["Home", "Settings"], "LoRa") is None
    assert app.start_screen_index([], "Home") is None
    assert app.start_screen_index(["Home"], 3) is None


def test_open_start_screen_is_called_before_pages_load():
    import inspect
    source = inspect.getsource(app.build_window)
    assert source.index("self.open_start_screen()") < source.index("self.lazy_pages_ready = True")


def test_shown_tile_names_hides_without_reordering():
    names = ("Home", "Wi-Fi", "Bluetooth", "LoRa", "GPS", "SDR", "Satellites")
    assert home_panel.shown_tile_names(names, None) == names
    assert home_panel.shown_tile_names(names, "garbage") == names
    assert home_panel.shown_tile_names(names, ["Bluetooth", "SDR"]) == ("Home", "Wi-Fi", "LoRa", "GPS", "Satellites")


class _Seeker:
    active = scanning = False


def test_hidden_tiles_drop_out_of_feature_tiles():
    radio = {k: {"state": "idle"} for k in ("wifi", "bt", "mesh", "gps", "sdr")}
    names = home_panel.shown_tile_names(home_panel.HOME_TILES, ["GPS"])
    tiles = home_panel.feature_tiles(radio, names, seeker=_Seeker())
    assert tuple(t[0] for t in tiles) == ("Wi-Fi", "Bluetooth", "LoRa", "SDR", "Satellites")
    every = home_panel.feature_tiles(radio, home_panel.shown_tile_names(home_panel.HOME_TILES, None), seeker=_Seeker())
    assert tuple(t[0] for t in every) == home_panel.HOME_TILES


def test_home_preferences_retry_after_unconfirmed_save(offline_layout, tmp_path, monkeypatch):
    from unittest.mock import Mock
    from PyQt6.QtWidgets import QComboBox
    from ops_gui import data

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    initial = {"start_screen": "Home", "guided_tour_seen": True, "theme": "dark",
               home_panel.HIDDEN_TILES_KEY: ["GPS"]}
    assert data.save_settings(initial)
    win = app.build_window()
    try:
        win.tabs.setCurrentIndex(list(win.names).index("Settings"))
        page = win.pages["Settings"]
        start = next(b for b in page.findChildren(QComboBox) if b.accessibleName() == "Start screen")
        tile = next(b for b in page.findChildren(type(win.power_page.auto_switch)) if b.accessibleName() == "GPS")
        assert start.currentData() == "Home" and not tile.isChecked()
        target = start.findData("Settings")
        assert target >= 0
        save = Mock(return_value=False)
        say = Mock()
        real_save = data.save_settings
        with monkeypatch.context() as patch:
            patch.setattr(data, "save_settings", save)
            patch.setattr(win, "say", say)
            start.setCurrentIndex(target)
            tile.click()
            assert start.currentData() == win.flag("start_screen") == "Home"
            assert not tile.isChecked() and win.flag(home_panel.HIDDEN_TILES_KEY) == ["GPS"]
            assert save.call_count == say.call_count == 2
            save.side_effect = real_save
            start.setCurrentIndex(target)
            tile.click()
            assert save.call_count == 4 and say.call_count == 2
            assert start.currentData() == "Settings" and tile.isChecked()
        saved = data.load_settings()
        assert saved["start_screen"] == "Settings"
        assert saved[home_panel.HIDDEN_TILES_KEY] == []
        assert saved["theme"] == "dark"
    finally:
        offline_layout(win)
