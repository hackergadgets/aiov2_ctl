"""Tests for the headless link CLI: argument parsing, output formatting and the main dispatch, all with
the web access server, the MQTT bridge and the mesh switch faked, so no network, broker or radio is needed."""
import json
import select
import subprocess
import sys
from unittest.mock import Mock

import pytest

from ops_agent import cli_link
from ops_agent.cli_link import CliError


@pytest.fixture(autouse=True)
def private_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli_link.preferences, "PREFERENCES_DIR", str(tmp_path / ".config" / "ops-agent"))



# ---- web access parsing --------------------------------------------------------------------------

def test_parse_webaccess_defaults():
    assert cli_link.parse_webaccess(["status"]) == {"action": "status", "window": None, "json": False}


def test_parse_webaccess_window_and_json():
    assert cli_link.parse_webaccess(["start", "--window", "120", "--json"]) == \
        {"action": "start", "window": 120, "json": True}


def test_parse_webaccess_window_equals_form():
    assert cli_link.parse_webaccess(["start", "--window=90"])["window"] == 90


def test_parse_webaccess_needs_action():
    with pytest.raises(CliError):
        cli_link.parse_webaccess([])


def test_parse_webaccess_rejects_bad_action():
    with pytest.raises(CliError):
        cli_link.parse_webaccess(["restart"])


def test_parse_webaccess_rejects_bad_window():
    with pytest.raises(CliError):
        cli_link.parse_webaccess(["start", "--window", "soon"])
    with pytest.raises(CliError):
        cli_link.parse_webaccess(["start", "--window", "0"])


def test_parse_webaccess_rejects_unknown_option():
    with pytest.raises(CliError):
        cli_link.parse_webaccess(["start", "--loud"])


# ---- mqtt parsing --------------------------------------------------------------------------------

def test_parse_mqtt_status():
    assert cli_link.parse_mqtt(["status"]) == {"action": "status", "json": False, "fields": {}}


def test_parse_mqtt_set_maps_topic_to_base_topic():
    opts = cli_link.parse_mqtt(["set", "--host", "pi.local", "--port", "1883", "--topic", "aiov2",
                                "--username", "u", "--password", "pw"])
    assert opts["action"] == "set"
    assert opts["fields"] == {"host": "pi.local", "port": "1883", "base_topic": "aiov2",
                              "username": "u", "password": "pw"}


def test_parse_mqtt_set_needs_a_field():
    with pytest.raises(CliError):
        cli_link.parse_mqtt(["set"])


def test_parse_mqtt_fields_only_for_set():
    with pytest.raises(CliError):
        cli_link.parse_mqtt(["start", "--host", "pi.local"])


def test_parse_mqtt_rejects_bad_action():
    with pytest.raises(CliError):
        cli_link.parse_mqtt(["publish"])


# ---- meshcore parsing ----------------------------------------------------------------------------

def test_parse_meshcore_status():
    assert cli_link.parse_meshcore(["status"]) == {"action": "status", "name": None, "json": False}


def test_parse_meshcore_engine_name():
    assert cli_link.parse_meshcore(["engine", "meshcore", "--json"]) == \
        {"action": "engine", "name": "meshcore", "json": True}


def test_parse_meshcore_engine_needs_name():
    with pytest.raises(CliError):
        cli_link.parse_meshcore(["engine"])


def test_parse_meshcore_rejects_unknown_engine():
    with pytest.raises(CliError):
        cli_link.parse_meshcore(["engine", "zigbee"])


def test_parse_meshcore_rejects_bad_action():
    with pytest.raises(CliError):
        cli_link.parse_meshcore(["select", "meshcore"])


# ---- formatting ----------------------------------------------------------------------------------

def test_format_result_text():
    text = cli_link.format_result({"state": "serving", "url": "https://10.0.0.1:8443/"}, False)
    assert "state: serving" in text
    assert "url: https://10.0.0.1:8443/" in text


def test_format_result_json_is_valid():
    out = cli_link.format_result({"state": "off", "adapters": ["Ethernet (eth0)"]}, True)
    assert json.loads(out) == {"state": "off", "adapters": ["Ethernet (eth0)"]}


