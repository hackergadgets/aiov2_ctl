"""Issues #510 and #511: the phone switches offer to enable their service, once, and say when it is not running.

Everything here is simulated: the panel's run() is a Mock and win.ask is scripted, so no systemctl or pkexec
ever runs."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import phone_charge
from ops_agent import phone_link as pl
from ops_gui import power_tools as pt

SHOW = ("Id=aiov2-phone-charge.service\nLoadState=loaded\nActiveState=inactive\n\n"
        "Id=aiov2-phone-link.service\nLoadState=loaded\nActiveState={link}\n")


@pytest.fixture(autouse=True)
def no_usb(monkeypatch):
    monkeypatch.setattr(phone_charge.Charger, "read_state", lambda self: {})
    monkeypatch.setattr(phone_charge.Charger, "phones", lambda self: [])
    monkeypatch.setattr(pt, "read_tether", lambda: ("", "", False))
    monkeypatch.setattr(pt, "charge_status", lambda: "")


def make(answer):
    pytest.importorskip("PyQt6.QtWidgets")
    win = SimpleNamespace(settings={}, activity=SimpleNamespace(add=Mock()))
    win.flag = lambda key: bool(win.settings.get(key))
    win.set_flag = lambda key, on: win.settings.__setitem__(key, on)
    win.ask = Mock(return_value=answer)
    panel = pt.build_panel(win)
    panel.run = Mock()
    return win, panel


def enable_calls(panel):
    return [c for c in panel.run.call_args_list if c.args[0].startswith("phone-enable:")]


def test_switching_tether_on_asks_once_and_enables_only_on_yes():
    win, panel = make(True)
    try:
        panel.on_done("phone-services", 0, SHOW.format(link="inactive"))
        assert "aiov2-phone-link.service is not running" not in panel.service_label.text()   # switch off
        panel.phone_switches["tether_keeper"].click()
        assert win.ask.call_count == 1
        question = win.ask.call_args.args[0]
        assert "aiov2-phone-link.service" in question and "No only saves the setting" in question
        (call,) = enable_calls(panel)
        assert call.args[1] == ["/usr/bin/pkexec", "/usr/bin/systemctl", "enable", "--now",
                                "aiov2-phone-link.service"]
        panel.on_done("phone-enable:tether_keeper", 0, "")
        assert "enabled and started" in panel.service_label.text()
        panel.on_done("phone-services", 0, SHOW.format(link="active"))
        assert "not running" not in panel.service_label.text()
    finally:
        panel.deleteLater()


def test_no_runs_nothing_and_page_says_not_running():
    win, panel = make(False)
    try:
        panel.on_done("phone-services", 0, SHOW.format(link="inactive"))
        panel.phone_switches["tether_keeper"].click()
        assert win.settings["tether_keeper"] is True
        assert win.ask.call_count == 1
        assert enable_calls(panel) == []
        assert "aiov2-phone-link.service is not running" in panel.service_label.text()
    finally:
        panel.deleteLater()


def test_running_service_is_not_offered_and_switch_off_never_asks():
    win, panel = make(True)
    try:
        panel.on_done("phone-services", 0, SHOW.format(link="active"))
        panel.phone_switches["tether_keeper"].click()
        panel.phone_switches["tether_keeper"].click()
        win.ask.assert_not_called()
        assert enable_calls(panel) == []
    finally:
        panel.deleteLater()


def test_charge_switch_offers_charge_service(monkeypatch):
    from ops_gui import data
    monkeypatch.setattr(data, "load_settings", lambda: {})
    monkeypatch.setattr(data, "save_settings", lambda values: True)
    win, panel = make(True)
    try:
        panel.on_done("phone-services", 0, SHOW.format(link="active"))
        panel.phone_switches["iphone_charge_control"].click()
        (call,) = enable_calls(panel)
        assert call.args[1][-1] == "aiov2-phone-charge.service"
        panel.on_done("phone-enable:iphone_charge_control", 126, "Not authorized")
        assert "authorisation was cancelled" in panel.service_label.text()
    finally:
        panel.deleteLater()


def test_missing_and_unreadable_units_are_said_plainly():
    win, panel = make(True)
    try:
        panel.on_done("phone-services", 0, "Id=aiov2-phone-link.service\nLoadState=not-found\nActiveState=inactive\n")
        panel.phone_switches["tether_keeper"].click()
        win.ask.assert_not_called()                     # nothing to enable
        assert "not installed" in panel.service_label.text()
        panel.on_done("phone-services", 1, "")
        assert "Could not tell whether aiov2-phone-link.service is running" in panel.service_label.text()
    finally:
        panel.deleteLater()


def test_labels_say_phone_where_not_apple_specific():
    from ops_gui import net_panel
    labels = dict(pt.PHONE_FLAGS)
    assert labels["tether_keeper"] == "Keep the phone tether alive"
    assert "iPhone" in labels["iphone_charge_control"]          # charge control stays iPhone only
    assert net_panel.tether_row(True, "").startswith("Phone tether: no status from aiov2-phone-link.service")
    assert "not running yet" not in pt.tether_text(True, "")


# ---- the keeper accepts an Android phone


class FakeRunner:
    def __init__(self, names):
        self.names, self.calls = names, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out = "\n".join(self.names) if "NAME" in argv else "bluetooth"
        return SimpleNamespace(returncode=0, stdout=out, stderr="")


def test_net_finds_android_connection_and_uses_it():
    runner = FakeRunner(["Home wifi", pl.ANDROID_CON])
    net = pl.Net(runner=runner)
    assert net.exists() and (net.con, net.kind) == (pl.ANDROID_CON, "android")
    net.up()
    assert runner.calls[-1][-1] == pl.ANDROID_CON


def test_net_prefers_iphone_connection():
    net = pl.Net(runner=FakeRunner([pl.ANDROID_CON, pl.CON]))
    assert net.exists() and (net.con, net.kind) == (pl.CON, "iphone")


class AndroidNet:
    kind = "android"

    def __init__(self):
        self.linked = False

    def exists(self):
        return True

    def link(self):
        return ("bnep0", "192.168.44.2", "192.168.44.1") if self.linked else None

    def pause_reason(self):
        return ""

    def present(self):
        return None

    def up(self):
        return 1, "timeout"

    def ping(self, ifc, gw):
        return 0

    def down(self):
        pass


def test_android_uses_its_own_timings(tmp_path):
    paths = pl.Paths(*(str(tmp_path / n) for n in ("state", "why", "join", "memory", "off", "log", "ops")),
                     yield_files=())
    net = AndroidNet()
    clock = [1000.0]
    k = pl.Keeper(net=net, paths=paths, now=lambda: clock[0], monotonic=lambda: clock[0], logger=lambda m: None)
    assert [k.step() for _ in range(3)] == list(pl.ANDROID_BACKOFF[:3])
    net.linked = True
    assert k.step() == pl.ANDROID_KEEPALIVE
    assert pl.ANDROID_BACKOFF != pl.BACKOFF and pl.ANDROID_KEEPALIVE != pl.KEEPALIVE
    assert (pl.BACKOFF, pl.REFUSED, pl.KEEPALIVE) == ((20, 20, 30, 30, 60, 60, 120), (120, 300, 600, 1800), 30)
