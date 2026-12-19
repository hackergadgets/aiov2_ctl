import json
import os

from ops_agent import btnames


def setup_function(_):
    btnames.clear_cache()


def test_bundled_tables():
    d = btnames.load()
    assert d is btnames.load()
    assert len(d["co"]) > 3000 and "Vervloesem" in d["about"]
    assert btnames.company(0x004C).startswith("Apple")
    assert "Battery" in btnames.service(0x180F)
    assert btnames.service("0000180F-0000-1000-8000-00805F9B34FB") == btnames.service(0x180F)


def test_overrides_and_fallbacks(tmp_path):
    p = os.path.join(str(tmp_path), "n.json")
    with open(p, "w") as f:
        json.dump({"co": {"004c": "Apple, Inc.", "0001": "Nokia Mobile Phones Ltd"}, "svc": {"180F": "Battery Service"},
                   "svc128": {"00001523-1212-EFDE-1523-785FEABCD123": "Nordic LED"}}, f)
    assert btnames.company(0x004C, {0x004C: "Apple"}, path=p) == "Apple"
    assert btnames.company(0x004C, path=p) == "Apple, Inc."
    assert btnames.short_company(0x0001, path=p) == "Nokia Mobile Phone"  # 18 characters
    assert btnames.company(0x9999, path=p) == "company 0x9999"
    assert btnames.short_company(0x9999, path=p) == ""
    assert btnames.service(0x180F, path=p) == "Battery Service"
    assert btnames.service(0xFE00, path=p) == "member service 0xfe00"
    assert btnames.service(0x1234, path=p) == "0x1234"
    assert btnames.service("00001523-1212-efde-1523-785feabcd123", path=p) == "Nordic LED"


def test_missing_file(tmp_path):
    p = os.path.join(str(tmp_path), "none.json")
    assert btnames.company(5, path=p) == "company 0x0005"
    assert btnames.counts(path=p) == {"companies": 0, "services": 0, "services128": 0}


def _scan_report(**kw):
    base = {"addr": "11:22:33:44:55:66", "kind": "random (fixed)", "connectable": True, "rssi": -60}
    base.update(kw)
    return base


def test_bt_scan_names_from_the_sig_tables():
    import aiov2_ctl as a
    assert 0x0008 not in a.BT_COMPANIES and 0x1819 not in a.BT_SERVICES
    dev = a.BtScan().add(_scan_report(company=0x0008, services=[0x1819]), 1.0)
    assert dev["maker"] == "Motorola"
    assert dev["services"] == ["Location and Navigation"]


def test_bt_scan_overrides_win():
    import aiov2_ctl as a
    dev = a.BtScan().add(_scan_report(company=0x0075, services=[0x180F]), 1.0)
    assert dev["maker"] == a.BT_COMPANIES[0x0075] == "Samsung"
    assert dev["services"] == [a.BT_SERVICES[0x180F]]


def test_bt_scan_loads_the_tables_once(monkeypatch):
    import aiov2_ctl as a
    calls = []
    real = a._ops_agent_module
    monkeypatch.setattr(a, "_ops_agent_module", lambda name: calls.append(name) or real(name))
    scan = a.BtScan()
    for i in range(5):
        scan.add(_scan_report(addr="aa:00:00:00:00:%02x" % i, company=0x0008, services=[0x1819]), 1.0)
    assert calls == ["btnames"]


def test_bt_scan_falls_back_when_btnames_is_missing(monkeypatch):
    import aiov2_ctl as a
    monkeypatch.setattr(a, "_ops_agent_module", lambda name: None)
    dev = a.BtScan().add(_scan_report(company=0x0008, services=[0x1819, 0x180D]), 1.0)
    assert dev["maker"] == "company 0x0008"
    assert dev["services"] == ["0x1819", a.BT_SERVICES[0x180D]]


def test_bt_scan_falls_back_when_the_load_fails(monkeypatch):
    import aiov2_ctl as a

    class Broken:
        @staticmethod
        def load():
            raise OSError("gone")
    monkeypatch.setattr(a, "_ops_agent_module", lambda name: Broken)
    dev = a.BtScan().add(_scan_report(company=0x0008), 1.0)
    assert dev["maker"] == "company 0x0008"


def test_later_company_id_supersedes_public_address_vendor():
    import aiov2_ctl as a
    scan = a.BtScan(vendor=lambda addr: "Address vendor")
    scan.add(_scan_report(kind="public"), 1.0)
    first = scan.snapshot(1.0, "hci0", "passive")["devices"][0]
    dev = scan.add(_scan_report(kind="public", company=8, services=[0x1819]), 2.0)
    assert first["maker"] == "Address vendor" and first["services"] == []
    assert dev["maker"] == "Motorola" and dev["services"] == ["Location and Navigation"]