def test_format_result_lists_render_in_text():
    assert "adapters: Ethernet (eth0), Phone link (bnep0)" in \
        cli_link.format_result({"adapters": ["Ethernet (eth0)", "Phone link (bnep0)"]}, False)


def test_format_result_empty_list_in_text():
    assert "adapters: (none)" in cli_link.format_result({"adapters": []}, False)


def test_mask_password_hides_the_secret():
    assert cli_link.mask_password({"host": "x", "password": "hunter2"})["password"] == "(set)"
    assert cli_link.mask_password({"host": "x", "password": ""})["password"] == "(none)"


# ---- fakes ---------------------------------------------------------------------------------------

class FakeWebAccess:
    def __init__(self, url="https://10.0.0.1:8443/", tls=True):
        self._url = url
        self.opened = None
        self.closed = False
        self.tls = tls

        class _Pairing:
            def start(self_inner):
                return True, 120

            def showing(self_inner):
                return "123456", 118
        self.pairing = _Pairing()

        class _Window:
            def is_open(self_inner):
                return False
        self.window = _Window()
        self.adapters = None

    def open_for(self, secs):
        self.opened = secs

    def url(self):
        return self._url

    def close(self):
        self.closed = True


class FakeBridge:
    def __init__(self, settings, ok=True):
        self.settings = settings
        self._ok = ok
        self.last_error = "" if ok else "connection refused"
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True
        return self._ok

    def stop(self):
        self.stopped = True


class FakeMqtt:
    _paho = None

    def __init__(self):
        self.saved = None
        self.stored = {"enabled": False, "host": "localhost", "port": 1883, "base_topic": "aiov2",
                       "username": "", "password": ""}

    def load_settings(self):
        return dict(self.stored)

    def update_fields(self, settings, host=None, port=None, base_topic=None, username=None, password=None):
        out = dict(settings)
        if host is not None:
            out["host"] = host
        if port is not None:
            out["port"] = int(port)
        if base_topic is not None:
            out["base_topic"] = base_topic
        if username is not None:
            out["username"] = username
        if password is not None:
            out["password"] = password
        return out

    def save_settings(self, settings):
        self.saved = self.stored = dict(settings)


class FakeSwitch:
    def __init__(self, ok=True, message="MeshCore is on the air as a companion"):
        self._ok = ok
        self._message = message
        self.switched = []

    def switch(self, name):
        self.switched.append(name)
        return self._ok, self._message

    def status(self):
        return {"mesh": "meshcore", "meshtastic": False, "meshcore": {"active": True}}


# ---- web access dispatch -------------------------------------------------------------------------

def test_webaccess_start_shows_url_and_code_then_closes():
    fake = FakeWebAccess()
    captured = []
    code = cli_link.main(["--webaccess", "start", "--json"], make_webaccess=lambda tls=True: fake,
                         webaccess_wait=lambda wa: None, webaccess_tls=False, out=captured.append)
    assert code == cli_link.EXIT_OK
    data = json.loads(captured[0])
    assert data["url"] == "https://10.0.0.1:8443/"
    assert data["access_code"] == "123456"
    assert fake.opened is not None            # the window was opened
    assert fake.closed                        # and closed again when the wait returned


def test_webaccess_start_fails_closed_with_no_adapter():
    fake = FakeWebAccess(url="")
    errs = []
    code = cli_link.main(["--webaccess", "start"], make_webaccess=lambda tls=True: fake,
                         webaccess_wait=lambda wa: None, webaccess_tls=False, err=errs.append)
    assert code == cli_link.EXIT_ERROR
    assert fake.closed                        # opened then closed at once, never left listening
    assert "no safe adapter" in errs[0]


# ---- mqtt dispatch -------------------------------------------------------------------------------

