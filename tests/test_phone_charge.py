# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""iPhone USB charge control: pure logic, sysfs scanning over a temp tree, and the control transfer mocked."""
import os

from ops_agent import phone_charge as pc


def test_is_apple_phone():
    assert pc.is_apple_phone(0x05AC, 0x1200)
    assert pc.is_apple_phone(0x05AC, 0x12AB)
    assert pc.is_apple_phone(0x05AC, 0x12FF)
    assert not pc.is_apple_phone(0x05AC, 0x11FF)   # below the phone range (e.g. a keyboard)
    assert not pc.is_apple_phone(0x1234, 0x1200)   # not Apple


def test_charge_values():
    assert pc.charge_values("off") == (0, 0)
    assert pc.charge_values("on") == (500, 0)
    assert pc.charge_values("status") is None


def _make_usb_device(root, name, vid, pid, bus=1, dev=7):
    d = os.path.join(root, name)
    os.makedirs(d)
    with open(os.path.join(d, "idVendor"), "w") as f:
        f.write(vid + "\n")
    with open(os.path.join(d, "idProduct"), "w") as f:
        f.write(pid + "\n")
    with open(os.path.join(d, "busnum"), "w") as f:
        f.write(str(bus) + "\n")
    with open(os.path.join(d, "devnum"), "w") as f:
        f.write(str(dev) + "\n")


def test_scan_phones_finds_only_apple_phones(tmp_path):
    root = str(tmp_path / "usb")
    os.makedirs(root)
    _make_usb_device(root, "1-1", "05ac", "12a8", bus=1, dev=5)   # an iPhone
    _make_usb_device(root, "1-2", "05ac", "0250", bus=1, dev=6)   # an Apple keyboard, not a phone
    _make_usb_device(root, "2-1", "1d6b", "0002", bus=2, dev=1)   # a root hub
    found = pc.scan_phones(root)
    assert len(found) == 1
    assert found[0]["pid"] == 0x12A8
    assert found[0]["name"] == "1-1"
    assert found[0]["address"] == 5


def test_scan_phones_ignores_unreadable_entries(tmp_path):
    root = str(tmp_path / "usb")
    os.makedirs(root)
    os.makedirs(os.path.join(root, "junk"))        # no idVendor/idProduct files
    assert pc.scan_phones(root) == []


def test_on_mains(tmp_path):
    root = str(tmp_path / "power")
    os.makedirs(root)
    batt = os.path.join(root, "BAT0")
    os.makedirs(batt)
    with open(os.path.join(batt, "type"), "w") as f:
        f.write("Battery\n")
    assert pc.on_mains(root) is False
    mains = os.path.join(root, "ACAD")
    os.makedirs(mains)
    with open(os.path.join(mains, "type"), "w") as f:
        f.write("Mains\n")
    with open(os.path.join(mains, "online"), "w") as f:
        f.write("0\n")
    assert pc.on_mains(root) is False
    with open(os.path.join(mains, "online"), "w") as f:
        f.write("1\n")
    assert pc.on_mains(root) is True


class FakeRunner:
    """Records every control transfer and returns a scripted result."""

    def __init__(self, result="ok"):
        self.result = result
        self.calls = []

    def __call__(self, pid, request_type, request, value, index, timeout=pc.REQUEST_TIMEOUT_MS):
        self.calls.append((pid, request_type, request, value, index))
        return self.result


def _charger_with(tmp_path, runner, usb_devices=()):
    usb = str(tmp_path / "usb")
    os.makedirs(usb)
    for i, (vid, pid) in enumerate(usb_devices):
        _make_usb_device(usb, "1-%d" % (i + 1), vid, pid, dev=5 + i)
    power = str(tmp_path / "power")
    os.makedirs(power)
    logs = []
    return pc.Charger(runner=runner, usb_root=usb, power_root=power, logger=logs.append,
                      state_path=str(tmp_path / "run" / "mode")), logs


def test_set_charge_off_sends_the_vendor_request(tmp_path):
    runner = FakeRunner("ok")
    charger, logs = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")])
    rc, results = charger.set_charge("off")
    assert rc == 0
    assert results == [("1-1", "ok")]
    # one vendor request: bmRequestType 0x40, bRequest 0x40, wValue 0 mA, wIndex 0
    assert runner.calls == [(0x12A8, pc.USB_REQUEST_TYPE, pc.USB_REQUEST, 0, 0)]
    assert logs and "off: port power 0 mA" in logs[0]


