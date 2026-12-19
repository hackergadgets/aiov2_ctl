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
