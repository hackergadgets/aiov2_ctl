"""GUI homes for passive traffic, the MQTT readout and the phone section: pure helpers, all off by default."""
import os

from ops_agent import traffic
from ops_gui import net_panel as n
from ops_gui import power_tools as p


class W:
    def __init__(self, **flags):
        self.settings = flags

    def flag(self, key):
        return self.settings.get(key)


INFO = {"name": "eth0", "carrier": True, "addresses": ["192.168.1.20/24"]}


def test_traffic_off_by_default():
    assert n.win_flag(W(), n.TRAFFIC_FLAG) is False
    ok, why = n.traffic_ready(False, INFO)
    assert not ok and "off" in why


def test_traffic_needs_a_link():
    assert n.traffic_ready(True, None)[0] is False
    assert n.traffic_ready(True, INFO) == (True, "")


def test_traffic_summary_lines():
    t = traffic.Traffic()
    t.feed("12:00:00.000001 IP 192.168.1.20.51000 > 192.168.1.1.53: UDP, length 40")
    lines = traffic.summary(t.state())
    assert lines[0].startswith("1 packets")
    assert any(line.startswith("Apps: DNS") for line in lines)
    assert traffic.summary(None)[0].startswith("0 packets")


def test_mqtt_text_states():
    assert n.mqtt_text(False, {}) == "MQTT bridge off."
    assert "not running" in n.mqtt_text(True, {"host": "h", "port": 1})

    class B:
        client, sent, last_error = object(), 3, ""
    assert "connected to h:1, 3 messages" in n.mqtt_text(True, {"host": "h", "port": 1}, B())
    B.client, B.last_error = None, "refused"
    assert n.mqtt_text(True, {}, B()).endswith("not connected: refused.")


def test_phone_flags_off_by_default():
    w = W()
    assert all(p.flag_on(w, k) is False for k, _ in p.PHONE_FLAGS)
    assert "off" in p.charge_text(False, "")
    assert "never touched" in p.tether_text(False, "up")


def test_phone_texts_when_on():
    assert p.charge_text(True, "phone on USB: none; kit on its charger: no").endswith("no.")
    assert "paused" in p.tether_text(True, "up", paused=True)
    assert p.tether_text(True, "up", "joined") == "Tether keeper on. Link: up. joined"


def test_read_tether_missing_files(tmp_path):
    class P:
        state = str(tmp_path / "s")
        why = str(tmp_path / "w")
        off = str(tmp_path / "o")
    assert p.read_tether(P()) == ("", "", False)
    open(P.state, "w").write("up\n")
    open(P.off, "w").close()
    assert p.read_tether(P()) == ("up", "", True)


def test_no_dashes_in_new_strings():
    for s in (n.mqtt_text(True, {}), n.traffic_ready(False, None)[1], p.tether_text(True, ""),
              p.charge_text(False, "")):
        assert "—" not in s and "–" not in s