def test_set_charge_on_uses_500ma(tmp_path):
    runner = FakeRunner("ok")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")])
    rc, results = charger.set_charge("on")
    assert rc == 0
    assert runner.calls[0][3] == 500        # wValue


def test_set_charge_no_phone_returns_one(tmp_path):
    runner = FakeRunner("ok")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[])
    rc, results = charger.set_charge("off")
    assert rc == 1
    assert results == []
    assert runner.calls == []               # no radio/USB touched when there is no phone


def test_set_charge_refusal_returns_one(tmp_path):
    runner = FakeRunner("the phone refused (libusb -1)")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")])
    rc, results = charger.set_charge("off")
    assert rc == 1
    assert results[0][1].startswith("the phone refused")


def test_status_line(tmp_path):
    runner = FakeRunner("ok")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")])
    line = charger.status_line()
    assert "product 12a8" in line
    assert "kit on its charger: no" in line


def test_main_status_and_bad_arg(tmp_path, capsys):
    runner = FakeRunner("ok")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[])
    assert pc.main(["status"], charger) == 0
    assert pc.main([], charger) == 2             # usage
    assert pc.main(["off"], charger) == 1        # no phone
    out = capsys.readouterr().out
    assert "no iPhone on USB" in out


# ---- the "off below N per cent" auto rule (#510)

import json

import pytest

from ops_agent import cli_link


@pytest.mark.parametrize("pct, below, mains, current, want", [
    (20, 30, False, None, "off"),     # on battery, under the line: cut
    (29, 30, False, "on", "off"),
    (30, 30, False, None, "on"),      # at the line: keep charging
    (80, 30, False, None, "on"),
    (10, 30, True, None, "on"),       # on the charger: always normal power
    (10, 30, True, "off", "on"),
    (None, 30, False, None, "on"),    # level unknown: never cut blind
    (None, 30, False, "off", "on"),
])
def test_auto_mode_table(pct, below, mains, current, want):
    assert pc.auto_mode(pct, below, mains, current) == want


def test_auto_mode_hysteresis():
    assert pc.HYSTERESIS == 5
    assert pc.auto_mode(30, 30, False, "off") == "off"   # once cut, stays cut just over the line
    assert pc.auto_mode(34, 30, False, "off") == "off"
    assert pc.auto_mode(35, 30, False, "off") == "on"    # back at below + 5
    assert pc.auto_mode(32, 30, False, "on") == "on"     # not cut again until under the line


def test_clamp_and_load_below():
    assert pc.clamp_below("40") == 40
    assert pc.clamp_below(1) == pc.BELOW_MIN
    assert pc.clamp_below(200) == pc.BELOW_MAX
    assert pc.clamp_below("junk") == pc.DEFAULT_BELOW
    assert pc.load_below({}) == 30
    assert pc.load_below({pc.PREF_KEY: 45}) == 45


def _supply(root, name, **files):
    d = os.path.join(root, name)
    os.makedirs(d, exist_ok=True)
    for key, value in files.items():
        with open(os.path.join(d, key), "w") as f:
            f.write(str(value) + "\n")


def test_battery_pct_reads_the_battery_supply(tmp_path):
    root = str(tmp_path)
    assert pc.battery_pct(root) is None
    _supply(root, "axp20x-ac", type="Mains", online=0)
    _supply(root, "axp20x-battery", type="Battery", capacity=42)
    assert pc.battery_pct(root) == 42
    _supply(root, "axp20x-battery", type="Battery", capacity="junk")
    assert pc.battery_pct(root) is None


def _rule_charger(tmp_path, pct, mains=False, phone=True, result="ok"):
    runner = FakeRunner(result)
    charger, logs = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")] if phone else [])
    _supply(charger.power_root, "battery", type="Battery", capacity=pct)
    _supply(charger.power_root, "ac", type="Mains", online=1 if mains else 0)
    return charger, runner, logs


def _set_pct(charger, pct):
    _supply(charger.power_root, "battery", type="Battery", capacity=pct)


def test_apply_rule_sends_only_on_a_change(tmp_path):
    charger, runner, logs = _rule_charger(tmp_path, 20)
    out = charger.apply_rule(30)
    assert out["mode"] == "off" and out["changed"] and out["rc"] == 0
    assert runner.calls == [(0x12A8, 0x40, 0x40, 0, 0)]
    assert len(logs) == 1 and "charging off" in logs[0]
    assert charger.last_mode() == "off"
    _set_pct(charger, 33)                   # inside the hysteresis band: nothing sent
    assert charger.apply_rule(30)["changed"] is False
    assert len(runner.calls) == 1 and len(logs) == 1
    _set_pct(charger, 36)
    out = charger.apply_rule(30)
    assert out["mode"] == "on" and out["changed"]
    assert runner.calls[-1][3] == 500


