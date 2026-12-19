from ops_gui import place_fingerprint as pf


def snap(lat=51.5, lon=-0.1, wifi=(), bt=(), sdr=None, mode=3):
    return {
        "gps": {"data": {"fix": {"mode": mode, "lat": lat, "lon": lon} if mode else None}},
        "wifi": {"data": {"networks": [{"bssid": b, "ssid": s} for b, s in wifi]}},
        "bt": {"data": {"devices": [dict(addr=a, name=n, **({"addr_type": t} if t else {}))
                                    for a, n, t in bt]}},
        "sdr": {"data": sdr or {}},
    }


def test_summarise_keeps_identifiers_only_and_skips_random_bt():
    s = pf.summarise(snap(wifi=[("AA:BB", "Home")], bt=[("aa:01", "Watch", None), ("bb:02", "", "random")],
                          sdr={"mhz": 433.92, "floor": -90.0}))
    assert s == {"wifi": {"aa:bb": "Home"}, "bt": {"AA:01": "Watch"}, "sdr": {"433.9": -90.0}}


def test_differences_wait_for_learnt_visits_then_list_new():
    place = pf.new_place(51.5, -0.1, "Home")
    base = pf.summarise(snap(wifi=[("aa", "Home")], bt=[("01", "Watch", None)], sdr={"mhz": 100.0, "floor": -95}))
    assert pf.differences(place, base) == {"wifi": [], "bt": [], "sdr": []}
    pf.learn(place, base, 1)
    pf.learn(place, base, 2)
    visit = pf.summarise(snap(wifi=[("aa", "Home"), ("cc", "FreeWifi")], bt=[("01", "Watch", None), ("02", "", None)],
                              sdr={"mhz": 100.0, "floor": -85}))
    diff = pf.differences(place, visit)
    assert diff == {"wifi": ["FreeWifi"], "bt": ["02"], "sdr": [("100.0", 10.0)]}
    titles = [t for t, _b, _l in pf.notices(place, diff)]
    assert titles == ["New Wi-Fi at Home", "New Bluetooth at Home", "Noisier RF at Home"]


def test_store_round_trip_and_near(tmp_path):
    path = str(tmp_path / "fp.json")
    store = pf.Store(path)
    place = store.save_place(51.5, -0.1, "Home")
    pf.learn(place, pf.summarise(snap(wifi=[("aa", "x")])), 5)
    assert store.save()
    again = pf.Store(path)
    assert again.near(51.5005, -0.1)["name"] == "Home"
    assert again.near(51.6, -0.1) is None
    assert again.places[0]["wifi"]["aa"]["seen"] == 1


def test_store_tolerates_junk(tmp_path):
    path = tmp_path / "fp.json"
    path.write_text('{"places": [1, {"lat": "x"}, {"lat": 1, "lon": 2, "visits": true}]}')
    places = pf.Store(str(path)).places
    assert len(places) == 1 and places[0]["visits"] == 0


def test_watcher_compares_once_after_dwell_and_learns(tmp_path):
    store = pf.Store(str(tmp_path / "fp.json"))
    store.save_place(51.5, -0.1, "Office")
    w = pf.Watcher(store, dwell=60)
    usual = dict(wifi=[("aa", "Corp")])
    for visit in range(2):
        w.update(snap(lat=0, lon=0), visit * 1000)        # away
        assert w.update(snap(**usual), visit * 1000 + 1) == []
        assert w.update(snap(**usual), visit * 1000 + 70) == []   # not learnt yet: nothing to report
    w.update(snap(lat=0, lon=0), 5000)
    w.update(snap(wifi=[("aa", "Corp"), ("dd", "Pineapple")]), 5001)
    w.update(snap(mode=0), 5030)                          # lost fix keeps the visit
    out = w.update(snap(**usual), 5070)
    assert out and out[0][0] == "New Wi-Fi at Office" and "Pineapple" in out[0][1]
    assert w.update(snap(**usual), 5100) == []
    assert pf.Store(store.path).places[0]["visits"] == 3


def test_bad_store_is_not_overwritten(tmp_path):
    import pytest
    path = tmp_path / "damaged"
    path.write_text("{broken")
    store = pf.Store(path)
    with pytest.raises(OSError):
        store.save_place(52, 1)
    assert path.read_text() == "{broken"


def test_empty_and_lost_fix_never_teach_a_place(tmp_path):
    store = pf.Store(tmp_path / "places.json")
    place = store.save_place(51.5, -0.1, "Home")
    watcher = pf.Watcher(store, dwell=0)
    watcher.update(snap(), 1)
    watcher.update(snap(mode=0, wifi=[("ignore", "away")]), 2)
    assert place["visits"] == 0
    watcher.update(snap(wifi=[("one", "first")]), 3)
    assert list(place["wifi"]) == ["one"]
    store.forget(place)
    assert not pf.Store(store.path).places


def test_selected_place_uses_only_fresh_existing_readings(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication, QWidget, QMessageBox
    from unittest.mock import Mock
    from ops_agent import favourites
    from ops_gui import favourites_panel, survey, radio_snapshot
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.notifier = Mock()
    monkeypatch.setattr(pf, "store_path", lambda: str(tmp_path / "places"))
    panel, _, _ = favourites_panel.build_panel(win)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    panel._doc = {"groups": [{"id": "places", "name": "Places", "kind": "list",
                              "items": [favourites.place("Home", 51.5, -0.1)]}]}
    panel.refresh()
    watcher = panel.rf
    watcher.dwell = 0
    monkeypatch.setattr(pf.time, "time", lambda: 500)
    sample = snap()
    sample["wifi"] = {"state": "active", "age": 2, "data": {"survey_aps": survey.ap_rows(
        {"t": 500, "aps": [{"bssid": "recent", "last": 499}, {"bssid": "old", "last": 300}]})}}
    sample["bt"] = {"state": "idle", "age": 1, "data": {"devices": [{"addr": "old", "last": 499}]}}
    sample["sdr"] = {"state": "active", "age": 300, "data": {"floor": -89, "mhz": 140}}
    capture = Mock(return_value=sample)
    monkeypatch.setattr(radio_snapshot, "capture", capture)
    watcher.timer.timeout.emit()
    capture.assert_not_called()
    panel.rf_button.click()
    watcher.timer.timeout.emit()
    place = watcher.store.places[0]
    assert list(place["wifi"]) == ["recent"] and not place["bt"] and not place["sdr"]
    panel.rf_button.click()
    assert not watcher.store.places
    watcher.timer.stop()
    panel.close()
    win.close()
    app.processEvents()