def test_mqtt_set_saves_merged_and_masks_password():
    mqtt = FakeMqtt()
    captured = []
    code = cli_link.main(["--mqtt", "set", "--host", "pi.local", "--topic", "kit", "--password", "s3cret"],
                         mqtt_module=mqtt, out=captured.append)
    assert code == cli_link.EXIT_OK
    assert mqtt.saved["host"] == "pi.local"
    assert mqtt.saved["base_topic"] == "kit"
    assert mqtt.saved["password"] == "s3cret"      # stored in full
    assert "s3cret" not in captured[0]             # but never printed
    assert "(set)" in captured[0]


def test_mqtt_enabled_only_while_serving():
    mqtt = FakeMqtt()
    bridge = FakeBridge({}, ok=True)
    captured = []
    def check_live(running):
        assert running is bridge and bridge.started and not bridge.stopped
        assert mqtt.saved["enabled"] is True
        assert "state: on" in captured[0]

    code = cli_link.main(["--mqtt", "start"], mqtt_module=mqtt, make_bridge=lambda s: bridge,
                         mqtt_wait=check_live, out=captured.append)
    assert code == cli_link.EXIT_OK
    assert mqtt.saved["enabled"] is False
    assert bridge.started and bridge.stopped


def test_mqtt_start_fails_when_broker_unreachable():
    mqtt = FakeMqtt()
    bridge = FakeBridge({}, ok=False)
    errs = []
    code = cli_link.main(["--mqtt", "start"], mqtt_module=mqtt, make_bridge=lambda s: bridge, err=errs.append)
    assert code == cli_link.EXIT_ERROR
    assert "could not reach the broker" in errs[0]
    assert not mqtt.stored["enabled"]


def test_mqtt_status_reports_without_connecting():
    mqtt = FakeMqtt()
    captured = []
    code = cli_link.main(["--mqtt", "status", "--json"], mqtt_module=mqtt, out=captured.append)
    assert code == cli_link.EXIT_OK
    assert json.loads(captured[0])["state"] == "off"


# ---- meshcore dispatch ---------------------------------------------------------------------------

def test_meshcore_status():
    switch = FakeSwitch()
    captured = []
    code = cli_link.main(["--meshcore", "status", "--json"], make_switch=lambda: switch, out=captured.append)
    assert code == cli_link.EXIT_OK
    assert json.loads(captured[0])["mesh"] == "meshcore"


def test_meshcore_engine_meshtastic_is_one_shot():
    switch = FakeSwitch(message="Meshtastic is running")
    captured = []
    code = cli_link.main(["--meshcore", "engine", "meshtastic"], make_switch=lambda: switch,
                         meshcore_wait=lambda s: None, out=captured.append)
    assert code == cli_link.EXIT_OK
    assert switch.switched == ["meshtastic"]       # switched once, no off afterwards


def test_meshcore_engine_meshcore_serves_then_turns_off():
    switch = FakeSwitch()
    captured = []
    code = cli_link.main(["--meshcore", "engine", "meshcore"], make_switch=lambda: switch,
                         meshcore_wait=lambda s: None, out=captured.append)
    assert code == cli_link.EXIT_OK
    assert switch.switched == ["meshcore", "off"]  # on the air, then handed back when the wait returned


def test_meshcore_engine_busy_radio_fails_closed():
    switch = FakeSwitch(ok=False, message="Something else holds the LoRa radio")
    errs = []
    code = cli_link.main(["--meshcore", "engine", "meshcore"], make_switch=lambda: switch,
                         meshcore_wait=lambda s: None, err=errs.append)
    assert code == cli_link.EXIT_BUSY
    assert "holds the LoRa radio" in errs[0]


def test_web_start_error_always_closes():
    wa = FakeWebAccess()

    def fail(secs):
        raise OSError("certificate failed")

    wa.open_for = fail
    assert cli_link.main(["--webaccess", "start"], make_webaccess=lambda **kw: wa,
                         webaccess_tls=False) == cli_link.EXIT_ERROR
    assert wa.closed