def test_apply_rule_no_phone_clears_the_memory(tmp_path):
    charger, runner, logs = _rule_charger(tmp_path, 20, phone=False)
    charger.write_state({"old-device": "off"})
    out = charger.apply_rule(30)
    assert out["rc"] == 1 and not out["changed"]
    assert runner.calls == [] and logs == []
    assert charger.last_mode() is None


def test_apply_rule_refusal_is_not_remembered(tmp_path):
    charger, runner, logs = _rule_charger(tmp_path, 20, result="the phone refused (libusb -1)")
    out = charger.apply_rule(30)
    assert out["rc"] == 1 and not out["changed"]
    assert out["results"] == ["the phone refused (libusb -1)"]
    assert charger.last_mode() is None      # tries again next run


# ---- the CLI: aiov2_ctl --phone-charge

def test_parse_phone_charge():
    assert cli_link.parse_phone_charge(["status"]) == {"action": "status", "below": None, "json": False}
    assert cli_link.parse_phone_charge(["auto", "--below", "40", "--json"]) == {
        "action": "auto", "below": 40, "json": True}
    assert cli_link.parse_phone_charge(["auto", "--below=25"])["below"] == 25
    for bad in ([], ["toast"], ["auto", "--below"], ["auto", "--below", "x"], ["auto", "--below", "99"],
                ["on", "--below", "30"], ["status", "--nope"]):
        with pytest.raises(cli_link.CliError):
            cli_link.parse_phone_charge(bad)


def _run(argv, charger, below=30):
    out, err = [], []
    code = cli_link.main(argv, make_charger=lambda: charger, load_below=lambda: below,
                         out=out.append, err=err.append)
    return code, out, err


def test_cli_auto_json(tmp_path):
    charger, runner, _ = _rule_charger(tmp_path, 20)
    code, out, _ = _run(["--phone-charge", "auto", "--json"], charger, below=30)
    assert code == 0
    data = json.loads(out[0])
    assert data["mode"] == "off" and data["changed"] is True and data["below"] == 30
    assert data["battery_pct"] == 20 and data["on_mains"] is False and data["hysteresis"] == 5
    code, out, _ = _run(["--phone-charge", "auto", "--below", "10", "--json"], charger)
    assert json.loads(out[0])["below"] == 10


def test_cli_status_and_on_off(tmp_path):
    charger, runner, _ = _rule_charger(tmp_path, 55, mains=True)
    code, out, _ = _run(["--phone-charge", "status", "--json"], charger, below=40)
    data = json.loads(out[0])
    assert code == 0 and data["below"] == 40 and data["battery_pct"] == 55 and data["on_mains"] is True
    assert data["phones"] == ["1-1 (product 12a8)"]
    code, out, _ = _run(["--phone-charge", "off"], charger)
    assert code == 0 and "mode: off" in out[0]
    assert charger.last_mode() == "off"


def test_cli_no_phone_and_bad_args(tmp_path):
    charger, _, _ = _rule_charger(tmp_path, 20, phone=False)
    code, out, err = _run(["--phone-charge", "on"], charger)
    assert code == cli_link.EXIT_ERROR and "no iPhone on USB" in err[0]
    code, out, err = _run(["--phone-charge", "auto", "--below", "nope"], charger)
    assert code == cli_link.EXIT_USAGE


def test_power_tools_below_words():
    from ops_gui import power_tools
    assert power_tools.below_text(30) == "Cut charging below 30% on battery; back on at 35%."
    assert "needs charge control on" in power_tools.below_text(30, on=False)
    assert power_tools.step_below(30, 5) == 35
    assert power_tools.step_below(5, -5) == pc.BELOW_MIN
    assert power_tools.step_below(95, 5) == pc.BELOW_MAX


def test_policy_off_below_threshold_restores_when_disabled(tmp_path):
    runner = FakeRunner()
    charger, _ = _charger_with(tmp_path, runner, [("05ac", "12a8")])
    charger.state_path = str(tmp_path / "state.json")
    battery = tmp_path / "power" / "BAT0"
    battery.mkdir()
    (battery / "type").write_text("Battery")
    (battery / "capacity").write_text("15")
    settings = {"iphone_charge_control": True, "iphone_charge_below": 25}
    charger.policy_step(settings)
    charger.policy_step(settings)
    assert [call[3] for call in runner.calls] == [0]
    assert "charging request off" in charger.status_line()
    charger.policy_step({})
    assert [call[3] for call in runner.calls] == [0, 500]
    assert "charging request on" in charger.status_line()


