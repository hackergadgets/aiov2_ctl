"""Exercise both prediction paths with synthetic orbits and no receiver or network."""
import io
from types import SimpleNamespace

import pytest

from ops_agent import cli_geo, satlib, satpass


@pytest.mark.parametrize("case", ["old", "broken", "working", "bad_download", "broken_import"])
def test_ephem_keeps_weather_validation(case, tmp_path, monkeypatch):
    now = 1760000000
    path = tmp_path / "weather.tle"
    epoch = now - 3 * 86400 if case == "old" else now
    tle = satlib.made_up_tle("Meteor-M2 4", 59051, epoch)
    original = "\n".join(tle) + "\n"
    path.write_text(original)
    monkeypatch.setattr(satlib, "TLE_FILE", str(path))
    def available():
        if case == "broken_import":
            raise OSError("broken import")
        return True

    monkeypatch.setattr(satlib, "have_ephem", available)
    fetch = satlib.fetch_tle
    invalid = ("Wrong\n1 nonsense\n2 nonsense\n" * 4).encode()
    if case != "bad_download":
        invalid = original.encode()
    monkeypatch.setattr(satlib, "fetch_tle", lambda **kw: fetch(
        **dict(kw, path=str(path), max_age=0, opener=lambda *a, **k: io.BytesIO(invalid))))
    monkeypatch.setattr(cli_geo, "_amateur_passes", lambda *a: [{"norad": 59051, "aos": now}])
    calls = []

    def predict(tles, *args, **kwargs):
        calls.append((tles, kwargs.get("alt")))
        if case == "broken":
            raise OSError("library unavailable")
        return [{"day": True, "aos": now}]

    monkeypatch.setattr(satlib, "passes", predict)
    monkeypatch.setattr(satlib, "pass_words", lambda *a: "daylight")
    deps = SimpleNamespace(satpass=satpass, satlib=satlib, now=lambda: now, sleep=None, clock=None,
                           acquire_fix=lambda *_: {"lat": 52, "lon": 0, "alt": 123})
    result = cli_geo._do_satpasses({"hours": 12}, deps)
    assert path.read_text() == original
    if case == "old":
        assert not calls and not result["passes"] and "48 h" in str(result["notes"])
        return
    if case == "broken_import":
        assert not calls and result["passes"] and "SGP4" in str(result["notes"])
        return
    assert len(calls) == 1 and len(calls[0][0]) == 1 and calls[0][1] == 123
    if case == "broken":
        assert result["passes"] and all(p["day"] is None for p in result["passes"])
        assert "SGP4" in str(result["notes"])
    else:
        assert result["passes"] == [{"day": True, "aos": now, "words": "daylight", "mode": "LRPT"}]