def test_web_session_across_processes(tmp_path):
    # Run the real foreground loop with no network. stdout is a pipe, so this
    # also tests that the code is flushed while it is still usable.
    script = """
from ops_agent import cli_link, webaccess
wa = webaccess.WebAccess()
wa.reconcile = lambda *a: None
wa.url = lambda: 'https://192.0.2.1:8443/'
raise SystemExit(cli_link.main(['--webaccess', 'start', '--json', '--window', '999999'],
                              make_webaccess=lambda **kw: wa, webaccess_tls=False))
"""
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert select.select([proc.stdout], [], [], 10)[0]
        ready = json.loads(proc.stdout.readline())
        assert len(ready["access_code"]) == 6 and ready["window_seconds"] == 43200
        assert proc.poll() is None
        results = []
        for action in ("status", "stop", "status"):
            wa = FakeWebAccess()
            assert cli_link.main(["--webaccess", action, "--json"], out=results.append,
                                 make_webaccess=lambda **kw: wa) == 0
            assert wa.opened is None
        assert [json.loads(line)["state"] for line in results] == ["serving", "off", "off"]
        assert "access_code" not in results[0]
        assert proc.wait(timeout=5) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_mqtt_set_and_stop_use_private_store(tmp_path):
    script = "from ops_agent.cli_link import main; import sys; sys.exit(main(sys.argv[1:]))"

    def run(*args):
        return subprocess.check_output([sys.executable, "-c", script, "--mqtt", *args, "--json"], text=True)

    report = run("set", "--host", "mybroker", "--password", "secret", "--allow", "battery,rails")
    assert "secret" not in report
    store = tmp_path / ".config/ops-agent/mqtt_bridge.json"
    assert store.stat().st_mode & 0o777 == 0o600
    assert json.loads(store.read_text())["password"] == "secret"
    status = json.loads(run("status"))
    assert status["allow"]["rails"] and not status["allow"]["gps"]
    assert status["password"] == "(set)"
    assert json.loads(run("stop"))["state"] == "off"


def test_mqtt_no_connection_on_stop_or_invalid_set():
    mqtt = FakeMqtt()
    mqtt.stored["enabled"] = True
    assert cli_link.main(["--mqtt", "stop"], mqtt_module=mqtt, make_bridge=lambda s: pytest.fail()) == 0
    assert mqtt.saved["enabled"] is False
    for port in ("0", "65536", "--json", "１８８３", "1_883", ""):
        assert cli_link.main(["--mqtt", "set", "--port", port], mqtt_module=mqtt) == cli_link.EXIT_USAGE


def test_mqtt_invalid_saved_port_requires_explicit_correction():
    mqtt = FakeMqtt()
    mqtt.stored.update(port=None, password="fixture")
    for args in (["start"], ["set", "--host", "elsewhere"]):
        errors = []
        assert cli_link.main(["--mqtt", *args], mqtt_module=mqtt, make_bridge=lambda s: pytest.fail(),
                             err=errors.append) == cli_link.EXIT_USAGE
        assert "--port" in errors[0] and mqtt.saved is None
    assert cli_link.main(["--mqtt", "set", "--port", "65535"], mqtt_module=mqtt) == cli_link.EXIT_OK
    assert mqtt.saved["port"] == 65535 and not mqtt.saved["password"]


def test_damaged_mqtt_requires_explicit_destination(tmp_path):
    from ops_agent import mqtt_bridge as mb

    path = tmp_path / "mqtt_bridge.json"
    path.write_bytes(b'{"password":"private"')

    class Store:
        load_settings = staticmethod(lambda: mb.load_settings(path))
        save_settings = staticmethod(lambda settings: mb.save_settings(settings, path))
        update_fields = staticmethod(mb.update_fields)

    for args in (["start"], ["set", "--port", "1883"], ["set", "--host", "example.test"]):
        errors = []
        assert cli_link.main(["--mqtt", *args], mqtt_module=Store, make_bridge=lambda s: pytest.fail(),
                             err=errors.append) == cli_link.EXIT_USAGE
        assert mb.DAMAGED in errors[0] and "private" not in errors[0]
    output = []
    assert cli_link.main(["--mqtt", "set", "--host", "example.test", "--port", "1883", "--json"],
                         mqtt_module=Store, out=output.append) == 0
    assert ".corrupt" in output[0] and "private" not in output[0]
    assert mb.load_settings(path)["host"] == "example.test"


