"""FM named presets are only shown where they are true (#524)."""
import pytest

from ops_agent import favourites, fm_stations, fmradio, preferences, sdr


@pytest.fixture
def stores(monkeypatch, tmp_path):
    monkeypatch.setattr(favourites, "FAVOURITES_PATH", str(tmp_path / "shared.json"))
    monkeypatch.setattr(favourites, "FM_FAVOURITES_PATH", str(tmp_path / "legacy.json"))
    monkeypatch.setattr(favourites, "STATIONS_PATH", str(tmp_path / "stations.json"))
    monkeypatch.setattr(preferences, "PREFERENCES_DIR", str(tmp_path))
    monkeypatch.setattr(preferences, "PREFERENCES_PATH", str(tmp_path / "preferences.json"))
    return tmp_path


def engine():
    e = sdr.SDR.__new__(sdr.SDR)
    e.spectrum = [0.0] * 8
    e.spectrum_center_mhz = 98.0
    e.freq_mhz = 98.0
    e.sample_rate = 2.4e6
    return e


def test_fresh_install_names_nothing(stores):
    e = engine()
    assert e.FM_PRESETS == []
    assert e.fm_station_name(98.8) is None
    assert fmradio.FavouritesStore().load() == []
    assert not fm_stations.builtin_enabled()


def test_unnamed_frequency_shows_as_the_frequency():
    assert fm_stations.frequency_label(98.8) == "98.8 MHz"
    assert fm_stations.step_list([("", 93.2)]) == [("93.2 MHz", 93.2)]


def test_saved_stations_step_first_then_last_scan(stores):
    store = fmradio.FavouritesStore()
    store.add(101.1, "Mine")
    store.add(89.3, "")
    e = engine()
    e.fm_scan_found = [95.0, 101.1, 104.4]
    assert e.FM_PRESETS == [("89.3 MHz", 89.3), ("Mine", 101.1), ("95 MHz", 95.0), ("104.4 MHz", 104.4)]
    assert e.fm_station_name(101.1) == "Mine"
    assert e.fm_station_name(101.2) is None          # a neighbouring channel never borrows a name
    assert e.fm_station_name(89.3) is None


def test_scan_never_borrows_a_name_from_a_nearby_channel(stores, monkeypatch):
    monkeypatch.setattr(sdr, "raster_stations", lambda *a, **k: [{"freq_mhz": 98.9, "db": 20.0}])
    e = engine()
    found = e._station_peaks({"name": "FM BC", "raster_mhz": 0.1}, 87.5, 108.0, 5)
    assert found[0]["preset"] is None
    assert e.fm_scan_found == [98.9]


def test_builtin_set_is_optional_labelled_and_saved(stores):
    assert "London" in fm_stations.BUILTIN_SET["label"]
    assert fm_stations.set_builtin_enabled(True)
    assert fm_stations.builtin_enabled()
    e = engine()
    assert e.fm_station_name(98.8) == "Radio 1"
    assert ("Radio 1", 98.8) in e.FM_PRESETS
    assert fm_stations.set_builtin_enabled(False)
    e.forget_fm_names()
    assert e.FM_PRESETS == []


def test_saved_name_wins_over_builtin(stores):
    fmradio.FavouritesStore().add(98.8, "Local One")
    fm_stations.set_builtin_enabled(True)
    e = engine()
    assert e.fm_station_name(98.8) == "Local One"
    assert e.FM_PRESETS[0] == ("Local One", 98.8)


def test_existing_saved_presets_untouched(stores):
    doc = favourites.load()
    favourites.set_fm_presets(doc, [{"n": "Old", "f": 99_900_000, "m": "wfm"}])
    favourites.save(doc)
    assert fmradio.FavouritesStore().load() == [{"f": 99.9, "n": "Old"}]


def test_remembered_wfm_station_counts_as_saved():
    doc = {"groups": [{"id": "stations", "kind": "stations", "stations": [
        {"mhz": 97.1, "name": "Heard", "modulation": "WFM"},
        {"mhz": 27.6, "name": "CB", "modulation": "NFM"}]}]}
    assert fm_stations.saved_stations(doc) == [("Heard", 97.1)]


def test_tune_to_preset_only_names_true_stations(stores):
    calls = []
    e = engine()
    e.active = True
    e.set_modulation = lambda *a, **k: calls.append(a)
    e.request_tune = lambda mhz, recenter=True: calls.append(mhz)
    e.fm_scan_found = [92.0, 96.0]
    e.freq_mhz = 92.0
    assert e.tune_to_preset(1) == ("96 MHz", 96.0)
    assert e.preset_name is None


def test_a_second_quick_press_goes_on_from_the_first(stores):
    e = engine()
    e.active, e.fm_scan_found, e.freq_mhz = True, [92.0, 96.0, 99.0], 92.0
    e.set_modulation = lambda *a, **k: None
    e.request_tune = lambda mhz, recenter=True: setattr(e, "pending_freq", mhz)
    assert [e.tune_to_preset(1)[1] for _ in range(2)] == [96.0, 99.0] and e.tune_to_preset(-1)[1] == 96.0
