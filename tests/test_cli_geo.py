"""Tests for the headless geo CLI (satpasses, tiles, gps-time): argument parsing, output formatting
and the main dispatch, all with gpsd, the network and chrony faked, so no fix, no server and no chrony
are needed."""
import json

import pytest

from ops_agent import cli_geo
from ops_agent.cli_geo import CliError


@pytest.mark.parametrize("cache", ["fresh", "absent", "expired", "invalid"])
def test_weather_without_ephem_uses_only_verified_cache(monkeypatch, tmp_path, cache):
    from ops_agent import satlib, satpass
    now = 1760000000
    path = tmp_path / "weather.tle"
    monkeypatch.setattr(satlib, "TLE_FILE", str(path))
    monkeypatch.setattr(satlib, "have_ephem", lambda: False)
    monkeypatch.setattr(satlib, "fetch_tle", lambda *a, **kw: pytest.fail("unexpected download"))
    monkeypatch.setattr(satpass.TleCache, "refresh", lambda self: None)
    epoch = now - 3 * 86400 if cache == "expired" else now
    tle = satlib.made_up_tle("Meteor-M2 4", 59051, epoch)
    monkeypatch.setattr(satpass.TleCache, "sats", lambda self: [tle])
    if cache != "absent":
        path.write_text("bad" if cache == "invalid" else "\n".join(tle) + "\n")
    deps = _deps(satpass=satpass, satlib=satlib, now=lambda: now,
                 acquire_fix=lambda *_: {"lat": 52, "lon": 0, "alt": 123})
    result = cli_geo._do_satpasses({"hours": 12}, deps)
    text = cli_geo.format_satpasses(result)
    if cache != "fresh":
        assert not result["passes"]
        assert "python3-ephem" in text and "Meteor-M" in text
        return
    expected = satpass.passes(satpass.Satellite(*tle, use_package=False), 52, 0, start=now,
                              hours=12, min_el=10, alt_m=123)
    assert expected and [p["id"] for p in result["passes"]] == [p["id"] for p in expected]
    assert "SGP4" in text and "LRPT" in text and "skipped" not in text
    for row in result["passes"]:
        assert row["freq"] == 137900000 and row["pipeline"] == "meteor_m2-x_lrpt"
        assert row["day"] is None and "infrared" not in row["words"]


def test_weather_keeps_ephem_results(monkeypatch):
    from ops_agent import satlib
    monkeypatch.setattr(satlib, "have_ephem", lambda: True)
    monkeypatch.setattr(satlib, "fetch_tle", lambda **kw: None)
    monkeypatch.setattr(_FakeSatMod, "meteor_status", lambda self, now: ([("Meteor", "1", "2")], ""), raising=False)
    monkeypatch.setattr(satlib, "passes", lambda *a, **kw: [{"day": True}])
    monkeypatch.setattr(satlib, "pass_words", lambda p, start: "daylight")
    notes = []
    rows = cli_geo._weather_passes(_deps(satlib=satlib), 52, 0, 1000, 12, notes)
    assert rows == [{"day": True, "words": "daylight", "mode": "LRPT"}] and not notes


# ---- argument parsing ----------------------------------------------------------------------------

def test_parse_satpasses_defaults():
    assert cli_geo.parse_satpasses([]) == {"hours": cli_geo.SATPASS_DEFAULT_HOURS, "json": False}


def test_parse_satpasses_hours_and_json():
    assert cli_geo.parse_satpasses(["--hours", "6", "--json"]) == {"hours": 6.0, "json": True}


@pytest.mark.parametrize("bad", ["0", "-3", "oops", "500"])
def test_parse_satpasses_rejects_bad_hours(bad):
    with pytest.raises(CliError):
        cli_geo.parse_satpasses(["--hours", bad])


def test_parse_satpasses_rejects_extra():
    with pytest.raises(CliError):
        cli_geo.parse_satpasses(["--wat"])


def test_parse_tiles_status():
    assert cli_geo.parse_tiles(["status", "--json"]) == {"sub": "status", "json": True}


def test_parse_tiles_download_bbox_and_default_zoom():
    opts = cli_geo.parse_tiles(["download", "--bbox", "-1.5,53.3,-1.3,53.5"])
    assert opts["sub"] == "download"
    assert opts["bbox"] == (-1.5, 53.3, -1.3, 53.5)
    assert opts["zooms"] == list(range(cli_geo.DEFAULT_ZOOMS[0], cli_geo.DEFAULT_ZOOMS[1] + 1))


def test_parse_tiles_download_zoom_range_and_single():
    assert cli_geo.parse_tiles(["download", "--bbox", "0,0,1,1", "--zoom", "11-13"])["zooms"] == [11, 12, 13]
    assert cli_geo.parse_tiles(["download", "--bbox", "0,0,1,1", "--zoom", "12"])["zooms"] == [12]


def test_parse_tiles_download_needs_bbox():
    with pytest.raises(CliError):
        cli_geo.parse_tiles(["download"])