def test_mqtt_only_publishes_allowed_readings(monkeypatch):
    from ops_agent import mqtt_bridge
    snap = {"power": {"capacity": 75, "voltage": 4.1}, "rails": {"GPS": "off", "SDR": "on"}}
    run = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps(snap)))
    monkeypatch.setattr(subprocess, "run", run)
    settings = dict(mqtt_bridge.DEFAULTS, allow={"rails": True})
    bridge = mqtt_bridge.MqttBridge(settings)
    messages = []
    bridge._send = messages.extend
    cli_link._publish_power(bridge, settings["allow"])
    run.assert_called_once_with(["aiov2_ctl", "--status", "--json"], stdout=subprocess.PIPE,
                                check=True, timeout=5, text=True)
    states = [json.loads(v) for topic, v, retain in messages if not retain]
    assert states == [{"on": False}, {"on": True}]


@pytest.mark.parametrize("failure", [FileNotFoundError(), subprocess.TimeoutExpired("aiov2_ctl", 5),
                                     subprocess.CalledProcessError(1, "aiov2_ctl", output='{"rails":{"GPS":"on"}}')])
def test_mqtt_ignores_failed_power_reads(monkeypatch, failure):
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=failure))
    bridge = Mock()
    cli_link._publish_power(bridge, {"rails": True, "battery": True})
    assert not bridge.mock_calls


def test_mesh_status_observes_service_and_foreground_engine():
    switch = FakeSwitch()
    results = []

    def check_live(owner):
        assert owner.switched == ["meshcore"]
        assert cli_link.main(["--meshcore", "status", "--json"], make_switch=lambda: pytest.fail(),
                             out=results.append) == 0
        assert json.loads(results[-1])["meshcore"]["active"]

    assert cli_link.main(["--meshcore", "engine", "meshcore"], make_switch=lambda: switch,
                         meshcore_wait=check_live) == 0
    switch.status = lambda: {"mesh": "off", "meshtastic": True, "meshcore": None}
    assert cli_link.main(["--meshcore", "status", "--json"], make_switch=lambda: switch,
                         out=results.append) == 0
    assert json.loads(results[-1])["mesh"] == "meshtastic"


def test_live_mqtt_bridge_stops_from_another_process(tmp_path):
    from ops_agent import mqtt_bridge
    from tests.test_mqtt_bridge import FakeBroker

    broker = FakeBroker()
    path = tmp_path / ".config/ops-agent/mqtt_bridge.json"
    mqtt_bridge.save_settings(dict(mqtt_bridge.DEFAULTS, host="127.0.0.1", port=broker.port), path)
    script = """
import sys
from ops_agent import cli_link, mqtt_bridge
mqtt_bridge._paho = None
raise SystemExit(cli_link.main(['--mqtt', 'start', '--json']))
"""
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert select.select([proc.stdout], [], [], 10)[0]
        assert json.loads(proc.stdout.readline())["state"] == "on"
        assert mqtt_bridge.load_settings(path)["enabled"]
        assert proc.poll() is None
        # Point the invoking process at the same isolated config as the child.
        class Store:
            def load_settings(self):
                return mqtt_bridge.load_settings(path)

            def save_settings(self, settings):
                mqtt_bridge.save_settings(settings, path)

        for action, expected in [("status", "on"), ("stop", "off"), ("status", "off")]:
            output = []
            assert cli_link.main(["--mqtt", action, "--json"], mqtt_module=Store(), out=output.append) == 0
            report = json.loads(output[0])
            assert report["state"] == expected
        assert proc.wait(timeout=5) == 0
        assert not mqtt_bridge.load_settings(path)["enabled"]
        broker.t.join(3)
        published = [body for kind, _, body in mqtt_bridge.parse_packets(broker.data) if kind == 3]
        assert len(published) == 2
        assert published[0].endswith(b"online") and published[1].endswith(b"offline")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_mesh_cannot_switch_or_power_down_another_owners_radio(tmp_path):
    from ops_agent.meshcore_engine import MeshSwitch, RadioLock
    path = str(tmp_path / "lora")
    owner = RadioLock(path)
    assert owner.take()
    try:
        switch = MeshSwitch(lock=RadioLock(path), run=lambda *a, **kw: pytest.fail("touched the radio"))
        for target in ("off", "meshtastic", "meshcore"):
            assert cli_link.main(["--meshcore", "engine", target],
                                 make_switch=lambda: switch) == cli_link.EXIT_BUSY
    finally:
        owner.drop()


