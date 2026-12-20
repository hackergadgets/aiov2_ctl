"""Exercise installer link ownership only in temporary directories."""
from pathlib import Path

import pytest

import aiov2_ctl
from aio_controller import install


@pytest.fixture(params=(aiov2_ctl, install))
def layout(request, tmp_path, monkeypatch):
    ctl = request.param
    dst = tmp_path / "local bin" / "aiov2_ctl"
    dst.parent.mkdir()
    dst.write_text("controller")
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setattr(ctl, "INSTALLED_PATH", str(dst))
    monkeypatch.setattr(ctl, "SUDO_LINK_DIRS", (str(folder),))
    monkeypatch.setattr(ctl, "checked_output", lambda *a, **kw: str(folder) + "/")
    return ctl, dst, folder / dst.name


def test_install_and_remove_direct_link(layout):
    ctl, dst, link = layout
    ctl.ensure_sudo_path_link(dst)
    assert link.readlink() == dst
    ino = link.lstat().st_ino
    ctl.ensure_sudo_path_link(str(dst))
    assert link.lstat().st_ino == ino
    dst.unlink()
    assert ctl._un_exe({}, {})[0] == "done"
    assert not link.is_symlink()


def test_preserve_indirect_link(layout):
    ctl, dst, link = layout
    alternate = link.with_name("local-choice")
    alternate.symlink_to(dst)
    link.symlink_to(alternate)
    ctl.ensure_sudo_path_link(dst)
    assert link.readlink() == alternate
    ctl._un_exe({}, {})
    assert link.is_symlink() and alternate.is_symlink()


def test_preserve_foreign_dangling_link(layout):
    ctl, dst, link = layout
    link.symlink_to("missing")
    ctl.ensure_sudo_path_link(dst)
    assert link.readlink() == Path("missing")


def test_never_clean_bytecode_in_redirected_cache(layout):
    ctl, dst, link = layout
    cache = dst.parent / "__pycache__"
    cache.symlink_to(link.parent, target_is_directory=True)
    other = link.parent / "aiov2_ctl.cpython-311.pyc"
    other.write_text("unrelated")
    ctl._un_exe({}, {})
    assert other.read_text() == "unrelated"
    assert cache.is_symlink()


def test_remove_only_controller_cache_entries(layout):
    ctl, dst, link = layout
    cache = dst.parent / "__pycache__"
    cache.mkdir()
    owned = cache / "aiov2_ctl.cpython-311.pyc"
    owned.touch()
    other = cache / "aiov2_ctl.helper.cpython-311.pyc"
    other.touch()
    ctl._un_exe({}, {})
    assert not owned.exists() and other.exists()
