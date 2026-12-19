"""Tests for ops_agent.netscan and the ported ops_agent.netprofile (no nmap, no network)."""
import io
import ipaddress
import json
import os

import pytest

from ops_agent import netprofile, netscan as ns

LINK = {"iface": "wlan0", "net": "192.168.1.0/24"}
OWN = ["192.168.1.50"]

XML = """<?xml version="1.0"?><nmaprun>
<host><status state="up"/><address addr="192.168.1.20" addrtype="ipv4"/>
<address addr="AA:BB:CC:00:11:22" addrtype="mac" vendor="Espressif"/>
<ports>
<port protocol="tcp" portid="23"><state state="open"/><service name="telnet"/></port>
<port protocol="tcp" portid="22"><state state="open"/><service name="ssh" product="OpenSSH" version="7.4"/></port>
<port protocol="tcp" portid="80"><state state="closed"/></port>
</ports></host>
<host><status state="down"/><address addr="192.168.1.21" addrtype="ipv4"/></host>
<host><status state="up"/><address addr="192.168.1.50" addrtype="ipv4"/>
<ports><port protocol="tcp" portid="23"><state state="open"/></port></ports></host>
</nmaprun>"""


@pytest.fixture
def xml(tmp_path):
    p = tmp_path / "profile-tcp.xml"
    p.write_text(XML)
    return str(p)


def test_pace_budget():
    assert ns.pace(20, 500) == ["--max-hostgroup", "8", "--scan-delay", "16ms", "--max-scan-delay", "20ms"]
    assert ns.pace(1, 100, udp=True) == ["--max-hostgroup", "1", "--scan-delay", "10ms"]
    # g devices each one probe per delay ms never exceeds the cap
    for rate in (100, 500):
        for n in (1, 3, 8, 50):
            a = ns.pace(n, rate)
            g, d = int(a[1]), int(a[3][:-2])
            assert g * 1000 / d <= rate


def test_sweep_parts_fit_one_second():
    addrs = ["10.0.0.%d" % i for i in range(1, 255)]
    for rate in (100, 500):
        parts = ns.sweep_parts(addrs, rate)
        assert sum(map(len, parts)) == 254
        assert all(len(p) * ns.ARP_COST <= rate for p in parts)
    assert ns.part_size(100, ns.PING_COST) == 4


def test_parse_never_and_read(tmp_path):
    nets = ns.parse_never("# c\n192.168.1.1\n10.0.0.0/30  # printer\n\n::1\n")
    assert [str(n) for n in nets] == ["192.168.1.1/32", "10.0.0.0/30"]
    with pytest.raises(ns.Refused):
        ns.parse_never("1.2.3.4 5.6.7.8")
    assert ns.read_never(str(tmp_path / "missing")) == []


def test_check_target():
    never = ns.parse_never("192.168.1.9")
    assert ns.check_target("192.168.1.20", LINK, never, OWN) == "192.168.1.20"
    for bad in ("192.168.1.9", "192.168.1.50", "192.168.2.1", "192.168.1.0", "192.168.1.255", "nope", "::1"):
        with pytest.raises(ns.Refused):
            ns.check_target(bad, LINK, never, OWN)


def test_public_network_refused():
    with pytest.raises(ns.Refused):
        ns.check_link({"net": "8.8.8.0/24"})
    with pytest.raises(ns.Refused):
        ns.plan("quick", {"net": "8.8.8.0/24"}, True)


def test_plan_needs_confirmation():
    with pytest.raises(ns.Refused):
        ns.plan("quick", LINK, False, OWN)
    with pytest.raises(ns.Refused):
        ns.plan("bogus", LINK, True, OWN)


def test_scope_excludes_own_and_never_and_caps():
    s = ns.scope(LINK, ns.parse_never("192.168.1.9"), OWN)
    assert "192.168.1.50" not in s and "192.168.1.9" not in s and len(s) == 252
    big = ns.scope({"net": "10.0.0.0/8"}, [], ["10.1.2.3"])
    assert len(big) <= ns.MAX_SCOPE and "10.1.0.1" in big


