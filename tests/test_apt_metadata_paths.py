"""Synthetic apt metadata and reboot markers. No package commands."""
import os
from pathlib import Path

import aiov2_ctl as ctl


def test_partial_lists_and_linked_compressed_index(tmp_path):
    folder = tmp_path / "lists"
    unknown = {"present": False, "age": None}
    assert not ctl.package_lists_present(path=folder)
    assert ctl.lists_info(path=folder) == unknown
    folder.mkdir()
    (folder / "lock").touch()
    (folder / "archive_InRelease").touch()
    assert not ctl.package_lists_present(path=folder)
    older = folder / "old_Packages"
    older.touch()
    os.utime(older, (100, 100))
    link = folder / "new_Packages.lz4"
    target = tmp_path / "target"
    link.symlink_to(target)
    assert ctl.package_lists_present(path=folder)
    assert ctl.lists_info(path=folder) == unknown
    target.touch()
    os.utime(target, (200, 200))
    assert ctl.lists_info(path=str(folder), now=260) == {"present": True, "age": 60}
    assert ctl.lists_info(path=folder, now=190) == {"present": True, "age": 0}


def test_reboot_marker_and_unreadable_metadata(tmp_path, monkeypatch):
    marker = tmp_path / "reboot-required"
    target = tmp_path / "target"
    marker.symlink_to(target)
    assert not ctl._installer_target_exists(str(marker))
    target.touch()
    assert ctl._installer_target_exists(str(marker))

    def denied(path):
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", denied)
        assert not ctl._installer_target_exists(str(marker))
        assert ctl.lists_info(path=tmp_path, listdir=lambda _: ["repo_Packages"]) == {
            "present": False, "age": None}
        patch.setattr(Path, "iterdir", denied)
        assert not ctl.package_lists_present(path=tmp_path)
        assert ctl.lists_info(path=tmp_path) == {"present": False, "age": None}
