"""What the phone page refuses, and the rail switch that is off until it is allowed on the kit."""
import http.client
import json
import socket
import threading
from unittest.mock import Mock

import pytest

from ops_agent import webaccess as web
from ops_gui import data
from tests.test_web_display import deliver, request, session  # noqa: F401
from tests.test_webaccess import live  # noqa: F401


def signed_in(wa):
    cookie = f"{web.COOKIE}={wa.passes.new('phone')}"
    assert wa.passes.mark_full(cookie)
    return cookie


@pytest.mark.parametrize("cookie", [None, "opa=", "opa=" + "A" * 43, "other=1", "opa=../../etc/passwd"])
def test_missing_or_wrong_pass_sees_nothing(live, cookie):  # noqa: F811
    _wa, req, _ = live
    reply, body = req("GET", "/api/status", cookie=cookie)
    assert reply.status == 401 and b"rails" not in body
    assert req("GET", "/", cookie=cookie)[0].status == 303


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example", "", "localhost", "127.0.0.1:1"])
def test_wrong_host_is_refused_even_with_a_good_pass(live, host):  # noqa: F811
    wa, req, _ = live
    assert req("GET", "/api/status", cookie=signed_in(wa), hdrs={"Host": host})[0].status == 403


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"])
def test_other_methods_are_refused_with_the_same_headers(live, method):  # noqa: F811
    wa, req, _ = live
    reply, body = req(method, "/api/status", cookie=signed_in(wa), hdrs={"Origin": "https://evil.example"})
    assert reply.status == 405 and b"rails" not in body
    assert reply.getheader("Cache-Control") == "no-store"
    assert "default-src 'self'" in reply.getheader("Content-Security-Policy")
    assert not [name for name, _ in reply.getheaders() if name.lower().startswith("access-control")]


@pytest.mark.parametrize("path", ["/../webaccess.py", "/..%2f..%2fetc/passwd", "/%2e%2e/%2e%2e/etc/passwd",
                                  "//etc/passwd", "/web/", "/tokens.json", "/tls-key.pem", "/phone.js/../index.html",
                                  "/api/status/../../etc/passwd", "/?file=/etc/passwd"])
def test_no_path_reaches_the_file_system(live, path):  # noqa: F811
    wa, req, _ = live
    reply, body = req("GET", path, cookie=signed_in(wa))
    assert b"root:" not in body and b"PRIVATE KEY" not in body and b"Directory" not in body
    assert reply.status == (200 if path.startswith("/?") else 404)


def test_window_ends_for_a_connection_already_open(tmp_path):
    now = [1000.0]
    wa = web.WebAccess(snapshot=lambda: {}, state_dir=str(tmp_path), port=0, tls=False, clock=lambda: now[0])
    wa.window.open_for(60)
    wa.reconcile({"127.0.0.1": "lo"})
    try:
        port = wa.servers["127.0.0.1"].server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        headers = {"Cookie": signed_in(wa)}
        conn.request("GET", "/api/status", headers=headers)
        reply = conn.getresponse()
        assert reply.status == 200 and reply.read()
        now[0] += 61
        conn.request("GET", "/api/status", headers=headers)
        reply = conn.getresponse()
        assert reply.status == 503 and reply.read()
        conn.close()
    finally:
        wa.close()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1)


def test_changing_the_time_does_not_stretch_the_window(monkeypatch):
    window = web.AccessWindow()
    window.open_for(60)
    monkeypatch.setattr(web.time, "time", lambda: 0)
    assert window.left() <= 60
    monkeypatch.setattr(web.time, "clock_gettime", lambda clock: window.until + 1)
    assert not window.is_open()


@pytest.mark.parametrize("addr", ["0.0.0.0", "", "8.8.8.8", "100.64.0.1", "172.32.0.1", "169.254.1.1", "::", "nonsense"])
def test_never_binds_to_everything_or_to_a_public_address(tmp_path, monkeypatch, addr):
    server = Mock()
    monkeypatch.setattr(web, "Server", server)
    wa = web.WebAccess(state_dir=str(tmp_path), port=0, tls=False)
    wa.window.open_for(60)
    wa.reconcile({addr: "eth0"})
    server.assert_not_called()
    assert not wa.serving()
    assert web.all_ifaces(f"2: eth0    inet {addr}/24 scope global eth0\n") == []


def test_mobile_data_is_never_offered():
    text = "2: wwan0    inet 10.1.2.3/24 scope global wwan0\n3: ppp0    inet 10.1.2.4/32 scope global ppp0\n"
    assert web.all_ifaces(text) == []


