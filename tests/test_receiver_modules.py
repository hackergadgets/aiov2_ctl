"""Optional receivers remain independent even though they share the SDR."""
from unittest.mock import patch

import pytest

import aiov2_ctl as ctl


@pytest.mark.parametrize("key,package,tool", [("aprs", "direwolf", "direwolf"),
                                             ("dab", "welle.io", "welle-cli"), ("sensors433", "rtl-433", "rtl_433")])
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


@pytest.mark.parametrize("key", ["wxsat", "dab", "sensors433", "aprs"])
def test_missing_binary_repair_matches_preview_and_rechecks_tools(key):
    pkg, = ctl.feature_row(key)["apt"]
    policy = {pkg: {"installed": "1", "candidate": "1"}}
    state = {"installed": {pkg}, "present": {"wxsat-nice", "wxsat-timeout"} if key == "wxsat" else set()}
    step, = ctl._apt_step(key, state)
    with patch.object(ctl, "package_preview", return_value={"notes": []}) as preview, \
            patch.object(ctl, "_missing_decoder_tools", return_value=["lost"]):
        ctl.plan_package_preview([step], state)
        args, = preview.call_args.args[0]
        assert "--reinstall" in args and "--no-remove" in args and args[-1] == pkg
        ctl.update_package_preview(ctl.feature_update_plan(key, policy))
        assert preview.call_args.args[0] == [args]
    with patch.object(ctl, "package_installed", return_value=True), \
            patch.object(ctl, "_missing_decoder_tools", side_effect=[["lost"], ["lost"], []]), \
            patch.object(ctl, "install_call", return_value=0) as call, patch.object(ctl, "recheck_transaction") as check:
        assert ctl._act_apt(step, {"approved_transactions": []})[0] == "failed"
        call.assert_not_called()
        ctx = {"approved_transactions": [{"argv": args, "changes": {}}]}
        assert ctl._act_apt(step, ctx)[0] == "done"
        check.assert_called_once_with(args, {})
        assert call.call_args.args[0] == args
        assert not ctx.get("added")


@pytest.mark.parametrize("key,pkg,tool", [("sdr", "rtl-sdr", "rtl_fm"), ("adsb", "readsb", "readsb")])
def test_radio_install_and_update_restore_missing_tools(key, pkg, tool):
    state = {"installed": {pkg}, "present": set(), "missing_radio_tools": {key: [tool]}}
    assert not ctl.feature_runtime_ready(key, state)
    assert f"the {tool} executable" in ctl.feature_missing(key, state)
    step, = ctl._apt_step(key, state)
    with patch.object(ctl, "package_preview", return_value={"notes": []}) as preview, patch.object(
            ctl.shutil, "which", side_effect=lambda name: None if name == tool else name):
        ctl.plan_package_preview([step], state)
        args, = preview.call_args.args[0]
        assert "--no-remove" in args and "--reinstall" in args and args[-1] == pkg
        ctl.update_package_preview(ctl.feature_update_plan(key, {pkg: {"installed": "1", "candidate": "1"}}))
        assert preview.call_args.args[0] == [args]
        with patch.object(ctl, "package_installed", return_value=True), patch.object(ctl, "install_call", return_value=0):
            status, detail = ctl._act_apt(step, {})
            assert status == "failed" and tool in detail
        state["missing_radio_tools"].clear()
        assert ctl.feature_runtime_ready(key, state)
        ctl.plan_package_preview([step], state)
        assert not preview.call_args.args[0]


def test_beacon_files_need_no_tuner_and_weather_pulls_both_libraries():
    assert ctl.select_features(["--only", "iqfiles"]) == ["core", "iqfiles"]
    assert ctl.select_features(["--only", "wxalerts"]) == ["core", "sdr", "iqfiles", "wxalerts"]
    assert not {"iqfiles", "wxalerts"}.intersection(ctl.default_features())
    state = {"installed": {"python3-numpy", "python3-scipy"}, "present": {"exe"}}
    assert not {"iqfiles", "wxalerts"}.intersection(ctl.recorded_features(None, state))
    assert not ctl.packages_to_remove(["iqfiles", "wxalerts"], ["console"], state["installed"])


@pytest.mark.parametrize("key,tool,pkg", [("iqfiles", "numpy", "python3-numpy"),
                                         ("wxalerts", "scipy.signal", "python3-scipy")])
def test_library_repairs_are_specific_to_missing_module(key, tool, pkg):
    step, = ctl._apt_step(key, {})
    assert step["packages"] == (pkg,) and not step["optional"]
    with patch.object(ctl.os.path, "isfile", return_value=False):
        assert ctl._missing_decoder_tools(key) == [tool]
        assert ctl.feature_update_plan(key, {pkg: {"installed": "1", "candidate": "1"}})["repair"] == [pkg]
        with patch.object(ctl, "package_installed", return_value=True), patch.object(ctl, "install_call", return_value=0):
            status, detail = ctl._act_apt(step, {})
            assert status == "failed" and tool in detail
