import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from ops_agent import webaccess
from ops_gui import webaccess_panel as wp

_APP = None


@pytest.fixture(autouse=True)
def at_once(monkeypatch):
    """Do the background work straight away. test_webaccess_background.py covers the threads."""
    monkeypatch.setattr(wp, "background", lambda work, done: done(work()))
    monkeypatch.setattr(webaccess.WebAccess, "_later", lambda self: self.reconcile())

IP = """1: lo    inet 127.0.0.1/8 scope host lo
2: eth0    inet 10.0.0.5/24 brd 10.0.0.255 scope global eth0
3: wlan0    inet 192.168.1.9/24 brd 192.168.1.255 scope global wlan0
"""


def make(tmp_path):
    t = [1000.0]
    wa = webaccess.WebAccess(state_dir=str(tmp_path), tls=False, port=0, clock=lambda: t[0])
    wa.reconcile = lambda want=None: None          # no sockets in unit tests
    return wa, t


def test_clock_text():
    assert wp.clock_text(0) == "0:00"
    assert wp.clock_text(125) == "2:05"
    assert wp.clock_text(3725) == "1:02:05"
    assert wp.clock_text(-5) == "0:00"


def test_start_stop_and_state(tmp_path):
    wa, t = make(tmp_path)
    cands = webaccess.all_ifaces(IP)
    st = wp.panel_state(wa, cands)
    assert st["badge"] == "Closed" and not st["open"] and st["left"] == ""
    assert ("eth0", "Ethernet (eth0)", True) in st["adapters"]
    assert ("wlan0", "Wi-Fi (wlan0)", False) in st["adapters"]
    assert wp.start(wa, 30) == 1800
    wa._stop.set()
    st = wp.panel_state(wa, cands)
    assert st["open"] and st["badge"] == "Open, no adapter" and st["left"] == "30:00"
    t[0] += 60
    assert wp.panel_state(wa, cands)["left"] == "29:00"
    wp.stop(wa)
    assert wp.panel_state(wa, cands)["badge"] == "Closed"


def test_start_clamps(tmp_path):
    wa, _ = make(tmp_path)
    assert wp.start(wa, 0) == 60
    assert wp.start(wa, 10 ** 6) == webaccess.MAX_WINDOW_S
    wp.stop(wa)


def test_code_shown(tmp_path):
    wa, _ = make(tmp_path)
    wa.pairing.start()
    st = wp.panel_state(wa, [])
    assert len(st["code"]) == 6 and st["code_left"] == wp.clock_text(webaccess.CODE_SECS)


