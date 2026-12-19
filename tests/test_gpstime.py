import types
import pytest
from ops_agent import gpstime as g

TRACK = """Reference ID    : 50505300 (PPS)
Stratum         : 1
Ref time (UTC)  : Fri Dec 18 10:00:00 2026
System time     : 0.000001234 seconds slow of NTP time
Last offset     : -0.000000500 seconds
RMS offset      : 0.000002000 seconds
Frequency       : 12.345 ppm fast
Residual freq   : +0.001 ppm
Skew            : 0.050 ppm
Root delay      : 0.000000001 seconds
Root dispersion : 0.000010000 seconds
Update interval : 16.0 seconds
Leap status     : Normal
"""
SRC = """MS Name/IP address         Stratum Poll Reach LastRx Last sample
===============================================================================
#- GPS                           0   4   377    12   +120ms[ +120ms] +/-  200ms
#* PPS                           0   4   377    13   -250ns[ -300ns] +/-  1100ns
^? 192.168.1.1                   2   6     1    40   +1.5ms[ +1.5ms] +/-   20ms
"""

def test_fragment_pps_and_allow():
    t = g.build_fragment("/dev/pps0", ["192.168.4.7/24"])
    assert "noselect" in t and "refclock PPS /dev/pps0 refid PPS lock GPS prefer" in t
    assert "allow 192.168.4.0/24" in t

def test_fragment_no_pps_and_bad_cidr():
    t = g.build_fragment()
    assert "SHM 1" in t and "noselect" not in t and "allow" not in t
    with pytest.raises(ValueError):
        g.build_fragment(allow_networks=["nonsense"])

def test_tracking():
    r = g.parse_tracking(TRACK)
    assert r["ref_name"] == "PPS" and r["stratum"] == 1
    assert r["offset_s"] == pytest.approx(-1.234e-6) and r["frequency_ppm"] == 12.345
    assert r["leap_status"] == "Normal"

def test_sources_and_summary():
    s = g.parse_sources(SRC)
    assert [x["name"] for x in s] == ["GPS", "PPS", "192.168.1.1"]
    assert s[1]["state_name"] == "selected" and s[1]["offset_s"] == pytest.approx(-300e-9)
    assert s[0]["reach"] == 255 and s[2]["mode_name"] == "server"
    assert g.summarise(g.parse_tracking(TRACK), s).startswith("Synchronised to PPS (GPS)")
    assert g.summarise({}, []) == "Not synchronised"

def test_adapters():
    nets = g.adapter_networks({"wlan0": ["192.168.4.1/24", "fe80::1/64"], "lo": ["127.0.0.1/8"]})
    assert nets == {"wlan0": ["192.168.4.0/24"]}
    assert g.allow_list(nets, ["wlan0", "eth0"]) == ["192.168.4.0/24"]

def test_apply_and_status_with_mock():
    calls = []
    def run(argv, inp=None):
        calls.append((argv, inp))
        out = TRACK if argv[-1] == "tracking" else SRC
        return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
    assert g.apply_fragment("x\n", run)[0]
    assert calls[0] == (["sudo", "-n", "tee", g.FRAGMENT_PATH], "x\n")
    assert calls[1][0][-2:] == ["restart", "chrony"]
    assert g.read_status(run)[0]["stratum"] == 1
    fail = lambda argv, inp=None: types.SimpleNamespace(returncode=1, stdout="", stderr="denied")
    ok, msg = g.apply_fragment("x", fail)
    assert not ok and "denied" in msg
    def missing(argv, inp=None):
        raise FileNotFoundError
    assert g.read_status(missing) == ({}, [])
    assert g.remove_fragment(run)[0]


IP_JSON = """[{"ifname":"lo","addr_info":[{"family":"inet","local":"127.0.0.1","prefixlen":8}]},
{"ifname":"wlan0","addr_info":[{"family":"inet","local":"192.168.4.1","prefixlen":24},
{"family":"inet6","local":"fe80::1","prefixlen":64}]},
{"ifname":"eth0","addr_info":[]}]"""


def test_parse_ip_and_networks():
    addrs = g.parse_ip_addr_json(IP_JSON)
    assert addrs["wlan0"] == ["192.168.4.1/24", "fe80::1/64"]
    assert g.adapter_networks(addrs) == {"wlan0": ["192.168.4.0/24"]}
    assert g.parse_ip_addr_json("not json") == {}


def test_read_adapter_networks_runner():
    run = lambda argv: types.SimpleNamespace(stdout=IP_JSON, returncode=0)
    assert g.read_adapter_networks(run) == {"wlan0": ["192.168.4.0/24"]}
    def boom(argv):
        raise OSError("no ip")
    assert g.read_adapter_networks(boom) == {}


def test_serve_choice_toggle_and_fragment():
    prefs = g.toggle_adapter({"other": 1}, "wlan0")
    assert g.chosen_adapters(prefs) == ["wlan0"] and prefs["other"] == 1
    assert g.chosen_adapters(g.toggle_adapter(prefs, "wlan0")) == []
    assert g.chosen_adapters({g.SERVE_PREF: "junk"}) == []
    nets = {"wlan0": ["192.168.4.0/24"]}
    assert "allow 192.168.4.0/24" in g.build_fragment(None, g.allow_list(nets, ["wlan0", "usb0"]))
    assert g.serve_text([], nets) == "Not serving NTP to other kit"
    assert g.serve_text(["wlan0", "usb0"], nets) == "Serving NTP on wlan0 (192.168.4.0/24); usb0 (no address)"
