"""Battery estimates must not straddle a missing sample or charger transition."""
import pytest

from ops_gui import power_tools, runtime


def drain(online, watts):
    return {"capacity": 60, "power": watts, "direction": "discharging", "charger_online": online}


def warm():
    est = runtime.Estimator(wh_per_pct=0.25)
    for now in range(0, 61, 10):
        est.feed(drain(False, 3), now)
    assert est.estimate(60)["hours"] == 5
    return est


@pytest.mark.parametrize("missing", [None, {}, drain(False, None), drain(False, float("nan"))])
def test_missing_reading_never_bridges_draw_windows(missing):
    est = warm()
    est.feed(missing, 65)
    assert est.estimate(65)["hours"] is None
    est.feed(drain(False, 6), 70)
    assert est.estimate(70)["hours"] is None
    for now in range(80, 131, 10):
        est.feed(drain(False, 6), now)
    assert est.estimate(130)["hours"] == 2.5
    assert est.wh_per_pct == 0.25


def test_source_change_with_continuing_discharge(tmp_path):
    from aio_controller.power import charger_state

    supplies = tmp_path / "sys/class/power_supply"
    for name, kind in (("ac", "Mains"), ("usb", "USB")):
        folder = supplies / name
        folder.mkdir(parents=True)
        (folder / "type").write_text(kind)
        (folder / "online").write_text("0")
    est = warm()
    ac = supplies / "ac/online"
    ac.write_text("1")
    for now, expected, label in [(65, True, "connected"), (70, None, power_tools.NA), (75, False, "disconnected")]:
        online = charger_state(tmp_path, config={})[0]
        assert online is expected
        rows = dict(power_tools.reading_rows({"battery": {"charger_online": online}}))
        assert rows["Charger"] == label
        est.feed(drain(online, 1), now)
        assert est.estimate(now)["hours"] is None
        if expected is True:
            ac.unlink()
        elif expected is None:
            ac.write_text("0")


def test_charge_rate_starts_again_after_lost_refresh():
    est = runtime.Estimator()
    for now, pct in enumerate(range(50, 55)):
        est.feed({"direction": "charging", "capacity": pct, "charger_online": True}, now * 60)
    assert est.estimate(240)["hours"] is not None
    est.feed(None, 245)
    assert runtime.short_options(est.estimate(245)) == ()
    est.feed({"direction": "charging", "capacity": 55, "charger_online": True}, 250)
    assert est.estimate(250)["hours"] is None