def test_widget_builds_and_toggles(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    global _APP
    import pytest
    _APP = QApplication.instance() or QApplication([])
    if not isinstance(_APP, QApplication):          # another test made a bare QCoreApplication
        pytest.skip("a QCoreApplication already exists")
    monkeypatch.setattr(webaccess, "all_ifaces", lambda out=None: [{"ifc": "eth0", "addr": "10.0.0.5", "label": "Ethernet (eth0)"}])
    wa, _ = make(tmp_path)
    w = wp.WebAccessPanel(wa)
    assert w.badge.text() == "Closed" and "eth0" in w._boxes
    w.toggle.click()
    assert wa.window.is_open() and w.toggle.text() == "Turn off"
    w._boxes["eth0"].setChecked(False)
    assert wa.adapters == []
    w.toggle.click()
    assert not wa.window.is_open() and w.badge.text() == "Closed"
    w.close()


class FakeWin:
    """Just enough of the main window for build_panel: a theme and a mutable flag."""
    def __init__(self, enabled):
        self.theme = "dark"
        self._flags = {"webaccess_enabled": enabled}

    def flag(self, key):
        return self._flags.get(key)


def _qt_app():
    from PyQt6.QtWidgets import QApplication
    import pytest
    global _APP
    _APP = QApplication.instance() or QApplication([])
    if not isinstance(_APP, QApplication):          # another test made a bare QCoreApplication
        pytest.skip("a QCoreApplication already exists")


def _stub_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(webaccess, "all_ifaces",
                        lambda out=None: [{"ifc": "eth0", "addr": "10.0.0.5", "label": "Ethernet (eth0)"}])

    real = webaccess.WebAccess

    def fake_wa(*a, **k):
        wa = real(state_dir=str(tmp_path), tls=False, port=0)
        wa.reconcile = lambda want=None: None        # no sockets in unit tests
        return wa

    monkeypatch.setattr(webaccess, "WebAccess", fake_wa)


def test_build_panel_fails_closed_when_flag_off(tmp_path, monkeypatch):
    _qt_app()
    _stub_engine(tmp_path, monkeypatch)
    widget, activate, deactivate = wp.build_panel(FakeWin(False))
    activate()
    assert widget.badge.text() == "Off in Settings"
    assert not widget.toggle.isEnabled()
    widget.toggle.click()                            # a click must never start a listener while off
    assert not widget.wa.window.is_open()
    deactivate()
    deactivate()                                     # idempotent: a second stop is fine
    widget.close()


def test_build_panel_opens_when_flag_on_and_shuts_when_flag_clears(tmp_path, monkeypatch):
    _qt_app()
    _stub_engine(tmp_path, monkeypatch)
    win = FakeWin(True)
    widget, activate, deactivate = wp.build_panel(win)
    activate()
    assert widget.toggle.isEnabled()
    widget.toggle.click()
    assert widget.wa.window.is_open() and widget.toggle.text() == "Turn off"
    win._flags["webaccess_enabled"] = False          # flag cleared while open: must fail closed
    widget.refresh()
    assert not widget.wa.window.is_open() and widget.badge.text() == "Off in Settings"
    deactivate()
    widget.close()


def test_status_and_address_text():
    serving = [("10.0.0.5", "eth0")]
    assert wp.status_text(False, serving) == "Closed"
    assert wp.status_text(True, []) == "Open, no adapter"
    assert wp.status_text(True, serving) == "Open"
    assert wp.address_text(False, "") == "Turn on web access to see the address"
    assert wp.address_text(True, "") == "Waiting for a network adapter"
    assert wp.address_text(True, "https://10.0.0.5:8443/") == "https://10.0.0.5:8443/"


def test_qr_only_encodes_address(monkeypatch):
    from types import SimpleNamespace
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(stdout=b"png")

    monkeypatch.setattr(wp.subprocess, "run", run)
    assert wp.qr_png("") == b"" and not calls
    assert wp.qr_png("https://10.0.0.5:8443/") == b"png"
    assert calls[0][0][0] == "qrencode"
    assert calls[0][1]["input"] == b"https://10.0.0.5:8443/"
    assert calls[0][1]["timeout"] == 5

    def unavailable(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(wp.subprocess, "run", unavailable)
    assert wp.qr_png("https://10.0.0.5:8443/") == b""


def test_panel_state_serving_url_and_password(tmp_path):
    from types import SimpleNamespace
    wa, _ = make(tmp_path)
    wa.port = 8443
    wa.tls = True
    wa.window.open_for(900)
    wa.servers = {"10.0.0.5": SimpleNamespace(ifc="eth0"),
                  "192.168.1.9": SimpleNamespace(ifc="wlan0")}
    st = wp.panel_state(wa, webaccess.all_ifaces(IP))
    assert st["url"] == "https://10.0.0.5:8443/"
    assert st["serving"] == [("10.0.0.5", "eth0"), ("192.168.1.9", "wlan0")]
    assert not st["password_set"]
    wa.admin.set("test password")
    assert wp.panel_state(wa, [])["password_set"]
    wa.window.close()
    st = wp.panel_state(wa, [])
    assert st["url"] == "" and st["serving"] == []


def test_connection_urls():
    serving = [("10.0.0.5", "eth0"), ("192.168.1.9", "wlan0")]
    assert wp.connection_urls("", serving, 8443, True) == []
    assert wp.connection_urls("https://10.0.0.5:8443/", serving, 8443, True) == [
        "https://10.0.0.5:8443/", "https://192.168.1.9:8443/"]
    assert wp.connection_urls("http://192.168.1.9:8080/", serving, 8080, False) == [
        "http://192.168.1.9:8080/", "http://10.0.0.5:8080/"]


def test_widget_selects_live_address_and_updates_qr(tmp_path, monkeypatch):
    from types import SimpleNamespace
    _qt_app()
    _stub_engine(tmp_path, monkeypatch)
    requests = []

    def encode(url):
        requests.append(url)
        return b""  # QR tool unavailable: the selectable URL still works

    monkeypatch.setattr(wp, "qr_png", encode)
    widget, _, deactivate = wp.build_panel(FakeWin(True))
    try:
        assert not requests
        widget.wa.port = 8443
        widget.wa.window.open_for(900)
        widget.wa.servers = {"10.0.0.5": SimpleNamespace(ifc="eth0"),
                             "192.168.1.9": SimpleNamespace(ifc="wlan0")}
        widget.refresh()
        assert widget.url_choice.count() == 2
        assert requests == ["http://10.0.0.5:8443/"]
        widget.url_choice.setCurrentIndex(1)
        assert requests[-1] == "http://192.168.1.9:8443/"
        assert "unavailable" in widget.qr_lbl.text()
        widget.refresh()
        assert len(requests) == 2
        widget.wa.window.close()
        widget.refresh()
        assert widget.url_choice.count() == 0
        assert widget.url_lbl.text() == wp.address_text(False, "")
        assert "appears" in widget.qr_lbl.text()
    finally:
        deactivate()
        widget.close()


def test_badge_survives_tab_change_and_late_click_cannot_reopen(tmp_path, monkeypatch):
    _qt_app()
    _stub_engine(tmp_path, monkeypatch)
    panel, activate, deactivate = wp.build_panel(FakeWin(True))
    badge = wp.AccessBadge(panel)
    clock = [1000]
    panel.wa.window.clock = lambda: clock[0]
    try:
        assert badge.isHidden() and not badge.timer.isActive() and not panel.tick.isActive()
        activate()
        panel.toggle.click()
        deactivate()
        assert not panel.tick.isActive()
        assert not badge.isHidden() and badge.timer.isActive()
        assert "no adapter" in badge.text()
        clock[0] += 5
        badge.sync()
        assert wp.clock_text(panel.wa.window.left()) in badge.text()
        badge.click()
        assert not panel.wa.window.is_open() and badge.isHidden()
        assert not badge.timer.isActive()
        panel.wa.window.open_for(30)
        badge.sync()
        clock[0] += 31
        badge.click()
        assert badge.isHidden() and not panel.wa.window.is_open()
    finally:
        badge.close()
        panel.close()


def test_shutdown_while_hidden_closes_window_and_pairing(tmp_path, monkeypatch):
    _qt_app()
    _stub_engine(tmp_path, monkeypatch)
    panel, activate, deactivate = wp.build_panel(FakeWin(True))
    activate()
    panel.toggle.click()
    panel.wa.pairing.start()
    deactivate()
    panel.shutdown()
    assert not panel.wa.window.is_open()
    assert not panel.wa.pairing.showing()[0]
    assert panel.wa._stop.is_set()
    panel.close()


def test_phone_navigation_stays_within_status_document():
    from pathlib import Path
    import re
    html = (Path(webaccess.WEB_DIR) / "index.html").read_text()
    anchors = re.findall(r'<a href="([^"]+)"', html)
    assert anchors == ["#charge", "#power", "#position", "#recent"]
    for anchor in anchors:
        assert f'id="{anchor[1:]}"' in html


def test_failed_adapter_save_can_be_retried_without_reopening(tmp_path, monkeypatch):
    _qt_app()
    candidates = webaccess.all_ifaces(IP)
    monkeypatch.setattr(webaccess, "all_ifaces", lambda: candidates)
    wa, _ = make(tmp_path)
    wa.window.open_for(120)
    panel = wp.WebAccessPanel(wa)
    try:
        def fail(*args, **kwargs):
            raise PermissionError

        with monkeypatch.context() as patch:
            patch.setattr(webaccess, "atomic_write_text", fail)
            panel._boxes["eth0"].click()
            assert not wa.window.is_open()
            panel.refresh(rescan=True)
            assert not panel._boxes["eth0"].isChecked()
            assert panel.toggle.text() == "Retry save"
            assert "Could not confirm" in panel.serving_lbl.text()
        panel.toggle.click()
        assert not wa.window.is_open() and panel.toggle.text() == "Turn on"
        assert "Could not confirm" not in panel.serving_lbl.text()
        assert webaccess.WebAccess(state_dir=str(tmp_path)).adapters == []
    finally:
        panel.close()


def test_damaged_choice_disables_start_until_reselection(tmp_path, monkeypatch):
    _qt_app()
    candidates = webaccess.all_ifaces(IP)
    monkeypatch.setattr(webaccess, "all_ifaces", lambda: candidates)
    (tmp_path / "adapters.json").write_text("{")
    wa = webaccess.WebAccess(state_dir=str(tmp_path))
    panel = wp.WebAccessPanel(wa)
    try:
        assert not panel.toggle.isEnabled()
        assert "Select adapters again" in panel.serving_lbl.text()
        assert not any(box.isChecked() for box in panel._boxes.values())
        panel._boxes["eth0"].click()
        assert panel.toggle.isEnabled()
        assert wa.adapters == ["eth0"] and not wa.window.is_open()
    finally:
        panel.close()


def test_enabled_feature_still_requires_reselection_after_adapter_damage(tmp_path, monkeypatch):
    _qt_app()
    _stub_engine(tmp_path, monkeypatch)
    (tmp_path / "adapters.json").write_text("{")
    panel, activate, deactivate = wp.build_panel(FakeWin(True))
    try:
        activate()
        panel.refresh(rescan=True)
        assert "Select adapters again" in panel.serving_lbl.text()
        assert not panel._boxes["eth0"].isChecked()
        assert not panel.toggle.isEnabled()
        panel.toggle.click()
        assert not panel.wa.window.is_open()
        panel._boxes["eth0"].click()
        panel.refresh()
        assert panel.toggle.isEnabled()
        assert panel.wa.adapters == ["eth0"] and not panel.wa.window.is_open()
        assert "Select adapters again" not in panel.serving_lbl.text()
    finally:
        deactivate()
        panel.close()
