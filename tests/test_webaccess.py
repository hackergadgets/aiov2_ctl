"""Tests for ops_agent.webaccess (phone web access). Ports Spectral's test_phoneweb363 checks to pytest.
Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence."""
import http.client
import json
import os
import stat
import subprocess
from unittest import mock

import pytest

from ops_agent import webaccess as wa


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


IP_OUT = """1: lo    inet 127.0.0.1/8 scope host lo
2: eth0    inet 192.168.1.5/24 brd 192.168.1.255 scope global eth0
3: wlan0    inet 10.0.0.7/24 scope global wlan0
4: wlan0mon    inet 10.9.9.9/24 scope global wlan0mon
5: bnep0    inet 192.168.44.1/24 scope global bnep0
6: docker0    inet 172.17.0.1/16 scope global docker0
7: eth0.5@eth0    inet 10.5.0.1/24 scope global eth0.5
8: usb0    inet 169.254.3.3/16 scope link usb0
"""


def test_adapters_default_never_wifi():
    names = [c["ifc"] for c in wa.all_ifaces(IP_OUT)]
    assert names == ["eth0", "bnep0", "wlan0"]
    assert wa.link_addrs(None, IP_OUT) == {"192.168.1.5": "eth0", "192.168.44.1": "bnep0"}
    assert wa.link_addrs(["wlan0"], IP_OUT) == {"10.0.0.7": "wlan0"}
    assert wa.link_addrs(["lo", "nothere"], IP_OUT) == {}
    assert wa.menu_label("bnep0") == "Phone link (bnep0)"


def test_pairing_code_tries_and_lockout():
    c = Clock()
    p = wa.Pairing(c)
    ok, secs = p.start()
    assert ok and secs == wa.CODE_SECS
    code, _ = p.showing()
    assert len(code) == 6
    assert p.start()[0]                       # the same code again
    assert p.finish(code)[0] and p.showing() == (None, 0)
    for n in range(wa.LOCK_CODES):
        c.t += 10
        assert p.start()[0]
        for _ in range(wa.CODE_TRIES):
            res = p.finish("x")
    assert "closed" in res[1]
    ok, secs = p.start()
    assert not ok and secs < 0


def test_pairing_code_expires():
    c = Clock()
    p = wa.Pairing(c)
    p.start()
    code, _ = p.showing()
    c.t += wa.CODE_SECS + 1
    assert not p.finish(code)[0]


def test_passes_store_only_hashes(tmp_path):
    ps = wa.Passes(str(tmp_path))
    tok = ps.new("phone")
    cookie = "a=b; %s=%s" % (wa.COOKIE, tok)
    assert ps.paired(cookie) and not ps.full(cookie)
    assert ps.mark_full(cookie) and ps.full(cookie)
    raw = open(tmp_path / "tokens.json").read()
    assert tok not in raw
    assert stat.S_IMODE(os.stat(tmp_path / "tokens.json").st_mode) == 0o600
    assert not ps.paired("%s=%s" % (wa.COOKIE, "x" * 30))


def test_admin_password(tmp_path):
    a = wa.AdminPassword(str(tmp_path))
    assert not a.is_set()
    with pytest.raises(ValueError):
        a.set("short")
    a.set("correct horse")
    assert a.is_set() and a.check("correct horse") and not a.check("wrong")


def test_initial_password_set_once(tmp_path):
    # Two clients racing the first-password setup must not each set a different one and both get in.
    a = wa.AdminPassword(str(tmp_path))
    assert a.set_initial("first-pass")
    assert not a.set_initial("second-pass")        # a password already exists now
    assert a.check("first-pass") and not a.check("second-pass")


def test_pairing_rejects_unicode_digits():
    c = Clock()
    p = wa.Pairing(c)
    p.start()
    code, _ = p.showing()
    ok, _ = p.finish("１２３４５６")   # full-width digits: must not raise
    assert not ok
    assert p.finish(code)[0]                        # the real ASCII code still works


def test_rate_limit_expires_inactive_ips():
    c = Clock(0)
    r = wa.RateLimit(5, c)
    r.allow("old")                                  # one entry, timestamp at t=0
    c.t = 1000
    for i in range(1025):                           # push past the cleanup threshold, all fresh
        r.allow("ip%d" % i)
    assert "old" not in r.hits                      # its stale deque was expired and removed


