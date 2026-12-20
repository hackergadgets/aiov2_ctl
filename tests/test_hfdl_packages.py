"""Only simulated package inventories and transactions. No install or receiver."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


@pytest.fixture
def packages(monkeypatch):
    state = SimpleNamespace(absent=set(), broken=set(), plugin=True)
    monkeypatch.setattr(ctl, "package_installed", lambda pkg: pkg not in state.absent)
    monkeypatch.setattr(ctl.shutil, "which", lambda path: None if path in state.broken else path)
    monkeypatch.setattr(ctl.Path, "is_file", lambda path: str(path) not in state.broken)
    monkeypatch.setattr(ctl.Path, "glob", lambda *_: [ctl.Path("module")] if state.plugin else [])
    monkeypatch.setattr(ctl, "_run_text", lambda *a, **kw: (0, "soapysdr0.8-module-rtlsdr (>= 0.3)", ""))
    state.preview = Mock(return_value={"errors": []})
    monkeypatch.setattr(ctl, "package_preview", state.preview)
    state.install = Mock(return_value=0)
    monkeypatch.setattr(ctl, "_apt_call", state.install)
    return state


def test_hfdl_preview_installs_only_missing_prerequisites(packages, capsys):
    assert "hfdl-build" not in ctl.feature_keys()
    assert ctl.features_command(["hfdl-build", "--preview"]) == 0
    assert json.loads(capsys.readouterr().out)["root"] == "sudo"
    packages.preview.assert_called_once_with([])
    packages.absent.update(("build-essential", "cmake", "pkg-config", "libglib2.0-dev", "libconfig++-dev",
                            "libliquid-dev", "libfftw3-dev", "libsoapysdr-dev", "soapysdr-module-rtlsdr", "zlib1g-dev"))
    assert ctl.features_command(["hfdl-build", "--preview"]) == 0
    argv, = packages.preview.call_args.args[0]
    assert set(argv[-10:]) == packages.absent
    assert "--no-remove" in argv and "--no-install-recommends" in argv and "--reinstall" not in argv
    packages.install.assert_not_called()


def test_broken_prerequisites_repair_owning_packages(packages):
    packages.broken.update(("/usr/bin/cmake", "/usr/bin/g++", "/usr/bin/pkg-config", "/usr/bin/pkgconf",
                            "/usr/include/libconfig.h++", "/usr/include/liquid/liquid.h"))
    packages.plugin = False
    assert ctl.features_command(["hfdl-build", "--preview"]) == 0
    argv, = packages.preview.call_args.args[0]
    assert "--reinstall" in argv
    assert set(argv[-7:]) == {"cmake", "g++", "pkgconf", "pkgconf-bin", "libconfig++-dev",
                              "libliquid-dev", "soapysdr0.8-module-rtlsdr"}
    packages.install.assert_not_called()


@pytest.mark.parametrize("case", ["changed", "broken", "ready", "nonroot", "resolution"])
def test_hfdl_approval_and_postcheck(packages, monkeypatch, case):
    command = ["apt-get", "install", "--no-remove", "cmake"]
    packages.preview.return_value = {"errors": [], "notes": [], "risk": False, "token": "a"*64,
                                     "transactions": [{"argv": command, "changes": {}}]}
    monkeypatch.setattr(ctl.os, "geteuid", lambda: int(case == "nonroot"))
    lock, release, check = Mock(return_value="held"), Mock(), Mock()
    monkeypatch.setattr(ctl, "acquire_privileged_lock", lock)
    monkeypatch.setattr(ctl, "release_lock", release)
    monkeypatch.setattr(ctl, "recheck_transaction", check)
    packages.broken.add("/usr/bin/cmake")
    if case == "ready":
        packages.install.side_effect = lambda argv: packages.broken.clear() or 0
    if case == "resolution":
        check.side_effect = ctl.InstallError("changed")
    assert ctl.features_command(["hfdl-build", "--yes"]) == 2
    lock.assert_not_called()
    token = ("b" if case == "changed" else "a") * 64
    assert ctl.features_command(["hfdl-build", "--approve-plan=" + token]) == int(case != "ready")
    if case == "nonroot":
        lock.assert_not_called()
    else:
        release.assert_called_once_with("held")
    if case in ("ready", "broken"):
        check.assert_called_once_with(command, {})
        packages.install.assert_called_once_with(command)
    else:
        packages.install.assert_not_called()


@pytest.mark.parametrize("ownership,repair", [
    ("soapysdr0.8-module-rtlsdr:arm64: /usr/lib/aarch64-linux-gnu/SoapySDR/modules0.8/librtlsdrSupport.so", True),
    ("soapysdr0.8-module-rtlsdr: /usr/lib/x86_64-linux-gnu/SoapySDR/modules0.8/librtlsdrSupport.so", True),
    ("other:arm64: /usr/lib/aarch64-linux-gnu/SoapySDR/modules0.8/librtlsdrSupport.so", False),
    ("", False),
])
def test_missing_wrapper_does_not_hide_damaged_installed_plugin(packages, monkeypatch, ownership, repair):
    wrapper = "soapysdr-module-rtlsdr"
    packages.absent.add(wrapper)
    packages.plugin = False
    lookup = Mock(return_value=(0 if ownership else 1, ownership, ""))
    monkeypatch.setattr(ctl, "_run_text", lookup)
    report = ctl._missing_hfdl_packages()
    assert report == [wrapper] + (["soapysdr0.8-module-rtlsdr"] if repair else [])
    ctl._hfdl_package_preview()
    argv, = packages.preview.call_args.args[0]
    assert ("--reinstall" in argv) == repair
    assert "--no-remove" in argv
    packages.install.assert_not_called()