def test_status_adds_temperature_services_and_a_fix_without_a_position(monkeypatch):
    monkeypatch.setattr(web, "_controller_snapshot", lambda: web.make_snapshot(rails={"GPS": True}))
    monkeypatch.setattr(web, "_services", lambda: {"gpsd": True})
    monkeypatch.setattr(web, "_cpu_temperature", lambda: 51.5)
    monkeypatch.setattr(web, "_gps_fix", lambda wait: True)
    snap = web.default_snapshot()
    assert (snap["gps_fix"], snap["temperature_c"], snap["services"]) == (True, 51.5, {"gpsd": True})
    assert snap["gps"]["lat"] is None and snap["gps"]["lon"] is None
    monkeypatch.setattr(web, "_gps_fix", lambda wait: None)
    assert "gps_fix" not in web.default_snapshot()
    monkeypatch.setattr(web, "_controller_snapshot", web.make_snapshot)
    monkeypatch.setattr(web, "_gps_fix", Mock(side_effect=AssertionError("the GPS rail is off")))
    assert "gps_fix" not in web.default_snapshot()


@pytest.mark.parametrize("reports,expected", [
    (b'{"class":"VERSION"}\n{"class":"TPV","mode":3,"lat":1.5,"lon":2.5}\n', True),
    (b'junk\n{"class":"TPV","mode":1}\n', False), (b'{"class":"VERSION"}\n', None)])
def test_gps_fix_reads_only_yes_or_no(monkeypatch, reports, expected):
    with socket.create_server(("127.0.0.1", 0)) as gpsd:
        def serve():
            peer, _ = gpsd.accept()
            with peer:
                peer.recv(100)
                peer.sendall(reports)
        thread = threading.Thread(target=serve)
        thread.start()
        monkeypatch.setattr(web, "GPSD_PORT", gpsd.getsockname()[1])
        assert web._gps_fix(1) is expected
        thread.join()
    assert web._gps_fix(0.3) is None


def test_services_and_temperature_when_unreadable(tmp_path):
    assert web._services(str(tmp_path / "none")) == {} and web._services(str(tmp_path)) == {}
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "comm").write_text("readsb\n")
    assert web._services(str(tmp_path)) == {"gpsd": False, "meshtasticd": False, "readsb": True, "rnsd": False}
    assert web._cpu_temperature(str(tmp_path / "none")) is None


# ---- rails
RAILS = {"GPS": "off", "SDR": "on", "USB": "on", "LORA": "off"}


@pytest.fixture
def rails(session):  # noqa: F811
    wa, cookie, card, win, now = session
    win.snap, win.rail_busy, win.toggle_rail = {"rails": dict(RAILS)}, False, Mock()
    win.radio_result, win.flip_shown = None, False
    card.refresh()
    return wa, cookie, card, win, now


def switch(wa, cookie, rail="gps", on=True, warning="", **headers):
    return request(wa, cookie, f"/api/rail/{rail}", body=json.dumps({"on": on, "warning": warning}).encode(),
                   headers={"X-Ops-Rail": wa.window.rail_grant, **headers})


def test_rails_are_off_until_ticked_on_the_kit(rails):
    wa, cookie, card, win, now = rails
    assert not card.allow_rail.isChecked()
    assert switch(wa, cookie)[0] == 403
    card.allow.click()                                      # the display permission does not cover rails
    status = request(wa, cookie, "/api/status", "GET")[1]
    assert "rail_grant" not in status and switch(wa, cookie)[0] == 403
    assert switch(wa, cookie, **{"X-Ops-Rail": wa.window.display_grant})[0] == 403
    card.allow_rail.click()
    status = request(wa, cookie, "/api/status", "GET")[1]
    assert status["rail_grant"] == wa.window.rail_grant != status["display_grant"]
    assert set(status["rail_state"]) == {"GPS", "SDR", "USB"}
    deliver(card)
    win.toggle_rail.assert_not_called()


def test_a_rail_goes_through_the_apps_own_switch_once(rails):
    wa, cookie, card, win, now = rails
    card.allow_rail.click()
    assert switch(wa, cookie)[0] == 202
    win.toggle_rail.assert_not_called()
    deliver(card)
    win.toggle_rail.assert_called_once_with("GPS", agreed=True)


def test_the_warning_must_be_the_one_the_kit_gives(rails):
    wa, cookie, card, win, now = rails
    card.allow_rail.click()
    warning = data.rail_warning("SDR", False, win.snap)
    assert warning
    code, reply = switch(wa, cookie, "sdr", False)
    assert code == 409 and reply["msg"] == warning
    assert switch(wa, cookie, "sdr", False, warning)[0] == 202
    deliver(card)
    win.toggle_rail.assert_called_once_with("SDR", agreed=True)
    assert switch(wa, cookie, "usb", False, data.rail_warning("USB", False, win.snap))[0] == 202
    win.flip_shown = True                                   # the warning changes before the request is carried out
    deliver(card)
    win.toggle_rail.assert_called_once()


