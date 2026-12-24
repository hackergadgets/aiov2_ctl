"""Held fixtures only. No sockets, radio calls or device operations."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
import json
import threading

import pytest

from ops_agent import cli_link, mqtt_bridge as mb
from ops_gui import mqtt_telemetry as mt


def settings(**allow):
    return dict(mb.DEFAULTS, allow=allow, alias_seed="private-seed", password="secret-word")


def test_closed_gates_do_not_even_request_readings(monkeypatch):
    capture = Mock(side_effect=AssertionError("not allowed"))
    monkeypatch.setattr(mt.radio_snapshot, "capture", capture)
    win = SimpleNamespace(snap={"power": {"capacity": 87}, "rails": {"GPS": "on"}})
    assert list(mt.readings(win, settings(gps="false", mesh=1))) == []
    assert list(mt.readings(win, settings(battery=True))) == [("battery", ({"percent": 87},))]
    assert list(mt.readings(win, settings(rails=True))) == [("rails", ({"GPS": {"on": True}},))]
    win.last_good_snapshot = SimpleNamespace(refreshed_at=5)
    assert list(mt.readings(win, settings(battery=True, rails=True), now=60)) == []
    capture.assert_not_called()


def test_no_private_fields_or_stale_reports(monkeypatch):
    from ops_gui import decoders_panel
    sensor = SimpleNamespace(key="private-sensor", last_seen=999,
                             last={"temperature_C": 17.5, "humidity": float("nan"), "message": "private"})
    tracker = SimpleNamespace(lock=threading.Lock(), devices={"x": sensor})
    monkeypatch.setattr(decoders_panel, "_SENSOR_TRACKER", tracker)
    node = {"user": {"longName": "private"}, "position": {"lat": 48.0}, "message": "private",
            "linkMetrics": {"time": 998, "rxRssi": -70, "rxSnr": 8},
            "telemetryReceived": 992, "deviceMetrics": {"batteryLevel": 90}}
    engine = SimpleNamespace(held_readings=lambda: {"active": True, "node_info": {"private-node": node}})
    win = SimpleNamespace(snap={}, mesh_hub=SimpleNamespace(engine=engine))
    opts = settings(mesh=True, sensors433=True)
    opts["position"] = True
    batch = list(mt.readings(win, opts, now=1000))
    assert len(batch) == 2
    assert list(mt.readings(win, opts, now=1400)) == []
    client = Mock()
    bridge = mb.MqttBridge(opts, client_factory=lambda _: client)
    assert bridge.start()
    for kind, args in batch:
        getattr(bridge, "publish_" + kind)(*args)
    published = str(client.publish.call_args_list)
    assert "rxSnr" not in published and "snr" in published and "temperature_c" in published
    assert all(word not in published for word in ("private", "secret-word", "position", "latitude", "NaN"))
    assert "alias_seed" not in cli_link.mask_password(opts)
    bridge.stop()


def test_position_needs_separate_consent_and_an_active_fix(monkeypatch):
    held = {"gps": {"state": "active", "data": {"fix": {"lat": 51, "lon": 1, "alt": 10}, "used": 4}}}
    monkeypatch.setattr(mt.radio_snapshot, "capture", lambda *a, **kw: held)
    win = SimpleNamespace(snap={})
    opts = settings(gps=True)
    assert "latitude" not in str(list(mt.readings(win, opts)))
    opts["position"] = True
    assert "latitude" in str(list(mt.readings(win, opts)))
    held["gps"]["state"] = "off"
    assert list(mt.readings(win, opts)) == [("gps", ({"fix": False},))]


def test_session_exclusion_shutdown_and_discovery(monkeypatch):
    owner = Mock()
    client = Mock(connected=True)
    factory = lambda s: mb.MqttBridge(s, client_factory=lambda _: client)
    session = mt.DesktopSession(settings(battery=True), factory, lambda _: nullcontext(owner))
    owner.acquire.return_value = False
    session.run()
    client.connect.assert_not_called()
    owner.acquire.return_value = True
    owner.stopping.return_value = False
    session = mt.DesktopSession(settings(battery=True), factory, lambda _: nullcontext(owner))
    win = SimpleNamespace(snap={"power": {"capacity": 60}})

    def wait(seconds):
        if session.sent:
            return True
        session.sample(win)
        return False

    monkeypatch.setattr(session.done, "wait", wait)
    session.run()
    messages = [call.args for call in client.publish.call_args_list]
    assert messages[0][1] == "online" and messages[-1][1] == "offline"
    assert json.loads(messages[1][1])["state_topic"] == messages[2][0]
    assert json.loads(messages[2][1]) == {"percent": 60}
    client.disconnect.assert_called_once()
    assert session.done.is_set() and not session.online


def test_refusal_disconnects_without_exposing_error_text():
    client = Mock()
    client.publish.side_effect = OSError("secret-word")
    bridge = mb.MqttBridge(settings(), client_factory=lambda _: client)
    assert not bridge.start()
    assert "secret-word" not in bridge.last_error
    client.disconnect.assert_called_once()


def test_broker_change_does_not_reuse_credentials_or_position():
    config = settings(gps=True, rails=True)
    config.update(username="private-user", position=True)
    store = SimpleNamespace(load_settings=lambda: config, save_settings=Mock(), update_fields=mb.update_fields)
    opts = cli_link.parse_mqtt(["set", "--host", "other.local", "--allow", "battery"])
    result = cli_link.run_mqtt(opts, store, None, None, Mock(), None)
    saved = store.save_settings.call_args.args[0]
    assert not saved["position"] and not saved["username"] and not saved["password"]
    assert saved["allow"] == dict(gps=False, rails=False, battery=True)
    assert "private" not in str(result)


@pytest.mark.parametrize("stop_by", ["button", "host", "gps", "position"])
def test_network_page_is_idle_until_explicit_start(monkeypatch, stop_by):
    from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget
    from ops_gui import settings_sections
    app = QApplication.instance() or QApplication([])
    controls, state = {}, {}
    root = QWidget()
    layout = QVBoxLayout(root)
    win = SimpleNamespace(settings=state, flag=state.get, set_flag=state.__setitem__)
    mocked = Mock()
    mocked.return_value.thread.is_alive.return_value = True
    mocked.return_value.done = threading.Event()
    mocked.return_value.stop.side_effect = mocked.return_value.done.set
    mocked.return_value.online = False
    saved = Mock()
    monkeypatch.setattr(mt, "DesktopSession", mocked)
    monkeypatch.setattr(mb, "load_settings", lambda: settings())
    monkeypatch.setattr(mb, "save_settings", saved)
    monkeypatch.setattr(cli_link, "_session", lambda _: nullcontext(Mock()))

    def switch(slot):
        b = QPushButton()
        b.setCheckable(True)
        b.clicked.connect(slot)
        return b

    def setting(column, title, tip, control):
        controls[title] = control
        column.addWidget(control)

    settings_sections.build_network(win, lambda: (root, layout), lambda parent: (layout, layout),
                                    lambda name, parent: layout, switch, setting,
                                    lambda text, muted=False: QLabel(text), QPushButton)
    assert not controls["Publish"].isEnabled()
    controls["MQTT and Home Assistant"].click()
    controls["Publish"].click()
    mocked.assert_not_called()
    controls["Publish GPS fix"].click()
    controls["Share my GPS position"].click()
    for invalid in ("", "wrong", "0", "65536"):
        controls["Port"].setText(invalid)
        controls["Save"].click()
        controls["Publish"].click()
        saved.assert_not_called()
        mocked.assert_not_called()
        assert any(mb.PORT_ERROR == label.text() for label in root.findChildren(QLabel))
    controls["Port"].setText("1883")
    assert not controls["Publish GPS fix"].isChecked()
    assert not controls["Password"].text()
    controls["Publish GPS fix"].click()
    controls["Share my GPS position"].click()
    controls["Publish GPS fix"].setChecked(False)
    assert not controls["Share my GPS position"].isChecked()
    controls["Publish GPS fix"].click()
    monkeypatch.setattr(mb, "load_settings", lambda: dict(settings(), recovery_warning=mb.DAMAGED))
    controls["Publish"].click()
    mocked.assert_not_called()
    saved.assert_not_called()
    assert any(mb.DAMAGED == label.text() for label in root.findChildren(QLabel))
    controls["Host"].setText("example.test")
    controls["Publish GPS fix"].click()
    controls["Share my GPS position"].click()
    controls["Save"].click()
    assert any(".corrupt" in label.text() for label in root.findChildren(QLabel))
    monkeypatch.setattr(mb, "load_settings", lambda: settings())
    assert saved.call_args.args[0]["position"]
    mocked.assert_not_called()
    # A CLI change while the page was open must not be overwritten by Start.
    saved.reset_mock()
    controls["Publish"].click()
    saved.assert_not_called()
    mocked.assert_not_called()
    assert not controls["Publish GPS fix"].isChecked()
    assert controls["Password"].text()
    controls["Host"].setText("other.local")
    assert not controls["Share my GPS position"].isChecked() and not controls["Password"].text()
    controls["Publish battery"].click()
    if stop_by in ("gps", "position"):
        controls["Publish GPS fix"].click()
        controls["Share my GPS position"].click()
    controls["Publish"].click()
    mocked.return_value.thread.start.assert_called_once()
    assert saved.call_args.args[0]["position"] == (stop_by in ("gps", "position"))
    if stop_by == "gps":
        controls["Publish GPS fix"].setChecked(False)
        assert not controls["Share my GPS position"].isChecked()
    elif stop_by == "position":
        controls["Share my GPS position"].setChecked(False)
    elif stop_by == "host":
        controls["Host"].setText("changed.local")
    else:
        controls["Publish"].click()
    mocked.return_value.stop.assert_called_once()
    root.close()
    root.deleteLater()
    assert app is not None


def test_invalid_measurements_never_reach_discovery_or_state():
    client = Mock()
    opts = settings(gps=True, sensors433=True, mesh=True, battery=True, rails=True)
    bridge = mb.MqttBridge(opts, client_factory=lambda _: client)
    assert bridge.start()
    try:
        assert not bridge.publish_battery({"percent": "private"})
        assert not bridge.publish_rails({"GPS": {"on": {"longitude": 1}}, "USB": None})
        # The CLI can pass decoder fields directly to the bridge.
        bridge.publish_sensor433("key", "private", {"temperature_C": "private", "humidity": 41,
                                                     "energy_kWh": float("inf")})
        bridge.publish_mesh_node("node", "private", {"snr": 5, "rssi": {"latitude": 52}})
        bridge.publish_gps({"fix": {"latitude": 51}, "satellites": 4, "longitude": 1})
        messages = [call.args for call in client.publish.call_args_list if len(call.args) == 3]
        configs = [json.loads(data) for topic, data, retain in messages if retain]
        states = [json.loads(data) for topic, data, retain in messages if not retain]
        assert states == [{"humidity": 41}, {"snr": 5}, {"satellites": 4}]
        assert len(configs) == 3
        assert all(word not in str(messages) for word in ("private", "latitude", "longitude", "Infinity"))
        assert bridge.publish_sensor433("key", "private", {"temperature_C": 15}) == 2
    finally:
        bridge.stop()


def test_position_requires_a_current_fix_even_with_consent():
    logic = mb.BridgeLogic(dict(settings(gps=True), position=True))
    for fix in (False, None, "no fix", 1):
        messages = logic.gps({"fix": fix, "satellites": 0, "latitude": 52, "longitude": 1, "altitude": 5})
        assert not any(key in str(messages) for key in ("latitude", "longitude", "altitude"))
    good = logic.gps({"fix": True, "latitude": 52, "longitude": 1, "altitude": 5})
    assert len([topic for topic, _, retain in good if retain and topic.endswith("_latitude/config")]) == 1
    assert json.loads(good[-1][1])["latitude"] == 52


def test_energy_discovery_uses_total_and_power_keeps_measurement():
    logic = mb.BridgeLogic(settings(sensors433=True))
    messages = logic.sensor433("lab", "Lab", {"energy_kWh": 1.25, "power_W": 10})
    classes = {json.loads(data)["device_class"]: json.loads(data)["state_class"]
               for _, data, retain in messages if retain}
    assert classes == {"energy": "total", "power": "measurement"}


def test_shared_topic_clears_absent_fields_without_replacing_zero_or_false():
    logic = mb.BridgeLogic(dict(settings(gps=True), position=True))
    good = logic.gps({"fix": True, "latitude": 52, "longitude": 1, "altitude": 5})
    configs = [json.loads(data) for _, data, retain in good if retain]
    assert len(configs) == 4
    for cfg in configs:
        key = cfg["unique_id"].rsplit("_", 1)[-1]
        assert cfg["value_template"] == "{{ value_json.%s | default('None') }}" % key
    lost = logic.gps({"fix": False, "satellites": 0})
    assert json.loads(lost[-1][1]) == {"fix": False, "satellites": 0}
