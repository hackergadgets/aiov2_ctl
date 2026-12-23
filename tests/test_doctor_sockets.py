"""The doctor's Ethernet, USB 3 and Wi-Fi antenna checks (#542, #543, #544), with no hardware."""
import os

import pytest

import aiov2_ctl as a

CM5 = "Raspberry Pi Compute Module 5 Lite Rev 1.0"
USB3 = bytes.fromhex("050f160002" "07100202000000" "0a1003000e00010aff07")
USB2 = bytes.fromhex("050f0c0001" "07100202000000")


def level(results):
    return [found[0] for found in results]


def test_ethernet_good_switched_off_and_not_a_cm5():
    assert level(a.check_ethernet(CM5, "okay", ["eth0"])) == ["ok"]
    off = a.check_ethernet(CM5, "disabled", [])
    assert level(off) == ["warn"] and "clockworkpi-kernel" in off[0][1] and "Nothing was changed" in off[0][1]
    assert level(a.check_ethernet(CM5, "okay", [])) == ["warn"]
    assert level(a.check_ethernet(CM5, None, [])) == ["info"]
    assert a.check_ethernet("Raspberry Pi Compute Module 4 Rev 1.1", "disabled", []) == []


@pytest.mark.parametrize("status, expected", [(b"okay\0", "ok"), (None, "ok"), (b"disabled\0", "warn")])
def test_ethernet_reads_the_device_tree(tmp_path, status, expected):
    tree = tmp_path / "proc/device-tree"
    port = tree / "axi/pcie/rp1/ethernet@100000"
    port.mkdir(parents=True)
    (tree / "aliases").mkdir()
    (tree / "aliases/ethernet0").write_bytes(b"/axi/pcie/rp1/ethernet@100000\0")
    (tree / "model").write_bytes(CM5.encode() + b"\0")
    if status:
        (port / "status").write_bytes(status)
    net = tmp_path / "sys/class/net"
    (net / "wlan0/device").mkdir(parents=True)
    if expected == "ok":
        (tmp_path / "drivers/macb").mkdir(parents=True)
        (net / "eth0/device").mkdir(parents=True)
        os.symlink(tmp_path / "drivers/macb", net / "eth0/device/driver")
    assert level(a._doctor_ethernet(str(tmp_path))) == [expected]


def test_usb3_capability_is_read_from_the_descriptor():
    assert a.usb3_capable(USB3) and not a.usb3_capable(USB2)
    for broken in (b"", b"\x05\x0f", bytes(40), USB3[:8], b"\x05\x0f\x05\x00\x01\x00\x00\x00"):
        assert a.usb3_capable(broken) is False


def test_a_usb3_device_on_a_slow_bus_is_a_thing_to_check(tmp_path):
    for port, speed, bos, kind in (("1-1", "480", USB3, "00"), ("2-1", "5000", USB3, "00"), ("1-2", "480", USB2, "00"),
                                   ("1-3", "480", USB3, "09"), ("1-4", "480", None, "00")):
        d = tmp_path / port
        d.mkdir()
        (d / "speed").write_text(speed + "\n")
        (d / "bDeviceClass").write_text(kind + "\n")
        (d / "product").write_text("Drive " + port + "\n")
        if bos:
            (d / "bos_descriptors").write_bytes(bos)
    card = tmp_path / "1-5"                                 # the AIO's own card is on a USB 2 rail, so it is never a fault
    card.mkdir()
    for name, text in (("speed", "480"), ("bDeviceClass", "ef"), ("product", "Wireless_Device"), ("idVendor", "0e8d"),
                       ("idProduct", "7961")):
        (card / name).write_text(text + "\n")
    (card / "bos_descriptors").write_bytes(USB3)
    found = a._doctor_usb_speeds(str(tmp_path))
    assert level(found) == ["warn", "ok"]                   # hubs and USB 2 devices have nothing to say
    assert "side USB-A and USB-C sockets" in found[0][1] and "adapter" in found[0][1]
    assert "Drive 1-1" in found[0][1] and "Check" in found[0][1] and "fault" not in found[0][1]


def dump(signal):
    return f"Station 02:00:00:00:00:01 (on wlan1)\n\tinactive time:\t10 ms\n\tsignal:  \t{signal} dBm\n\tsignal avg:\t-50 [-50, -90] dBm\n"


def test_antennas():
    assert level(a.check_antennas("wlan1", dump("-50 [-51, -55]"))) == ["ok"]
    assert level(a.check_antennas("wlan1", dump("-50 [-51, -60]"))) == ["info"]
    bad = a.check_antennas("wlan1", dump("-50 [-51, -75]"))
    assert level(bad) == ["warn"] and "antenna 2" in bad[0][1] and "24 dB" in bad[0][1]
    one = a.check_antennas("wlan0", dump("-68"))
    assert level(one) == ["info"] and "one signal" in one[0][1]
    assert "not connected" in a.check_antennas("wlan0", "")[0][1]
