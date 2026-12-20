import json

import pytest

from ops_gui import bandplan


@pytest.fixture(autouse=True)
def _no_user_copy(tmp_path, monkeypatch):
    """Keep a real user copy on the test machine out of every test here."""
    monkeypatch.setattr(bandplan, "USER_PATH", tmp_path / "prefs" / "bandplan.json")


def test_shipped_plan_is_sane():
    plan = bandplan.load()
    assert len(plan["bands"]) > 15
    for band in plan["bands"]:
        assert band["lo"] < band["hi"] and band["source"]
        for seg in band.get("segments", []):
            assert band["lo"] <= seg["lo"] < seg["hi"] <= band["hi"], seg
        for ch in band.get("channels", []):
            assert band["lo"] <= ch["freq"] <= band["hi"], ch


def test_name_at():
    plan = bandplan.load()
    assert bandplan.name_at(plan, 145_500_000) == "2 m amateur: FM simplex"
    assert bandplan.name_at(plan, 156_800_000) == "Marine VHF: Ch 16 distress and calling"
    assert bandplan.name_at(plan, 446_006_250) == "PMR446: PMR446 ch 1"
    assert bandplan.name_at(plan, 100_000_000) == "Broadcast FM"
    assert bandplan.name_at(plan, 300_000_000) is None


def test_overlapping_span():
    plan = bandplan.load()
    names = [e["name"] for e in bandplan.overlapping(plan, 433_500_000, 446_100_000, levels=("band",))]
    assert names == ["70 cm amateur", "ISM / SRD 433 MHz", "PMR446"]
    assert bandplan.overlapping(plan, 300e6, 301e6) == []


def test_jump_list_sorted_and_filtered():
    plan = bandplan.load()
    jumps = bandplan.jump_list(plan)
    assert [j[1] for j in jumps] == sorted(j[1] for j in jumps)
    am = bandplan.jump_list(plan, kinds={"amateur"})
    assert am[0][0] == "160 m amateur" and all("amateur" in j[0] for j in am)


def test_user_file_and_fallback(tmp_path):
    p = tmp_path / "mine.json"
    p.write_text(json.dumps({"bands": [{"name": "Test", "lo": 1, "hi": 10, "source": "me"}]}))
    assert bandplan.name_at(bandplan.load(p), 5) == "Test"
    (tmp_path / "bad.json").write_text("{nope")
    assert len(bandplan.load(tmp_path / "bad.json")["bands"]) > 15


def test_user_copy_overrides_shipped_by_default():
    bandplan.USER_PATH.parent.mkdir(parents=True)
    bandplan.USER_PATH.write_text(json.dumps({"bands": [{"name": "Mine", "lo": 1, "hi": 10, "source": "me"}]}))
    plan = bandplan.load()
    assert [b["name"] for b in plan["bands"]] == ["Mine"]


def test_broken_or_empty_user_copy_falls_back():
    bandplan.USER_PATH.parent.mkdir(parents=True)
    bandplan.USER_PATH.write_text("{nope")
    assert len(bandplan.load()["bands"]) > 15
    bandplan.USER_PATH.write_text(json.dumps({"bands": [{"name": "Upside", "lo": 10, "hi": 1}]}))
    assert len(bandplan.load()["bands"]) > 15


def test_validate_drops_bad_entries():
    plan = {"name": "x", "bands": [
        {"name": "Good", "lo": 100, "hi": 200, "kind": "amateur",
         "segments": [{"name": "ok", "lo": 110, "hi": 120}, {"name": "flip", "lo": 150, "hi": 140},
                      {"name": "text", "lo": "1", "hi": 2}, "junk"],
         "channels": [{"name": "c1", "freq": 150}, {"name": "neg", "freq": 150, "width": -5},
                      {"freq": 160}, {"name": "nan", "freq": float("nan")}]},
        {"name": "Reversed", "lo": 200, "hi": 100},
        {"name": "Bool", "lo": True, "hi": 5},
        {"lo": 1, "hi": 2},
        "not a band",
    ]}
    out = bandplan.validate(plan)
    assert out["name"] == "x"
    assert [b["name"] for b in out["bands"]] == ["Good"]
    good = out["bands"][0]
    assert [s["name"] for s in good["segments"]] == ["ok"]
    assert [c["name"] for c in good["channels"]] == ["c1"]
    assert good["source"] == ""
    assert bandplan.validate({"bands": "no"}) is None
    assert bandplan.validate([]) is None
    assert bandplan.name_at(out, 115) == "Good: ok"


def test_export_default_round_trips_and_keeps_edits(tmp_path):
    dest = tmp_path / "deep" / "plan.json"
    assert bandplan.export_default(dest) == dest
    assert bandplan.load(dest) == bandplan.validate(json.loads(bandplan.DEFAULT_PATH.read_text()))
    dest.write_text(json.dumps({"bands": [{"name": "Edited", "lo": 1, "hi": 2}]}))
    bandplan.export_default(dest)
    assert bandplan.load(dest)["bands"][0]["name"] == "Edited"
    bandplan.export_default(dest, overwrite=True)
    assert len(bandplan.load(dest)["bands"]) > 15


def test_export_default_seeds_user_path():
    path = bandplan.export_default()
    assert path == bandplan.USER_PATH and path.is_file()


def test_user_path_honours_preference(tmp_path):
    assert bandplan.user_path({}) == bandplan.USER_PATH
    assert bandplan.user_path({"sdr_bandplan_path": "  "}) == bandplan.USER_PATH
    custom = tmp_path / "x.json"
    assert bandplan.user_path({"sdr_bandplan_path": str(custom)}) == custom


@pytest.mark.parametrize("kind", [[], {}])
def test_bad_kind_safe_on_startup_and_rejected_on_save(kind):
    raw = {"bands": [{"name": "Test", "lo": 1, "hi": 2, "kind": kind}]}
    assert bandplan.validate(raw)["bands"][0]["kind"] == ""
    with pytest.raises(ValueError):
        bandplan.parse_edit(json.dumps(raw))


def test_editor_accepts_shipped_data_and_dates():
    plan = bandplan.parse_edit(bandplan.DEFAULT_PATH.read_text())
    assert all(b["source"] and b["date"] for b in plan["bands"])
