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