def test_policy_failure_does_not_claim_charge_off(tmp_path):
    runner = FakeRunner("the phone refused")
    charger, _ = _charger_with(tmp_path, runner, [("05ac", "12a8")])
    charger.state_path = str(tmp_path / "state.json")
    battery = tmp_path / "power" / "BAT0"
    battery.mkdir()
    (battery / "type").write_text("Battery")
    (battery / "capacity").write_text("5")
    charger.policy_step({"iphone_charge_control": True})
    assert "charging request unknown" in charger.status_line()
    assert len(runner.calls) == 1


def test_policy_mains_and_manual_override(tmp_path):
    runner = FakeRunner()
    charger, _ = _charger_with(tmp_path, runner, [("05ac", "12a8")])
    charger.state_path = str(tmp_path / "state.json")
    battery = tmp_path / "power" / "BAT0"
    battery.mkdir()
    (battery / "type").write_text("Battery")
    (battery / "capacity").write_text("5")
    mains = tmp_path / "power" / "AC"
    mains.mkdir()
    (mains / "type").write_text("Mains")
    (mains / "online").write_text("0")
    settings = {"iphone_charge_control": True}
    charger.policy_step(settings)
    (mains / "online").write_text("1")
    charger.policy_step(settings)
    assert [call[3] for call in runner.calls] == [0, 500]
    charger.set_charge("off")
    charger.policy_step({})
    assert [call[3] for call in runner.calls] == [0, 500, 0]


def test_installer_writes_isolated_service_without_starting(monkeypatch):
    import aiov2_ctl as a
    from pathlib import Path
    written, commands = {}, []
    monkeypatch.setattr(a, "_write_system_file", lambda p, s: written.setdefault(p, s) is s)
    def run(cmd, **kwargs):
        commands.append(cmd)
        return 0, "", ""
    result = a._act_phone_services({"path": str(Path(__file__).resolve().parents[1])}, {"home": "/home/test"}, run)
    assert result[0] == "done"
    assert commands == [["systemctl", "daemon-reload"]]
    unit = written["/etc/systemd/system/aiov2-phone-charge.service"]
    assert "python3 -I /usr/local/share/aiov2_ctl/phone/phone_charge.py" in unit
    assert '--service "/home/test/.config/ops_gui/settings.json"' in unit


def test_opt_in_and_replug_same_product(tmp_path):
    charger, runner, logs = _rule_charger(tmp_path, 10)
    charger.policy_step({"iphone_charge_control": "false"})
    assert not runner.calls
    settings = {"iphone_charge_control": True}
    charger.policy_step(settings)
    with open(os.path.join(charger.usb_root, "1-1", "devnum"), "w") as stream:
        stream.write("78")
    charger.policy_step(settings)
    assert len(runner.calls) == 2