def test_cert_change_restarts_existing_listeners(tmp_path):
    w = wa.WebAccess(state_dir=str(tmp_path), port=0, tls=True)

    class FakeSrv:
        def __init__(self, addr, ifc):
            self.addr, self.ifc, self.closed = addr, ifc, False

        def shutdown(self):
            pass

        def server_close(self):
            self.closed = True

    w._start_one = lambda addr, ifc: FakeSrv(addr, ifc)
    ens = []

    def fake_ensure(addrs):
        ens.append(list(addrs))
        return len(ens) > 1                         # regenerate on the second reconcile

    w.certs.ensure = fake_ensure
    w.window.open_for(600)
    w.reconcile({"192.168.1.5": "eth0"})
    first = w.servers["192.168.1.5"]
    w.reconcile({"192.168.1.5": "eth0", "192.168.44.1": "bnep0"})
    assert first.closed                             # old listener on the old cert torn down
    assert set(w.servers) == {"192.168.1.5", "192.168.44.1"}
    assert w.servers["192.168.1.5"] is not first    # recreated on the new cert


def test_login_lockout():
    c = Clock()
    lg = wa.Login(c)
    for _ in range(wa.LOGIN_TRIES):
        lg.wrong()
    assert lg.locked() == wa.LOGIN_LOCK
    c.t += wa.LOGIN_LOCK
    assert lg.locked() == 0


def test_window_closes_by_itself():
    c = Clock()
    w = wa.AccessWindow(c)
    assert not w.is_open()
    w.open_for(60)
    assert w.is_open() and w.left() == 60
    c.t += 61
    assert not w.is_open()
    w.open_for(10 ** 9)
    assert w.left() == wa.MAX_WINDOW_S


def test_rate_limit():
    c = Clock(0)
    r = wa.RateLimit(3, c)
    assert all(r.allow("1.2.3.4") for _ in range(3))
    assert not r.allow("1.2.3.4") and r.allow("5.6.7.8")
    c.t = 60
    assert r.allow("1.2.3.4")


def test_csrf_and_host():
    h = "192.168.1.5:8443"
    assert wa.csrf_ok("GET", {}, "https", h)
    assert wa.csrf_ok("POST", {"Origin": "https://" + h}, "https", h)
    assert not wa.csrf_ok("POST", {"Origin": "https://evil.example"}, "https", h)
    assert not wa.csrf_ok("POST", {}, "https", h)
    assert wa.csrf_ok("POST", {"Sec-Fetch-Site": "same-origin"}, "https", h)
    assert wa.host_ok(h, "192.168.1.5", 8443) and not wa.host_ok("evil:8443", "192.168.1.5", 8443)


def test_snapshot_shape():
    s = wa.make_snapshot(battery={"percent": 80, "volts": "x", "charging": 1}, rails={"GPS": 1},
                         gps={"fix": True, "lat": 53.4, "lon": -1.5}, events=[{"t": 5, "kind": "ais", "text": "y" * 500}] * 99, now=7)
    assert s["battery"] == {"percent": 80, "volts": None, "charging": True}
    assert s["rails"] == {"GPS": True} and s["gps"]["lat"] == 53.4
    assert len(s["events"]) == wa.MAX_EVENTS and len(s["events"][0]["text"]) == 200


def test_make_cert_destroys_ca_key(tmp_path):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        for i, a in enumerate(argv):
            if a in ("-keyout", "-out"):
                open(argv[i + 1], "w").write("x")
        return subprocess.CompletedProcess(argv, 0, "", "")
    c = wa.Certs(str(tmp_path), run=run)
    c.make(["192.168.1.5"])
    assert os.path.exists(c.cert) and os.path.exists(c.key) and os.path.exists(c.ca)
    assert stat.S_IMODE(os.stat(c.key).st_mode) == 0o600
    assert not [n for n in os.listdir(tmp_path) if n.startswith("cert-")]
    first = calls[0]
    assert "basicConstraints=critical,CA:TRUE,pathlen:0" in first
    assert any("permitted;DNS:" + wa.NO_NAME in a for a in first)
    assert str(wa.LEAF_DAYS) in calls[2]


def test_ensure_reuses_cert(tmp_path):
    c = wa.Certs(str(tmp_path))
    for p in (c.cert, c.key, c.ca):
        open(p, "w").write("x")
    with mock.patch.object(c, "san_ips", return_value=["192.168.1.5"]), \
         mock.patch.object(c, "days_left", return_value=400), mock.patch.object(c, "make") as mk:
        assert not c.ensure(["192.168.1.5"])
        assert c.ensure(["10.0.0.7"])
        mk.assert_called_once_with(["10.0.0.7", "192.168.1.5"])


@pytest.fixture
def live(tmp_path):
    codes = []
    w = wa.WebAccess(snapshot=lambda: wa.make_snapshot(rails={"GPS": True}), state_dir=str(tmp_path),
                     port=0, tls=False, on_code=lambda c, s: codes.append(c))
    w.window.open_for(600)
    w.reconcile({"127.0.0.1": "lo"})
    port = w.servers["127.0.0.1"].server_address[1]
    host = "127.0.0.1:%d" % port

    def req(method, path, body=None, cookie=None, origin=True, hdrs=None):
        h = {"Host": host}
        if method == "POST" and origin:
            h["Origin"] = "http://" + host
        if cookie:
            h["Cookie"] = cookie
        h.update(hdrs or {})
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r, data
    yield w, req, codes
    w.close()


