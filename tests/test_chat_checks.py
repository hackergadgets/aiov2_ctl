"""Mock both commands, including when executing the helper's script entry point."""
import json
import runpy
import subprocess
import sys
from unittest.mock import Mock

import pytest

from ops_gui import chat_checks as checks


@pytest.fixture
def run(monkeypatch):
    fake = Mock(side_effect=AssertionError("No live command"))
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


@pytest.mark.parametrize("key, command, raw, expected", [
    ("kernel", ("/usr/bin/uname", "-srm"), b"Linux 6.6.51+rpt-rpi-v8 aarch64\n",
     "Linux 6.6.51+rpt-rpi-v8 aarch64"),
    ("connectivity", ("/usr/bin/nmcli", "-t", "-f", "STATE,CONNECTIVITY", "general", "status"),
     b"connected (local only):limited\n", "Network connected (local only), cached connectivity limited"),
])
def test_script_runs_only_the_selected_check(run, monkeypatch, capsys, key, command, raw, expected):
    run.side_effect = None
    run.return_value = subprocess.CompletedProcess(command, 0, raw)
    monkeypatch.setenv("PRIVATE_SENTINEL", "private")
    monkeypatch.setattr(sys, "argv", [checks.__file__, key])
    with pytest.raises(SystemExit) as exit_status:
        runpy.run_path(checks.__file__, run_name="__main__")
    assert exit_status.value.code == 0
    run.assert_called_once_with(command, check=True, timeout=3,
                                env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    output = capsys.readouterr()
    assert output.out == json.dumps(expected) + "\n"
    assert not output.err


@pytest.mark.parametrize("args", [[], ["kernel", "-a"], ["kernel\n"], ["connectivity check"], ["other"]])
def test_extra_or_unknown_arguments_never_run(run, args, capsys):
    assert checks.main(args) == 2
    run.assert_not_called()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("key, raw", [
    ("connectivity", b"connected:full:private"),
    ("connectivity", b"connected:full\nother:private\n"),
    ("connectivity", b"connected:\x1bfull"),
    ("connectivity", b"private:unknown"),
    ("kernel", b"Linux 6.6 private x86_64"),
    ("kernel", b"Linux 6.6 x86_64\n\n"),
    ("kernel", b"Linux 6.6 \xff"),
    ("kernel", b"x" * 4096),
    ("kernel", b""),
])
def test_unknown_or_private_output_is_never_printed(run, key, raw, capsys):
    with pytest.raises(ValueError):
        checks.parse_result(key, raw)
    run.side_effect = None
    run.return_value = subprocess.CompletedProcess([], 0, raw)
    assert checks.main([key]) == 1
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("error", [FileNotFoundError("private"), subprocess.TimeoutExpired("private", 3),
                                   subprocess.CalledProcessError(1, "private")])
def test_failures_never_echo_diagnostics_or_retry(run, error, capsys):
    run.side_effect = error
    assert checks.main(["connectivity"]) == 1
    run.assert_called_once()
    assert capsys.readouterr() == ("", "")
