from pathlib import Path

import aiov2_ctl as ctl


def test_boot_probe_follows_links_and_accepts_strings(tmp_path):
    target = tmp_path / "file"
    link = tmp_path / "link"
    link.symlink_to(target)
    assert not ctl._boot_path_exists(str(link))
    assert not ctl._boot_path_exists("")
    assert ctl._fixes_read_root(link) is None
    target.write_text("boot")
    assert ctl._boot_path_exists(str(link))
    assert ctl._fixes_read_file(str(link)) == "boot"
    assert ctl._fixes_read_root(link) == "boot"
    ctl._pt_write(str(link), "changed")
    assert target.read_text() == "changed"
    assert link.is_symlink()


def test_denied_paths(monkeypatch, tmp_path):
    def denied(*args, **kwargs):
        raise PermissionError()

    with monkeypatch.context() as m:
        m.setattr(Path, "stat", denied)
        m.setattr(Path, "open", denied)
        assert not ctl._boot_path_exists(str(tmp_path))
        assert ctl.boot_file("config.txt") == "/boot/firmware/config.txt"
        assert ctl._fixes_read_file(tmp_path) is None
        assert ctl._fixes_read_root(tmp_path) is None
        assert ctl.folder_fs_type(tmp_path, tmp_path / "mounts") is None


def test_mount_links_and_empty_folder(tmp_path):
    mounts = tmp_path / "mounts"
    target = tmp_path / "card"
    target.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(target)
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    mounts.write_text(f"root / ext4\ncard {target} tmpfs\n")
    assert ctl.folder_fs_type(alias / "missing", mounts) == "tmpfs"
    assert ctl.folder_fs_type(loop, mounts) == "ext4"
    assert "Cannot use" in ctl.bench_disk("", free=0, mounts_path=mounts)["skipped"]
