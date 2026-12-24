import gzip
import os

from unittest.mock import Mock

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


def test_system_miss_and_bad_addresses(tmp_path):
    p = _write(tmp_path, [("A0BB3E", "Big Co"), ("001BC5", macmakers.SPLIT)])
    system = tmp_path / "oui.csv"
    system.write_text("MA-L,001BC5,Wrong parent\nMA-L,18C7A1,System Co\nMA-L,101112,IEEE Registration Authority\n")
    assert macmakers.lookup("18c7.a1ff.2211", p, (system,)) == "System Co"
    assert macmakers.lookup("001bc5112233", p, (system,)) == ""
    assert macmakers.lookup("101112112233", p, (system,)) == ""
    for bad in ("A0BB3E", "A0BB3E112233zz", "000000000000", "01:00:5e:11:22:33", 42):
        assert macmakers.lookup(bad, p, (system,)) == ""
        assert macmakers.block(bad, p) == ("", 0)


def test_partial_bundle_still_uses_specific_blocks(tmp_path):
    p = _write(tmp_path, [("001BC5009", "Small Co")])
    assert macmakers.lookup("001BC5009ABC", p, ()) == "Small Co"
    assert "1 MA-S/IAB" in macmakers.summary(p)


def test_local_builder_is_reproducible_and_keeps_good_output(tmp_path):
    import pytest
    from ops_agent.data import build_macmakers as build
    for file, prefix in (("oui.csv", "001bc5"), ("mam.csv", "001bc51"),
                         ("oui36.csv", "001bc5123"), ("iab.csv", "001bc5456")):
        (tmp_path / file).write_text(f'Registry,Assignment,Organisation,Address\nTest,{prefix},"{file}, Ltd",private\n')
    out = tmp_path / "out.gz"
    build.main(tmp_path, out, "2026-01-02")
    good = out.read_bytes()
    assert "private" not in gzip.decompress(good).decode()
    assert macmakers.date(out) == "2026-01-02"
    assert macmakers.lookup("00:1b:c5:12:34:56", out) == "oui36.csv, Ltd"
    build.main(tmp_path, out, "2026-01-02")
    assert out.read_bytes() == good
    (tmp_path / "mam.csv").write_text("not data")
    with pytest.raises(ValueError, match="mam.csv"):
        build.main(tmp_path, out, "2026-01-02")
    assert out.read_bytes() == good


def test_a_list_that_could_not_be_opened_once_is_read_the_next_time(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", Mock(side_effect=OSError("too many open files")))
        assert macmakers.load()[6] == {}
    assert macmakers.lookup("00:00:00:11:22:33") == "XEROX CORPORATION"
