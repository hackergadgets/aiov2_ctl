"""Tests for the headless link CLI: argument parsing, output formatting and the main dispatch, all with
the web access server, the MQTT bridge and the mesh switch faked, so no network, broker or radio is needed."""
import json

import pytest

from ops_agent import cli_link
from ops_agent.cli_link import CliError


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
        self.saved = dict(settings)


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


def test_mqtt_start_marks_enabled_and_checks_broker():
    mqtt = FakeMqtt()
    bridge = FakeBridge({}, ok=True)
    captured = []
    code = cli_link.main(["--mqtt", "start"], mqtt_module=mqtt, make_bridge=lambda s: bridge,
                         out=captured.append)
    assert code == cli_link.EXIT_OK
    assert mqtt.saved["enabled"] is True
    assert bridge.started and bridge.stopped


def test_mqtt_start_fails_when_broker_unreachable():
    mqtt = FakeMqtt()
    bridge = FakeBridge({}, ok=False)
    errs = []
    code = cli_link.main(["--mqtt", "start"], mqtt_module=mqtt, make_bridge=lambda s: bridge, err=errs.append)
    assert code == cli_link.EXIT_ERROR
    assert "could not reach the broker" in errs[0]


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
