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
    with patch.object(ctl, "package_installed", return_value=True), patch.object(
            ctl, "install_call", return_value=0), patch.object(ctl.shutil, "which", return_value=None):
        outcome, detail = ctl._act_apt(step, {})
        assert outcome == "failed" and tool in detail
    state["present"].add(f"{key}-{tool}")
    assert ctl.feature_runtime_ready(key, state)
    assert key not in ctl.recorded_features(None, state)
    assert ctl.uninstall_selection([key]) == [key]


@pytest.mark.parametrize("key", ["wxsat", "dab", "sensors433", "aprs"])
def test_missing_binary_repair_matches_preview_and_rechecks_tools(key):
    packages = ctl.feature_row(key)["apt"]
    pkg = packages[0]
    policy = {p: {"installed": "1", "candidate": "1"} for p in packages}
    state = {"installed": set(packages), "present": set(ctl.FEATURE_MARKERS["wxsat"]) - {"wxsat-satdump"} if key == "wxsat" else set()}
    lost = "satdump" if key == "wxsat" else "lost"
    step, = ctl._apt_step(key, state)
    with patch.object(ctl, "package_preview", return_value={"notes": []}) as preview, \
            patch.object(ctl, "_missing_decoder_tools", return_value=[lost]):
        ctl.plan_package_preview([step], state)
        args, = preview.call_args.args[0]
        assert "--reinstall" in args and "--no-remove" in args and args[-1] == pkg
        ctl.update_package_preview(ctl.feature_update_plan(key, policy))
        assert preview.call_args.args[0] == [args]
    with patch.object(ctl, "package_installed", return_value=True), \
            patch.object(ctl, "_missing_decoder_tools", side_effect=[[lost], [lost], []]), \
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


def test_update_scope_is_limited_to_the_chosen_receiver():
    assert ctl._update_packages("wxalerts") == ["rtl-sdr", "python3-numpy", "python3-scipy"]
    assert ctl._update_packages("iqfiles") == ["python3-numpy"]
    assert ctl._update_packages("aprs") == ["rtl-sdr", "direwolf"]
    assert ctl._update_packages("gps") == ["gpsd"]


def test_update_reinstalls_lost_parent_and_installs_missing_library():
    policy = {pkg: {"installed": "1", "candidate": "2"} for pkg in ctl._update_packages("wxalerts")}
    policy["python3-numpy"]["installed"] = None
    with patch.object(ctl, "_missing_decoder_tools", side_effect=lambda k: ["rtl_fm"] if k == "sdr" else []):
        plan = ctl._update_with_dependencies("wxalerts", policy)
        assert plan == {"upgrade": ["python3-scipy"], "install": ["python3-numpy"],
                        "repair": ["rtl-sdr"], "unavailable": []}
    with patch.object(ctl, "_missing_decoder_tools", return_value=[]):
        plan = ctl._update_with_dependencies("wxalerts", policy)
        assert "repair" not in plan and plan["upgrade"] == ["python3-scipy"]


def test_update_stops_for_unavailable_prerequisite_and_checks_repair_result():
    policy = {"direwolf": {"installed": "1", "candidate": "1"}}
    calls, words = [], []

    def update():
        return ctl.packages_command(["update", "aprs", "--yes"], euid=0, isatty=False, lists={"present": False, "age": None},
                                    call=lambda argv, **kw: calls.append(argv) or 0, say=words.append)

    with patch.object(ctl, "read_policy", return_value=policy) as read, patch.object(
            ctl, "_missing_decoder_tools", side_effect=lambda k: ["rtl_fm"] if k == "sdr" else []):
        assert update() == 1
        assert read.call_args.args[0] == ["rtl-sdr", "direwolf"]
        assert "rtl-sdr" in words[-1] and not calls
        policy["rtl-sdr"] = {"installed": "1", "candidate": "1"}
        with patch.object(ctl, "install_readiness", return_value=([], [])), patch.object(
                ctl, "feature_simulation", return_value={"install": [], "upgrade": [], "remove": []}):
            assert update() == 1
            assert calls == [ctl._decoder_repair_argv(["rtl-sdr"])]
            assert "rtl_fm" in words[-1]


def test_weather_preview_declines_unavailable_parent(capsys):
    import json
    policy = {"python3-scipy": {"installed": "1", "candidate": "1"},
              "python3-numpy": {"installed": "1", "candidate": "1"}}
    with patch.object(ctl, "read_policy", return_value=policy), patch.object(
            ctl, "_missing_decoder_tools", return_value=[]), patch.object(ctl, "install_readiness", return_value=([], [])):
        assert ctl.features_command(["preview", "update", "wxalerts"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["unavailable"] == ["rtl-sdr"]
    assert report["transactions"] == [] and "rtl-sdr" in report["errors"][0]


def test_preview_labels_a_same_version_repair():
    with patch.object(ctl, "install_readiness", return_value=([], [])), patch.object(
            ctl, "package_space", return_value=([], [])):
        report = ctl.package_preview([ctl._decoder_repair_argv(["rtl-sdr"])],
                                     run=lambda *a, **kw: (0, "Inst rtl-sdr [2] (2 stable [arm64])", ""))
    assert "Reinstall rtl-sdr 2" in report["notes"]


def test_sdr_checks_the_helper_path_used_by_the_service():
    with patch.object(ctl.shutil, "which", side_effect=lambda name: None if name == ctl.RTL_BIAST else name):
        assert ctl._missing_decoder_tools("sdr") == ["rtl_biast"]
        policy = {"rtl-sdr": {"installed": "1", "candidate": "1"}}
        assert ctl.feature_update_plan("sdr", policy)["repair"] == ["rtl-sdr"]


@pytest.mark.parametrize("key,tool,pkg", [("iqfiles", "numpy", "python3-numpy"),
                                         ("wxalerts", "scipy.signal", "python3-scipy")])
def test_broken_native_library_gets_reviewed_repair_even_when_marker_exists(key, tool, pkg):
    policy = {pkg: {"installed": "1", "candidate": "1"}}
    with patch.object(ctl.os.path, "isfile", return_value=True), patch.object(ctl, "_run_text") as run:
        run.return_value = (1, "", "ImportError")
        assert ctl.feature_update_plan(key, policy)["repair"] == [pkg]
        args, kwargs = run.call_args
        assert args[0][:5] == ["/usr/bin/python3", "-I", "-S", "-B", "-c"]
        assert kwargs == {"cwd": "/", "timeout": 20}
        step, = ctl._apt_step(key, {})
        status, message = ctl._apt_ready(step, "done", "")
        assert status == "failed" and tool in message
        run.return_value = (0, "", "")
        assert "repair" not in ctl.feature_update_plan(key, policy)
        assert ctl._apt_ready(step, "done", "") == ("done", "")
