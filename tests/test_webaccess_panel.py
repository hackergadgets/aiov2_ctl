import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ops_agent import webaccess
from ops_gui import webaccess_panel as wp

_APP = None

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
    assert wa.window.is_open() and w.toggle.text() == "Close"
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
    assert widget.wa.window.is_open() and widget.toggle.text() == "Close"
    win._flags["webaccess_enabled"] = False          # flag cleared while open: must fail closed
    widget.refresh()
    assert not widget.wa.window.is_open() and widget.badge.text() == "Off in Settings"
    deactivate()
    widget.close()
