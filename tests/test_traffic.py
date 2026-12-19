import ipaddress
import io
import json
import subprocess

import pytest

from ops_agent import traffic as t

IPJ = json.dumps([{"addr_info": [{"local": "192.168.1.20", "prefixlen": 24},
                                 {"local": "fd00::20", "prefixlen": 64}]}])


def fake_run(argv, **kw):
    assert argv[:2] == ["ip", "-j"]
    return subprocess.CompletedProcess(argv, 0, IPJ, "")


LINES = [
    "12:00:00.000001 IP 192.168.1.20.51000 > 192.168.1.1.53: UDP, length 40",
    "12:00:00.000002 IP 192.168.1.1.53 > 192.168.1.20.51000: UDP, length 120",
    "12:00:00.000003 IP 192.168.1.20.40000 > 192.168.1.5.443: tcp 1400",
    "12:00:00.000004 IP6 fd00::20.5353 > ff02::fb.5353: UDP, length 90",
    "12:00:00.000005 ARP, Request who-has 192.168.1.1 tell 192.168.1.20, length 28",
    "12:00:00.000006 IP 192.168.1.20 > 192.168.1.1: ICMP echo request, id 1, seq 1, length 64",
    "garbage",
]


def test_parse():
    p = t.parse_line(LINES[0])
    assert p["src"] == "192.168.1.20" and p["dport"] == "53" and p["app"] == "DNS" and p["size"] == 40
    assert t.parse_line(LINES[2])["proto"] == "TCP" and t.parse_line(LINES[2])["app"] == "HTTPS"
    p6 = t.parse_line(LINES[3])
    assert p6["src"] == "fd00::20" and p6["proto"] == "IPv6 UDP" and p6["app"] == "mDNS"
    assert t.parse_line(LINES[4])["proto"] == "ARP"
    assert t.parse_line(LINES[5])["proto"] == "ICMP"
    assert t.parse_line("garbage") is None


def test_traffic_state():
    clock = iter(range(100)).__next__
    tr = t.Traffic(ipaddress.ip_network("192.168.1.0/24"), clock=lambda: float(clock()))
    for line in LINES:
        tr.feed(line)
    s = tr.state()
    assert s["packets"] == 7 and s["bytes"] == 40 + 120 + 1400 + 90 + 64
    assert dict(s["proto"])["UDP"] == 2 and dict(s["proto"])["other"] == 1
    assert dict(s["apps"])["DNS"] == 2
    top = s["talkers"][0]
    assert top[0] == "192.168.1.20" and top[3] is True
    assert s["convs"][0][:2] == ["192.168.1.1", "192.168.1.20"] and s["convs"][0][2] == 3
    assert s["pps"] > 0 and "own network" in s["banner"]
    assert s["recent"][0] == "garbage"


def test_gate():
    assert str(t.authorise("eth0", "192.168.1.0/24", run=fake_run)) == "192.168.1.0/24"
    assert str(t.authorise("eth0", "fd00::/64", run=fake_run)) == "fd00::/64"
    for iface, net, why in [("eth0", "10.9.0.0/24", "not on"), ("eth0", "8.8.8.0/24", "not a private"),
                            ("eth0", "192.168.0.0/8", "too wide"), ("eth0; rm", "192.168.1.0/24", "interface"),
                            ("eth0", "nope", "not a subnet")]:
        with pytest.raises(t.Refused, match=why):
            t.authorise(iface, net, run=fake_run)
    pub = json.dumps([{"addr_info": [{"local": "81.2.69.9", "prefixlen": 24}]}])
    run = lambda a, **k: subprocess.CompletedProcess(a, 0, pub, "")
    with pytest.raises(t.Refused):
        t.authorise("eth0", "81.2.69.0/24", run=run)
    assert t.authorise("eth0", "81.2.69.0/24", authorised=["81.2.69.0/24"], run=run)


class FakeProc:
    def __init__(self, argv, **kw):
        self.argv, self.stdout, self.done = argv, io.StringIO("\n".join(LINES) + "\n"), False

    def poll(self):
        return 0 if self.done else None

    def terminate(self):
        self.done = True

    def wait(self, timeout=None):
        return 0


def test_capture_listen_only():
    seen = []
    c = t.Capture("eth0", "192.168.1.0/24", popen=lambda a, **k: seen.append(FakeProc(a, **k)) or seen[-1],
                  run=fake_run).start()
    c.thread.join(2)
    argv = seen[0].argv
    assert argv[0] == "tcpdump" and "-w" not in argv and argv[-2:] == ["net", "192.168.1.0/24"]
    assert c.traffic.state()["packets"] == 7
    c.stop()
    assert not c.running()
