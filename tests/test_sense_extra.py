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


def _snap(t, devices):
    return {"t": t, "devices": [dict(addr=a, rssi=r, last=t) for a, r in devices]}


def test_publish_beacons_calls_each_listener_once_per_record():
    from ops_gui import bt_panel
    got = []
    snap = _snap(10.0, [("aa:01", -60), ("aa:02", -70)])
    snap["devices"].append({"addr": "aa:03", "rssi": None})            # no signal: not a reading
    snap["devices"].append({"addr": "aa:04", "rssi": -50, "last": 1.0})  # stale: not heard now
    assert bt_panel.publish_beacons(snap, [lambda *a: got.append(a)]) == 2
    assert got == [("aa:01", -60, 10.0), ("aa:02", -70, 10.0)]


def test_publish_beacons_survives_a_broken_listener():
    from ops_gui import bt_panel
    got = []

    def broken(*_a):
        raise RuntimeError("boom")
    bt_panel.add_beacon_listener(broken)
    bt_panel.add_beacon_listener(broken)                             # added once only
    def keep(*a):
        got.append(a)
    bt_panel.add_beacon_listener(keep)
    try:
        assert bt_panel.BEACON_LISTENERS.count(broken) == 1
        bt_panel.publish_beacons(_snap(5.0, [("aa:01", -60)]))
    finally:
        bt_panel.remove_beacon_listener(broken)
        bt_panel.remove_beacon_listener(keep)
    assert got == [("aa:01", -60, 5.0)]                              # the scan carried on past the failure
    assert broken not in bt_panel.BEACON_LISTENERS


def test_beacon_tap_feeds_engine_and_detaches_on_stop():
    from ops_gui import bt_panel

    class Eng:
        def __init__(self):
            self.got = []

        def beacon(self, addr, rssi, t=None):
            self.got.append((addr, rssi, t))
    holder = {"e": Eng()}
    tap = sense.BeaconTap(lambda: holder["e"])
    tap("aa:01", -60, 1.0)
    assert holder["e"].got == []                                     # not attached: nothing passed on
    tap.attach()
    try:
        assert tap in bt_panel.BEACON_LISTENERS
        bt_panel.publish_beacons(_snap(2.0, [("aa:01", -61)]))
        bt_panel.publish_beacons(_snap(2.0, [("aa:01", -61)]))        # the same reading again: once
        assert holder["e"].got == [("aa:01", -61, 2.0)]
        holder["e"] = Eng()                                          # engine rebuilt: the new one is fed
        bt_panel.publish_beacons(_snap(3.0, [("aa:01", -62)]))
        assert holder["e"].got == [("aa:01", -62, 3.0)]
    finally:
        tap.detach()
    assert tap not in bt_panel.BEACON_LISTENERS
    bt_panel.publish_beacons(_snap(4.0, [("aa:01", -63)]))
    assert holder["e"].got == [("aa:01", -62, 3.0)]


def test_ble_note():
    eng = sense.Engine()
    assert sense.ble_note(eng, None, now=100.0) == "No recent Bluetooth readings"
    assert sense.ble_note(eng, 10.0, now=100.0) == "No recent Bluetooth readings"
    assert sense.ble_note(eng, 95.0, now=100.0) == "0 Bluetooth links"


def test_scan_to_engine_end_to_end():
    from ops_gui import bt_panel
    rnd = random.Random(7)
    eng = sense.Engine()
    tap = sense.BeaconTap(lambda: eng)
    tap.attach()
    try:
        for i in range(100):                                         # one snapshot a second for 100 s
            bt_panel.publish_beacons(_snap(float(i), [("aa:bb:cc:dd:ee:01", -65 + rnd.gauss(0, 1)),
                                                      ("aa:bb:cc:dd:ee:02", -80 + 0.5 * i)]))   # carried
    finally:
        tap.detach()
    eng.step(99.0)
    ble = {n for n in eng.links if n.startswith("ble:")}
    assert ble == {"ble:ee01"}
    assert sense.ble_note(eng, 99.0, now=100.0) == "1 Bluetooth link"


