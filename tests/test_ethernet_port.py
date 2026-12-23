"""Switching the CM5's Ethernet back on (#542). Every config.txt and overlay here is a temporary file."""
import os
from types import SimpleNamespace as NS

import pytest

import aiov2_ctl as a

CM5 = "Raspberry Pi Compute Module 5 Lite Rev 1.0"
BASE = b"# mine \x85\r\n[pi5]\r\ndtoverlay=clockworkpi-uconsole-cm5\r\n"
DTBO = b"\xd0\x0d\xfe\xedmade"


@pytest.fixture
def boot(tmp_path, monkeypatch):
    """A boot folder, with a device tree compiler that only records what it was asked to do."""
    folder = tmp_path / "boot"
    (folder / "overlays").mkdir(parents=True)
    path = folder / "config.txt"
    path.write_bytes(BASE)
    ran = []

    def run(args, **how):
        ran.append((args, how["input"]))
        return NS(returncode=0, stdout=DTBO)

    import subprocess
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    return NS(path=path, overlay=folder / "overlays/aiov2-ethernet.dtbo", ran=ran, folder=folder)


def board(tmp_path, status=b"disabled\0", model=CM5, wired=False):
    root = tmp_path / "root"
    tree, net = root / "proc/device-tree", root / "sys/class/net"
    port = tree / "axi/ethernet@100000"
    port.mkdir(parents=True)
    (tree / "aliases").mkdir()
    (tree / "aliases/ethernet0").write_bytes(b"/axi/ethernet@100000\0")
    (tree / "model").write_bytes(model.encode() + b"\0")
    (port / "status").write_bytes(status)
    (net / "wlan0").mkdir(parents=True)
    if wired:
        (root / "drivers/macb").mkdir(parents=True)
        (net / "eth0/device").mkdir(parents=True)
        os.symlink(root / "drivers/macb", net / "eth0/device/driver")
    return root


def test_it_shows_the_change_and_makes_it_only_with_yes_and_root(boot, tmp_path, capsys, monkeypatch):
    root = board(tmp_path)
    assert a.ethernet_port_command([], root, boot.path) == 0
    assert a.ethernet_port_command(["on"], root, boot.path) == 0
    said = capsys.readouterr().out
    assert "Nothing has been changed" in said and 'target-path = "ethernet0"' in said and "dtoverlay=aiov2-ethernet" in said
    assert "clockworkpi-kernel" in said and str(boot.overlay) in said
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    assert a.ethernet_port_command(["on", "--yes"], root, boot.path) == 1
    assert boot.path.read_bytes() == BASE and not boot.overlay.exists() and boot.ran == []
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    assert a.ethernet_port_command(["on", "--yes"], root, boot.path) == 0
    text = boot.path.read_bytes()
    assert text.startswith(BASE) and text.index(b"[pi5]\r\ndtoverlay=aiov2-ethernet\r\n") > text.index(b"uconsole-cm5")
    assert text.endswith(b"[all]\r\n# END aiov2_ctl ethernet\r\n")
    assert boot.overlay.read_bytes() == DTBO and boot.ran[0][1] == a.ETHERNET_DTS.encode()
    assert [p.read_bytes() for p in boot.folder.glob("config.txt.aio-ethernet-backup-*")] == [BASE]
    assert "off --yes" in capsys.readouterr().out
    assert a.ethernet_port_command(["on"], root, boot.path) == 0 and "Already in" in capsys.readouterr().out


def test_off_puts_everything_back(boot, tmp_path):
    root = board(tmp_path)
    assert a.ethernet_port_command(["on", "--yes"], root, boot.path) == 0
    assert a.ethernet_port_command(["off"], board(tmp_path / "b", b"okay\0", wired=True), boot.path) == 0
    assert boot.overlay.exists()
    assert a.ethernet_port_command(["off", "--yes"], root, boot.path) == 0
    assert boot.path.read_bytes() == BASE and not boot.overlay.exists()
    assert a.ethernet_port_command(["off", "--yes"], root, boot.path) == 0


@pytest.mark.parametrize("how", [
    {"status": b"okay\0", "wired": True}, {"wired": True}, {"status": b"okay\0"},
    {"model": "Raspberry Pi Compute Module 4 Rev 1.1"}])
def test_it_refuses_when_the_port_is_there_or_is_not_what_is_wrong(boot, tmp_path, how):
    assert a.ethernet_port_command(["on", "--yes"], board(tmp_path, **how), boot.path) == 1
    assert boot.path.read_bytes() == BASE and not boot.overlay.exists() and boot.ran == []


@pytest.mark.parametrize("text", [BASE + b"dtoverlay=enable-ethernet\n", b"[pi5]\ndtoverlay=vc4-kms-v3d\n",
                                  b"#dtoverlay=clockworkpi-uconsole-cm5\n", BASE + b"os_prefix=other/\n",
                                  BASE + b"# BEGIN aiov2_ctl ethernet\n"])
def test_a_config_it_does_not_understand_is_left_alone(boot, tmp_path, capsys, text):
    boot.path.write_bytes(text)
    assert a.ethernet_port_command(["on", "--yes"], board(tmp_path), boot.path) == 1
    assert boot.path.read_bytes() == text and not boot.overlay.exists()
    assert "Nothing was changed" in capsys.readouterr().err


def test_no_compiler_or_a_bad_overlay_changes_nothing(boot, tmp_path, capsys, monkeypatch):
    import subprocess

    def missing(*_, **__):
        raise FileNotFoundError("dtc")

    for run in (missing, lambda *_, **__: NS(returncode=0, stdout=b"junk"), lambda *_, **__: NS(returncode=1, stdout=DTBO)):
        monkeypatch.setattr(subprocess, "run", run)
        assert a.ethernet_port_command(["on", "--yes"], board(tmp_path / str(id(run))), boot.path) == 1
        assert boot.path.read_bytes() == BASE and not boot.overlay.exists()
    assert "apt install device-tree-compiler" in capsys.readouterr().err


def test_a_failed_config_write_takes_the_overlay_away_again(boot, tmp_path, monkeypatch):
    monkeypatch.setattr(a, "_rewrite_firmware_config", lambda *_: False)
    assert a.ethernet_port_command(["on", "--yes"], board(tmp_path), boot.path) == 1
    assert not boot.overlay.exists()


def test_it_lives_beside_the_fan_block_and_usage_is_checked(boot):
    base = BASE.decode("latin-1")
    one = a.fan_config_text(a.ethernet_config_text(base, True), "cool")
    assert a.fan_curve_name(one) == "cool" and "dtoverlay=aiov2-ethernet" in one
    assert "ethernet" not in a.ethernet_config_text(one, False) and "fan_temp0=45000" in a.ethernet_config_text(one, False)
    assert a.ethernet_port_command(["maybe"]) == 2