def test_end_to_end(live):
    w, req, codes = live
    r, _ = req("GET", "/api/status")
    assert r.status == 401
    r, _ = req("GET", "/")
    assert r.status == 303 and r.getheader("Location") == "/pair"
    r, _ = req("GET", "/pair")
    assert r.status == 200 and "frame-ancestors 'none'" in r.getheader("Content-Security-Policy")
    r, _ = req("POST", "/pair/start", origin=False)
    assert r.status == 403                                  # CSRF: no Origin
    r, _ = req("POST", "/pair/start", hdrs={"Origin": "http://evil.example"})
    assert r.status == 403
    r, _ = req("GET", "/pair", hdrs={"Host": "evil.example"})
    assert r.status == 403                                  # Host check
    r, d = req("POST", "/pair/start")
    assert r.status == 200 and json.loads(d)["ok"] and codes[-1]
    r, d = req("POST", "/pair/finish", {"code": codes[-1]})
    cookie = r.getheader("Set-Cookie").split(";")[0]
    assert "HttpOnly" in r.getheader("Set-Cookie") and "SameSite=Strict" in r.getheader("Set-Cookie")
    r, d = req("GET", "/api/status", cookie=cookie)
    assert r.status == 401 and json.loads(d)["login"]
    r, d = req("POST", "/login", {"pw": "longenough", "create": True}, cookie=cookie)
    assert json.loads(d)["ok"]
    r, d = req("GET", "/api/status", cookie=cookie)
    j = json.loads(d)
    assert r.status == 200 and j["rails"] == {"GPS": True} and j["window_left"] > 0
    r, _ = req("GET", "/", cookie=cookie)
    assert r.status == 200
    r, _ = req("POST", "/api/do", {"a": "tx_send"}, cookie=cookie)
    assert r.status == 404                                  # no actions at all
    w.window.close()
    r, d = req("GET", "/api/status", cookie=cookie)
    assert r.status == 503
    r, d = req("GET", "/", cookie=cookie)
    assert b"Web access is off" in d


def test_pair_start_rate_limited(live):
    w, req, codes = live
    w.pair_rate = wa.RateLimit(1)
    assert req("POST", "/pair/start")[0].status == 200
    assert req("POST", "/pair/start")[0].status == 429


def test_close_stops_servers(live):
    w, req, codes = live
    assert w.serving()
    w.close()
    assert w.serving() == [] and not w.window.is_open()


def test_late_adapter_result_does_not_reopen_closed_window(tmp_path):
    from unittest.mock import Mock
    access = wa.WebAccess(state_dir=str(tmp_path), tls=False)
    access._start_one = Mock()
    access.window.open_for(60)
    access.close()
    access.reconcile({"192.0.2.7": "eth0"})
    access._start_one.assert_not_called()
    assert not access.serving()


def test_default_phone_status_filters_controller_output(monkeypatch):
    data = {"power": {"capacity": 64, "voltage": 3.85, "direction": "idle"},
            "rails": {"GPS": "off", "USB": "on", "LORA": "unknown", "other": "on"},
            "location": "private", "events": ["private"]}
    def read(argv, **kwargs):
        assert argv == ["aiov2_ctl", "--status", "--json"]
        assert kwargs == dict(check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(data))
    monkeypatch.setattr(subprocess, "run", read)
    snap = wa.default_snapshot()
    assert snap["battery"] == {"percent": 64, "volts": 3.85, "charging": False}
    assert snap["rails"] == {"GPS": False, "USB": True}
    assert "private" not in json.dumps(snap)
    data["power"] = {"capacity": True, "voltage": float("nan"), "direction": "unknown"}
    assert wa.default_snapshot()["battery"] == dict(percent=None, volts=None, charging=None)


@pytest.mark.parametrize("raw", ["bad", "[]", '{"power": [], "rails": 1}', None])
def test_unavailable_controller_never_claims_the_rails_are_off(monkeypatch, raw):
    def read(*args, **kwargs):
        if raw is None:
            raise subprocess.TimeoutExpired("aiov2_ctl", 4)
        return subprocess.CompletedProcess(args[0], 0, stdout=raw)
    monkeypatch.setattr(subprocess, "run", read)
    snap = wa.default_snapshot()
    assert snap["rails"] == {} and snap["battery"]["charging"] is None


