"""Optional receivers remain independent even though they share the SDR."""
from unittest.mock import patch

import pytest

import aiov2_ctl as ctl


@pytest.mark.parametrize("key,package,tool", [("dab", "welle.io", "welle-cli"), ("sensors433", "rtl-433", "rtl_433")])
def test_receiver_modules(key, package, tool):
    assert key not in ctl.default_features()
    assert ctl.select_features(["--only", key]) == ["core", "sdr", key]
    step, = ctl._apt_step(key, {})
    assert step["packages"] == (package,)
    args = ctl.apt_install_argv(step["packages"])
    assert "--no-remove" in args and "--no-install-recommends" in args
    state = {"present": {"exe"}, "installed": {package, "rtl-sdr"}}
    assert ctl.feature_missing(key, state) == [f"the {tool} executable"]
    with patch.object(ctl, "package_installed", return_value=True), patch.object(ctl.shutil, "which", return_value=None):
        outcome, detail = ctl._act_apt(step, {})
        assert outcome == "failed" and tool in detail
    state["present"].add(f"{key}-{tool}")
    assert ctl.feature_runtime_ready(key, state)
    assert key not in ctl.recorded_features(None, state)
    assert ctl.uninstall_selection([key]) == [key]
