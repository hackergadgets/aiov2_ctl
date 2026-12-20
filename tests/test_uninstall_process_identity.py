"""Use synthetic argv only. No processes are signalled."""
import pytest

import aiov2_ctl
from aio_controller import install


@pytest.fixture(params=(aiov2_ctl, install))
def ctl(request):
    return request.param


@pytest.mark.parametrize("argv", [
    ["python3", "-m", "pytest", "ops.py"],
    ["python3", "other.py", "-m", "ops_gui"],
    ["python3", "-c", "print(1)", "ops.py"],
    ["python3", "/other/ops.py"],
    ["python3", "archive/ops.py"],
    ["python-editor", "ops.py"],
    ["python3", "-m", "ops_gui", "ops.py"],
])
def test_uninstall_skips_unrelated_console_arguments(ctl, tmp_path, argv):
    path = str(tmp_path)
    assert not ctl.runs_ops_from(path, "console")(argv, path)
    if argv[1:3] != ["-m", "ops_gui"]:
        assert not ctl.runs_ops_from(path)(argv, path)


def test_uninstall_filters_by_actual_python_entry_point(ctl, tmp_path):
    path = str(tmp_path)
    gui = ctl.runs_ops_from(path, "gui")
    console = ctl.runs_ops_from(path, "console")
    assert gui(["/usr/bin/python3.13", "-Bu", "-m", "ops_gui"], path)
    assert console(["python3", "-X", "utf8", "--", "./ops.py"], path)
    assert console(["python", str(tmp_path / "ops.py")], path)
    assert not console(["python", "ops.py"], "/elsewhere")
    assert not ctl.is_tray_process(["nano", ctl.INSTALLED_PATH, "--gui"], path)
    assert ctl.is_tray_process(["python3", "-u", ctl.INSTALLED_PATH, "--gui"], path)
    assert ctl.is_tray_process([ctl.INSTALLED_PATH, "--gui"], path)