def test_usb_request_keeps_failure_code_and_never_opens_a_link_session(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(cli_link, "_session", lambda *args: pytest.fail("USB is a one-shot command"))
    charger = SimpleNamespace(set_charge=lambda mode: (1, [(0, "refused")]))
    code, out, err = _run(["--phone-charge", "off", "--json"], charger)
    assert code == cli_link.EXIT_ERROR
    assert json.loads(out[0]) == {"mode": "off", "results": ["refused"]}
    assert not err


def test_policy_only_uses_present_kit_power_supplies(tmp_path):
    charger, runner, _ = _rule_charger(tmp_path, 80)
    root = charger.power_root
    _supply(root, "a-mouse", type="Battery", scope="Device", capacity=3)
    _supply(root, "a-spare", type="Battery", present=0, capacity=0)
    settings = {"iphone_charge_control": True, "iphone_charge_below": 30}
    assert charger.policy_step(settings)["battery_pct"] == 80
    assert not runner.calls
    _set_pct(charger, 10)
    _supply(root, "usb-device", type="USB", scope="Device", online=1)
    step = charger.policy_step(settings)
    assert not step["on_mains"] and step["mode"] == "off"
    assert len(runner.calls) == 1


@pytest.mark.parametrize("raw", [
    b'{"iphone_charge_control":false,"iphone_charge_control":true}',
    b'{"iphone_charge_control":true}'.ljust(1024 * 1024) + b'{}',
    b'[' * 2000,
])
def test_invalid_service_settings_never_enable_policy(tmp_path, raw):
    config = tmp_path / "settings.json"
    config.write_bytes(raw)
    charger, runner, _ = _rule_charger(tmp_path, 10)
    charger.policy_step(pc.read_settings(config))
    assert not runner.calls


@pytest.mark.parametrize("value", [[], True, "unexpected value", {"state": "on"}])
def test_invalid_request_state_is_unknown(tmp_path, value):
    charger, _, _ = _rule_charger(tmp_path, 10)
    key = charger.device_key(charger.phones()[0])
    charger.write_state({key: value})
    assert charger.status()["requests"] == ["unknown"]
    assert charger.last_mode() is None
    assert "charging request unknown" in charger.status_line()


def test_status_uses_one_usb_snapshot(tmp_path, monkeypatch):
    charger, _, _ = _rule_charger(tmp_path, 10)
    charger.apply_rule(30)
    snapshots = iter([charger.phones(), []])
    monkeypatch.setattr(charger, "phones", lambda: next(snapshots))
    assert charger.status()["last_auto_mode"] == "off"


def test_charge_service_clean_exit_restores_once(tmp_path, monkeypatch):
    import threading
    from unittest.mock import Mock
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(threading, "Event", lambda: stop)
    monkeypatch.setattr(pc.signal, "signal", lambda *_: None)
    charger = Mock()
    assert pc.main(["--service", str(tmp_path / "settings.json")], charger) == 0
    charger.policy_step.assert_called_once_with({})


def test_staging_failure_preserves_previous_request(tmp_path, monkeypatch):
    charger, _, _ = _rule_charger(tmp_path, 10)
    charger.write_state({"first": "on"})
    monkeypatch.setattr(pc.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError, match="could not be saved"):
        charger.write_state({"first": "off"})
    assert charger.read_state() == {"first": "on"}
    assert os.listdir(tmp_path / "run") == ["mode"]


@pytest.mark.parametrize("mode", ["on", "off"])
def test_status_does_not_present_manual_requests_as_automatic(tmp_path, mode):
    charger, runner, logs = _rule_charger(tmp_path, 10)
    serial = "SYNTHETIC-SERIAL-PRIVATE"
    (tmp_path / "usb" / "1-1" / "serial").write_text(serial)
    charger.apply_rule(30)
    assert charger.status()["last_auto_mode"] == "off"
    assert charger.set_charge(mode)[0] == 0
    code, out, err = _run(["--phone-charge", "status", "--json"], charger)
    assert code == 0 and not err
    assert serial not in "".join(logs + out + [charger.status_line(), (tmp_path / "run" / "mode").read_text()])
    status = json.loads(out[0])
    assert status["requests"] == ["manual " + mode]
    assert charger.last_mode() == mode
    assert len(runner.calls) == 2
    assert status["last_auto_mode"] is None


def test_cli_auto_reports_only_successful_requests_as_changes(tmp_path):
    charger, _ = _charger_with(tmp_path, FakeRunner("refused"), [("05ac", "12a8")] * 2)
    code, out, _ = _run(["--phone-charge", "auto", "--json"], charger)
    result = json.loads(out[0])
    assert code != 0 and result["results"] == ["refused", "refused"]
    assert result["changed"] is False

    results = iter(["refused", "ok"])
    charger.runner = lambda *args: next(results)
    code, out, _ = _run(["--phone-charge", "auto", "--json"], charger)
    result = json.loads(out[0])
    assert code != 0 and result["results"] == ["refused", "ok"]
    assert result["changed"] is True


@pytest.mark.parametrize("value,legacy,expected", [
    (True, None, 30), (False, None, 30), ("42.5", None, 42),
    (False, 50, 50), ("invalid", 45, 45), (95, 20, 95),
])
def test_isolated_service_uses_power_tools_threshold(tmp_path, value, legacy, expected):
    from ops_gui import data
    settings = {"iphone_charge_control": True, "iphone_charge_below": value}
    if legacy is not None:
        settings[pc.PREF_KEY] = legacy
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(settings))
    assert pc.load_below(data.load_settings(path)) == expected
    charger, runner, _ = _rule_charger(tmp_path, expected - 1)
    result = charger.policy_step(pc.read_settings(path))
    assert result["below"] == expected
    assert result["mode"] == "off" and len(runner.calls) == 1