def test_plan_quick_and_profile():
    steps = ns.plan("quick", LINK, True, OWN, nmap="/usr/bin/nmap", xfile="/x", outdir="/o")
    sweeps = [s for s in steps if s["name"].startswith("sweep-")]
    assert len(sweeps) == 2 and all(s["pause"] == 1.0 for s in sweeps)
    q = steps[-1]
    assert q["targets"] == "live" and "--top-ports" in q["argv"] and "100" in q["argv"]
    assert q["argv"][:4] == ["/usr/bin/nmap", "-n", "--max-rate", "450"]
    assert "--excludefile" in q["argv"] and "/o/quick.xml" in q["argv"]
    prof = ns.plan("profile", LINK, True, OWN, gentle=True)
    names = [s["name"] for s in prof if not s["name"].startswith("sweep-")]
    assert names == ["profile-tcp", "profile-udp"]
    tcp = prof[-2]["argv"]
    assert "90" in tcp and "-T3" in tcp and "-sV" in tcp and ns.QUICK_TCP_SCRIPTS in tcp


def test_plan_deep():
    steps = ns.plan("deep", LINK, True, OWN, targets=["192.168.1.30", "192.168.1.20", "192.168.1.20"])
    assert [s["targets"] for s in steps] == [["192.168.1.20"]] * 2 + [["192.168.1.30"]] * 2
    assert "-p-" in steps[0]["argv"] and steps[0]["argv"][-1] == "192.168.1.20"
    with pytest.raises(ns.Refused):
        ns.plan("deep", LINK, True, OWN, targets=[])
    with pytest.raises(ns.Refused):
        ns.plan("deep", LINK, True, OWN, targets=["192.168.1.%d" % i for i in range(1, 19)])


def test_deep_scripts_exclude_intrusive():
    for word in ("brute", "exploit", "intrusive", "vuln", "dos"):
        assert word in ns.DEEP_SCRIPTS.split("and not")[1]


def test_exclude_lines():
    assert ns.exclude_lines(ns.parse_never("10.0.0.0/30"), OWN, "192.168.1.1") == \
        ["10.0.0.0/30", "192.168.1.1", "192.168.1.50"]


def test_parse_progress():
    assert ns.parse_progress("SYN Stealth Scan Timing: About 42.50% done; ETC: 12:00") == {"pct": 42.5}
    p = ns.parse_progress("Stats: 0:00:10 elapsed; 3 hosts completed (5 up), 2 undergoing Service Scan")
    assert p == {"done": 3, "up": 5, "left": 2, "task": "Service Scan"}
    assert ns.parse_progress("nothing") is None


def test_read_xml_and_flags(xml):
    hosts = netprofile.read_xml(xml, {})
    assert set(hosts) == {"192.168.1.20", "192.168.1.50"}
    assert set(hosts["192.168.1.20"]["ports"]) == {"23/tcp", "22/tcp"}
    profs = ns.profiles([xml], own=OWN)
    dev = profs[0]
    assert dev["guess"].startswith("smart-home device")
    assert any("Telnet" in f for f in dev["flags"]) and any("OpenSSH older" in f for f in dev["flags"])
    assert profs[1]["is_kit"] and profs[1]["flags"] == []
    assert ns.deep_candidates(profs) == ["192.168.1.20"]
    fs = ns.findings(profs)
    assert {f["severity"] for f in fs} <= {"high", "warn", "info"}
    assert any(f["severity"] == "high" for f in fs) and all(f["subject"] == "192.168.1.20" for f in fs)


def test_read_xml_cut_short(tmp_path):
    p = tmp_path / "cut.xml"
    p.write_text(XML[:XML.index("<host><status state=\"down\"")] + "<host><status")
    assert list(netprofile.read_xml(str(p), {})) == ["192.168.1.20"]


def test_old_software():
    assert netprofile.old_software("nginx", "1.14.0")
    assert not netprofile.old_software("nginx", "1.25.3")
    assert netprofile.old_software("Apache httpd", "2.4.62", "OpenSSL/1.0.2k")


def test_warning_text():
    w = ns.scan_warning("deep", LINK)
    assert "192.168.1.0/24" in w and "hours" in w and "own" in w
    assert chr(0x2014) not in w and chr(0x2013) not in w
    assert "100 probe" in ns.scan_warning("quick", LINK, gentle=True)


IPERF = {"end": {"sum_received": {"bits_per_second": 94.3e6, "seconds": 10.0, "bytes": 117875000},
                 "sum_sent": {"retransmits": 3}}}


