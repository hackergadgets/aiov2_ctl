"""Phone display preferences over in-memory requests. No listeners or adapters."""
import io
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent

from ops_agent import webaccess as web
from ops_gui import webaccess_panel as panel


def request(wa, cookie, path="/api/display/reduce-motion", method="POST", body=b"true",
            scheme="https", headers=None):
    handler = object.__new__(web.Handler)
    handler.server = SimpleNamespace(wa=wa, scheme=scheme, addr="192.0.2.1", server_address=("192.0.2.1", 8443))
    handler.client_address = ("192.0.2.2", 1234)
    handler.command, handler.path = method, path
    handler.headers = {"Host": "192.0.2.1:8443", "Origin": "https://192.0.2.1:8443", "Cookie": cookie,
                       "Content-Type": "application/json", "Content-Length": str(len(body)),
                       "X-Ops-Display": wa.window.display_grant, **(headers or {})}
    handler.rfile = io.BytesIO(body)
    result = []
    handler.json = handler.send = lambda status, data, *_: result.append((status, data))
    handler.do_POST() if method == "POST" else handler.do_GET()
    assert len(result) == 1
    return result[0]


@pytest.fixture
def session(tmp_path, monkeypatch):
    now = [1000]
    wa = web.WebAccess(snapshot=lambda: {}, state_dir=str(tmp_path), clock=lambda: now[0])
    wa.reconcile = lambda *_: None
    wa.window.open_for(60)
    monkeypatch.setattr(web, "all_ifaces", lambda: [])
    monkeypatch.setattr(web, "WebAccess", lambda **kw: wa)
    prefs = {"webaccess_enabled": True}
    win = SimpleNamespace(theme="dark", flag=prefs.get, set_flag=Mock(), set_contrast=Mock(),
                          settings=prefs, set_depth_controls=Mock())
    card, activate, deactivate = panel.build_panel(win)
    activate()
    cookie = f"{web.COOKIE}={wa.passes.new('phone')}"
    assert wa.passes.mark_full(cookie)
    yield wa, cookie, card, win, now
    deactivate()
    card.close()
    card.deleteLater()
    QCoreApplication.sendPostedEvents(card, QEvent.Type.DeferredDelete)


def deliver(card):
    QCoreApplication.sendPostedEvents(card, QEvent.Type.MetaCall)


def test_permission_is_local_temporary_and_https_only(session):
    wa, cookie, card, win, now = session
    assert not card.allow.isChecked()
    assert request(wa, cookie)[0] == 403
    assert "display_grant" not in request(wa, cookie, "/api/status", "GET")[1]
    card.allow.click()
    grant = request(wa, cookie, "/api/status", "GET")[1]["display_grant"]
    assert grant and grant == wa.window.display_grant
    assert request(wa, cookie, scheme="http", headers={"Origin": "http://192.0.2.1:8443"})[0] == 403
    assert request(wa, cookie, headers={"Origin": "https://other.test"})[0] == 403
    assert request(wa, cookie, headers={"Origin": None, "Sec-Fetch-Site": "same-origin"})[0] == 403
    assert request(wa, cookie, headers={"X-Ops-Display": ""})[0] == 403
    assert request(wa, cookie, headers={"Host": "other.test"})[0] == 403
    assert request(wa, "")[0] == 401
    paired = f"{web.COOKIE}={wa.passes.new('phone')}"
    assert request(wa, paired)[0] == 401
    assert request(wa, paired, "/api/status", "GET")[0] == 401
    card.allow.click()
    card.allow.click()
    assert request(wa, cookie, headers={"X-Ops-Display": grant})[0] == 403
    wa.window.open_for(30)
    assert request(wa, cookie)[0] == 403
    deliver(card)
    win.set_flag.assert_not_called()


