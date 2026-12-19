"""Short console probes must not block later work or trigger changes on failure."""
import subprocess
import sys
from unittest.mock import patch

import pytest

from ops_agent import bootstrap, power


def test_status_timeout_leaves_state_unknown():
    with patch.object(power.subprocess, 'run', side_effect=subprocess.TimeoutExpired('aiov2_ctl', 15)) as run:
        assert power.read_rail('GPS') is None
    run.assert_called_once_with(['aiov2_ctl', '--status'], check=True, timeout=power.RAIL_TIMEOUT,
                                stdout=subprocess.PIPE, text=True)


def test_status_still_reports_known_states():
    result = subprocess.CompletedProcess([], 0, stdout='GPS ON\nUSB OFF\n')
    with patch.object(power.subprocess, 'run', return_value=result):
        assert power.get_aio_status() == {'GPS': True, 'USB': False}


@pytest.mark.parametrize('outcome', [
    subprocess.TimeoutExpired('whoami', 5),
    subprocess.CalledProcessError(1, 'whoami'),
    subprocess.CompletedProcess([], 0, stdout='\n'),
])
def test_failed_identity_check_never_reaches_sudo_or_install(monkeypatch, outcome, capsys):
    monkeypatch.setitem(sys.modules, 'textual.app', None)
    monkeypatch.setattr('builtins.input', lambda: 'y')
    with patch.object(bootstrap.subprocess, 'run', side_effect=[outcome]) as run, pytest.raises(SystemExit) as exc:
        bootstrap._ensure_textual_imports()
    assert exc.value.code == 1
    run.assert_called_once_with(['whoami'], check=True, timeout=5, stdout=subprocess.PIPE, text=True)
    assert 'Manual fix' in capsys.readouterr().out


@pytest.mark.parametrize("off,on,expected", [
    (False, None, "Could not confirm LoRa off"),
    (True, False, "Could not confirm LoRa on"),
    (True, True, "Power cycle complete"),
])
def test_lora_timeout_checks_each_requested_transition(monkeypatch, capsys, off, on, expected):
    monkeypatch.setattr(bootstrap, "MESHTASTIC_AVAILABLE", True)
    monkeypatch.setattr(bootstrap, "MESHTASTIC_HOST", None)
    monkeypatch.setattr("builtins.input", lambda: "")
    with patch.object(bootstrap.subprocess, "run", side_effect=subprocess.TimeoutExpired("probe", 3)) as run, \
            patch.object(bootstrap, "get_key", side_effect=["y", "n"]), \
            patch.object(bootstrap.time, "sleep"), \
            patch.object(bootstrap, "disable_feature", return_value=off) as disable, \
            patch.object(bootstrap, "enable_feature", return_value=on) as enable:
        bootstrap.check_lora_dependencies({"LORA": True})
    assert run.call_args.args[0][0] == sys.executable
    assert run.call_args.kwargs["timeout"] == 3 and run.call_args.kwargs["check"]
    disable.assert_called_once_with("LORA")
    assert enable.call_count == int(off)
    out = capsys.readouterr().out
    assert expected in out
    assert ("Power cycle complete" in out) == bool(on)
    assert ("Configure region now" in out) == bool(on)


def test_probe_launch_error_does_not_offer_rail_changes(monkeypatch, capsys):
    monkeypatch.setattr(bootstrap, "MESHTASTIC_AVAILABLE", True)
    monkeypatch.setattr(bootstrap, "MESHTASTIC_HOST", None)
    with patch.object(bootstrap.subprocess, "run", side_effect=OSError), \
            patch.object(bootstrap, "get_key", side_effect=AssertionError):
        bootstrap.check_lora_dependencies({"LORA": True})
    assert "state is unknown" in capsys.readouterr().out
