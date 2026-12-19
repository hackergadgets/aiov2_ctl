"""Synthetic BlueZ object trees only. No scan, bus, adapter or real settings."""
import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from ops_gui import bt_memory, bt_panel, tracker_ring as ring

MAC = "11:22:33:44:55:66"
PICK = MAC, "public", "bag"
ADAPTER = "/org/bluez/hci1"
DEVICE = ADAPTER + "/dev_11_22_33_44_55_66"
SERVICE = DEVICE + "/service0001"
CHAR = SERVICE + "/char0002"
TARGET = (MAC, "public", "Samsung SmartTag", "hci1")


def prop(sig, value):
    return {"type": sig, "data": value}


@pytest.fixture
def bluez(monkeypatch):
    device = {name: prop("b", True) for name in ("Paired", "Trusted", "Connected", "ServicesResolved")}
    device.update(Address=prop("s", MAC), Blocked=prop("b", False),
                  AddressType=prop("s", "public"), Adapter=prop("o", ADAPTER))
    service = dict(UUID=prop("s", "00001802-0000-1000-8000-00805f9b34fb"),
                   Device=prop("o", DEVICE), Primary=prop("b", True))
    char = dict(UUID=prop("s", "00002a06-0000-1000-8000-00805f9b34fb"),
                Service=prop("o", SERVICE), Flags=prop("as", ["write-without-response"]))
    objects = {DEVICE: {"org.bluez.Device1": device}, SERVICE: {"org.bluez.GattService1": service},
               CHAR: {"org.bluez.GattCharacteristic1": char}}
    state = SimpleNamespace(device=device, service=service, char=char, objects=objects, silent=False,
                            log=[], writes=[], calls=0, fail=False)

    def run(argv, **kw):
        assert argv[0] == "/usr/bin/busctl" and "--auto-start=no" in argv and kw["timeout"] == 2
        if argv[-1] == "GetManagedObjects":
            state.calls += 1
            return SimpleNamespace(stdout=json.dumps(prop("a{oa{sa{sv}}}", [objects])))
        state.writes.append(argv)
        if state.fail:
            raise subprocess.TimeoutExpired(argv, 2)
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(ring.subprocess, "run", run)
    monkeypatch.setattr(ring.txguard, "radio_silenced", lambda: state.silent)
    return state


def sample(now):
    memory = bt_memory.Memory()
    memory.see(MAC, "public", when=now - 1900)
    memory.set_mine(MAC)
    snap = {"adapter": "hci1", "devices": [{"addr": MAC, "kind": "public", "last": now,
                                            "service_uuids": ["fd5a"]}]}
    return memory, snap


def test_recent_named_remembered_tracker_only(bluez):
    memory, snap = sample(4000)
    assert ring.candidate(PICK, snap, memory, 4000, "hci1") == TARGET
    assert not ring.candidate(PICK, snap, memory, 4061, "hci1")
    assert not ring.candidate(PICK, snap, memory, 4000, "hci0")
    assert not ring.candidate((MAC, "private (changes)", ""), snap, memory, 4000, "hci1")
    memory.set_mine(MAC, False)
    assert not ring.candidate(PICK, snap, memory, 4000, "hci1")
    memory.set_mine(MAC)
    memory.known(MAC)["first"] = 3990
    assert not ring.candidate(PICK, snap, memory, 4000, "hci1")
    memory.known(MAC)["first"] = 2100
    snap["devices"][0]["service_uuids"] = []
    assert not ring.candidate(PICK, snap, memory, 4000, "hci1")
    assert not bluez.calls and not bluez.writes


@pytest.mark.parametrize("field", ["Connected", "Trusted", "Paired", "ServicesResolved", "Blocked",
                                   "Address", "Adapter", "AddressType", "Device", "Service", "UUID", "Flags"])
def test_lost_support_after_confirmation(bluez, field):
    def confirm(prompt):
        for props in [bluez.device, bluez.service, bluez.char]:
            props.pop(field, None)
        return True
    ring.ring(lambda: TARGET, confirm, bluez.log.append)
    assert bluez.calls == 2 and not bluez.writes
    assert "cancelled" in bluez.log[-1]


def test_silence_and_changed_ownership(bluez):
    bluez.silent = True
    ring.ring(lambda: TARGET, pytest.fail, bluez.log.append)
    assert not bluez.calls
    bluez.silent = False
    targets = iter([TARGET, None])
    ring.ring(lambda: next(targets), lambda _: True, bluez.log.append)
    def confirm(prompt):
        bluez.silent = True
        return True
    ring.ring(lambda: TARGET, confirm, bluez.log.append)
    assert not bluez.writes and len(bluez.log) == 3


def test_ambiguous_or_wrong_service_never_offered(bluez):
    bluez.objects[SERVICE + "/char0003"] = bluez.objects[CHAR]
    ring.ring(lambda: TARGET, pytest.fail, bluez.log.append)
    del bluez.objects[SERVICE + "/char0003"]
    bluez.service["UUID"] = prop("s", "00001803-0000-1000-8000-00805f9b34fb")
    ring.ring(lambda: TARGET, pytest.fail, bluez.log.append)
    assert not bluez.writes


def test_timeout_is_logged_without_retry(bluez):
    bluez.fail = True
    ring.ring(lambda: TARGET, lambda _: True, bluez.log.append)
    assert len(bluez.writes) == 1 and "No retry" in bluez.log[-1]


def test_button_requires_consent_and_sends_one_mild_alert(bluez, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    monkeypatch.setattr(bt_panel.BtLog, "recover", lambda: None)
    monkeypatch.setattr(bt_memory.Memory, "load", lambda self: self)
    win = SimpleNamespace(activity=SimpleNamespace(add=bluez.log.append))
    page = bt_panel.build_page(win)
    page.memory, page.last_snap = sample(time.time())
    page.row_info = [PICK]
    page.pick_row(0, 0)
    assert not page.ring.isHidden() and not bluez.calls
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])

    def question(parent, title, prompt, choices, default):
        assert default == QMessageBox.StandardButton.No
        assert MAC in prompt and "mild Immediate Alert" in prompt
        return next(answers)

    monkeypatch.setattr(QMessageBox, "question", question)
    page.ring.click()
    assert not bluez.writes and "cancelled" in bluez.log[-1]
    page.ring.click()
    assert len(bluez.writes) == 1
    assert bluez.writes[0][-10:] == [CHAR, "org.bluez.GattCharacteristic1", "WriteValue",
                                      "aya{sv}", "1", "1", "1", "type", "s", "command"]
    assert "unconfirmed" in bluez.log[-1] and all(MAC not in line for line in bluez.log)
    page.close()