@pytest.mark.parametrize("bbox", ["1,2,3", "a,b,c,d", "1,1,0,2", "0,0,200,2"])
def test_parse_tiles_rejects_bad_bbox(bbox):
    with pytest.raises(CliError):
        cli_geo.parse_tiles(["download", "--bbox", bbox])


def test_parse_tiles_unknown_sub():
    with pytest.raises(CliError):
        cli_geo.parse_tiles(["frobnicate"])


def test_parse_gpstime():
    assert cli_geo.parse_gpstime([]) == {"apply": False, "json": False, "pps": False}
    assert cli_geo.parse_gpstime(["--apply", "--json"]) == {"apply": True, "json": True, "pps": False}


# ---- output formatting ---------------------------------------------------------------------------

def test_format_satpasses_no_fix_lists_downlinks():
    text = cli_geo.format_satpasses({"hours": 24.0, "fix": None, "passes": [],
                                     "notes": ["Known amateur downlinks:", "  ISS: 145.8000 MHz FM"]})
    assert "No GPS fix" in text
    assert "145.8000 MHz" in text


def test_format_satpasses_with_passes():
    text = cli_geo.format_satpasses({
        "hours": 2.0, "fix": {"lat": 53.4, "lon": -1.4, "alt_m": 0.0}, "notes": [],
        "passes": [{"words": "ISS in 10 min: up to 42 deg, N to S, 6 min", "freq": 145800000, "mode": "FM"}]})
    assert "53.4000, -1.4000" in text
    assert "ISS in 10 min" in text
    assert "145.8000 MHz FM" in text


def test_format_tiles_download():
    text = cli_geo.format_tiles_download({"fetched": 120, "cached": 30, "failed": 2, "stopped": False,
                                          "size_bytes": 5 * 1024 * 1024})
    assert "Downloaded 120 tiles" in text
    assert "30 already cached" in text
    assert "2 failed" in text
    assert "5.0 MiB" in text


def test_format_tiles_status():
    text = cli_geo.format_tiles_status({"cache_dir": "/c", "tiles": 40, "size_bytes": 1024 * 1024,
                                        "max_bytes": 512 * 1024 * 1024, "offline": False})
    assert "/c" in text and "40 tiles" in text and "1.0 MiB of 512.0 MiB" in text


def test_format_gpstime_missing_chrony():
    assert "chronyc is not available" in cli_geo.format_gpstime({"have_chrony": False})


def test_format_gpstime_synced():
    text = cli_geo.format_gpstime({"have_chrony": True, "summary": "Synchronised to PPS (GPS)",
                                   "offset_s": 1.2e-6,
                                   "stratum": 1, "selected": {"name": "PPS", "stratum": 0}})
    assert "Synchronised to PPS" in text
    assert "stratum 1" in text
    assert "1.2 us" in text


# ---- main dispatch with faked backends -----------------------------------------------------------

class _FakeCache:
    def __init__(self, allow=True):
        self.cache_dir = "/tmp/tiles"
        self.max_bytes = 512 * 1024 * 1024
        self.offline = False
        self.upstream = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
        self._allow = allow
        self._size = 2 * 1024 * 1024

    def size(self):
        return self._size

    def _files(self):
        return iter([("a", 1, 0), ("b", 1, 0)])

    def download_area(self, bbox, zooms):
        if not self._allow:
            raise PermissionError("This tile server does not allow bulk downloads.")
        self._size = 3 * 1024 * 1024
        return cli_geo_result()


def cli_geo_result():
    from ops_agent import tiles
    return tiles.DownloadResult(fetched=4, cached=1, failed=0, stopped=False)


def _deps(**kw):
    base = dict(acquire_fix=lambda s, c: None, make_tilecache=lambda: _FakeCache(),
                satpass=_FakeSatMod(), satlib=_FakeSatlib(), gpstime=_FakeGpstime(),
                sleep=lambda s: None, clock=lambda: 0.0, now=lambda: 1000.0)
    base.update(kw)
    return cli_geo.Deps(**base)


class _FakeSatMod:
    DOWNLINKS = {25544: ("ISS", 145800000, "FM voice")}

    class SatError(Exception):
        pass


class _FakeSatlib:
    def have_ephem(self):
        return False


class _FakeGpstime:
    def read_fragment(self):
        return None

    def fragment_text(self, fragment):
        return "No GPS time fragment on disk"

    def read_status(self):
        return {}, []


def _capture():
    out = []
    return out, out.append


def test_main_rejects_unknown_flag():
    errs, emit = _capture()
    assert cli_geo.main(["--nope"], deps=_deps(), out=lambda m: None, err=emit) == 2


def test_main_satpasses_no_fix_json():
    outs, emit = _capture()
    code = cli_geo.main(["--satpasses", "--json"], deps=_deps(), out=emit, err=lambda m: None)
    assert code == 0
    payload = json.loads(outs[0])
    assert payload["fix"] is None
    assert payload["passes"] == []
    assert any("145.8000 MHz" in n for n in payload["notes"])


def test_main_tiles_status_json():
    outs, emit = _capture()
    code = cli_geo.main(["--tiles", "status", "--json"], deps=_deps(), out=emit, err=lambda m: None)
    assert code == 0
    payload = json.loads(outs[0])
    assert payload["tiles"] == 2
    assert payload["size_bytes"] == 2 * 1024 * 1024


