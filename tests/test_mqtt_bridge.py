import json
import socket
import threading

import pytest

from ops_agent import mqtt_bridge as mb


class FakeBroker:
    def __init__(self, refuse=False):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.data = b""
        self.refuse = refuse
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        c, _ = self.srv.accept()
        c.settimeout(3)
        first = c.recv(4096)
        self.data += first
        c.sendall(b"\x20\x02\x00" + (b"\x05" if self.refuse else b"\x00"))
        try:
            while True:
                b = c.recv(4096)
                if not b:
                    break
                self.data += b
        except OSError:
            pass
        c.close()
        self.srv.close()


def settings(**kw):
    s = mb.load_settings("/nonexistent")
    s.update(kw)
    return s


def test_packets_roundtrip():
    p = mb.parse_packets(mb.connect_packet("id", 30, "u", "p") + mb.publish_packet("a/b", "x" * 200) + mb.PINGREQ)
    assert [t for t, _, _ in p] == [1, 3, 12]
    assert p[0][2][:6] == b"\x00\x04MQTT" and p[0][2][7] == 0xC2
    assert p[1][2] == b"\x00\x03a/b" + b"x" * 200


def test_defaults_publish_nothing():
    logic = mb.BridgeLogic(settings())
    assert logic.battery({"percent": 80}) == [] and logic.mesh_node("!a", "n", {"snr": 3}) == []


def test_position_behind_switch():
    s = settings(allow={"gps": True, "mesh": True})
    logic = mb.BridgeLogic(s)
    msgs = logic.gps({"fix": "3D", "satellites": 7, "latitude": 53.4, "longitude": -1.5})
    assert "53.4" not in "".join(m[1] for m in msgs)
    assert "latitude" not in "".join(m[1] for m in logic.mesh_node("!a", "n", {"snr": 1, "latitude": 53.4}))
    s["position"] = True
    logic = mb.BridgeLogic(s)
    state = json.loads(logic.gps({"fix": "3D", "latitude": 53.4})[-1][1])
    assert state["latitude"] == 53.4


def test_discovery_once_and_sensor_units():
    logic = mb.BridgeLogic(settings(allow={"sensors433": True}))
    first = logic.sensor433("Acurite-1-A", "Acurite", {"temperature_C": 20.5, "humidity": 40, "id": 1})
    cfgs = [json.loads(p) for t, p, r in first if t.endswith("/config")]
    assert {c["device_class"] for c in cfgs} == {"temperature", "humidity"}
    assert all(r for t, p, r in first if t.endswith("/config"))
    again = logic.sensor433("Acurite-1-A", "Acurite", {"temperature_C": 21})
    assert len(again) == 1 and not again[0][0].endswith("/config")


def test_against_fake_broker():
    b = FakeBroker()
    br = mb.MqttBridge(settings(port=b.port, host="127.0.0.1", allow={"battery": True, "rails": True}),
                       client_factory=lambda s: mb.make_client(s, force_mini=True))
    assert br.start()
    assert br.publish_battery({"percent": 77, "voltage": 3.9}) == 3
    assert br.publish_rails({"5V": {"voltage": 5.1, "on": True}}) == 3
    br.stop()
    b.t.join(3)
    pk = mb.parse_packets(b.data)
    assert pk[0][0] == 1 and pk[-1][0] == 14
    topics = [body[2:2 + int.from_bytes(body[:2], "big")].decode() for t, _, body in pk if t == 3]
    assert topics[0] == "aiov2/status"
    assert "aiov2/power/battery/state" in topics and topics[-1] == "aiov2/status"


def test_refused_connect():
    b = FakeBroker(refuse=True)
    br = mb.MqttBridge(settings(port=b.port, host="127.0.0.1"),
                       client_factory=lambda s: mb.make_client(s, force_mini=True))
    assert not br.start() and "refused" in br.last_error


class FlakyClient:
    """Connects, publishes the availability message in start(), then fails every later publish."""

    def __init__(self, *a, **k):
        self.disconnected = False
        self.calls = 0

    def connect(self):
        pass

    def publish(self, topic, payload, retain=False):
        self.calls += 1
        if self.calls > 1:
            raise OSError("broker gone")

    def ping_if_due(self, now=None):
        return False

    def disconnect(self):
        self.disconnected = True

    @property
    def connected(self):
        return not self.disconnected


