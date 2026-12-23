"""Web access never makes the window wait for ip, openssl or qrencode, and outlives a page that has gone."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import threading
import time
from types import SimpleNamespace

import pytest
from PyQt6 import sip
from PyQt6.QtWidgets import QApplication

from ops_agent import webaccess
from ops_gui import webaccess_panel as wp

ETH = [{"ifc": "eth0", "addr": "127.0.0.1", "label": "Ethernet (eth0)"}]


@pytest.fixture
def slow(tmp_path, monkeypatch):
    """A page whose certificate is not ready until `gate` is set. Records which threads did the slow parts."""
    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication):
        pytest.skip("a QCoreApplication already exists")
    gate, threads, made = threading.Event(), [], []

    def note(result):
        threads.append(threading.current_thread())
        return result
    monkeypatch.setattr(webaccess, "all_ifaces", lambda out=None: note(list(ETH)))
    monkeypatch.setattr(wp, "qr_png", lambda url: note(b""))
    wa = webaccess.WebAccess(state_dir=str(tmp_path), port=0, adapters=["eth0"])

    def ensure(addrs):
        note(None)
        made.append(addrs)
        gate.wait(20)
        return False

    class Listener:
        def __init__(self, ifc):
            self.ifc, self.shut = ifc, False

        def shutdown(self):
            self.shut = True

        server_close = shutdown
    listeners = []
    wa.certs = SimpleNamespace(ensure=ensure)
    wa._start_one = lambda addr, ifc: listeners.append(Listener(ifc)) or listeners[-1]
    page = wp.WebAccessPanel(wa)
    page.tick.stop()

    def until(check):
        end = time.monotonic() + 15
        while not check() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert check()
    until(lambda: "eth0" in page._boxes and not page._scanning)
    yield SimpleNamespace(page=page, wa=wa, gate=gate, threads=threads, made=made, listeners=listeners, until=until, app=app)
    gate.set()
    if not sip.isdeleted(page):
        page.close()
        page.deleteLater()
    wa.close()


def test_the_window_stays_free_and_there_is_one_start(slow):
    page, wa = slow.page, slow.wa
    begun = time.monotonic()
    page.toggle.click()
    slow.until(lambda: slow.made)
    page.refresh()                                  # as the timer does, with openssl still running
    page._toggle()
    badge = wp.AccessBadge(page)
    assert time.monotonic() - begun < 2
    assert page.toggle.text() == "Working" and not page.toggle.isEnabled() and page.badge.text() == "Starting"
    slow.gate.set()
    slow.until(lambda: not wa.working())
    page.refresh()
    assert page.toggle.text() == "Turn off" and page.toggle.isEnabled() and page.badge.text() == "Open"
    slow.until(lambda: "unavailable" in page.qr_lbl.text())
    assert len(slow.made) == len(slow.listeners) == 1
    assert slow.threads and threading.main_thread() not in slow.threads
    badge.close()


@pytest.mark.parametrize("how", ["close", "delete"])
def test_a_page_that_goes_during_a_start_leaves_nothing_open(slow, how):
    page, wa = slow.page, slow.wa
    page.toggle.click()
    slow.until(lambda: slow.made)
    begun = time.monotonic()
    page.shutdown()                                 # what closing the app does
    assert time.monotonic() - begun < 1 and not wa.window.is_open()
    if how == "delete":
        page._scan()                                # answers after the page has gone
        sip.delete(page)
    slow.gate.set()
    slow.until(lambda: not wa.working())
    for _ in range(50):
        slow.app.processEvents()
        time.sleep(0.01)
    assert not wa.servers and all(x.shut for x in slow.listeners)


def test_a_close_that_overtakes_a_listener_still_stops_it(slow):
    """The window closes after the last check and before the lock is let go."""
    wa = slow.wa
    slow.gate.set()
    real = wa._start_one

    def start(addr, ifc):
        wa.close()
        return real(addr, ifc)
    wa._start_one = start
    wa.open_for(60, wait=False)
    slow.until(lambda: not wa.working())
    assert slow.listeners[0].shut and not wa.servers


def test_a_late_qr_code_is_not_shown_for_another_address(slow, monkeypatch):
    waiting = []
    monkeypatch.setattr(wp, "background", lambda work, done: waiting.append(done))
    slow.page._refresh_qr("https://10.0.0.5:8443/")
    slow.page._refresh_qr("")
    waiting[0](b"")
    assert "appears" in slow.page.qr_lbl.text()
