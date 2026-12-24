"""Offline installer checks for optional weather satellite decoding."""
from unittest.mock import patch

import pytest

import aiov2_ctl as ctl


def test_weather_selection_and_no_implicit_adoption():
    assert "wxsat" not in ctl.default_features()
    assert ctl.select_features(["--only", "wxsat"]) == ["core", "sdr", "wxsat"]
    state = {"present": {"exe", *ctl.FEATURE_MARKERS["wxsat"]}, "installed": {"satdump", "python3-ephem"}}
    assert "wxsat" not in ctl.recorded_features(None, state)
    assert not ctl.feature_runtime_ready("wxsat", {})
    assert ctl.feature_missing("wxsat", {}) == ["the package satdump", "the package python3-ephem"]
    assert ctl.feature_runtime_ready("wxsat", state)
    assert "wxsat" not in ctl.plain_selection({"features": ["core", "sdr"]}, state)[0]


def test_weather_report_checks_tools_and_sdr():
    state = {"present": {"exe", *ctl.FEATURE_MARKERS["wxsat"]}, "installed": {"satdump", "python3-ephem", "rtl-sdr"}}

    def row():
        report = ctl.features_report(state, {"features": ["core", "sdr", "wxsat"]}, {"aio_board": True})
        return next(r for r in report["features"] if r["key"] == "wxsat")

    assert row()["usable"]
    state["installed"].remove("rtl-sdr")
    assert not row()["usable"]
    assert row()["prerequisites_missing"] == ["Software radio"]
    state["installed"].add("rtl-sdr")
    state["present"].remove("wxsat-timeout")
    assert not row()["usable"]
    assert row()["missing"] == ["the timeout executable"]


def test_no_satdump_candidate_reports_unavailable_without_trying_install():
    step, note = ctl._apt_step("wxsat", {"unavailable": {"satdump"}})
    assert step["packages"] == ("satdump", "python3-ephem")
    assert "not available on this system" in note["detail"] and "--extras satdump" in note["detail"]
    with patch.object(ctl, "_decoder_library_ready", return_value=False), patch.object(ctl, "package_installed", return_value=False), \
            patch.object(ctl, "package_available", return_value=False), patch.object(ctl, "install_call") as run:
        status, detail = ctl._act_apt(step, {"apt_updated": True})
    run.assert_not_called()
    assert status == "skipped" and "--extras satdump" in detail


@pytest.mark.parametrize("missing", ["nice", "satdump", "timeout", "ephem", None])
@pytest.mark.parametrize("installed", [False, True])
def test_check_programs_after_install_and_on_repair(missing, installed):
    step, = ctl._apt_step("wxsat", {})
    with patch.object(ctl, "_decoder_library_ready", return_value=missing != "ephem"), patch.object(ctl, "package_installed", return_value=installed), \
            patch.object(ctl, "package_available", return_value=True), \
            patch.object(ctl, "install_call", return_value=0), \
            patch.object(ctl.shutil, "which", side_effect=lambda t: None if t == missing else "/bin/" + t):
        status, detail = ctl._act_apt(step, {"apt_updated": True})
    if missing:
        assert status == "failed" and missing in detail
    else:
        assert status == ("already" if installed else "done")


def test_satdump_preserves_existing_radio_utilities():
    plain = ctl.apt_install_argv(["rtl-sdr"])
    assert "--no-install-recommends" not in plain
    for packages in (["satdump"], ["rtl-sdr", "satdump"]):
        argv = ctl.apt_install_argv(iter(packages))
        assert argv == plain[:-1] + ["--no-install-recommends", "--no-remove", *packages]