@pytest.mark.parametrize("headers,code", [
    ({"Origin": "https://evil.example"}, 403), ({"Origin": None, "Sec-Fetch-Site": "same-origin"}, 403),
    ({"X-Ops-Rail": ""}, 403), ({"X-Ops-Rail": "\u00e9"}, 403), ({"Host": "evil.example"}, 403),
    ({"Cookie": ""}, 401), ({"Content-Type": "text/plain"}, 400), ({"Transfer-Encoding": "chunked"}, 403)])
def test_rail_request_checks(rails, headers, code):
    wa, cookie, card, win, now = rails
    card.allow_rail.click()
    assert switch(wa, cookie, **headers)[0] == code
    deliver(card)
    win.toggle_rail.assert_not_called()


def test_lora_get_odd_bodies_and_plain_http_are_refused(rails):
    wa, cookie, card, win, now = rails
    card.allow_rail.click()
    assert switch(wa, cookie, "lora")[0] == 404
    assert request(wa, cookie, "/api/rail/gps", "GET")[0] == 404
    good = {"X-Ops-Rail": wa.window.rail_grant}
    for body in (b"", b"true", b"[]", b'{"on":1,"warning":""}', b'{"on":true}', b'{"on":true,"warning":"","x":1}'):
        assert request(wa, cookie, "/api/rail/gps", body=body, headers=good)[0] == 400
    assert request(wa, cookie, "/api/rail/gps", scheme="http",
                   headers=dict(good, Origin="http://192.0.2.1:8443"))[0] == 403
    deliver(card)
    win.toggle_rail.assert_not_called()


def test_a_burst_of_rail_requests_is_limited(rails):
    wa, cookie, card, win, now = rails
    card.allow_rail.click()
    codes = [switch(wa, cookie)[0] for _ in range(web.RAILS_PER_MIN + 1)]
    assert codes == [202] * web.RAILS_PER_MIN + [429]


@pytest.mark.parametrize("event", ["expiry", "revoke", "forget", "disable", "busy", "already", "reopen"])
def test_a_queued_rail_request_cannot_outlive_its_reason(rails, event):
    wa, cookie, card, win, now = rails
    card.allow_rail.click()
    assert switch(wa, cookie)[0] == 202
    if event == "expiry":
        now[0] += 61
    elif event == "revoke":
        card.allow_rail.click()
    elif event == "forget":
        card._forget()
        assert not card.allow_rail.isChecked()
    elif event == "disable":
        win.flag = lambda key: False
    elif event == "busy":
        win.rail_busy = True
    elif event == "already":
        win.snap["rails"]["GPS"] = "on"
    elif event == "reopen":
        wa.close()
        wa.window.open_for(60)
        card.refresh()
        assert not card.allow_rail.isChecked()
        card.allow_rail.click()
    deliver(card)
    win.toggle_rail.assert_not_called()


def test_stale_or_unknown_rails_cannot_be_switched(rails):
    wa, cookie, card, win, now = rails
    win.snap["rails"]["USB"] = "unknown"
    card.allow_rail.click()
    assert switch(wa, cookie, "usb")[0] == 409
    now[0] += 5
    assert switch(wa, cookie)[0] == 409


def test_headless_access_can_never_switch_a_rail(tmp_path):
    wa = web.WebAccess(state_dir=str(tmp_path))
    wa.window.open_for(60)
    wa.allow_rails(True)
    assert not wa.rails_allowed()


def test_badge_says_rails_are_allowed(rails):
    from ops_gui.webaccess_panel import AccessBadge
    wa, cookie, card, win, now = rails
    badge = AccessBadge(card)
    assert "Rail" not in badge.text()
    card.allow_rail.click()
    assert "Rail switching allowed" in badge.text()
    badge.end_access()
    assert not wa.rails_allowed() and badge.isHidden()
    badge.deleteLater()


def test_a_vpn_address_is_served_only_on_tailscales_own_link():
    """Carriers hand out 100.64.x addresses too, so the address alone is not enough."""
    out = "".join(f"{n}: {ifc}    inet {addr}/32 scope global {ifc}\n" for n, ifc, addr in (
        (2, "tailscale0", "100.100.1.2"), (3, "eth0", "100.100.1.3"), (4, "usb0", "100.70.0.9"), (5, "wlan0", "192.168.0.4")))
    assert {a["ifc"] for a in web.all_ifaces(out)} == {"tailscale0", "wlan0"}
    assert not web.private_addr("8.8.8.8", "tailscale0") and web.default_adapters(web.all_ifaces(out)) == []
