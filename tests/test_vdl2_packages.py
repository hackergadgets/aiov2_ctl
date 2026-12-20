"""Local VDL2 package review with fake headers and a mocked package manager."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


@pytest.fixture
def inventory(monkeypatch):
    inv = SimpleNamespace(absent=set(), broken=set(), preview=Mock(return_value={"errors": []}), apt=Mock(return_value=0))
    monkeypatch.setattr(ctl, "package_installed", lambda pkg: pkg not in inv.absent)
    monkeypatch.setattr(ctl.shutil, "which", lambda path: None if path in inv.broken else path)
    monkeypatch.setattr(ctl.Path, "is_file", lambda path: str(path) not in inv.broken)
    monkeypatch.setattr(ctl.Path, "glob", Mock(side_effect=AssertionError("No SoapySDR check for VDL2")))
    monkeypatch.setattr(ctl, "_run_text", lambda *a, **kw: (0, "", ""))
    monkeypatch.setattr(ctl, "package_preview", inv.preview)
    monkeypatch.setattr(ctl, "_apt_call", inv.apt)
    return inv


def test_vdl2_package_set_and_empty_preview(inventory):
    assert "vdl2-build" not in ctl.feature_keys()
    assert ctl.features_command(["vdl2-build", "--preview"]) == 0
    inventory.preview.assert_called_once_with([])
    inventory.absent.update(ctl.VDL2_BUILD_PACKAGES)
    assert ctl.features_command(["vdl2-build", "--preview"]) == 0
    argv, = inventory.preview.call_args.args[0]
    assert set(inventory.absent) == {"build-essential", "cmake", "pkg-config", "libglib2.0-dev",
                                     "librtlsdr-dev", "zlib1g-dev"}
    assert set(argv[-6:]) == inventory.absent
    assert "--no-remove" in argv and "--no-install-recommends" in argv and "--reinstall" not in argv
    inventory.apt.assert_not_called()


def test_vdl2_repairs_only_missing_headers_and_tools(inventory):
    inventory.broken.update(("/usr/include/rtl-sdr.h", "/usr/include/glib-2.0/glib.h", "/usr/bin/gcc"))
    assert ctl.features_command(["vdl2-build", "--preview"]) == 0
    argv, = inventory.preview.call_args.args[0]
    assert set(argv[-3:]) == {"librtlsdr-dev", "libglib2.0-dev", "gcc"}
    assert "--reinstall" in argv
    inventory.apt.assert_not_called()


@pytest.mark.parametrize("case", ["changed", "still missing", "repaired"])
def test_vdl2_approval_and_recheck(inventory, monkeypatch, case):
    inventory.broken.add("/usr/include/rtl-sdr.h")
    command = ["apt-get", "install", "--no-remove", "--reinstall", "librtlsdr-dev"]
    inventory.preview.return_value = {"errors": [], "notes": [], "risk": False, "token": "a"*64,
                                      "transactions": [{"argv": command, "changes": {}}]}
    lock, release, check = Mock(return_value="held"), Mock(), Mock()
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ctl, "acquire_privileged_lock", lock)
    monkeypatch.setattr(ctl, "release_lock", release)
    monkeypatch.setattr(ctl, "recheck_transaction", check)
    assert ctl.features_command(["vdl2-build", "--yes"]) == 2
    lock.assert_not_called()
    if case == "repaired":
        inventory.apt.side_effect = lambda argv: inventory.broken.clear() or 0
    token = ("b" if case == "changed" else "a") * 64
    assert ctl.features_command(["vdl2-build", "--approve-plan=" + token]) == int(case != "repaired")
    release.assert_called_once_with("held")
    if case == "changed":
        inventory.apt.assert_not_called()
    else:
        check.assert_called_once_with(command, {})
        inventory.apt.assert_called_once_with(command)