@pytest.mark.parametrize("lost", [{"nice"}, {"timeout"}, {"nice", "timeout"}, {"satdump", "nice"}])
def test_weather_repair_targets_owners_and_requires_review(lost):
    state = {"installed": {"satdump", "python3-ephem"}, "present": {f"wxsat-{t}" for t in ctl.DECODER_TOOLS["wxsat"] if t not in lost}}
    step, = ctl._apt_step("wxsat", state)
    owners = ["satdump", "coreutils"] if "satdump" in lost else ["coreutils"]
    with patch.object(ctl, "_decoder_library_ready", return_value=True), patch.object(ctl.shutil, "which", side_effect=lambda t: None if t in lost else t), patch.object(
            ctl, "package_preview", return_value={"notes": []}) as preview:
        ctl.plan_package_preview([step], state)
        args = ctl._decoder_repair_argv(owners)
        assert preview.call_args.args[0] == [args]
        assert "--no-remove" in args
        plan = ctl.feature_update_plan("wxsat", {p: {"installed": "1", "candidate": "1"} for p in state["installed"]})
        assert plan["repair"] == owners
        with patch.object(ctl, "package_installed", return_value=True), patch.object(ctl, "install_call") as call:
            assert ctl._act_apt(step, {})[0] == "failed"
            call.assert_not_called()
            ctx = {"approved_transactions": [{"argv": args, "changes": {}}]}
            with patch.object(ctl, "recheck_transaction") as check:
                call.side_effect = lambda *a, **kw: lost.clear()
                assert ctl._act_apt(step, ctx)[0] == "done"
                check.assert_called_once_with(args, {})
                assert not ctx.get("added")


@pytest.mark.parametrize("code", [0, 1])
def test_ephem_requires_a_working_distro_observer(code):
    with patch.object(ctl.os.path, "isfile", return_value=True), patch.object(
            ctl, "_run_text", return_value=(code, "", "")) as run:
        assert ctl._decoder_library_ready("ephem") is (code == 0)
    argv, = run.call_args.args
    assert argv[:-1] == ["/usr/bin/python3", "-I", "-S", "-B", "-c"]
    assert "ephem.Observer()" in argv[-1] and "ephem.Sun(observer)" in argv[-1]
    assert run.call_args.kwargs == {"cwd": "/", "timeout": 20}


@pytest.mark.parametrize("other", ["1", "2", None])
def test_ephem_repair_is_independent_of_satdump(other):
    policy = {"satdump": {"installed": other, "candidate": "2"},
              "python3-ephem": {"installed": "1", "candidate": "1"}}
    with patch.object(ctl, "_missing_decoder_tools", return_value=["ephem"]):
        plan = ctl.feature_update_plan("wxsat", policy)
    assert plan["repair"] == ["python3-ephem"]
    assert plan["install"] == (["satdump"] if other is None else [])
    assert plan["upgrade"] == (["satdump"] if other == "1" else [])


def test_weather_library_upgrade_and_repair_follow_the_reviewed_plan():
    state = {"installed": {"satdump", "python3-ephem"}, "present": set(ctl.FEATURE_MARKERS["wxsat"]) - {"wxsat-ephem"}}
    assert not ctl.feature_runtime_ready("wxsat", state)
    assert ctl.feature_missing("wxsat", state) == ["the ephem library"]
    step, = ctl._apt_step("wxsat", state)
    with patch.object(ctl, "package_preview", return_value={"notes": []}) as preview:
        ctl.plan_package_preview([step], state)
    command = ctl._decoder_repair_argv(["python3-ephem"])
    assert preview.call_args.args[0] == [command]
    ctx = {"approved_transactions": [{"argv": command, "changes": {}}]}
    with patch.object(ctl, "package_installed", return_value=True), patch.object(
            ctl, "_missing_decoder_tools", side_effect=[["ephem"], []]), patch.object(
            ctl, "install_call", return_value=0) as call, patch.object(ctl, "recheck_transaction") as check:
        assert ctl._act_apt(step, ctx)[0] == "done"
    check.assert_called_once_with(command, {})
    assert call.call_args.args[0] == command
    policy = {"satdump": {"installed": "1", "candidate": "1"},
              "python3-ephem": {"installed": None, "candidate": "1"}}
    with patch.object(ctl, "_missing_decoder_tools", return_value=["ephem"]):
        plan = ctl.feature_update_plan("wxsat", policy)
    assert plan["install"] == ["python3-ephem"] and not plan.get("repair")