def test_only_five_fixed_boolean_actions_are_queued(session):
    wa, cookie, card, win, now = session
    card.allow.click()
    for path in ("/api/display", "/api/display/other", "/api/display/edge-glow?key=extra"):
        assert request(wa, cookie, path)[0] == 404
    for data in (b"", b"null", b"TRUE", b'{"value":true}', b'"on"', b"1"):
        assert request(wa, cookie, body=data)[0] == 400
    assert request(wa, cookie, headers={"Content-Type": "text/plain"})[0] == 400
    assert request(wa, cookie, method="GET")[0] == 404
    assert request(wa, cookie)[0] == 202
    assert request(wa, cookie, "/api/display/edge-glow", body=b"false")[0] == 202
    assert request(wa, cookie, "/api/display/high-contrast", body=b"null")[0] == 400
    assert request(wa, cookie, "/api/display/high-contrast", body=b"true")[0] == 202
    for action, value in (("depth-controls", b"true"), ("glow-theme", b"false")):
        assert request(wa, cookie, "/api/display/" + action, body=b"null")[0] == 400
        assert request(wa, cookie, "/api/display/" + action, body=value)[0] == 202
    win.set_depth_controls.assert_not_called()
    win.set_contrast.assert_not_called()
    win.set_flag.assert_not_called()
    deliver(card)
    win.set_depth_controls.assert_called_once_with(True)
    win.set_contrast.assert_called_once_with(True)
    assert [c.args for c in win.set_flag.call_args_list] == [("reduce_motion", True), ("edge_glow", False),
                                                              ("edge_glow_theme", False)]


@pytest.mark.parametrize("event", ["expiry", "revoke", "forget", "reopen", "disable", "forget_backend"])
def test_late_delivery_cannot_outlive_permission(session, event):
    wa, cookie, card, win, now = session
    card.allow.click()
    assert request(wa, cookie)[0] == 202
    assert request(wa, cookie, "/api/display/high-contrast", body=b"false")[0] == 202
    for action, value in (("depth-controls", b"true"), ("glow-theme", b"false")):
        assert request(wa, cookie, "/api/display/" + action, body=b"null")[0] == 400
        assert request(wa, cookie, "/api/display/" + action, body=value)[0] == 202
    if event == "expiry":
        now[0] += 61
        assert request(wa, cookie)[0] == 503
    elif event == "revoke":
        card.allow.click()
    elif event == "forget":
        card._forget()
        assert not card.allow.isChecked()
    elif event == "forget_backend":
        wa.passes.forget_all()
    elif event == "disable":
        win.flag = lambda key: False
    elif event == "reopen":
        wa.close()
        wa.window.open_for(60)
        card.refresh()
        card.allow.click()
    deliver(card)
    win.set_flag.assert_not_called()
    win.set_depth_controls.assert_not_called()
    win.set_contrast.assert_not_called()


def test_headless_cannot_grant_display(tmp_path):
    wa = web.WebAccess(state_dir=str(tmp_path))
    wa.window.open_for(60)
    wa.allow_display(True)
    assert not wa.display_allowed()
    wa.tls = False
    wa.on_display = Mock()
    wa.allow_display(True)
    assert not wa.display_allowed()


def test_expiry_during_gui_pass_check(session, monkeypatch):
    wa, cookie, card, win, now = session
    card.allow.click()
    assert request(wa, cookie)[0] == 202

    def slow_lookup(digest):
        now[0] += 61
        return True

    monkeypatch.setattr(wa.passes, "full_hash", slow_lookup)
    deliver(card)
    win.set_flag.assert_not_called()


def test_display_readback_needs_fresh_local_permission(session):
    wa, cookie, card, win, now = session
    flags = {"reduce_motion": True, "edge_glow": False, "high_contrast": True,
             "depth_controls": True, "edge_glow_theme": False}
    win.flag = dict(flags, webaccess_enabled=True, private=True).get
    wa.snapshot = lambda: {"display_state": {"private": True}}

    def status():
        return request(wa, cookie, "/api/status", "GET")[1]

    assert "display_state" not in status()
    card.allow.click()
    assert status()["display_state"] == flags
    previous = wa.display_snapshot
    now[0] += 5
    assert "display_state" not in status()
    win.settings.update(edge_glow=True, reduce_motion="false", high_contrast=None,
                        depth_controls=None, edge_glow_theme=None)
    win.flag = win.settings.get
    card.sample_display()
    assert status()["display_state"] == {"edge_glow": True}
    card.allow.click()
    assert not card.display_timer.isActive()
    assert "display_state" not in status()
    card.allow.click()
    wa.display_snapshot = previous
    now[0] -= 5
    assert "display_state" not in status()


def test_display_readback_uses_desktop_defaults(session):
    wa, cookie, card, win, now = session
    card.allow.click()
    assert request(wa, cookie, "/api/status", "GET")[1]["display_state"] == {
        "edge_glow": True, "edge_glow_theme": True, "high_contrast": False,
        "depth_controls": False, "reduce_motion": False,
    }