def test_failed_publish_disconnects_before_clearing():
    client = FlakyClient()
    br = mb.MqttBridge(settings(allow={"battery": True}), client_factory=lambda s: client)
    assert br.start()
    assert br.publish_battery({"percent": 50, "voltage": 3.9}) == 0
    assert client.disconnected            # network loop stopped, not just the reference dropped
    assert br.client is None


def test_discovery_not_marked_when_not_published():
    # A publish attempt while disconnected must not leave discovery topics marked announced,
    # or Home Assistant never sees them after the broker returns.
    br = mb.MqttBridge(settings(allow={"battery": True}), client_factory=lambda s: mb.make_client(s, force_mini=True))
    assert br.publish_battery({"percent": 50}) == 0   # client is None, nothing sent
    assert br.logic.announced == set()


def test_settings_roundtrip(tmp_path):
    p = str(tmp_path / "m.json")
    s = settings(host="ha.local")
    s["allow"]["mesh"] = True
    mb.save_settings(s, p)
    t = mb.load_settings(p)
    assert t["host"] == "ha.local" and t["allow"]["mesh"] and not t["position"]


def test_update_fields_merges_and_validates():
    base = settings()
    base["allow"]["mesh"] = True
    out = mb.update_fields(base, host=" ha.local ", port="8883", base_topic=" homelab ",
                           username="u", password="secret")
    assert out["host"] == "ha.local" and out["port"] == 8883 and out["base_topic"] == "homelab"
    assert out["username"] == "u" and out["password"] == "secret"
    assert out["allow"]["mesh"] and base["host"] != "ha.local"          # untouched fields kept, source copied


def test_update_fields_preserves_omitted_port_and_accepts_boundaries():
    base = settings(host="keep", port=8883)
    assert mb.update_fields(base, host=None)["host"] == "keep"
    assert mb.update_fields(base, host="  ")["host"] == mb.DEFAULTS["host"]
    assert mb.update_fields(base, port=None)["port"] == 8883
    assert mb.update_fields(base, port="1")["port"] == 1
    assert mb.update_fields(base, port=65535)["port"] == 65535


@pytest.mark.parametrize("port", ["", " ", "not a number", "65536", "0", "-1", "１８８３", "1_883", "9" * 100, True])
def test_reject_invalid_input_instead_of_changing_destination(port):
    with pytest.raises(ValueError, match="65535"):
        mb.update_fields(settings(), port=port)


@pytest.mark.parametrize("port", [False, True, 0, -1, 65536, 1883.0, "1883", None])
def test_invalid_stored_port_never_falls_back_or_connects(tmp_path, port):
    path = tmp_path / "mqtt.json"
    original = json.dumps(dict(port=port, host="kit.local", password="fixture"))
    path.write_text(original)
    loaded = mb.load_settings(path)
    assert loaded["port"] is None
    bridge = mb.MqttBridge(loaded, client_factory=lambda cfg: pytest.fail("unexpected client"))
    assert not bridge.start() and "port" in bridge.last_error
    with pytest.raises(ValueError, match="65535"):
        mb.save_settings(loaded, path)
    assert path.read_text() == original


def test_paho_does_not_report_ready_when_broker_refuses(monkeypatch):
    from types import SimpleNamespace

    class Client:
        stopped = False

        def will_set(self, topic, payload, qos, retain):
            assert (topic, payload, qos, retain) == ("aiov2/status", "offline", 0, True)

        def connect(self, *args):
            pass

        def loop_start(self):
            self.on_connect(self, None, {}, 5)

        def is_connected(self):
            return False

        def disconnect(self):
            pass

        def loop_stop(self):
            self.stopped = True

    client = Client()
    monkeypatch.setattr(mb, "_paho", SimpleNamespace(Client=lambda **kw: client))
    bridge = mb.MqttBridge(settings())
    assert not bridge.start()
    assert client.stopped and "refused" in bridge.last_error


def test_malformed_allow_flags_do_not_enable_telemetry(tmp_path):
    path = tmp_path / "mqtt.json"
    path.write_text('{"allow":{"battery":"false","rails":true,"gps":1}}')
    assert mb.load_settings(path)["allow"] == dict.fromkeys(mb.SOURCES, False) | {"rails": True}


def test_malformed_position_and_enabled_settings_are_off(tmp_path):
    path = tmp_path / "mqtt.json"
    path.write_text('{"position":"false","enabled":1}')
    cfg = mb.load_settings(path)
    assert cfg["position"] is False and cfg["enabled"] is False


