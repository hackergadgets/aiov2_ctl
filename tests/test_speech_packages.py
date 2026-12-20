import json
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


def test_speech_preview_only_requests_missing_tools(monkeypatch, capsys):
    monkeypatch.setattr(ctl.shutil, "which", lambda name: None if name == "/usr/bin/cmake" else name)
    monkeypatch.setattr(ctl, "_run_text", lambda *a, **kw: (0, "", ""))
    monkeypatch.setattr(ctl, "package_installed", lambda name: True)
    preview = Mock(return_value={"errors": []})
    monkeypatch.setattr(ctl, "package_preview", preview)
    assert ctl.features_command(["speech-build", "--preview"]) == 0
    assert json.loads(capsys.readouterr().out)["root"] == "sudo"
    argv, = preview.call_args.args[0]
    assert argv[-1] == "cmake" and "--no-remove" in argv and "--reinstall" in argv
    assert "build-essential" not in argv


@pytest.mark.parametrize("changed,missing,result", [(True, False, 1), (False, True, 1), (False, False, 0)])
def test_approved_speech_packages_use_lock_and_recheck(monkeypatch, changed, missing, result):
    command = ["apt-get", "install", "--no-remove", "cmake"]
    report = {"errors": [], "notes": [], "risk": False, "token": "a"*64,
              "transactions": [{"argv": command, "changes": {}}]}
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ctl, "acquire_privileged_lock", lambda: "held")
    monkeypatch.setattr(ctl, "_speech_package_preview", lambda: report)
    monkeypatch.setattr(ctl, "_missing_speech_packages", lambda: ["cmake"] if missing else [])
    release, check, apt = Mock(), Mock(), Mock(return_value=0)
    monkeypatch.setattr(ctl, "release_lock", release)
    monkeypatch.setattr(ctl, "recheck_transaction", check)
    monkeypatch.setattr(ctl, "_apt_call", apt)
    assert ctl.features_command(["speech-build", "--yes"]) == 2
    assert ctl.features_command(["speech-build", "--approve-plan=" + ("b" if changed else "a")*64]) == result
    release.assert_called_once_with("held")
    if changed:
        apt.assert_not_called()
    else:
        check.assert_called_once_with(command, {})
        apt.assert_called_once_with(command)
