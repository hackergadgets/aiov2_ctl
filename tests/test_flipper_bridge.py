"""Starting the Flipper's USB-UART Bridge, its charging report and Marauder recon, on fake serial ports."""
import json
import os
import select
import threading

import pytest

import aiov2_ctl as a
from ops_gui import device_check, flipper_session as fs

DEVICE = "firmware_origin_fork : {}\r\nfirmware_api_major : 88\r\n"
POWER = "charge.level : 40\r\ncharge.state : charging\r\nbattery.current : 870\r\n"


class FakeFlipper:
    """A command line that hands its port to a Marauder board once OK is pressed in the GPIO app."""

    def __init__(self, origin="Unleashed", running="", works=True, opens=True, board=True, bridge=False, power=POWER):
        self.master, self.slave = os.openpty()
        self.path = os.ttyname(self.slave)
        self.origin, self.running, self.works, self.opens = origin, running, works, opens
        self.board, self.bridge, self.power = board, bridge, power
        self.commands, self.stop = [], False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def close(self):
        self.stop = True
        self.thread.join(2)
        os.close(self.master)
        os.close(self.slave)

    def answer(self, line):
        if line == "device_info":
            return DEVICE.format(self.origin)
        if line == "info power":
            return self.power
        if line == "loader info":
            return f'Application "{self.running}" is running' if self.running else "No application is running"
        if line == "loader open GPIO" and self.opens:
            self.running = "GPIO"
        return ""

    def serve(self):
        buf, pressed = b"", []
        while not self.stop:
            if not select.select([self.master], [], [], 0.02)[0]:
                continue
            buf += os.read(self.master, 4096)
            while self.bridge and b"\n" in buf:
                line, _, buf = buf.partition(b"\n")
                if self.board and line.strip() == b"info":
                    os.write(self.master, b"ESP32 Marauder\r\nv1.21.0\r\n")
            while not self.bridge and b"\r" in buf:
                raw, _, buf = buf.partition(b"\r")
                line = raw.decode()
                if line:
                    self.commands.append(line)
                if line.startswith("input send"):
                    pressed.append(line)
                    if len(pressed) == 3 and self.works:
                        self.bridge = True
                        break
                os.write(self.master, f"{line}\r\n{self.answer(line)}\r\n>: ".encode())


@pytest.fixture
def make(monkeypatch):
    made = []
    monkeypatch.setattr(a.FlipperCli.__init__, "__defaults__", (0.6, 2.0))      # a silent port is known sooner
    monkeypatch.setattr(a, "FLIPPER_BRIDGE_WAIT", 1.0)

    def build(**how):
        made.append(FakeFlipper(**how))
        return made[-1]
    yield build
    for fake in made:
        fake.close()


def cmd(capsys, fake, *args):
    code = a.flipper_tools_command([*args, "--port", fake.path])
    return code, capsys.readouterr().out


def test_the_bridge_starts_with_one_press_and_the_board_answers(make, capsys):
    fake = make()
    code, out = cmd(capsys, fake, "bridge", "--yes")
    assert code == 0 and "Bridge is running" in out and "board answered" in out
    assert [c for c in fake.commands if c.startswith("input")] == [
        "input send ok press", "input send ok short", "input send ok release"]
    assert "loader open GPIO" in fake.commands


def test_a_running_bridge_is_left_alone(make, capsys):
    fake = make(bridge=True)
    code, out = cmd(capsys, fake, "bridge", "--yes")
    assert code == 0 and "already running" in out and not fake.commands


def test_a_silent_port_is_not_called_a_bridge(make, capsys):
    code, out = cmd(capsys, make(bridge=True, board=False), "bridge", "--yes")
    assert code == 1 and "something else" in out


def test_no_board_is_said(make, capsys):
    code, out = cmd(capsys, make(board=False), "bridge", "--yes")
    assert code == 0 and "No Wi-Fi board answered" in out


@pytest.mark.parametrize("how, args, words", [
    ({}, [], "Add --yes"),
    ({"running": "NFC"}, ["--yes"], "Close the app"),
    ({"opens": False}, ["--yes"], "did not open its GPIO app"),
    ({"origin": "Somebody"}, ["--yes"], "do not know this firmware"),
])
def test_nothing_is_pressed_when_it_is_not_certain(make, capsys, how, args, words):
    fake = make(**how)
    code, out = cmd(capsys, fake, "bridge", *args)
    assert code == 1 and words in out and not [c for c in fake.commands if c.startswith("input")]


def test_a_press_that_did_nothing_is_a_failure(make, capsys):
    code, out = cmd(capsys, make(works=False), "bridge", "--yes")
    assert code == 1 and "did not start" in out


