# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""sense_extra: level shift, sensitivity, BLE links and the kit-moved state, on synthetic signals."""
import json
import random

from ops_gui import sense, sense_dsp as dsp, sense_extra as sx


def test_gate_lines_steps():
    assert sx.gate_lines("normal") == (dsp.MOTION_ON_DB, dsp.MOTION_OFF_DB)
    assert sx.gate_lines("high")[0] < dsp.MOTION_ON_DB < sx.gate_lines("low")[0]
    assert sx.gate_offset("normal") == 0.0 and sx.gate_offset("high") < 0 < sx.gate_offset("low")
    assert set(sx.ENGINE_NAME.values()) == set(sense.SENSITIVITY)


def test_level_shift_step_and_flat():
    rnd = random.Random(1)
    ts = [i * 0.1 for i in range(130)]
    flat = [-60 + rnd.gauss(0, 0.5) for _ in ts]
    assert sx.level_shift(ts, flat, ts[-1]) == (0.0, 0.0)
    step = [v - (6 if t > ts[-1] - 3 else 0) for t, v in zip(ts, flat)]
    shift, z = sx.level_shift(ts, step, ts[-1], spread=0.5)
    assert shift > 5 and z > 1


def test_link_shift_sensitivity():
    link = dsp.LinkSense("ap")
    for i in range(130):
        link.add(i * 0.1, -60.0 if i < 100 else -64.0)
    _s, hi = sx.link_shift(link, 12.9, "high")
    _s, lo = sx.link_shift(link, 12.9, "low")
    assert hi > lo > 0


def test_carried():
    ts = [i for i in range(30)]
    assert sx.carried(ts, [-70 + 0.5 * t for t in ts], 29)
    rnd = random.Random(2)
    assert not sx.carried(ts, [-70 + rnd.gauss(0, 1) for _ in ts], 29)


def test_ble_links_feed_engine():
    rnd = random.Random(3)
    eng = sense.Engine()
    ble = sx.BleLinks()
    for i in range(120):
        ble.beacon("aa:bb:cc:dd:ee:01", -65 + rnd.gauss(0, 1), float(i))
        ble.beacon("aa:bb:cc:dd:ee:02", -80 + 0.5 * i, float(i))      # carried
        if i < 20:
            ble.beacon("aa:bb:cc:dd:ee:03", -70, float(i))            # not steady
    names = ble.feed(eng, 119.0)
    assert names == {"ble:ee01"}
    n = eng.links["ble:ee01"].total
    ble.feed(eng, 119.0)
    assert eng.links["ble:ee01"].total == n                          # no reading handed over twice
    ble.feed(eng, 200.0)                                              # quiet: dropped
    assert "ble:ee01" not in eng.links


def test_parse_tpv():
    assert sx.parse_tpv(json.dumps({"class": "TPV", "mode": 3, "speed": 1.2, "eps": 0.4})) [:3] == (3, 1.2, 0.4)
    assert sx.parse_tpv('{"class":"SKY"}') is None and sx.parse_tpv("junk") is None


def test_kit_judge_cases():
    still = [(t * 1.0, 3, 0.2, None) for t in range(10)]
    assert sx.kit_judge(still, 9.5, False)[0] == "still"
    walk = [(t * 1.0, 3, 1.3, None) for t in range(6)]
    assert sx.kit_judge(walk, 5.5, False)[0] == "moving"
    poor = [(t * 1.0, 3, 1.3, 2.0) for t in range(6)]                 # big speed error: no move
    assert sx.kit_judge(poor, 5.5, False)[0] == "still"
    assert sx.kit_judge(walk, 30.0, False) == (None, None)


def _engine_with_links(n=4):
    eng = sense.Engine()
    for k in range(n):
        for i in range(400):
            eng.add("l%d" % k, i * 0.1, -60.0 - k)
    eng.step(40.0)
    return eng


def test_kit_motion_gps_relearns():
    eng = _engine_with_links()
    eng.state = "quiet"
    kit = sx.KitMotion()
    for t in range(6):
        kit.gps_fix(3, 1.4, None, 100.0 + t)
    assert "kit_moving" in kit.update(eng, 105.5) and kit.label() == "kit moving"
    for t in range(6, 16):
        kit.gps_fix(3, 0.1, None, 100.0 + t)
    ev = kit.update(eng, 115.5)
    assert "relearn" in ev and eng.state == "calibrating" and eng.started == 115.5
    assert all(l.floor is None and l.times for l in eng.links.values())   # readings kept


def test_kit_motion_accelerometer():
    eng = _engine_with_links()
    kit = sx.KitMotion()
    for i in range(10):
        kit.accel(1.0 + (0.2 if i % 2 else -0.2), 50 + i * 0.1)
    assert "kit_moving" in kit.update(eng, 50.95)
    for i in range(70):
        kit.accel(1.0, 51 + i * 0.1)
    assert "relearn" in kit.update(eng, 57.95)


def test_settle_test_without_fix():
    assert sx.settled_elsewhere({"a": -60, "b": -70, "c": -55, "d": -80}, {"a": -66, "b": -75, "c": -50, "d": -80})
    assert not sx.settled_elsewhere({"a": -60, "b": -70}, {"a": -70, "b": -80})      # too few signals
    eng = _engine_with_links()
    kit = sx.KitMotion()
    kit.update(eng, 40.0, ["movement_start"])
    for k, name in enumerate(list(eng.links)):
        for i in range(200):
            eng.links[name].add(40.0 + i * 0.1, -60.0 - k - 8)
    kit.update(eng, 50.0, ["movement_end"])
    assert "kit_moved" in kit.update(eng, 60.0)


def test_read_accel(tmp_path):
    assert sx.read_accel(str(tmp_path)) is None
    d = tmp_path / "iio:device0"
    d.mkdir()
    for ax, v in zip("xyz", ("0", "0", "1000")):
        (d / ("in_accel_%s_raw" % ax)).write_text(v)
    (d / "in_accel_scale").write_text("0.00980665")
    assert abs(sx.read_accel(str(tmp_path)) - 1.0) < 1e-6


def test_quiet_band_step_reaches_presence_without_faking_motion(monkeypatch):
    # Isolate the median path from motion-band power, using five readings a second.
    monkeypatch.setattr(dsp.LinkSense, "update", lambda self: None)
    for delta, expected in [(1.9, False), (2.0, True), (-2.0, True)]:
        engine = sense.Engine()
        events = []
        for i in range(401):
            t = i / 5
            engine.add("ap", t, -60 + (delta if t >= 70 else 0))
            events.extend(engine.step(t))
        assert ("presence_start" in events) == expected
        assert "movement_start" not in events
        assert engine.db == 0
        for i in range(401, 501):
            engine.add("ap", i / 5, -60 + delta)
            engine.step(i / 5)
        assert engine.state == "quiet"
