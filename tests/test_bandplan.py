import json

from ops_gui import bandplan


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
