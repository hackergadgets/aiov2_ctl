"""The CM5 fan curve (#546). Every config.txt here is a temporary file."""
import re

import pytest

import aiov2_ctl as a

BASE = b"# mine \x85\r\n[cm5]\r\ndtoverlay=vc4-kms-v3d-pi5,cma-384\r\n"


@pytest.fixture
def boot(tmp_path):
    path = tmp_path / "config.txt"
    path.write_bytes(BASE)
    return path


def board(tmp_path, status=b"okay\0"):
    if status is not None:
        node = tmp_path / "proc/device-tree/cooling_fan"
        node.mkdir(parents=True)
        (node / "status").write_bytes(status)
    return tmp_path


def test_cool_is_the_values_the_forum_shared():
    got = {k: int(v) for k, v in re.findall(r"(fan_temp\w+)=(\d+)", "\n".join(a.fan_lines("cool")))}
    assert got == {"fan_temp0": 45000, "fan_temp0_hyst": 1500, "fan_temp0_speed": 75,
                   "fan_temp1": 53000, "fan_temp1_hyst": 2500, "fan_temp1_speed": 127,
                   "fan_temp2": 58000, "fan_temp2_hyst": 3500, "fan_temp2_speed": 191,
                   "fan_temp3": 63000, "fan_temp3_hyst": 4500, "fan_temp3_speed": 255}
    assert a.fan_lines("normal") == []


def test_every_curve_climbs_and_is_nearly_flat_out_before_the_chip_slows_itself():
    for curve in (a.FAN_DEFAULTS, *filter(None, a.FAN_CURVES.values())):
        temps, _, speeds = zip(*curve, strict=True)
        assert list(temps) == sorted(set(temps)) and list(speeds) == sorted(set(speeds))
        assert max(temps) < 80 and 250 <= max(speeds) <= 255


def test_on_and_off_again_puts_the_file_back_byte_for_byte(boot):
    assert a.set_fan_curve("cool", boot)
    text = boot.read_bytes()
    assert text.startswith(BASE) and b"[all]\r\ndtoverlay=\r\ndtparam=fan_temp0=45000\r\n" in text
    backup, = boot.parent.glob("config.txt.aio-fan-backup-*")
    assert backup.read_bytes() == BASE
    assert a.fan_curve_name(text.decode("latin-1")) == "cool"
    assert a.set_fan_curve("cool", boot) and boot.read_bytes() == text
    assert a.set_fan_curve("normal", boot) and boot.read_bytes() == BASE


def test_it_lives_beside_the_rail_block_in_either_order():
    base = BASE.decode("latin-1")
    pins = {7: True}
    one = a.fan_config_text(a.firmware_gpio_text(base, pins), "cool")
    two = a.firmware_gpio_text(a.fan_config_text(base, "cool"), pins)
    for text in (one, two):
        assert a.FAN_BEGIN in text and a.FIRMWARE_GPIO_BEGIN in text and a.fan_curve_name(text) == "cool"
        assert "dtparam=fan" not in a.fan_config_text(text, "normal")
        assert a.firmware_gpio_text(text, pins).count("gpio=7=op,dh") == 1


def test_settings_added_below_keep_the_resets_they_rely_on():
    text = a.fan_config_text(BASE.decode("latin-1"), "cool") + "dtparam=i2c_arm=on\r\n"
    assert a.fan_config_text(text, "normal").endswith("[all]\r\ndtoverlay=\r\ndtparam=i2c_arm=on\r\n")


@pytest.mark.parametrize("extra", [b"dtparam=fan_temp0=40000\n", b"dtparam=audio=on,fan_temp1_speed=90\n"])
def test_a_fan_set_by_hand_is_left_alone(boot, tmp_path, capsys, extra):
    boot.write_bytes(BASE + extra)
    assert a.fan_curve_name((BASE + extra).decode("latin-1")) == "custom"
    assert not a.set_fan_curve("cool", boot)
    assert a.fan_command(["cool", "--yes"], board(tmp_path), boot) == 1
    assert boot.read_bytes() == BASE + extra and "by hand" in capsys.readouterr().err


@pytest.mark.parametrize("text", [a.FAN_BEGIN + "\n", a.FAN_END + "\n",
                                  a.FAN_BEGIN + "\n[all]\ndtoverlay=\ndtparam=audio=on\n" + a.FAN_END + "\n"])
def test_damaged_markers_are_refused(boot, text):
    boot.write_text(text)
    assert not a.set_fan_curve("normal", boot) and boot.read_text() == text


def test_the_command_only_writes_with_yes_and_root(boot, tmp_path, capsys, monkeypatch):
    root = board(tmp_path)
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    assert a.fan_command([], root, boot) == 0
    assert a.fan_command(["cool"], root, boot) == 0
    said = capsys.readouterr().out
    assert "Nothing has been changed" in said and "dtparam=fan_temp3=63000" in said and "100% speed" in said
    assert a.fan_command(["cool", "--yes"], root, boot) == 1
    assert boot.read_bytes() == BASE
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    assert a.fan_command(["cool", "--yes"], root, boot) == 0 and b"fan_temp0=45000" in boot.read_bytes()
    assert "Restart" in capsys.readouterr().out
    assert a.fan_command(["quiet"], root, boot) == 2


def test_it_says_when_there_is_no_fan_or_no_fan_control(boot, tmp_path, capsys):
    assert a.fan_command(["status"], tmp_path, boot) == 0 and "needs a CM5" in capsys.readouterr().out
    assert a.fan_command(["cool"], tmp_path, boot) == 1
    assert a.fan_command(["status"], board(tmp_path, b"disabled\0"), boot) == 0
    assert "none found" in capsys.readouterr().out
