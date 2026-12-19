"""Desktop controller paths with synthetic checkouts, crash files and a fake launcher."""
import importlib
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

import aiov2_ctl
from aio_controller import install, status


@pytest.fixture(params=[status, aiov2_ctl])
def controller(request, monkeypatch, tmp_path):
    ctl = request.param
    root = tmp_path / "local install"
    monkeypatch.setattr(ctl, "CONTROLLER_PATH", str(root / "controller"))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    return ctl


@pytest.mark.parametrize("package", ["ops_gui", "ops_agent"])
def test_package_lookup_and_fallback(controller, package, monkeypatch, tmp_path):
    local = Path(controller.CONTROLLER_PATH).parent
    checkout = tmp_path / "recorded source"
    for root in (local, checkout):
        (root / package).mkdir(parents=True)
    source = install if controller is status else controller
    monkeypatch.setattr(source, "source_repo", lambda: checkout)
    monkeypatch.setattr(source, "app_source", lambda path: path)
    found = Mock()
    load = Mock(side_effect=[ImportError(), found])
    monkeypatch.setattr(importlib, "import_module", load)
    assert getattr(controller, f"_{package}_module")("fixture") is found
    assert [call.args for call in load.call_args_list] == [(package + ".fixture",)] * 2
    assert sys.path[:2] == [str(checkout), str(local)]


def test_restart_checks_adjacent_package_and_uses_string_paths(controller, monkeypatch):
    local = Path(controller.CONTROLLER_PATH).parent
    features, launch, processes = Mock(), Mock(), Mock(return_value=[])
    monkeypatch.setattr(controller, "_ops_gui_module", lambda name: features)
    monkeypatch.setattr(controller, "ops_gui_processes", processes)
    monkeypatch.setattr(controller.subprocess, "Popen", launch)
    assert controller.app_restart() == 1
    launch.assert_not_called()
    processes.assert_not_called()
    (local / "ops_gui").mkdir(parents=True)
    monkeypatch.setattr(Path, "exists", Mock(side_effect=PermissionError))
    assert controller.app_restart() == 0
    features.restart_argv.assert_called_once_with(sys.executable)
    launch.assert_called_once()
    assert launch.call_args.kwargs["cwd"] == str(local)


def test_report_read_redaction_and_save_paths(controller, monkeypatch, tmp_path, capsys):
    reports = Mock()
    monkeypatch.setattr(controller, "_reports_module", lambda: reports)
    reports.crash_dir.return_value = tmp_path
    reports.parse_crash_args.return_value = ("latest", "latest", False, False)
    reports.resolve_crash.return_value = "fixture.txt"
    reports.redact.return_value = "filtered"
    (tmp_path / "fixture.txt").write_text("private fixture")
    assert controller.crash_command(["latest"]) == 0
    reports.crash_show_text.assert_called_once_with("fixture.txt", "private fixture")
    assert capsys.readouterr().out.strip() == "filtered"
    reports.resolve_crash.return_value = "missing.txt"
    assert controller.crash_command(["latest"]) == 1
    output = tmp_path / "saved report.txt"
    reports.parse_report_args.return_value = (str(output), False, "")
    reports.build_report.return_value = "fixture summary"
    assert controller.report_command(["--save", str(output)]) == 0
    assert output.read_text() == "fixture summary\n"