@pytest.mark.parametrize("raw", [b"{", b"[]", b"null", b"\xff", b'{"host":5,"password":"private","enabled":true}'])
def test_damaged_store_needs_explicit_repair_and_keeps_private_original(tmp_path, raw):
    path = tmp_path / "mqtt_bridge.json"
    backup = tmp_path / "mqtt_bridge.json.corrupt"
    path.write_bytes(raw)
    loaded = mb.load_settings(path)
    assert loaded["recovery_warning"] == mb.DAMAGED
    assert not loaded["enabled"] and not any(loaded["allow"].values())
    assert loaded["host"] == loaded["password"] == "" and loaded["port"] is None
    assert not mb.MqttBridge(loaded).start()
    repaired = mb.update_fields(loaded, host="example.test", port="1883")
    with pytest.raises(ValueError):
        mb.save_settings(dict(repaired, enabled=True), path)
    assert path.read_bytes() == raw and not backup.exists()
    mb.save_settings(repaired, path)
    assert backup.read_bytes() == raw and backup.stat().st_mode & 0o777 == 0o600
    assert "recovery_warning" not in json.loads(path.read_text())
    assert mb.load_settings(path)["host"] == "example.test"


def test_recovery_write_failure_retains_primary(tmp_path, monkeypatch):
    def full(*a, **kw):
        raise OSError("full")
    path = tmp_path / "store"
    assert mb.load_settings(path) == mb.DEFAULTS
    path.write_bytes(b"broken")
    monkeypatch.setattr(mb, "atomic_write_bytes", full)
    with pytest.raises(OSError):
        mb.save_settings(mb.DEFAULTS, path)
    assert path.read_bytes() == b"broken"


def test_unreadable_store_blocks_writes_and_connections(tmp_path):
    path = tmp_path / "store"
    path.symlink_to(tmp_path / "missing")
    assert mb.load_settings(path)["recovery_warning"] == mb.UNREADABLE
    with pytest.raises(OSError):
        mb.save_settings(mb.DEFAULTS, path)
    assert path.is_symlink()


@pytest.mark.parametrize("raw", [
    b'{"allow":{"gps":true},"position":false,"position":true}',
    b'{"allow":{"gps":false,"gps":true},"position":true}',
    b'{"host":"first.test","host":"other.test","password":"private"}',
])
def test_ambiguous_settings_require_explicit_repair(tmp_path, raw):
    path = tmp_path / "bridge.json"
    path.write_bytes(raw)
    loaded = mb.load_settings(path)
    assert loaded["recovery_warning"] == mb.DAMAGED
    assert not any(loaded["allow"].values()) and not loaded["position"]
    assert not loaded["password"] and loaded["port"] is None
    mb.save_settings(mb.DEFAULTS, path)
    backup = tmp_path / "bridge.json.corrupt"
    assert backup.read_bytes() == raw and backup.stat().st_mode & 0o777 == 0o600


def test_impossible_position_is_never_advertised():
    logic = mb.BridgeLogic(settings(allow={"gps": True}, position=True))
    for bad in ({"latitude": True, "longitude": False, "altitude": True},
                {"latitude": -91, "longitude": 181}):
        msgs = logic.gps({"fix": True, "satellites": 5, **bad})
        assert json.loads(msgs[-1][1]) == {"fix": True, "satellites": 5}
        assert all("latitude" not in topic and "longitude" not in topic for topic, _, _ in msgs)
    good = logic.gps({"fix": True, "latitude": -90, "longitude": 180})
    assert json.loads(good[-1][1]) == {"fix": True, "latitude": -90, "longitude": 180}


def test_bad_telemetry_containers_do_not_interrupt_other_sources():
    logic = mb.BridgeLogic(settings(allow={"gps": True, "mesh": True, "rails": True}))
    assert logic.gps(["bad"]) == []
    assert logic.mesh_node("!a", "n", ["bad"]) == []
    assert logic.rails(["bad"]) == []
    assert logic.gps({"fix": False})


@pytest.mark.parametrize("allow", [{}, {"gps": False}, {"gps": 1}, {"gps": "true"}, None])
def test_position_permission_cannot_outlive_disabled_gps(tmp_path, allow):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"position": True, "allow": allow}))
    cfg = mb.load_settings(path)
    assert not cfg["position"]
    cfg["allow"]["gps"] = True
    mb.save_settings(cfg, str(path))
    assert not mb.load_settings(path)["position"]


