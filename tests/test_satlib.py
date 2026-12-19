# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""satlib with made-up orbits (converted from Spectral's test/sat/test_satlib.py)."""
import io
import os
import time

import pytest

from ops_agent import satlib

NOW = time.time()
T4 = satlib.made_up_tle("METEOR-M2 4", 59051, NOW - 2 * 86400)
T3 = satlib.made_up_tle("METEOR-M 2-3", 57166, NOW - 86400, raan=170.0)
TN = satlib.made_up_tle("NOAA 19", 33591, NOW)


@pytest.fixture
def tle_path(tmp_path):
    p = tmp_path / "w.tle"
    p.write_text("\n".join(TN + T4 + T3) + "\n")
    return str(p)


def test_made_up_lines_have_checksums():
    assert all(len(l) == 69 and int(l[68]) == satlib.tle_checksum(l) for l in T4[1:] + T3[1:])


def test_read_by_name_and_number(tle_path):
    tl = satlib.read_tle(tle_path)
    assert sorted(tl) == ["Meteor-M2 3", "Meteor-M2 4"]
    assert abs(satlib.tle_epoch_age(tl["Meteor-M2 4"][1], NOW) - 2.0) < 0.01


def test_compass_and_countdown():
    assert [satlib.compass(a) for a in (0, 44, 46, 180, 359)] == ["N", "NE", "NE", "S", "N"]
    assert satlib.countdown(0) == "now"
    assert satlib.countdown(240) == "in 4 min"
    assert satlib.countdown(3900) == "in 1 h 05 min"


def test_fetch_cached_kept_and_missing(tle_path, tmp_path):
    def boom(*a, **k):
        raise OSError("no network")
    assert satlib.fetch_tle(tle_path, opener=boom, max_age=3600)[2] == "cached"
    os.utime(tle_path, (NOW - 90000, NOW - 90000))
    p, age, how = satlib.fetch_tle(tle_path, opener=boom, max_age=3600)
    assert p == tle_path and how.startswith("kept the last") and age > 80000
    p, age, how = satlib.fetch_tle(str(tmp_path / "none.tle"), opener=boom)
    assert p is None and how.startswith("no orbit data")


def test_fetch_writes_and_rejects_junk(tmp_path):
    good = ("\n".join(TN + T4 + T3) + "\n").encode()

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()
    path = str(tmp_path / "sub" / "w.tle")
    assert satlib.fetch_tle(path, opener=lambda r, timeout: Resp(b"<html>")) [2].startswith("no orbit data")
    p, age, how = satlib.fetch_tle(path, opener=lambda r, timeout: Resp(good))
    assert how == "fetched" and sorted(satlib.read_tle(p)) == ["Meteor-M2 3", "Meteor-M2 4"]


def test_satdump_argv_is_capped_and_niced():
    argv = satlib.satdump_command("meteor_m2-x_lrpt", "/tmp/x", samplerate=2_400_000, gain_db=30)
    assert argv[:3] == ["nice", "-n", "10"] and argv[argv.index("--samplerate") + 1] == "1000000"
    with pytest.raises(ValueError):
        satlib.satdump_command("x; rm -rf /", "/tmp/x")


def test_pass_cache_computes_once_a_day():
    calls = []

    def fake(tles, lat, lon, start, hours, min_el):
        calls.append(start)
        return [{"sat": "Meteor-M2 4", "aos": start + 50000, "los": start + 50600}]
    c = satlib.PassCache(compute=fake)
    day0 = (NOW // 86400) * 86400
    assert len(c.get({}, 53.38, -1.47, "a", now=day0 + 100)) == 1
    c.get({}, 53.38, -1.47, "a", now=day0 + 200)
    assert len(calls) == 1
    assert c.get({}, 53.38, -1.47, "a", now=day0 + 60000) == []
    c.get({}, 53.38, -1.47, "b", now=day0 + 300)
    assert len(calls) == 2


def test_passes(tle_path):
    pytest.importorskip("ephem")
    tl = satlib.read_tle(tle_path)
    ps = satlib.passes(tl, 53.38, -1.47, start=NOW, hours=24, min_el=10)
    assert len(ps) >= 6 and all(ps[i]["aos"] <= ps[i + 1]["aos"] for i in range(len(ps) - 1))
    assert all(p["aos"] < p["tca"] < p["los"] and 300 < p["secs"] < 1200 and 10 <= p["max_el"] <= 90 for p in ps)
    assert {p["dir"] for p in ps} == {"north to south", "south to north"}
    assert all(p["freq"] == 137900000 and p["pipeline"] == "meteor_m2-x_lrpt" for p in ps)
    assert all(p["note"] for p in ps if p["sat"] == "Meteor-M2 3")
    hi = satlib.passes(tl, 53.38, -1.47, start=NOW, hours=24, min_el=40)
    assert 0 < len(hi) < len(ps)
    assert satlib.pass_words(ps[0], now=NOW)
