"""Exercise the foreground link commands with temporary homes and loopback sockets."""
import http.client
import json
import select
import shutil
import ssl
import subprocess
import sys
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import pytest

from ops_agent import mqtt_bridge
from tests.test_mqtt_bridge import FakeBroker


@pytest.fixture
def command(tmp_path):
    script = """
import sys
from ops_agent import cli_link, mqtt_bridge, webaccess
mqtt_bridge._paho = None
webaccess.all_ifaces = lambda: []
webaccess.link_addrs = lambda chosen: {'127.0.0.1': 'fixture'}
def make_webaccess(**kwargs):
    wa = webaccess.WebAccess(snapshot=lambda: {'fixture': 73}, port=0, **kwargs)
    wa.url = lambda: ('https://127.0.0.1:%d/' % wa.servers['127.0.0.1'].server_address[1]
                      if wa.serving() else '')
    return wa
sys.exit(cli_link.main(sys.argv[1:], make_webaccess=make_webaccess))
"""
    def invoke(mode, action, *args):
        cmd = [sys.executable, "-c", script, mode, action, *args, "--json"]
        env = {"HOME": str(tmp_path), "PATH": str(tmp_path)}
        if mode == "--webaccess":
            env["PATH"] = "/usr/bin:/bin"
        if action == "start":
            return subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, text=True)
        return json.loads(subprocess.check_output(cmd, env=env, text=True, timeout=10))
    return invoke


@contextmanager
def serving(command, mode):
    assert command(mode, "status")["state"] == "off"
    proc = command(mode, "start")
    try:
        assert select.select([proc.stdout], [], [], 15)[0]
        report = json.loads(proc.stdout.readline())
        status = command(mode, "status")
        assert "access_code" not in status
        assert status["state"] == report["state"]
        yield report
        assert command(mode, "stop")["state"] == "off"
        assert proc.wait(timeout=5) == 0
        assert command(mode, "status")["state"] == "off"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def test_mqtt_discovery_and_states(command, tmp_path):
    ctl = tmp_path / "aiov2_ctl"
    ctl.write_text("""#!/bin/sh
[ "$*" = "--status --json" ] || exit 1
echo '{"power":{"capacity":73,"direction":"unknown","current":1e999,"voltage":"private"},
       "rails":{"USB":"off","private":"on","SDR":"unknown"}}'
""")
    ctl.chmod(0o700)
    broker = FakeBroker()
    command("--mqtt", "set", "--host", "127.0.0.1", "--port", str(broker.port),
            "--topic", "kit", "--allow", "battery,rails")
    with serving(command, "--mqtt") as report:
        assert report["state"] == "on"
        until = time.monotonic() + 3
        while b"kit/rails/usb/state" not in broker.data and time.monotonic() < until:
            time.sleep(.01)
    broker.t.join(3)
    assert not broker.t.is_alive()
    configs, states, availability = [], {}, []
    for kind, flags, body in mqtt_bridge.parse_packets(broker.data):
        if kind != 3:
            continue
        end = 2 + int.from_bytes(body[:2], "big")
        topic, payload = body[2:end].decode(), body[end:]
        if topic == "kit/status":
            assert flags & 1
            availability.append(payload)
        elif topic.endswith("/config"):
            assert flags & 1 and topic.startswith("homeassistant/sensor/")
            configs.append(json.loads(payload))
        else:
            assert not flags & 1
            states[topic] = json.loads(payload)
    assert availability == [b"online", b"offline"]
    assert states == {"kit/power/battery/state": {"percent": 73}, "kit/rails/usb/state": {"on": False}}
    assert len(configs) == len({c["unique_id"] for c in configs}) == 2
    assert {c["state_topic"] for c in configs} == set(states)
    for cfg in configs:
        assert cfg["availability_topic"] == "kit/status"
        key, = states[cfg["state_topic"]]
        assert cfg["value_template"] == "{{ value_json.%s | default('None') }}" % key


@pytest.mark.skipif(not shutil.which("openssl", path="/usr/bin:/bin"), reason="needs openssl")
def test_https_pair_login_and_query(command, tmp_path):
    with serving(command, "--webaccess") as report:
        url = urlsplit(report["url"])
        assert url.hostname == "127.0.0.1" and url.scheme == "https"
        ca = tmp_path / ".config/ops-agent/webaccess/tls-ca.pem"
        context = ssl.create_default_context(cafile=str(ca))
        headers = {"Origin": report["url"].rstrip("/")}

        def request(path, data=None):
            conn = http.client.HTTPSConnection(url.hostname, url.port, context=context, timeout=5)
            try:
                conn.request("POST" if data else "GET", path, json.dumps(data) if data else None, headers)
                response = conn.getresponse()
                if response.getheader("Set-Cookie"):
                    headers["Cookie"] = response.getheader("Set-Cookie").split(";")[0]
                return response.status, json.loads(response.read())
            finally:
                conn.close()

        assert request("/api/status")[0] == 401
        assert request("/pair/finish", {"code": report["access_code"]})[1]["ok"]
        assert request("/api/status")[1]["login"]
        assert request("/login", {"create": True, "pw": "synthetic-local-pass"})[1]["ok"]
        assert request("/api/status")[1]["fixture"] == 73
