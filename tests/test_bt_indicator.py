"""Only temporary sysfs, synthetic HCI counters and fake command execution."""
import subprocess
import threading
import time
from unittest.mock import Mock

import pytest
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from ops_gui import bt_indicator as bt, edge_glow, port_activity
from ops_gui.port_tab import describe


def adapter(root, bus="serial0-0", name="hci0"):
    target = root / "devices" / bus / "bluetooth" / name
    target.mkdir(parents=True)
    directory = root / "class/bluetooth"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).symlink_to(target)


def status(rx=23, tx=9, management=4, flags="UP RUNNING", bus="UART"):
    return subprocess.CompletedProcess([], 0, f"""hci0: Type: Primary  Bus: {bus}
        BD Address: 00:00:00:00:00:00
        {flags} PSCAN
        RX bytes:122 acl:{rx} sco:0 events:{management} errors:0
        TX bytes:150 errors:0 commands:{management} acl:0 sco:{tx}
""".encode())


def test_onboard_power_and_data_only(tmp_path, monkeypatch):
    run = Mock(return_value=status())
    monkeypatch.setattr(bt.subprocess, "run", run)
    adapter(tmp_path, "usb1", "hci1")
    assert bt.read(tmp_path) == {}
    run.assert_not_called()
    adapter(tmp_path)
    first = bt.read(tmp_path)
    assert run.call_args.args == (["hciconfig", "hci0"],)
    assert 0 < run.call_args.kwargs["timeout"] < 1
    assert "00:00" not in repr(first)
    for result, expected in [(status(management=55), set()), (status(rx=24), {"in"}),
                             (status(tx=10), {"out"}), (status(rx=0, tx=0), set())]:
        run.return_value = result
        assert port_activity.activity(first, bt.read(tmp_path)) == {"bt": expected}
    adapter(tmp_path, "serial1-0", "hci2")
    run.reset_mock()
    assert bt.read(tmp_path) == {}
    run.assert_not_called()


@pytest.mark.parametrize("result", [status(flags="UP"), status(flags="DOWN"), status(bus="USB"),
                                    FileNotFoundError(), subprocess.TimeoutExpired("hciconfig", .8)])
def test_missing_or_unconfirmed_power(tmp_path, monkeypatch, result):
    adapter(tmp_path)
    monkeypatch.setattr(bt.subprocess, "run", Mock(side_effect=[result]))
    assert bt.read(tmp_path) == {}


def test_overlay_background_and_expiry(monkeypatch):
    app = QApplication.instance() or QApplication([])
    win = QWidget()
    win.resize(1280, 480)
    win.show()
    overlay = edge_glow.build(win)
    monkeypatch.setattr(port_activity, "sample", lambda *_: {})
    monkeypatch.setattr(edge_glow.top_activity, "sample", lambda *_: {})
    calls = []
    gate = threading.Event()

    def sample():
        calls.append(threading.get_ident())
        gate.wait(2)
        return {"bt": {"counts": (len(calls), 0)}}

    def settle():
        deadline = time.monotonic() + 2
        while overlay._bt.pending and time.monotonic() < deadline:
            QTest.qWait(10)
        assert not overlay._bt.pending

    monkeypatch.setattr(bt, "read", sample)
    settings = {"edge_glow_top": [["bt", 440]]}
    try:
        overlay.refresh_ports({}, {})
        assert not calls and not overlay._bt.pending
        overlay.refresh_ports(settings, {})
        overlay.refresh_ports(settings, {})
        assert overlay._bt.pending
        gate.set()
        settle()
        assert len(calls) == 1 and calls[0] != threading.get_ident()
        assert overlay.activity == {"bt": set()}
        assert describe({"id": "bt"}, overlay.activity, {}) == ("Bluetooth", "Powered")
        overlay._bt.last -= 2
        overlay.refresh_ports(settings, {})
        settle()
        assert overlay.activity == {"bt": {"in"}} and overlay._pulse.isActive()
        overlay._bt.timer.start(1)
        QTest.qWait(50)
        assert "bt" not in overlay.activity and not overlay._pulse.isActive()
        assert overlay._bt.previous == {}
        overlay._bt.last -= 2
        overlay.refresh_ports(settings, {})
        overlay.refresh_ports({}, {})
        settle()
        assert "bt" not in overlay.activity
    finally:
        gate.set()
        win.close()
        app.processEvents()
