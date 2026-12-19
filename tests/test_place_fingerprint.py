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
