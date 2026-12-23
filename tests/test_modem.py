"""4G modem through ModemManager (#548), with made-up mmcli, nmcli and ip answers. Nothing here has a real modem.

The mmcli answers follow cli/mmcli-output.c in ModemManager: dotted field names become nested objects, every value is
a string and "--" means nothing."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import aiov2_ctl as a
from ops_gui import data, net_panel as panel

PATH = "/org/freedesktop/ModemManager1/Modem/0"
IDENTITY = ("490154203237518", "234150999999999", "8944500000000000001", "+447700900123", "a1b2c3d4e5f6")


def mmcli_modem(state="registered", lock="sim-pin2", failure="--", signal="67", tech=("lte",), operator="Example Mobile"):
    imei, imsi, iccid, number, device = IDENTITY
    return json.dumps({"modem": {
        "dbus-path": PATH,
        "3gpp": {"imei": imei, "operator-code": "23415", "operator-name": operator, "registration-state": "home",
                 "enabled-locks": ["sim"], "eps": {"initial-bearer": {"settings": {"user": imsi, "password": iccid}}}},
        "generic": {"access-technologies": list(tech), "device-identifier": device, "equipment-identifier": imei,
                    "manufacturer": "Example", "model": "LTE Stick", "own-numbers": [number], "sim": "/SIM/0",
                    "signal-quality": {"recent": "yes", "value": signal}, "state": state,
                    "state-failed-reason": failure, "unlock-required": lock, "unlock-retries": ["sim-pin (3)"]}}})


class Kit:
    """Answers mmcli, nmcli and ip, and keeps what was asked."""

    def __init__(self, modem=None, service=True, link=None, v4=(), v6=(), error=""):
        self.modem, self.service, self.link, self.error = modem, service, link, error
        self.routes, self.calls = {"-4": v4, "-6": v6}, []

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if argv[0] == "mmcli":
            if not self.service:
                return 1, "", "error: couldn't find the ModemManager process in the bus"
            if "-L" in argv:
                return 0, json.dumps({"modem-list": [PATH] if self.modem else []}), ""
            return 0, self.modem, ""
        if argv[0] == "ip":
            return 0, json.dumps([{"dst": "default", "gateway": "192.0.2.1", "dev": d, "metric": m}
                                  for d, m in self.routes[argv[2]]]), ""
        if "show" in argv:
            return (0, self.link, "") if self.link else (10, "", "Error: aiov2-modem - no such connection profile.")
        if self.error:
            return 4, "", self.error
        if "add" in argv:
            self.link = LINK_DOWN
        elif "up" in argv:
            self.link = LINK_UP
        elif "down" in argv:
            self.link = LINK_DOWN
        return 0, "", ""

    def changes(self):
        return [c for c in self.calls if c[0] == "nmcli" and "show" not in c]


LINK_DOWN = "connection.type:gsm\nconnection.autoconnect:no\nipv4.route-metric:700\n"
LINK_UP = LINK_DOWN + "GENERAL.NAME:aiov2-modem\nGENERAL.DEVICES:cdc-wdm0\nGENERAL.IP-IFACE:wwan0\nGENERAL.STATE:activated\n"


@pytest.fixture
def root(tmp_path):
    (tmp_path / "sys/class/net/wlan0/wireless").mkdir(parents=True)
    return str(tmp_path)


def go(kit, *args, aio=True, gone=(), **more):
    more.setdefault("silent", lambda path: False)
    return a.modem_command(args, run=kit, which=lambda name: None if name in gone else "/usr/bin/" + name, aio=aio, **more)


def test_status_shows_the_modem_and_none_of_its_identity(root, capsys):
    kit = Kit(mmcli_modem("connected"), link=LINK_UP, v4=[("wwan0", 700), ("wlan0", 600)], v6=[("wwan0", 700)])
    assert go(kit, root=root) == 0
    text = capsys.readouterr().out
    assert "Example LTE Stick: connected, Example Mobile, LTE, signal 67%" in text
    assert "IPv4 order:  wlan0 (600), then wwan0 (700)" in text
    assert go(kit, "--json", root=root) == 0
    said = capsys.readouterr().out
    got = json.loads(said)
    assert got["modems"][0]["signal"] == 67 and got["connection"]["active"] and got["aio"]
    for secret in (*IDENTITY, "192.0.2.1", "23415"):
        assert secret not in text + said
    assert not kit.changes()                                       # looking never changes or dials anything


def test_odd_answers_are_not_shown_as_readings():
    for text in ("", "null", "[]", "{", '{"modem": []}', '{"modem": {"generic": "x"}}'):
        assert a.modem_facts(text) is None and a.modem_paths(text) is None
    assert a.modem_paths('{"modem-list": ["/etc/passwd", "%s", 3]}' % PATH) == [PATH]
    off = a.modem_facts(mmcli_modem("disabled", signal="0", operator="--", tech=("unknown",)))
    assert (off["signal"], off["network"], off["technology"]) == (None, "", [])
    assert a.modem_facts(mmcli_modem(operator="490154203237518"))["network"] == "[hidden]"
    assert "no SIM card found" in a.modem_line(a.modem_facts(mmcli_modem("failed", failure="sim-missing")))


def test_setup_makes_one_connection_that_waits_to_be_asked_and_goes_last(capsys):
    kit = Kit(mmcli_modem())
    assert go(kit, "setup", "internet", "--yes") == 0
    call, = kit.changes()
    assert call[1:8] == ["connection", "add", "type", "gsm", "con-name", "aiov2-modem", "ifname"]
    pairs = dict(zip(call[9::2], call[10::2], strict=True))
    assert pairs["connection.autoconnect"] == "no" and pairs["gsm.apn"] == "internet"
    for family in ("ipv4", "ipv6"):                                # both asked for, neither needed: IPv6-only works
        assert (pairs[f"{family}.method"], pairs[f"{family}.may-fail"]) == ("auto", "yes")
        assert int(pairs[f"{family}.route-metric"]) > 600          # after Wi-Fi's own 600 and Ethernet's 100
    assert pairs["gsm.pin-flags"] == "2" and "gsm.pin" not in pairs
    assert "only when you ask" in capsys.readouterr().out
    assert go(kit, "setup", "other.apn", "--auto", "--yes") == 0   # a second setup changes the same one
    again = kit.changes()[1]
    assert again[1:4] == ["connection", "modify", "id"] and "yes" == again[again.index("connection.autoconnect") + 1]


def test_setup_shows_the_plan_and_asks(capsys):
    kit = Kit(mmcli_modem())
    assert go(kit, "setup", "internet", ask=lambda q: "") == 1
    said = capsys.readouterr()
    assert "after Ethernet and Wi-Fi" in said.out and "nothing was changed" in said.err and not kit.changes()
    assert go(kit, "setup", "internet", ask=lambda q: "y") == 0 and len(kit.changes()) == 1


@pytest.mark.parametrize("apn", ["-x", "a b", "", "x;y", "a" * 64])
def test_a_bad_apn_changes_nothing(apn):
    kit = Kit(mmcli_modem())
    assert go(kit, "setup", apn, "--yes") == 1 and not kit.changes()


def test_a_connection_of_another_kind_is_left_alone(capsys):
    kit = Kit(mmcli_modem(), link="connection.type:wifi\n")
    for args in (("setup", "internet", "--yes"), ("forget",), ("down",)):
        assert go(kit, *args) == 1
    assert not kit.changes()


def test_missing_programs_are_named_and_not_installed(capsys):
    kit = Kit()
    assert go(kit, "setup", "internet", "--yes", gone=("mmcli",)) == 1
    assert "sudo apt install modemmanager" in capsys.readouterr().err
    assert go(kit, gone=("mmcli",)) == 0 and "sudo apt install modemmanager" in capsys.readouterr().out
    assert not any("apt" in c for c in kit.calls)
    assert go(Kit(service=False)) == 0 and "ModemManager is not running" in capsys.readouterr().out


@pytest.mark.parametrize("aio", [True, False])
def test_the_stock_card_is_never_switched_on(capsys, aio):
    kit = Kit()
    assert go(kit, "power-on", aio=aio) == 1 and not kit.calls
    said = capsys.readouterr().err
    assert said.startswith("Refused.") and "LoRa radio" in said
    assert ("An AIO is fitted here" in said and "Use a USB modem" in said) == aio
    assert ("github.com/clockworkpi" in said) == (not aio)         # the steps are not pointed to with an AIO fitted
    assert go(kit, aio=aio) == 0 and "LoRa radio" in capsys.readouterr().out
    assert {c[0] for c in kit.calls} <= {"mmcli", "nmcli", "ip"}


def test_the_aio_is_looked_for(monkeypatch, capsys):
    seen = Mock(return_value={"aio_board": True})
    monkeypatch.setattr(a, "hardware_facts", seen)
    assert a.modem_command(["power-on"], run=Kit()) == 1
    seen.assert_called_once()
    assert "An AIO is fitted here" in capsys.readouterr().err


def test_up_down_and_forget(root, capsys):
    kit = Kit(mmcli_modem(), link=LINK_DOWN)
    assert go(kit, "up", "--json", root=root) == 0
    assert json.loads(capsys.readouterr().out)["connection"]["active"]
    assert go(kit, "down", root=root) == 0 and go(kit, "down", root=root) == 0    # already down is fine
    assert go(kit, "forget") == 0
    assert [next(w for w in c if w in ("up", "down", "delete")) for c in kit.changes()] == ["up", "down", "delete"]


@pytest.mark.parametrize("kit, more, why", [
    (Kit(mmcli_modem()), {}, "set it up first"),
    (Kit(link=LINK_DOWN), {}, "no modem was found"),
    (Kit(service=False, link=LINK_DOWN), {}, "ModemManager is not running"),
    (Kit(mmcli_modem("locked", "sim-pin"), link=LINK_DOWN), {}, "never asks for a PIN"),
    (Kit(mmcli_modem("failed", failure="sim-missing"), link=LINK_DOWN), {}, "no SIM card found"),
    (Kit(mmcli_modem(), link=LINK_DOWN), {"silent": lambda path: True}, "radio silence is on"),
])
def test_up_says_why_it_will_not_dial(kit, more, why, capsys):
    assert go(kit, "up", **more) == 1 and not kit.changes()
    assert why in capsys.readouterr().err


def test_what_networkmanager_says_is_passed_on_without_numbers(capsys):
    kit = Kit(mmcli_modem(), link=LINK_DOWN, error="Error: activation failed for 234150999999999.\nHint: x")
    assert go(kit, "up") == 1
    assert capsys.readouterr().err == "Error: NetworkManager said: activation failed for [hidden].\n"


def test_route_order_and_what_it_costs(root):
    def notes(v4, v6):
        rows = [r for f, routes in ((4, v4), (6, v6)) for r in a.modem_routes(
            json.dumps([{"dev": d, "metric": m} for d, m in routes]), f, "wwan0", root)]
        return " ".join(a.modem_route_notes(rows))
    wifi, modem = ("wlan0", 600), ("wwan0", 700)
    assert notes([modem, wifi], [wifi, modem]) == ""               # Wi-Fi first on both: nothing to say
    assert notes([modem], [modem]) == ""                           # Wi-Fi gone: the modem carries it all
    assert notes([wifi], [wifi]) == ""
    assert "ahead of another connection" in notes([("wlan0", 800), modem], [])
    assert "no IPv6, so IPv6 traffic uses the modem" in notes([wifi, modem], [modem])
    assert "IPv6 only" in notes([], [modem])
    got = a.modem_routes(json.dumps([{"dev": "wwan0", "metric": 700}, {"dev": "eth0"}, {"dev": "wlan0", "metric": 600}, 5]),
                         4, "", root)
    assert [(r["device"], r["kind"], r["metric"]) for r in got] == [
        ("eth0", "other", 0), ("wlan0", "wifi", 600), ("wwan0", "modem", 700)]


@pytest.mark.parametrize("args", [("dial",), ("setup",), ("up", "--yes"), ("status", "--auto"), ("up", "now"),
                                  ("forget", "--json")])
def test_bad_words_are_refused(args):
    kit = Kit(mmcli_modem(), link=LINK_DOWN)
    assert go(kit, *args) == 2 and not kit.calls


def test_the_command_is_wired_and_in_the_help(monkeypatch):
    seen = Mock(return_value=0)
    monkeypatch.setattr(a, "modem_command", seen)
    with pytest.raises(SystemExit) as end:
        a.main(["--modem", "status", "--json"])
    assert end.value.code == 0
    seen.assert_called_once_with(["status", "--json"])
    assert "--modem [status|setup APN|up|down|forget]" in a.HELP_TEXT and "--modem" in a.BASH_COMPLETION


def test_all_the_wording_is_plain():
    for text in (a.MODEM_USAGE, a.MODEM_PIN_HELP, a.modem_card_note(True), a.modem_card_note(False)):
        assert "\u2014" not in text and "\u2013" not in text


# ---- the card on the Network page

def status(modem=None, link=None, **more):
    return a.modem_status(Kit(modem, link=link, **more), lambda name: name)


def test_the_card_is_only_there_for_a_modem_or_a_connection():
    assert panel.modem_card(None) is None and panel.modem_card({}) is None
    assert panel.modem_card(status()) is None
    head, detail, action = panel.modem_card(status(mmcli_modem()))
    assert head == "READY  Example Mobile" and action == "" and "--modem setup" in detail
    assert panel.modem_card(status(link=LINK_DOWN))[::2] == ("NO MODEM", "")
    assert panel.modem_card(status(mmcli_modem(), LINK_DOWN))[2] == "up"
    head, detail, action = panel.modem_card(status(mmcli_modem("connected"), LINK_UP))
    assert (head, action) == ("CONNECTED  Example Mobile", "down") and "LTE" in detail and "signal 67%" in detail
    assert "nmcli --ask" in panel.modem_card(status(mmcli_modem("locked", "sim-pin"), LINK_DOWN))[1]


def test_the_network_tab_is_there_for_a_modem_without_a_wired_port(tmp_path):
    net, usb, saved = tmp_path / "net", tmp_path / "usbmisc", tmp_path / "x.nmconnection"
    (net / "wlan0").mkdir(parents=True)
    assert not data.has_modem(str(net), str(usb), str(saved))
    (usb / "cdc-wdm0").mkdir(parents=True)
    assert data.has_modem(str(net), str(usb), str(saved))
    (usb / "cdc-wdm0").rmdir()
    saved.write_text("")
    assert data.has_modem(str(net), str(usb), str(saved))
    saved.unlink()
    (net / "wwan0").mkdir()
    assert data.has_modem(str(net), str(usb), str(saved))


@pytest.fixture
def page(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    if not isinstance(app, QApplication):
        pytest.skip("a QCoreApplication already exists")
    monkeypatch.setattr(panel.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(panel.subprocess, "run", Mock(side_effect=AssertionError("ran on the window's thread")))
    monkeypatch.setattr(panel.threading, "Thread", Mock())
    return panel.build_panel(SimpleNamespace(settings={}, ask=Mock(return_value=True), activity=Mock()))


def test_connect_and_disconnect_run_off_the_window_thread(page, monkeypatch):
    assert page.modem_box.isHidden()
    page.modem_busy = "status"
    page.on_modem("status", json.dumps(status(mmcli_modem(), LINK_DOWN)))
    assert not page.modem_box.isHidden() and page.modem_b.text() == "Connect" and page.modem_b.isEnabled()
    page.modem_b.click()
    assert page.modem_busy == "up" and not page.modem_b.isEnabled() and "Connecting" in page.modem_title.text()
    work = panel.threading.Thread.call_args.kwargs["target"]
    monkeypatch.setattr(panel.subprocess, "run", Mock(return_value=SimpleNamespace(
        stdout=json.dumps(status(mmcli_modem("connected"), LINK_UP)), stderr="")))
    work()
    assert panel.subprocess.run.call_args.args[0] == ["aiov2_ctl", "--modem", "up", "--json"]
    assert page.modem_b.text() == "Disconnect" and not page.modem_busy
    page.modem_b.click()
    page.on_modem("down", "Error: NetworkManager said: no.")
    assert "NetworkManager said: no." in page.modem_detail.text() and page.modem_b.isEnabled()
    page.on_modem("status", json.dumps(status()))
    assert not page.modem_box.isHidden()                           # an answer nobody is waiting for is dropped
    page.modem_busy = "status"
    page.on_modem("status", json.dumps(status()))
    assert page.modem_box.isHidden()


def test_a_kit_without_modemmanager_never_looks(page, monkeypatch):
    panel.threading.Thread.reset_mock()
    monkeypatch.setattr(panel.shutil, "which", lambda name: None)
    page.look_for_modem()
    panel.threading.Thread.assert_not_called()