def test_explicit_gps_and_position_permissions_survive_reload(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"position":true,"allow":{"gps":true}}')
    assert mb.load_settings(path)["position"] is True


@pytest.mark.parametrize("fail_at", ["online", "telemetry", "offline"])
def test_paho_rejected_publish_does_not_count_or_leave_a_worker(monkeypatch, fail_at):
    from types import SimpleNamespace

    class Client:
        stopped = False

        def will_set(self, topic, payload, qos, retain):
            assert (topic, payload, qos, retain) == ("aiov2/status", "offline", 0, True)

        def connect(self, *args):
            pass

        def loop_start(self):
            self.on_connect(self, None, {}, 0)

        def is_connected(self):
            return True

        def publish(self, topic, payload, **kwargs):
            stage = payload if payload in ("online", "offline") else "telemetry"
            return SimpleNamespace(rc=4 if stage == fail_at else 0)

        def disconnect(self):
            raise RuntimeError("already disconnected")

        def loop_stop(self):
            self.stopped = True

    client = Client()
    monkeypatch.setattr(mb, "_paho", SimpleNamespace(Client=lambda **kw: client))
    bridge = mb.MqttBridge(settings(allow={"battery": True}))
    assert bridge.start() is (fail_at != "online")
    if fail_at == "telemetry":
        assert bridge.publish_battery({"percent": 50}) == 0
    if fail_at == "offline":
        bridge.stop()
    assert bridge.sent == 0
    assert client.stopped and bridge.client is None
    assert not bridge.logic.announced and bridge.last_error


def test_mini_retained_will_precedes_credentials_and_clean_stop(monkeypatch):
    from unittest.mock import Mock

    sock = Mock()
    sock.recv.return_value = b"\x20\x02\x00\x00"
    monkeypatch.setattr(mb.socket, "create_connection", lambda *a, **kw: sock)
    bridge = mb.MqttBridge(settings(client_id="id", username="u", password="p", base_topic="/kit/one/"),
                           client_factory=lambda s: mb.make_client(s, force_mini=True))
    assert bridge.start()
    bridge.stop()
    packets = mb.parse_packets(b"".join(call.args[0] for call in sock.sendall.call_args_list))
    body = packets[0][2]
    assert body[7] == 0xE6  # user, password, retained QoS 0 will, clean session
    assert body[10:] == b"\x00\x02id\x00\x0ekit/one/status\x00\x07offline\x00\x01u\x00\x01p"
    assert packets[1:] == [(3, 1, b"\x00\x0ekit/one/statusonline"),
                           (3, 1, b"\x00\x0ekit/one/statusoffline"), (14, 0, b"")]


@pytest.mark.parametrize("modern", [False, True])
def test_paho_will_and_fresh_discovery_on_explicit_restart(monkeypatch, modern):
    from types import SimpleNamespace
    from unittest.mock import Mock

    clients = []

    def factory(*args, **kw):
        assert kw["reconnect_on_failure"] is False
        c = Mock()
        c.publish.return_value.rc = 0
        c.is_connected.return_value = True
        c.loop_start.side_effect = lambda: c.on_connect(c, None, {}, 0)
        clients.append(c)
        return c

    paho = SimpleNamespace(Client=factory)
    if modern:
        paho.CallbackAPIVersion = SimpleNamespace(VERSION2=2)
    monkeypatch.setattr(mb, "_paho", paho)
    bridge = mb.MqttBridge(settings(base_topic="/kit/one/", allow={"battery": True}))
    for _ in range(2):
        assert bridge.start()
        client = clients[-1]
        client.will_set.assert_called_once_with("kit/one/status", "offline", qos=0, retain=True)
        assert [c[0] for c in client.method_calls][:2] == ["will_set", "connect"]
        client.publish.assert_called_once_with("kit/one/status", "online", qos=0, retain=True)
        assert bridge.publish_battery({"percent": 72}) == 2
        bridge.stop()
        client.publish.assert_called_with("kit/one/status", "offline", qos=0, retain=True)
        client.loop_stop.assert_called_once()


def test_old_paho_without_reconnect_control_uses_mini(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(mb, "_paho", SimpleNamespace(Client=lambda client_id: None))
    client = mb.make_client(settings(base_topic="kitchen"))
    assert isinstance(client, mb.MiniClient)
    assert client.status_topic == "kitchen/status"
