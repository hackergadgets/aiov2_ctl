"""Exercise the standalone controller and its source against the same temporary tree."""
import json
from pathlib import Path

import pytest

import aiov2_ctl
from aio_controller import install


@pytest.fixture(params=(aiov2_ctl, install))
def controller(request):
    return request.param


def test_process_table_handles_linux_task_bytes(controller, tmp_path):
    pid = tmp_path / "100"
    pid.mkdir()
    (pid / "cmdline").write_bytes(b"python3\0-m\0ops_gui\0")
    (pid / "stat").write_bytes(b"100 (partial ) \xffname) S 42 0 0\n")
    (pid / "cwd").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / "101").mkdir()
    assert controller.process_table(tmp_path) == [
        (100, pid.stat().st_uid, 42, ["python3", "-m", "ops_gui"], str(tmp_path))
    ]


def test_plan_paths_round_trip_and_existing_link_is_preserved(controller, tmp_path):
    home = tmp_path / "user with spaces"
    plan = controller.uninstall_plan(["autostart", "wiki", "wiki-pictures"], {"home": str(home), "user": "tester"})
    assert str(home / ".config/autostart/aiov2_ctl.desktop") in json.dumps(plan)
    directory = tmp_path / "real"
    directory.mkdir()
    link = tmp_path / "entry"
    link.symlink_to(directory, target_is_directory=True)
    assert controller._un_files({"trees": [str(link)]}, {}) == ("already", "")
    assert link.is_symlink() and directory.is_dir()


def test_picture_manifest_takes_path_and_missing_checkout(controller, tmp_path):
    assert controller.load_wiki_pictures(None) == {}
    manifest = tmp_path / "docs/wiki/pictures.json"
    manifest.parent.mkdir(parents=True)
    records = {"img/one.webp": {"bytes": 4, "sha256": "0" * 64}}
    manifest.write_text(json.dumps(records), encoding="utf-8")
    assert controller.load_wiki_pictures(Path(tmp_path)) == records


def test_uninstall_does_not_select_neighbouring_bytecode(controller, tmp_path):
    program = tmp_path / "aiov2_ctl"
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    owned = ["aiov2_ctl.cpython-313.pyc", "aiov2_ctlcpython-311.opt-1.pyc",
             "aiov2_ctl.cpython-313t.opt-2.pyc"]
    other = ["aiov2_ctl.backup.cpython-313.pyc", "aiov2_ctl.helper.pyc",
             "aiov2_ctlcpython-copy.pyc", "aiov2_ctl.cpython-313.local.pyc"]
    for name in owned + other:
        (cache / name).touch()
    assert controller.compiled_copies(str(program)) == sorted(str(cache / n) for n in owned)


def test_uninstall_recognises_dangling_links(controller, tmp_path):
    link = tmp_path / "old shortcut"
    link.symlink_to(tmp_path / "removed")
    assert controller._uninstall_entry_exists(link)
    assert not controller._uninstall_entry_exists(link.resolve())
    assert not controller._uninstall_entry_exists("")