def test_charging_is_told_with_the_uconsoles_own_power(make, capsys, monkeypatch):
    fake = make()
    monkeypatch.setattr(a.Telemetry, "ac_online", staticmethod(lambda: False))
    code, out = cmd(capsys, fake, "power")
    assert code == 0 and "charging at 40%, 870 mA into its battery" in out and "draining the uConsole" in out
    monkeypatch.setattr(a.Telemetry, "ac_online", staticmethod(lambda: True))
    assert "draining" not in cmd(capsys, fake, "power")[1]
    assert json.loads(cmd(capsys, fake, "power", "--json")[1]) == {
        "state": "charging", "level": 40, "battery_ma": 870, "uconsole_on_charger": True}


def test_a_flipper_that_does_not_say_is_not_guessed(make, capsys):
    code, out = cmd(capsys, make(power="Usage:"), "power")
    assert code == 1 and "did not say" in out


class FakeSerial:
    def __init__(self, status):
        self.status, self.sent = status, []

    def collect(self, command, idle=1.0, limit=8.0):
        self.sent.append(command)
        return self.status

    def send(self, command):
        self.sent.append(command)

    def read_lines(self, wait):
        return ["-50 Ch: 6 aa:bb:cc:dd:ee:ff"]


class Log:
    def write(self, line):
        pass


def test_recon_listens_and_is_always_stopped(monkeypatch):
    monkeypatch.setattr(a.time, "sleep", lambda s: None)
    ser, heard = FakeSerial(["#recon status", "stopped"]), []
    a.marauder_recon(ser, 0.01, Log(), heard.append)
    assert ser.sent == ["recon status", "recon wifi", "stopscan"] and heard
    ser = FakeSerial(["stopped"])

    def lost(wait):
        raise a.MarauderError("Lost the device")
    ser.read_lines = lost
    with pytest.raises(a.MarauderError):
        a.marauder_recon(ser, 1, Log(), heard.append)
    assert ser.sent[-1] == "stopscan"


@pytest.mark.parametrize("answer", [[], ["#recon status", "Unknown command"], ["recon wifi|ble|status|stop"]])
def test_older_firmware_has_no_recon(answer):
    ser = FakeSerial(answer)
    with pytest.raises(a.MarauderError, match="no recon"):
        a.marauder_recon(ser, 1, Log(), print)
    assert ser.sent == ["recon status"]


def test_recon_takes_no_mode(capsys):
    assert a.marauder_tools_command(["recon", "ble"]) == 1


# ---- the Ops app and the kit test

def test_charging_words():
    assert fs.charging_text({"charge.state": "charging", "battery.current": "870"}) == "charging, 870 mA into its battery"
    assert fs.charging_text({"charge.state": "charged", "battery.current": "3"}) == "charged"
    assert fs.charging_text({}) == fs.charging_text(None) == fs.charging_text({"charge.state": "odd"}) == ""
    assert ("Charging", "charged") in fs.info_rows({}, {"battery": {"charge.state": "charged"}})


def test_kit_test_charging(monkeypatch):
    monkeypatch.setattr(device_check, "run", lambda argv, timeout=20: (
        0, '{"state": "charged", "level": 100, "battery_ma": 0, "uconsole_on_charger": false}'))
    assert device_check.flipper_charge() == ("pass", "charged at 100%, the uConsole is on battery")
    monkeypatch.setattr(device_check, "run", lambda argv, timeout=20: (1, "Error: x"))
    assert device_check.flipper_charge()[0] == "fail"


def test_kit_test_only_starts_the_bridge_when_a_board_is_expected(monkeypatch):
    from ops_agent import flipper
    status = {"wifi_board": "unchecked", "apps": [], "declared_modules": []}
    ran, said = [], [0, "The USB-UART Bridge is running.\nThe Wi-Fi board answered.\n"]
    monkeypatch.setattr(flipper, "get_status", lambda: status)
    monkeypatch.setattr(device_check, "run", lambda argv, timeout=20: ran.append(argv) or tuple(said))
    assert device_check.flipper_board()[0] == "skip" and not ran
    status["apps"] = ["esp32_wifi_marauder"]
    assert device_check.flipper_board()[0] == "pass" and ran == [fs.bridge_args()]
    said[1] = "The USB-UART Bridge is running.\nNo Wi-Fi board answered through it.\n"
    assert device_check.flipper_board()[0] == "skip"
    said[:] = [1, "Error: Close the app on the Flipper.\n"]
    assert device_check.flipper_board() == ("fail", "the bridge could not be started: Close the app on the Flipper")