def test_iperf3():
    assert ns.iperf3_argv("10.0.0.2", 5, port=5202) == ["iperf3", "-c", "10.0.0.2", "-t", "5", "-J", "-p", "5202", "-R"]
    r = ns.parse_iperf3(json.dumps(IPERF))
    assert r["mbps"] == 94.3 and r["retransmits"] == 3
    u = ns.parse_iperf3(json.dumps({"end": {"sum": {"bits_per_second": 1e6, "jitter_ms": 0.5, "lost_percent": 1}}}))
    assert u["jitter_ms"] == 0.5
    with pytest.raises(OSError):
        ns.parse_iperf3('{"error": "unable to connect"}')


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_http_download():
    t = iter([0.0, 0.1] + [0.1 + i for i in range(1, 10)])
    r = ns.http_download("http://x", 15, opener=lambda req, timeout: FakeResp(b"a" * 300000),
                         clock=lambda: next(t), chunk=100000)
    assert r["method"] == "http" and r["bytes"] == 300000 and r["first_byte_ms"] == 100.0 and r["mbps"] > 0


def test_speed_test_choice():
    class R:
        stdout = json.dumps(IPERF)
    calls = []
    run = lambda argv, **k: calls.append(argv) or R()        # noqa: E731
    dl = lambda url, max_seconds: {"method": "http", "url": url}  # noqa: E731
    assert ns.speed_test("10.0.0.2", which=lambda n: "/usr/bin/iperf3", run=run, download=dl)["method"] == "iperf3"
    assert calls[0][0] == "/usr/bin/iperf3"
    assert ns.speed_test("10.0.0.2", url="http://u", which=lambda n: None, run=run, download=dl)["url"] == "http://u"
    assert ns.speed_test(None, url="http://u", which=lambda n: "/x", run=run, download=dl)["method"] == "http"
    with pytest.raises(OSError):
        ns.speed_test(None, url="", which=lambda n: None, run=run, download=dl)


def test_runner_with_fake_nmap(tmp_path, xml):
    class P:
        def __init__(self, argv, **k):
            out = argv[argv.index("-oX") + 1]
            with open(out, "w") as f:
                f.write(XML)
            self.stdout = iter(["Timing: About 50.00% done\n"])

        def wait(self):
            return 0

        def poll(self):
            return 0

    seen, done = [], []
    r = ns.NmapRunner("quick", LINK, OWN, outdir=str(tmp_path), nmap="nmap", popen=P, sleep=lambda s: None)
    with pytest.raises(ns.Refused):
        r.start(False)
    r.start(True, seen.append, done.append)
    r.thread.join(5)
    assert done and done[0]["error"] is None
    assert any(s["pct"] == 50.0 for s in seen)
    assert done[0]["profiles"][0]["ip"] == "192.168.1.20"
    assert not [f for f in os.listdir(tmp_path) if f.startswith("exclude-")]


def test_scope_stays_inside_connected_network():
    # An own address from another network must not push the capped scope outside the connected range.
    big = ns.scope({"net": "10.0.0.0/8"}, [], ["192.168.0.5"])
    link = ns.check_link({"net": "10.0.0.0/8"})
    assert big and all(ipaddress.ip_address(a) in link for a in big)


def test_stop_between_check_and_popen_launches_nothing():
    # Pressing Stop after the loop's stopped check but as the subprocess is about to be created must
    # not start the stage: the lock lets stop() win and the runner raises before any Popen.
    launched = []

    class P:
        def __init__(self, argv, **k):
            launched.append(argv)
            self.stdout = iter([])

        def wait(self):
            return 0

        def poll(self):
            return None

    r = ns.NmapRunner("quick", LINK, OWN, nmap="nmap", popen=P, sleep=lambda s: None)
    r._proc_lock.acquire()           # hold the lock as if stop() were mid-flight
    steps = ns.plan("quick", LINK, True, OWN, nmap="nmap", xfile="/x", outdir="/o")
    import threading as _t
    t = _t.Thread(target=r._run, args=(steps, "/dev/null", None, lambda d: None))
    t.start()
    r.stopped = True                 # cancellation arrives while the lock is held
    r._proc_lock.release()
    t.join(5)
    assert not launched
