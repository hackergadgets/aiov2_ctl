"""Exercise service exit handling without invoking systemd or touching GPIO."""
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import aiov2_ctl as ctl


def test_service_queries_and_actions_keep_exit_codes(monkeypatch):
    run = Mock(side_effect=[
        SimpleNamespace(returncode=3),
        SimpleNamespace(returncode=1, stdout="disabled\n"),
        SimpleNamespace(returncode=1),
        SimpleNamespace(returncode=5),
    ])
    monkeypatch.setattr(ctl, "subprocess", SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL,
                                                        TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(ctl, "os", SimpleNamespace(geteuid=lambda: 0))
    assert ctl.GpioController._service_active("fixture") is False
    assert ctl.GpioController._service_enabled("fixture") is False
    assert ctl.GpioController._run_service("start", "fixture") == 5
    assert [c.args[0][1] for c in run.call_args_list] == ["is-active", "is-enabled", "reset-failed", "start"]
    assert [c.kwargs["timeout"] for c in run.call_args_list] == [5, 5, 5, 30]
    assert all(c.kwargs["check"] is False for c in run.call_args_list)


def test_with_no_gpio_tool_it_says_so_and_runs_nothing(capsys):
    from unittest import mock
    from aio_controller import gpio
    with mock.patch.object(gpio, "check_active_board"), mock.patch.object(gpio, "_read_board_config"), \
            mock.patch.object(gpio.GpioController, "gpio_backend", return_value=None), \
            mock.patch.object(gpio, "call_command") as call:
        assert gpio.GpioController.set_gpio(27, True) == 1
    call.assert_not_called()
    assert "Neither pinctrl nor gpioset" in capsys.readouterr().err
