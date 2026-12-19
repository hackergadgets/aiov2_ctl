import numpy as np

from ops_agent.gnss_watch import GnssWatch, haversine_m, parse_gps_time

RNG = np.random.default_rng(4)
BASE = [42, 38, 45, 30, 35, 40, 28, 44]


def sky(levels):
    return [{"PRN": i + 1, "ss": float(v), "used": True} for i, v in enumerate(levels)]


def warmed():
    w = GnssWatch(clock=lambda: 0.0)
    for t in range(20):
        w.feed_sky(sky(np.array(BASE) + RNG.normal(0, 1, len(BASE))), now=t)
    return w


def test_normal_sky_is_quiet():
    w = warmed()
    assert w.feed_sky(sky(BASE), now=21) == []


def test_broad_drop_is_jamming():
    w = warmed()
    v = w.feed_sky(sky(np.array(BASE) - 15), now=21)
    assert [x.kind for x in v] == ["jamming"]
    assert "8 of 8" in v[0].reason


def test_total_loss_is_jamming_and_baseline_not_poisoned():
    w = warmed()
    v = w.feed_sky([], now=21)
    assert v and v[0].kind == "jamming" and "lost entirely" in v[0].reason
    assert abs(w.baselines[(None, 1)][0] - 42) < 2


def test_one_satellite_fading_is_not_jamming():
    w = warmed()
    levels = list(BASE)
    levels[0] = 20
    assert w.feed_sky(sky(levels), now=21) == []


def test_no_verdict_before_baseline():
    w = GnssWatch(clock=lambda: 0.0)
    w.feed_sky(sky(BASE), now=0)
    assert w.feed_sky(sky(np.array(BASE) - 20), now=1) == []


def test_strong_and_even_is_spoofing():
    w = GnssWatch(clock=lambda: 0.0)
    v = w.feed_sky(sky([52.0, 52.3, 51.9, 52.1, 52.2, 52.0]), now=0)
    kinds = [x.reason for x in v]
    assert len(v) == 2 and all(x.kind == "spoofing" for x in v)
    assert any("strong" in r for r in kinds) and any("within" in r for r in kinds)


def test_impossible_jump_and_speed():
    w = GnssWatch(clock=lambda: 0.0)
    assert w.feed_tpv({"mode": 3, "lat": 53.38, "lon": -1.47}, now=0) == []
    v = w.feed_tpv({"mode": 3, "lat": 51.5, "lon": -0.12, "speed": 900}, now=10)
    reasons = " ".join(x.reason for x in v)
    assert "jumped" in reasons and "speed" in reasons


def test_walking_is_fine():
    w = GnssWatch(clock=lambda: 0.0)
    w.feed_tpv({"mode": 3, "lat": 53.38, "lon": -1.47}, now=0)
    assert w.feed_tpv({"mode": 3, "lat": 53.3801, "lon": -1.47, "speed": 1.4}, now=10) == []


def test_clock_offset_and_time_jump():
    now = parse_gps_time("2026-12-18T12:00:00.000Z")
    w = GnssWatch()
    assert w.feed_tpv({"mode": 3, "time": "2026-12-18T12:00:00.500Z"}, now=now) == []
    v = w.feed_tpv({"mode": 3, "time": "2026-12-18T13:00:01.000Z"}, now=now + 1)
    kinds = {x.kind for x in v}
    assert kinds == {"clock", "spoofing"}
    assert w.verdicts()[0].level == "warning"


def test_helpers():
    assert abs(haversine_m(0, 0, 0, 1) - 111195) < 50
    assert parse_gps_time("rubbish") is None and parse_gps_time(None) is None


def test_gnss_alerter_raises_each_warning_once_until_it_clears():
    from ops_agent.gnss_watch import Verdict
    from ops_gui import notify, gps_panel
    a = notify.GnssAlerter()
    jam = Verdict("jamming", "warning", "Likely jamming: 5 of 6 satellites dropped at once.")
    note = Verdict("spoofing", "notice", "Possible spoofing: signals are unusually strong.")
    assert a.update([note]) == []
    first = a.update([jam, note])
    assert first and first[0][0] == "GPS jamming likely" and first[0][2] == "hot"
    assert a.update([jam]) == []
    assert a.update([]) == []
    assert len(a.update([jam])) == 1
    assert gps_panel.gnss_text([jam, note]).splitlines()[0].startswith("Warning: ")
    assert gps_panel.gnss_text([]) == ""
