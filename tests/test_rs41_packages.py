"""RS41 prerequisite review with a synthetic inventory and no receiver."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


@pytest.fixture
def inventory(monkeypatch):
    inv = SimpleNamespace(missing=set(), broken=set(), preview=Mock(return_value={"errors": []}),
                          install=Mock(return_value=0))
    monkeypatch.setattr(ctl, "package_installed", lambda pkg: pkg not in inv.missing)
    monkeypatch.setattr(ctl.shutil, "which", lambda path: None if path in inv.broken else path)
    monkeypatch.setattr(ctl, "_run_text", lambda *a, **kw: (1, "", ""))
    monkeypatch.setattr(ctl, "package_preview", inv.preview)
    monkeypatch.setattr(ctl, "_apt_call", inv.install)
    return inv


def test_rs41_review_only_lists_missing_packages(inventory, capsys):
    assert "rs41-build" not in ctl.feature_keys()
    assert ctl.features_command(["rs41-build", "--preview"]) == 0
    inventory.preview.assert_called_once_with([])
    assert json.loads(capsys.readouterr().out)["root"] == "pkexec"
    inventory.missing.update(("build-essential", "make", "gcc", "rtl-sdr", "sox", "libsox-fmt-base"))
    assert ctl.features_command(["rs41-build", "--preview"]) == 0
    argv, = inventory.preview.call_args.args[0]
    assert set(argv[-6:]) == inventory.missing
    assert "--no-remove" in argv and "--no-install-recommends" in argv and "--reinstall" not in argv
    inventory.install.assert_not_called()


@pytest.mark.parametrize("tool,owner", [("make", "make"), ("gcc", "gcc"), ("rtl_fm", "rtl-sdr"), ("sox", "sox")])
def test_rs41_repair_targets_the_owner(inventory, tool, owner):
    inventory.broken.add("/usr/bin/" + tool)
    assert ctl.features_command(["rs41-build", "--preview"]) == 0
    argv, = inventory.preview.call_args.args[0]
    assert argv[-1] == owner and "--reinstall" in argv
    assert not set(ctl.RS41_BUILD_PACKAGES).intersection(argv[:-1])
    inventory.install.assert_not_called()


@pytest.mark.parametrize("case", ["changed", "still missing", "repaired"])
def test_rs41_requires_current_review_and_checks_repair(inventory, monkeypatch, case):
    inventory.broken.add("/usr/bin/rtl_fm")
    command = ["apt-get", "install", "--no-remove", "--reinstall", "rtl-sdr"]
    inventory.preview.return_value = {"errors": [], "notes": [], "risk": False, "token": "a"*64,
                                      "transactions": [{"argv": command, "changes": {}}]}
    lock, release, check = Mock(return_value="held"), Mock(), Mock()
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ctl, "acquire_privileged_lock", lock)
    monkeypatch.setattr(ctl, "release_lock", release)
    monkeypatch.setattr(ctl, "recheck_transaction", check)
    assert ctl.features_command(["rs41-build", "--yes"]) == 2
    lock.assert_not_called()
    if case == "repaired":
        inventory.install.side_effect = lambda argv: inventory.broken.clear() or 0
    token = ("b" if case == "changed" else "a") * 64
    assert ctl.features_command(["rs41-build", "--approve-plan=" + token]) == int(case != "repaired")
    release.assert_called_once_with("held")
    if case == "changed":
        inventory.install.assert_not_called()
    else:
        check.assert_called_once_with(command, {})
        inventory.install.assert_called_once_with(command)
