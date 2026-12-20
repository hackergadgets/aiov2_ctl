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
    with patch.object(ctl, "apply_mesh_on_boot", return_value=True) as apply, pytest.raises(SystemExit) as result:
        invoke(*args)
    assert result.value.code == 0
    apply.assert_called_once_with(expected)


def test_measure_arguments(invoke):
    with patch.object(ctl, "measure_feature", return_value=0) as measure:
        with pytest.raises(SystemExit) as exc:
            invoke("--measure", "gps", "--interval", "0.5", "--seconds", "2")
        assert exc.value.code == 0
        measure.assert_called_once_with(feature="GPS", interval=0.5, seconds=2.0)


def test_direct_rail_alias(invoke):
    with patch.object(ctl.GpioController, "set_feature", return_value=0) as set_feature:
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
        assert ctl.GpioController._service_enabled("readsb") is None
        assert all(call.kwargs["timeout"] == 5 for call in run.call_args_list)


def test_gpio_probe_timeout():
    with patch.object(ctl.subprocess, "run",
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
    with patch.object(ctl, "checked_command") as call:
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


@pytest.mark.parametrize("option", ["--seconds", "--settle", "--interval"])
@pytest.mark.parametrize("value", ["-1", "nan", "inf", "1e999"])
def test_bad_measure_times_stop_before_initialisation(invoke, option, value):
    with patch.object(ctl, "apply_configured_resistance") as initialise, pytest.raises(SystemExit) as exc:
        invoke("--measure", "GPS", option, value)
    assert exc.value.code == 1
    initialise.assert_not_called()


@pytest.mark.parametrize("option", ["--seconds", "--interval"])
def test_zero_sampling_time_is_invalid(invoke, option):
    with patch.object(ctl, "measure_feature") as measure, pytest.raises(SystemExit) as exc:
        invoke("--measure", "GPS", option, "0")
    assert exc.value.code == 1
    measure.assert_not_called()


@pytest.mark.parametrize("backend", ["pinctrl", "gpiod"])
def test_measure_never_switches_an_unreadable_rail(invoke, backend):
    gpio = ctl.GpioController
    with patch.object(gpio, "gpio_backend", return_value=backend), \
            patch.object(gpio, "gpiod_major", return_value=2), \
            patch.object(ctl.subprocess, "run", side_effect=subprocess.TimeoutExpired(backend, 5)), \
            patch.object(gpio, "set_feature") as switch, patch.object(ctl, "sample_battery_power") as sample, \
            pytest.raises(SystemExit) as exc:
        invoke("--measure", "GPS")
    assert exc.value.code == 1
    switch.assert_not_called()
    sample.assert_not_called()


@pytest.mark.parametrize("original", [True, False])
def test_measure_restores_known_rail_after_interrupt(invoke, original):
    with patch.object(ctl.GpioController, "get_pin_state", return_value=(original, "pinctrl")), \
            patch.object(ctl, "read_throttled", return_value=0), \
            patch.object(ctl.GpioController, "set_feature", return_value=0) as switch, \
            patch.object(ctl.Telemetry, "ac_online", return_value=False), \
            patch.object(ctl, "sample_battery_power", side_effect=[{"power_mean": 2}, KeyboardInterrupt]), \
            pytest.raises(SystemExit) as exc:
        invoke("--measure", "GPS", "--settle", "0")
    assert exc.value.code == 130
    assert [c.args for c in switch.call_args_list] == [("GPS", not original), ("GPS", original)]


def test_mesh_disable_readback_timeout_is_not_success(invoke, capsys):
    with patch.object(ctl, "load_config", return_value={}), patch.object(ctl, "save_config"), \
            patch.object(ctl, "command_status", return_value=0), \
            patch.object(ctl.subprocess, "run", side_effect=subprocess.TimeoutExpired("systemctl", 5)):
        with pytest.raises(SystemExit) as exc:
            invoke("--mesh-off-boot")
        assert exc.value.code == 1
        assert "Could not verify" in capsys.readouterr().out
        invoke("--mesh-on-boot", "status")
        assert "autostart: unknown" in capsys.readouterr().out


@pytest.mark.parametrize("output, expected", [("disabled\n", False), ("", None), ("not-found", None)])
def test_service_readback_distinguishes_disabled_from_errors(output, expected):
    result = subprocess.CompletedProcess([], 1, stdout=output)
    with patch.object(ctl.subprocess, "run", return_value=result):
        assert ctl.GpioController._service_enabled("meshtasticd") is expected


def test_standalone_controller_matches_package_and_runs_alone(tmp_path):
    from aio_controller import cli
    from tools.build_controller import ROOT, render

    script = tmp_path / "aiov2_ctl"
    source = (ROOT / "aiov2_ctl.py").read_text(encoding="utf-8")
    assert source == render()
    script.write_text(source, encoding="utf-8")
    out = subprocess.run([sys.executable, "-I", str(script), "--help"], cwd=tmp_path,
                         capture_output=True, text=True, check=True, timeout=15)
    assert out.stdout == cli.HELP_TEXT + "\n"
    assert ctl.BASH_COMPLETION == cli.BASH_COMPLETION


def test_blocking_subprocess_calls_are_bounded():
    import ast
    from pathlib import Path

    tree = ast.parse(Path(ctl.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and \
                isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess" and \
                node.func.attr in ("run", "call", "check_call", "check_output"):
            assert node.func.attr == "run", node.lineno
            assert any(k.arg == "timeout" for k in node.keywords), node.lineno


def test_status_keeps_unknown_rails_distinct_from_off():
    with patch.object(ctl.GpioController, "get_pin_state", return_value=(False, "unknown")), \
            patch.object(ctl.Telemetry, "power_summary", return_value=None), \
            patch.object(ctl, "detect_companions", return_value=[]), \
            patch.object(ctl, "read_throttled", return_value=0):
        assert set(ctl.status_data()["rails"].values()) == {"unknown"}


def test_measure_reports_a_failed_restore(capsys):
    with patch.object(ctl.GpioController, "get_pin_state", return_value=(True, "pinctrl")), \
            patch.object(ctl, "read_throttled", return_value=0), \
            patch.object(ctl.GpioController, "set_feature", side_effect=[0, 124]), \
            patch.object(ctl.Telemetry, "ac_online", return_value=False), \
            patch.object(ctl, "sample_battery_power", return_value={"power_mean": 2}):
        assert ctl.measure_feature("GPS", settle=0) == 1
    assert "Could not restore GPS" in capsys.readouterr().err


def test_command_timeout_is_a_failed_exit():
    with patch.object(ctl, "command_status", side_effect=subprocess.TimeoutExpired("systemctl", 2)) as run:
        assert ctl.call_command(["systemctl", "daemon-reload"], timeout=2) == 124
        run.assert_called_once_with(["systemctl", "daemon-reload"], timeout=2)


@pytest.mark.parametrize("flag", ["--phone-charge", "--meshcore", "--webaccess", "--mqtt"])
def test_link_dispatch_preserves_delegated_arguments(invoke, flag):
    with patch.object(ctl, "_ops_agent_cli", return_value=0) as agent, pytest.raises(SystemExit) as result:
        invoke(flag, "status", "--json")
    assert result.value.code == 0
    agent.assert_called_once_with("cli_link", [flag, "status", "--json"])


@pytest.mark.parametrize("args", [
    ["--mesh-on-b"], ["--version", "extra"], ["--"], ["-hh"], ["--doctor=yes"],
    ["--mesh-on-boot=on"], ["--unknown"], ["--", "--install"],
])
def test_selector_rejects_unknown_forms_before_initialisation(args):
    with patch.object(ctl, "apply_configured_resistance") as initialise, pytest.raises(SystemExit) as result:
        ctl.main(args)
    assert result.value.code == 1
    initialise.assert_not_called()


def test_controller_keeps_delegated_terminator_and_order(invoke):
    with patch.object(ctl, "report_command", return_value=0) as report, pytest.raises(SystemExit) as result:
        invoke("--report", "--json", "--", "--help")
    assert result.value.code == 0
    report.assert_called_once_with(["--json", "--", "--help"])
