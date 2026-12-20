"""Tests for ops_agent.satpass: TLE parsing, the built in SGP4 against Vallado's published check case,
passes and Doppler."""
import math
import os
import time

import pytest

from ops_agent import satlib, satpass

# Vallado et al. (2006) verification satellite 00005, with its published SGP4 results (km, km/s)
L1 = "1 00005U 58002B   00179.78495062  .00000023  00000-0  28098-4 0  4753"
L2 = "2 00005  34.2682 348.7242 1859667 331.7664  19.3264 10.82419157413667"
ISS1 = "1 25544U 98067A   24001.50000000  .00016717  00000-0  30000-3 0  9990"
ISS2 = "2 25544  51.6400 200.0000 0005000  90.0000 270.0000 15.50000000400000"


def _fix(line):
    return line[:68] + str(satlib.tle_checksum(line))


def test_parse_three_and_two_line():
    text = "ISS (ZARYA)\n%s\n%s\n%s\n%s\n" % (_fix(ISS1), _fix(ISS2), _fix(L1), _fix(L2))
    sats = satpass.parse_tles(text)
    assert [s[0] for s in sats] == ["ISS (ZARYA)", "00005"]
    good = _fix(ISS1)
    bad = good[:68] + str((int(good[68]) + 1) % 10)
    assert satpass.parse_tles("X\n%s\n%s\n" % (bad, _fix(ISS2))) == []
    assert len(satpass.parse_tles("X\n%s\n%s\n" % (bad, _fix(ISS2)), check=False)) == 1


def test_exp_field():
    assert satpass._exp_field(" 28098-4") == pytest.approx(0.28098e-4)
    assert satpass._exp_field("-11606-4") == pytest.approx(-0.11606e-4)
    assert satpass._exp_field(" 00000-0") == 0.0


@pytest.mark.parametrize("mins,r,v", [
    (0.0, (7022.46529266, -1400.08296755, 0.03995155), (1.893841015, 6.405893759, 4.534807250)),
    (360.0, (-7154.03120202, -3783.17682504, -3536.19412294), (4.741887409, -4.151817765, -2.093935425)),
])
def test_built_in_sgp4_matches_vallado(mins, r, v):
    ne = satpass._NearEarth(L1, L2)
    rr, vv = ne.propagate(mins)
    for a, b in zip(rr, r):
        assert a == pytest.approx(b, abs=1e-3)
    for a, b in zip(vv, v):
        assert a == pytest.approx(b, abs=1e-6)


def test_passes_and_doppler():
    sat = satpass.Satellite("ISS", _fix(ISS1), _fix(ISS2), use_package=False)
    assert sat.engine == "built in"
    start = sat.epoch
    ps = satpass.passes(sat, 53.38, -1.47, start=start, hours=24, min_el=0)
    assert 3 <= len(ps) <= 8
    for p in ps:
        assert p["aos"] < p["tca"] < p["los"]
        assert 0 < p["max_el"] <= 90
        assert 60 < p["secs"] < 900
        assert abs(satpass.look(sat, 53.38, -1.47, p["aos"])["el"]) < 0.2
    p = max(ps, key=lambda q: q["max_el"])
    f0 = 145800000
    up, shift_up = satpass.doppler_at(sat, f0, 53.38, -1.47, p["aos"] + 30)
    down, shift_down = satpass.doppler_at(sat, f0, 53.38, -1.47, p["los"] - 30)
    assert 1000 < shift_up < 4000 and -4000 < shift_down < -1000
    _, mid = satpass.doppler_at(sat, f0, 53.38, -1.47, p["tca"])
    assert abs(mid) < abs(shift_up)
    assert "ISS" in satpass.pass_words(p, now=p["aos"] - 600)
    assert sat.downlink()[1] == f0


def test_cache_age_and_find(tmp_path):
    path = tmp_path / "amateur.tle"
    path.write_text("ISS (ZARYA)\n%s\n%s\n" % (_fix(ISS1), _fix(ISS2)))
    now = time.time()
    os.utime(path, (now - 7200, now - 7200))
    c = satpass.TleCache(path=str(path), clock=lambda: now)
    assert c.file_age() == pytest.approx(7200, abs=2)
    assert "2.0 h" in c.words()
    assert c.find(25544)[0] == "ISS (ZARYA)"
    assert c.find("zarya")[1].startswith("1 25544")
    assert satpass.TleCache(path=str(tmp_path / "none")).words() == "no orbit data yet"
    sat = satpass.Satellite(*c.find(25544), use_package=False)
    assert "days old" in satpass.stale_words(sat, now=sat.epoch + 30 * 86400)


def test_deep_space_refused_without_package():
    gps1 = "1 24876U 97035A   24001.00000000  .00000000  00000-0  00000-0 0  9990"
    gps2 = "2 24876  55.5000 100.0000 0050000  50.0000 310.0000  2.00563000200000"
    with pytest.raises(satpass.SatError):
        satpass.Satellite("GPS", gps1, gps2, use_package=False)


@pytest.mark.parametrize("norad", [25544, 59051])
def test_refresh_preserves_active_pass_and_manual_offset(norad):
    from ops_gui.satpass_panel import carried_offset_hz

    start = 1760000000
    sat = satpass.Satellite(*satlib.made_up_tle("test", norad, start), use_package=False)
    passes = satpass.passes(sat, 52, 0, start=start, hours=12, min_el=10)
    original = max(passes, key=lambda p: p["max_el"])
    descent = original["los"] - 60
    assert 0 < satpass.look(sat, 52, 0, descent)["el"] < 10
    for now in (original["aos"] + 61.3, original["tca"] + 0.7, descent):
        refreshed, = satpass.passes(sat, 52, 0, start=now, hours=0.5, min_el=10)
        assert refreshed["aos"] == original["aos"]
        assert refreshed["los"] == original["los"]
        assert refreshed["max_el"] == original["max_el"]
        assert carried_offset_hz(original["id"], 1500, refreshed["id"]) == 1500


def test_continuously_visible_orbit_has_bounded_lookback(monkeypatch):
    from types import SimpleNamespace
    start = 1760000000
    samples = []

    def visible(sat, lat, lon, when, alt):
        samples.append(when)
        assert len(samples) < 150
        return {"el": 45, "az": 90}

    monkeypatch.setattr(satpass, "look", visible)
    sat = SimpleNamespace(name="test", norad=1)
    current, = satpass.passes(sat, 52, 0, start=start, hours=0.1)
    assert min(samples) >= start - 1800
    assert current["aos"] == start
