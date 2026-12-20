"""Synthetic block counters, mapped USB routes and an offscreen overlay."""
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QWidget

from ops_gui import edge_glow, port_activity as io
from tests.test_port_activity import write


def test_native_nvme_only(tmp_path):
    ctrl = tmp_path / "class/nvme/nvme0"
    disk = ctrl / "nvme0n1"
    write(ctrl, "state", "live")
    write(ctrl, "transport", "tcp")
    write(disk, "diskseq", 4)
    write(disk, "stat", "0 0 1 0 0 0 2")
    block = tmp_path / "class/block"
    block.mkdir()
    (block / "nvme0n1").symlink_to(disk)
    write(block / "nvme0n1p1", "stat", "1 2 3 4 5 6 7")
    write(block / "sda", "stat", "1 2 3 4 5 6 7")
    assert io.sample({}, True, tmp_path) == {}
    write(ctrl, "transport", "pcie")
    assert io.sample({}, False, tmp_path) == {}
    first = io.sample({}, True, tmp_path)
    assert io.activity({}, first) == {"m2": set()}
    write(disk, "stat", "0 0 3 0 0 0 2")
    second = io.sample({}, True, tmp_path)
    assert io.activity(first, second) == {"m2": {"in"}}
    write(disk, "stat", "0 0 3 0 0 0 4")
    assert io.activity(second, io.sample({}, True, tmp_path)) == {"m2": {"out"}}
    write(disk, "diskseq", 5)
    assert io.activity(second, io.sample({}, True, tmp_path)) == {"m2": set()}
    write(disk, "stat", "incomplete")
    assert io.sample({}, True, tmp_path) == {"m2": {}}
    write(ctrl.parent / "nvme1", "transport", "pcie")
    assert io.sample({}, True, tmp_path) == {}


def test_internal_usb_needs_learning(tmp_path):
    port = tmp_path / "bus/usb/devices/1-1.4.1"
    write(port, "devnum", 7)
    write(port, "urbnum", 100)
    assert io.sample({}, True, tmp_path) == {}
    routes = io.map_socket({"usb-c": "1-1.4.1"}, "internal-usb-c", set(), io.usb_sockets(tmp_path))
    assert routes == {"internal-usb-c": "1-1.4.1"}
    assert io.sample(routes, False, tmp_path) == {}
    first = io.sample(routes, True, tmp_path)
    write(port, "urbnum", 101)
    assert io.activity(first, io.sample(routes, True, tmp_path)) == {"internal-usb-c": {"request"}}


def test_bottom_geometry_and_idle(monkeypatch):
    win = QWidget()
    win.resize(640, 480)
    win.setStyleSheet("background: black")
    win.show()
    sample = {"internal-usb-c": {}, "m2": {1: (2, 3)}}
    monkeypatch.setattr(io, "sample", lambda *args: sample.copy())
    monkeypatch.setattr(edge_glow.top_activity, "sample", lambda *args: {})
    try:
        overlay = edge_glow.build(win, use_theme=False)
        overlay.refresh_ports({}, {})
        image = win.grab().toImage()
        assert image.pixelColor(77, 479) == QColor("#3fe0d0")
        assert image.pixelColor(563, 479) == QColor("#ffbc4c")
        assert image.pixelColor(563, 470) == QColor("black")
        assert not overlay._pulse.isActive()
        sample["m2"] = {1: (4, 3)}
        overlay.refresh_ports({}, {})
        assert overlay._pulse.isActive()
        assert win.grab().toImage().pixelColor(563, 470) != QColor("black")
        overlay.refresh_ports({"edge_glow_v2": False}, {})
        assert win.grab().toImage().pixelColor(563, 479) == QColor("black")
        assert not overlay._pulse.isActive()
    finally:
        win.close()