def test_source_changes_preserve_other_choices_and_never_enable_position():
    mqtt = FakeMqtt()
    mqtt.stored.update(allow={"battery": True, "mesh": True, "rails": True}, position=False)
    assert cli_link.main(["--mqtt", "set", "--allow", "gps,sensors433", "--deny", "rails"],
                         mqtt_module=mqtt) == 0
    assert mqtt.saved["allow"] == {"battery": True, "rails": False, "gps": True, "mesh": True, "sensors433": True}
    assert mqtt.saved["position"] is False
    assert cli_link.main(["--mqtt", "set", "--allow", "none"], mqtt_module=mqtt) == 0
    assert {k for k, v in mqtt.saved["allow"].items() if v} == {"mesh"}
    for source in ("", "position", "mesh", "rails,other"):
        with pytest.raises(CliError):
            cli_link.parse_mqtt(["set", "--allow", source])


@pytest.mark.parametrize("allowed,busy", [(False, False), (True, False), (True, True)])
def test_sensor_feed_is_opt_in_locked_and_released(monkeypatch, allowed, busy):
    from types import SimpleNamespace
    from ops_agent import sensors433

    events = []

    class Receiver:
        def __init__(self, tracker):
            tracker.add_reading({"model": "Outdoor", "id": 3, "temperature_C": 5.5})

        def start(self):
            events.append("start")
            return not busy, "Busy: another screen has the dongle" if busy else "Listening"

        def running(self):
            return True

        def stop(self):
            events.append("stop")

    monkeypatch.setattr(sensors433, "Rtl433Runner", Receiver)
    monkeypatch.setattr(cli_link.time, "sleep", lambda _: None)
    ticks = iter([False, True])
    session = SimpleNamespace(stopping=lambda: next(ticks))
    bridge = SimpleNamespace(settings={"allow": {"sensors433": allowed}},
                             client=SimpleNamespace(connected=True, ping_if_due=lambda: None),
                             publish_sensor433=lambda *args: events.append(args))
    if busy:
        with pytest.raises(CliError) as exc:
            cli_link._serve_mqtt(bridge, session)
        assert exc.value.code == cli_link.EXIT_BUSY
        assert events == ["start", "stop"]
    else:
        cli_link._serve_mqtt(bridge, session)
        assert events == (["start", ("Outdoor|3|", "Outdoor", {"temperature_C": 5.5}), "stop"] if allowed else [])


@pytest.mark.parametrize("bad", ["{", "{}", '{"adapters":[{}]}', '{"adapters":"eth0"}'])
def test_invalid_saved_adapters_do_not_restore_default_bindings(tmp_path, bad):
    from ops_agent import webaccess
    state = str(tmp_path)
    assert webaccess.WebAccess(state_dir=state).adapters is None
    (tmp_path / "adapters.json").write_text(bad)
    wa = webaccess.WebAccess(state_dir=state)
    assert wa.adapters == [] and wa.tls and not wa.serving()
    assert webaccess.link_addrs(wa.adapters, "2: eth0 inet 192.0.2.1/24") == {}


@pytest.mark.parametrize("target", ["meshcore", "meshtastic"])
def test_failed_rail_does_not_start_a_mesh_engine(tmp_path, target):
    from ops_agent.meshcore_engine import MeshSwitch, RadioLock
    from types import SimpleNamespace

    def run(argv, **kwargs):
        assert argv[:2] != ["systemctl", "start"]
        return SimpleNamespace(returncode=3, stdout="")

    lock = RadioLock(str(tmp_path / "radio"))
    switch = MeshSwitch(engine_factory=lambda: pytest.fail("started engine"), run=run, lock=lock)
    ok, message = switch.switch(target)
    assert not ok and "rail" in message and lock.fd is None
