"""Test the controller's own argument grammar without touching the board."""
import subprocess
import sys
from unittest.mock import patch

import pytest

import aiov2_ctl as ctl


@pytest.fixture
def invoke(monkeypatch):
    monkeypatch.setattr(ctl, "apply_configured_resistance", lambda: None)
    monkeypatch.setattr(ctl, "unfinished_notice_for", lambda *args: None)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["aiov2_ctl", *args])
        return ctl.main()

    return run


@pytest.mark.parametrize("args", [
    ("--mesh-on-boot", "maybe"),
    ("--mesh-on-boot", "on", "off"),
    ("--mesh-off-boot", "on"),
    ("--boot-rail", "GPS", "maybe"),
    ("--boot-rail", "unknown", "on"),
    ("--wifi-monitor", "on", "extra"),
    ("--measure", "GPS", "--seconds", "bad"),
    ("--measure", "GPS", "--interval"),
    ("USB", "on", "extra"),
    ("--doctor", "--install"),
    ("--boot-device", "typo"),
])
def test_invalid_commands_do_not_dispatch(invoke, args):
    with patch.object(ctl, "apply_configured_resistance") as initialise:
        with pytest.raises(SystemExit) as exc:
            invoke(*args)
        assert exc.value.code == 1
        initialise.assert_not_called()


@pytest.mark.parametrize("args, expected", [
    (("--mesh-on-boot",), True),
    (("--mesh-on-boot", "ON"), True),
    (("--mesh-on-boot", "OFF"), False),
    (("--mesh-off-boot",), False),
])
def test_mesh_aliases(invoke, args, expected):
    with patch.object(ctl, "apply_mesh_on_boot") as apply:
        invoke(*args)
        apply.assert_called_once_with(expected)


def test_measure_arguments(invoke):
    with patch.object(ctl, "measure_feature", return_value=0) as measure:
        with pytest.raises(SystemExit) as exc:
            invoke("--measure", "gps", "--interval", "0.5", "--seconds", "2")
        assert exc.value.code == 0
        measure.assert_called_once_with(feature="GPS", interval=0.5, seconds=2.0)


def test_direct_rail_alias(invoke):
    with patch.object(ctl.GpioController, "set_feature") as set_feature:
        invoke("gps", "OFF")
        set_feature.assert_called_once_with("GPS", False)


def test_usb_on_still_uses_guard(invoke):
    with patch.object(ctl, "usb_rail_on_guarded", return_value=0) as guard:
        with pytest.raises(SystemExit) as exc:
            invoke("usb", "ON")
        assert exc.value.code == 0
        guard.assert_called_once_with()


def test_service_probe_timeout():
    with patch.object(ctl.subprocess, "run",
                      side_effect=subprocess.TimeoutExpired("systemctl", 5)) as run:
        assert not ctl.GpioController._service_active("readsb")
        assert not ctl.GpioController._service_enabled("readsb")
        assert all(call.kwargs["timeout"] == 5 for call in run.call_args_list)


def test_gpio_probe_timeout():
    with patch.object(ctl.subprocess, "check_output",
                      side_effect=subprocess.TimeoutExpired("pinctrl", 5)) as run:
        assert ctl.GpioController.run(["pinctrl", "get", "1"]) is None
        assert run.call_args.kwargs["timeout"] == 5


def test_tray_assets_copy_without_shell(tmp_path, monkeypatch):
    source = tmp_path / "checkout" / "img"
    source.mkdir(parents=True)
    (source / "icon.png").write_bytes(b"new icon")
    dest = tmp_path / "assets"
    monkeypatch.setattr(ctl, "ASSET_BASE", str(dest))
    context = {"source": (None, str(source), {})}
    with patch.object(ctl.subprocess, "check_call") as call:
        assert ctl._act_tray_assets({}, context) == ("done", "")
        assert (dest / "img" / "icon.png").read_bytes() == b"new icon"
        assert ctl._act_tray_assets({}, context) == ("already", "")
        call.assert_not_called()


def test_update_yes_alias(invoke):
    with patch.object(ctl, "update_self", return_value=0) as update:
        with pytest.raises(SystemExit) as exc:
            invoke("--update", "--yes")
        assert exc.value.code == 0
        update.assert_called_once_with(confirmed=True)