@pytest.mark.parametrize("failure", ["replace", "directory sync"])
def test_adapter_write_failure_closes_and_requires_restart(tmp_path, monkeypatch, failure):
    from ops_agent import persistence

    access = wa.WebAccess(state_dir=str(tmp_path), tls=False)
    access.set_adapters(["eth0"])
    access.window.open_for(120)
    access.pairing.start()
    server = mock.Mock(ifc="eth0")
    access.servers = {"192.0.2.1": server}
    access._start_one = mock.Mock(side_effect=AssertionError("unexpected socket"))
    monkeypatch.setattr(wa, "link_addrs", lambda _: {})
    with monkeypatch.context() as patch:
        fault = mock.Mock(side_effect=OSError("disk failure"))
        if failure == "replace":
            patch.setattr(persistence.os, "replace", fault)
        else:
            patch.setattr(persistence, "sync_directory", fault)
        with pytest.raises(OSError):
            access.set_adapters(["wlan0"])
    server.shutdown.assert_called_once()
    server.server_close.assert_called_once()
    assert not access.window.is_open() and not access.serving()
    assert access.adapters == [] and not access.pairing.showing()[0]
    path = tmp_path / "adapters.json"
    expected = ["eth0"] if failure == "replace" else ["wlan0"]
    assert json.loads(path.read_text())["adapters"] == expected
    access.set_adapters(["wlan0"])
    assert access.adapters == ["wlan0"] and not access.window.is_open()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert wa.WebAccess(state_dir=str(tmp_path)).adapters == ["wlan0"]


def test_adapter_change_discards_previous_lookup(tmp_path, monkeypatch):
    access = wa.WebAccess(state_dir=str(tmp_path), adapters=["eth0"], tls=False)
    access.window.open_for(120)
    access._start_one = mock.Mock(side_effect=AssertionError("stale selection"))

    def lookup(chosen):
        if not chosen:
            return {}
        access.set_adapters([])
        return {"192.0.2.1": "eth0"}

    monkeypatch.setattr(wa, "link_addrs", lookup)
    access.reconcile()
    assert access.adapters == [] and not access.serving()


def test_too_many_adapters_does_not_silently_save_a_subset(tmp_path):
    access = wa.WebAccess(state_dir=str(tmp_path), tls=False)
    access.window.open_for(120)
    with pytest.raises(ValueError):
        access.set_adapters(["eth0", "eth1", "eth2", "eth3", "eth4"])
    assert access.adapters == [] and not access.window.is_open()
    assert not (tmp_path / "adapters.json").exists()


@pytest.mark.parametrize("raw", [b"", b'{"adapters":null}', b'{"adapters":["eth0","eth0"]}',
                                 b'{"adapters":["a","b","c","d","e"]}', b"[" * 2000, b"\xff"])
def test_bad_choice_stays_closed_until_explicit_repair(tmp_path, raw, monkeypatch):
    path = tmp_path / "adapters.json"
    path.write_bytes(raw)
    access = wa.WebAccess(state_dir=str(tmp_path))
    assert access.adapter_error and access.adapters == []
    monkeypatch.setattr(access, "reconcile", lambda: pytest.fail("invalid choice opened"))
    access.open_for(60)
    assert not access.window.is_open()
    access.set_adapters(["eth0"])
    assert not access.adapter_error and not access.window.is_open()
    backup = tmp_path / "adapters.json.corrupt"
    assert backup.read_bytes() == raw and stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert wa.WebAccess(state_dir=str(tmp_path)).adapters == ["eth0"]


def test_missing_and_unreadable_adapter_choices_are_distinct(tmp_path):
    assert wa.WebAccess(state_dir=str(tmp_path)).adapters is None
    source = tmp_path / "original"
    source.write_text('{"adapters":["eth0"]}')
    (tmp_path / "adapters.json").symlink_to(source)
    access = wa.WebAccess(state_dir=str(tmp_path))
    assert access.adapters == [] and access.adapter_error
    with pytest.raises(OSError):
        access.set_adapters(["eth1"])
    assert access.adapter_error and not access.window.is_open()
    assert source.read_text() == '{"adapters":["eth0"]}'


def test_phone_distinguishes_live_and_historical_power_warning(monkeypatch):
    firmware = {"undervoltage_now": False, "undervoltage_since_boot": True, "other": "private"}
    def read(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"firmware_power": firmware}))

    monkeypatch.setattr(subprocess, "run", read)
    snap = wa.default_snapshot()
    assert snap["supply"] == {"undervoltage_now": False, "undervoltage_since_boot": True}
    firmware.update(undervoltage_now="no", undervoltage_since_boot=1)
    assert wa.default_snapshot()["supply"] == {}


def test_failed_phone_status_ignores_partial_output(monkeypatch):
    def read(argv, **kwargs):
        assert kwargs["check"] is True
        raise subprocess.CalledProcessError(1, argv, output='{"rails":{"USB":"on"},"power":{"capacity":99}}')

    monkeypatch.setattr(subprocess, "run", read)
    snap = wa.default_snapshot()
    assert snap["rails"] == {}
    assert snap["battery"]["percent"] is None