def test_main_tiles_download_bulk_refused_fails_closed():
    errs, emit = _capture()
    deps = _deps(make_tilecache=lambda: _FakeCache(allow=False))
    code = cli_geo.main(["--tiles", "download", "--bbox", "0,0,0.1,0.1", "--zoom", "10"],
                        deps=deps, out=lambda m: None, err=emit)
    assert code == 1
    assert "does not allow bulk downloads" in errs[0]


def test_main_tiles_download_ok():
    outs, emit = _capture()
    code = cli_geo.main(["--tiles", "download", "--bbox", "0,0,0.1,0.1", "--zoom", "10", "--json"],
                        deps=_deps(), out=emit, err=lambda m: None)
    assert code == 0
    assert json.loads(outs[0])["fetched"] == 4


def test_main_gpstime_missing_chrony_text():
    outs, emit = _capture()
    code = cli_geo.main(["--gps-time"], deps=_deps(), out=emit, err=lambda m: None)
    assert code == 0
    assert "chronyc is not available" in outs[0]


def test_gpstime_errors_and_explicit_pps(monkeypatch):
    from ops_agent import gpstime
    outs, emit = _capture()
    args = ["--gps-time", "--apply"]
    assert cli_geo.main(args, deps=_deps(), out=emit) == 1
    assert cli_geo.main(["--gps-time", "--pps"], deps=_deps(), err=emit) == 2
    monkeypatch.setattr(gpstime, "read_fragment", lambda: None)
    monkeypatch.setattr(gpstime, "read_status", lambda: ({"stratum": 1}, []))
    monkeypatch.setattr(gpstime, "detect_pps", lambda: None)
    calls = []
    monkeypatch.setattr(gpstime, "apply_fragment", lambda text: (calls.append(text) is not None, "failed"))
    deps = _deps(gpstime=gpstime)
    assert cli_geo.main(args + ["--pps"], deps=deps, err=emit) == 1
    assert not calls
    assert cli_geo.main(args + ["--json"], deps=deps, out=emit) == 1
    assert "SHM 1" in calls.pop() and json.loads(outs[-1])["applied"] is False
    monkeypatch.setattr(gpstime, "detect_pps", lambda: gpstime.PPS_DEVICE)
    assert cli_geo.main(args + ["--pps"], deps=deps, out=emit) == 1
    assert "PPS /dev/pps0" in calls.pop()


def test_gpstime_cli_preserves_only_written_client_rules(tmp_path, monkeypatch):
    from ops_agent import gpstime
    config = tmp_path / "ops-agent-gps.conf"
    original = gpstime.build_fragment(allow_networks=["10.2.0.0/24"], adapter="usb0")
    config.write_text(original)
    read = gpstime.read_fragment
    monkeypatch.setattr(gpstime, "read_fragment", lambda: read(config))
    monkeypatch.setattr(gpstime, "read_adapter_networks", lambda: pytest.fail("unexpected adapter read"))
    monkeypatch.setattr(gpstime, "read_status", lambda: ({"stratum": 1}, []))
    calls = []
    monkeypatch.setattr(gpstime, "apply_fragment", lambda text: (calls.append(text) is None, "ok"))
    outs, emit = _capture()
    deps = _deps(gpstime=gpstime)
    args = ["--gps-time", "--apply"]
    assert cli_geo.main(args, deps=deps, out=emit) == 0
    assert calls == [original] and "usb0" in outs[-1] and "10.2.0.0/24" in outs[-1]
    config.write_text("custom rules\n")
    assert cli_geo.main(args, deps=deps, err=emit) == 1
    changes = iter([None, {"adapter": "usb0", "networks": [], "pps": None}])
    monkeypatch.setattr(gpstime, "read_fragment", lambda: next(changes))
    assert cli_geo.main(args, deps=deps, err=emit) == 1
    assert calls == [original]


@pytest.mark.parametrize("ok", [True, False])
def test_gpstime_apply_does_not_reuse_previous_clock(monkeypatch, ok):
    from ops_agent import gpstime

    previous = ({"stratum": 1, "offset_s": 0.001}, [{"mode": "#", "state": "*", "name": "PPS"}])
    after = ({"stratum": 3, "offset_s": 0.002}, [{"mode": "^", "state": "*", "name": "ntp"}])
    readings = iter([previous, after if ok else ({}, [])])
    monkeypatch.setattr(gpstime, "read_status", lambda: next(readings))
    monkeypatch.setattr(gpstime, "read_fragment", lambda: None)
    monkeypatch.setattr(gpstime, "apply_fragment", lambda text: (ok, "applied" if ok else "restart failed"))
    result = cli_geo._do_gpstime({"apply": True}, _deps(gpstime=gpstime))
    text = cli_geo.format_gpstime(result)
    assert "PPS" not in text and result["applied"] is ok
    if ok:
        assert result["stratum"] == 3 and result["offset_s"] == 0.002 and "ntp" in text
    else:
        assert result["stratum"] is result["offset_s"] is result["selected"] is None
        assert "restart failed" in text and "no status" in text
