"""Offline mount and power report fixtures for the controller and its installed form."""
from pathlib import Path

import pytest

import aiov2_ctl
from aio_controller import power


@pytest.fixture(params=(power, aiov2_ctl))
def ctl(request):
    return request.param


@pytest.mark.parametrize(("name", "encoded"), [
    ("RAM card", r"RAM\040card"),
    ("RAM\tcard", r"RAM\011card"),
    ("RAM\ncard", r"RAM\012card"),
    (r"RAM\card", r"RAM\134card"),
    (r"RAM\040card", r"RAM\134040card"),
    ("RAM\u00a0card", "RAM\u00a0card"),
])
def test_escaped_mount_names_do_not_turn_memory_into_disk(ctl, tmp_path, monkeypatch, name, encoded):
    folder = tmp_path / name
    folder.mkdir()
    mounts = tmp_path / "mounts"
    mounts.write_text(f"root / ext4 rw 0 0\nnone {tmp_path}/{encoded} tmpfs rw 0 0\n")
    assert ctl.folder_fs_type(folder / "child", mounts) == "tmpfs"
    assert ctl.folder_fs_type(tmp_path / (name + "-copy"), mounts) == "ext4"
    monkeypatch.setattr(ctl.tempfile, "mkstemp", lambda **kw: pytest.fail("unexpected disk test"))
    assert "in memory" in ctl.bench_disk(str(folder), mounts_path=mounts, free=1 << 40)["skipped"]


def test_non_utf8_entry_does_not_hide_other_mounts(ctl, tmp_path):
    mounts = tmp_path / "mounts"
    mounts.write_bytes(b"disk /media/bad-\xff ext4 rw 0 0\nnone / tmpfs rw 0 0\n")
    assert ctl.folder_fs_type(tmp_path, mounts) == "tmpfs"


def test_wireless_selection_skips_unreadable_or_looping_links(ctl, tmp_path, monkeypatch):
    base = tmp_path / ctl.PT_NET.lstrip("/")
    for name in ("a", "b", "c"):
        (base / name).mkdir(parents=True)
    (base / "a/wireless").symlink_to("wireless")
    (base / "c/wireless").mkdir()
    real = Path.stat

    def denied(path, *args, **kwargs):
        if path == base / "b/wireless":
            raise PermissionError()
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", denied)
    assert ctl.wifi_iface(tmp_path) == "c"


def test_iw_fallback_accepts_string_callback_and_skips_loop(ctl, tmp_path, monkeypatch):
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    file = tmp_path / "iw"
    file.touch()
    monkeypatch.setattr(ctl.shutil, "which", lambda name: None)
    monkeypatch.setattr(ctl, "PT_IW_PLACES", (str(loop), str(file)))
    assert ctl.iw_path() == str(file)
    assert ctl.iw_path(lambda name: name == str(loop)) == str(loop)


def test_mount_alias_with_loop_keeps_resolved_parent(ctl, tmp_path):
    target = tmp_path / "ram"
    target.mkdir()
    (target / "loop").symlink_to("loop")
    alias = tmp_path / "alias"
    alias.symlink_to(target)
    mounts = tmp_path / "mounts"
    mounts.write_text(f"root / ext4 rw 0 0\nnone {target} ramfs rw 0 0\n")
    assert ctl.folder_fs_type(alias / "loop" / "child", mounts) == "ramfs"
    assert ctl.folder_fs_type(alias, target / "loop") is None
