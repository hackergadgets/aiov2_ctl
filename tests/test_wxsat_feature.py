"""Offline installer checks for optional weather satellite decoding."""
from unittest.mock import patch

import pytest

import aiov2_ctl as ctl


def test_weather_selection_and_no_implicit_adoption():
    assert "wxsat" not in ctl.default_features()
    assert ctl.select_features(["--only", "wxsat"]) == ["core", "sdr", "wxsat"]
    state = {"present": {"exe", *ctl.FEATURE_MARKERS["wxsat"]}, "installed": {"satdump"}}
    assert "wxsat" not in ctl.recorded_features(None, state)
    assert not ctl.feature_runtime_ready("wxsat", {})
    assert ctl.feature_missing("wxsat", {}) == ["the package satdump"]
    assert ctl.feature_runtime_ready("wxsat", state)
    assert "wxsat" not in ctl.plain_selection({"features": ["core", "sdr"]}, state)[0]


def test_weather_report_checks_tools_and_sdr():
    state = {"present": {"exe", *ctl.FEATURE_MARKERS["wxsat"]}, "installed": {"satdump", "rtl-sdr"}}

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
    assert step["packages"] == ("satdump",)
    assert "cannot be installed" in note["detail"]
    with patch.object(ctl, "package_installed", return_value=False), \
            patch.object(ctl, "package_available", return_value=False), patch.object(ctl, "install_call") as run:
        status, detail = ctl._act_apt(step, {"apt_updated": True})
    run.assert_not_called()
    assert status == "failed" and "satdump" in detail


@pytest.mark.parametrize("missing", ["nice", "satdump", "timeout", None])
@pytest.mark.parametrize("installed", [False, True])
def test_check_programs_after_install_and_on_repair(missing, installed):
    step, = ctl._apt_step("wxsat", {})
    with patch.object(ctl, "package_installed", return_value=installed), \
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
    state = {"installed": {"satdump"}, "present": {f"wxsat-{t}" for t in ctl.DECODER_TOOLS["wxsat"] if t not in lost}}
    step, = ctl._apt_step("wxsat", state)
    owners = ["satdump", "coreutils"] if "satdump" in lost else ["coreutils"]
    with patch.object(ctl.shutil, "which", side_effect=lambda t: None if t in lost else t), patch.object(
            ctl, "package_preview", return_value={"notes": []}) as preview:
        ctl.plan_package_preview([step], state)
        args = ctl._decoder_repair_argv(owners)
        assert preview.call_args.args[0] == [args]
        assert "--no-remove" in args
        plan = ctl.feature_update_plan("wxsat", {"satdump": {"installed": "1", "candidate": "1"}})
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