def test_actual_scanner_cadence_and_page_lifetime(monkeypatch):
    from types import SimpleNamespace
    import aiov2_ctl
    from PyQt6.QtWidgets import QApplication
    from ops_gui import bt_panel, position
    monkeypatch.setattr(sx, "read_accel", lambda: None)
    monkeypatch.setattr(position, "current", lambda _: None)
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(sense, "read_levels", lambda: {"wlan0": -54})
    monkeypatch.setattr(sense, "air_available", lambda: False)
    monkeypatch.setattr(sense, "csi_blocker", lambda: ("off", "off"))
    win = SimpleNamespace(bssid_registry=SimpleNamespace(label=str), activity=SimpleNamespace(add=lambda _: None))
    page = sense.build_page(win)
    page.view.setCurrentIndex(page.view.findData(3))
    page.choose_view()
    page.show()
    scan = aiov2_ctl.BtScan()
    report = dict(addr="aa:bb:cc:dd:ee:02", kind="random")
    page.start()
    try:
        for t in range(0, 102, 2):
            scan.add(dict(report, rssi=-60 + t % 6), t)
            bt_panel.publish_beacons(scan.snapshot(t, "hci1", "legacy"))
            page.engine.add(page.source, t, -55 + t % 6, native=1)
        scan.add(dict(report, rssi=None), 101)
        bt_panel.publish_beacons(scan.snapshot(101, "hci1", "legacy"))
        page.engine.step(101)
        assert page.engine.links["ble:ee02"].total == 51
        assert page.engine.shared.links == 2
        assert page.engine.fusion is not None
        page.render(101, -55, [])
        assert {mark[2] for mark in page.scope.nodes} == {"wifi", "ble"}
        assert "ee02" not in repr(page.scope.nodes)
        page.render(101 + sense.BLE_HEARD_S, -55, [])
        assert {mark[2] for mark in page.scope.nodes} == {"wifi"}
    finally:
        page.stop()
        page.close()
    assert not page.scope.sweep_timer.isActive() and not page.scope.nodes
    assert page.beacons not in bt_panel.BEACON_LISTENERS
    assert not page.beacons.last
    page.deleteLater()
    app.processEvents()


def test_carried_during_calibration_pauses_card_and_room(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication
    from ops_gui import position, room3d
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(sense, "read_levels", lambda: {"wlan0": -54})
    monkeypatch.setattr(sense, "air_available", lambda: False)
    monkeypatch.setattr(sense, "csi_blocker", lambda: ("off", "off"))
    monkeypatch.setattr(sx, "read_accel", lambda: None)
    fix = dict(mode=3, time="first", speed=3.0)
    monkeypatch.setattr(position, "current", lambda _: fix)
    win = SimpleNamespace(bssid_registry=SimpleNamespace(label=str), activity=SimpleNamespace(add=lambda _: None))
    page = sense.build_page(win)
    page.view.setCurrentIndex(page.view.findData(3))
    page.choose_view()
    page.show()
    page.start()
    try:
        assert page.kit_timer.isActive() and page.kit_timer.interval() <= 200
        for t in range(3):
            if t == 2:
                fix["time"] = "second"
            page.kit_feed.feed(page.engine, t)
            page.engine.add("wlan0", t, -54.0)
            events = page.engine.step(t)
            page.render(t, -54.0, events)
            assert bool(page.engine.kit_label()) == (t == 2)
        assert events == ["kit_moving"] and page.state.text() == "KIT MOVING"
        assert page.room.state == page.ring.state == page.scope.state == room3d.KIT_MOVING
        assert not page.scope.sweep_timer.isActive()
        page.scope.grab()
        page.room.grab()
        page.ring.grab()
        link = page.engine.links["wlan0"]
        for t in range(3, 11):
            page.engine.gps_fix(3, 0, t=t)
            page.engine.add("wlan0", t, -60.0)
            events = page.engine.step(t)
        assert events == ["kit_still", "relearn"]
        page.render(t, -60.0, events)
        assert page.scope.sweep_timer.isActive()
        page.set_presentation_suspended(True)
        assert not page.scope.sweep_timer.isActive() and page.kit_timer.isActive()
        page.set_presentation_suspended(False)
        assert page.scope.sweep_timer.isActive()
        assert link is page.engine.links["wlan0"] and link.total == 11
    finally:
        page.stop()
        page.close()
        page.deleteLater()
    assert not page.kit_timer.isActive()
    app.processEvents()
