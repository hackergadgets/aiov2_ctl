import gzip
import os

from ops_agent import macmakers


def _write(tmp_path, rows):
    p = os.path.join(str(tmp_path), "m.tsv.gz")
    with gzip.open(p, "wt", encoding="utf-8") as f:
        f.write("# test list, 2026-01-02\n# counts\n")
        for k, v in rows:
            f.write("%s\t%s\n" % (k, v))
    return p


def setup_function(_):
    macmakers.clear_cache()


def test_most_specific_block_wins(tmp_path):
    p = _write(tmp_path, [("001BC5", "IEEE Registration Authority"), ("001BC5009", "Tiny IoT Ltd"),
                          ("70B3D5", "IEEE Registration Authority"), ("A0BB3E", "Big Co"), ("A0BB3E1", "Mid Co")])
    assert macmakers.lookup("00:1b:c5:00:90:12", path=p) == "Tiny IoT Ltd"
    assert macmakers.lookup("a0-bb-3e-1f-00-00", path=p) == "Mid Co"
    assert macmakers.lookup("a0bb3e2f0000", path=p) == "Big Co"
    assert macmakers.lookup("70:b3:d5:ff:ff:ff", path=p) == ""          # split block, no sub-block known
    assert macmakers.block("00:1b:c5:00:90:12", path=p) == ("001BC5009", 36)
    assert macmakers.date(path=p) == "2026-01-02"
    assert "1 MA-L" not in macmakers.summary(path=p)


def test_locally_administered_and_junk(tmp_path):
    p = _write(tmp_path, [("02AAAA", "Nobody")])
    assert macmakers.lookup("02:aa:aa:00:00:00", path=p) == ""
    assert macmakers.lookup("", path=p) == ""
    assert macmakers.lookup(None, path=p) == ""


def test_falls_back_to_system_list(tmp_path):
    sysf = os.path.join(str(tmp_path), "oui.txt")
    with open(sysf, "w") as f:
        f.write("A0-BB-3E   (hex)\t\tSystem Co\n")
    missing = os.path.join(str(tmp_path), "nope.gz")
    assert macmakers.lookup("a0:bb:3e:00:00:01", path=missing, system=(sysf,)) == "System Co"
    assert macmakers.date(path=missing) == ""
    assert "missing" in macmakers.summary(path=missing)


def test_bundled_list_is_cached_and_real():
    a = macmakers.load()
    assert a is macmakers.load()
    assert len(a[6]) > 30000 and len(a[7]) > 1000 and len(a[9]) > 1000
    assert macmakers.date()
    assert macmakers.lookup("00:00:00:11:22:33") == "XEROX CORPORATION"
    pre9 = next(iter(a[9]))
    assert macmakers.lookup(pre9 + "000") == a[9][pre9]
