"""Simulated interruption at publication boundaries, entirely inside temporary folders."""
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


@pytest.fixture
def staged(tmp_path, monkeypatch):
    monkeypatch.setattr(ctl, "privileged_lock_path", lambda: str(tmp_path / "privileged.lock"))
    reviewed = tmp_path / "staged" / "aiov2_ctl.py"
    reviewed.parent.mkdir()
    reviewed.write_bytes(b"revision = 2\n")
    installed = tmp_path / "bin" / "aiov2_ctl"
    installed.parent.mkdir()
    installed.write_bytes(b"revision = 1\n")
    installed.chmod(0o755)
    config = tmp_path / "config.json"
    config.write_bytes(b'{"previous": true}')
    for key, path in (("INSTALLED_PATH", installed), ("CONFIG_PATH", config),
                      ("USER_CONFIG_PATH", tmp_path / "user.json"),
                      ("INSTALL_META_PATH", tmp_path / "install.json")):
        monkeypatch.setattr(ctl, key, str(path))
    monkeypatch.setattr(ctl, "ensure_sudo_path_link", Mock())
    ctx = {"source": (str(reviewed), None, {"installed_by": ctl.file_stamp(installed)}),
           "stamp": ctl.file_stamp(reviewed), "full_install": True, "requested": ["core"]}
    return reviewed, installed, config, ctx


@pytest.mark.parametrize("cut", ["controller_backup", "config_backup", "swap", "after_swap"])
def test_upgrade_cut_and_explicit_rollback(staged, monkeypatch, cut):
    source, installed, config, ctx = staged
    previous = installed.read_bytes()
    backup = Path(ctl._backup_path(installed))
    plan = [{"id": "core.copy", "kind": "copy", "feature": "core", "detail": "copy"}]
    original = os.replace
    failed = {"controller_backup": backup, "config_backup": Path(ctl._backup_path(config)),
              "swap": installed, "after_swap": installed}[cut]

    def interrupt(src, dst):
        if Path(dst) == failed:
            if cut == "after_swap":
                original(src, dst)
            raise OSError("simulated power interruption")
        original(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        outcomes = ctl.run_install(plan, ctx, say=lambda _: None)
    assert outcomes[0][1] == "failed"
    assert ctl.unfinished_steps(ctl.load_install_meta()) == ["core.copy"]
    assert ctl.pending_update() == "installer"
    assert installed.read_bytes() == (source.read_bytes() if cut == "after_swap" else previous)
    assert not list(installed.parent.glob("*.tmp"))
    assert ctl._act_core_copy({}, ctx)[0] in ("already", "done")
    assert installed.read_bytes() == source.read_bytes() and backup.read_bytes() == previous
    assert ctl.restore_command(["controller"], euid=0, say=lambda _: None) == 0
    assert installed.read_bytes() == previous and os.stat(installed).st_mode & 0o111


def test_unconfirmed_initial_journal_never_runs_a_step(staged, monkeypatch):
    _, _, _, ctx = staged
    step = Mock()
    real_sync = ctl._fsync_dir

    def fail(directory, *, strict=False):
        if strict:
            raise OSError("directory sync failed")
        real_sync(directory)

    monkeypatch.setattr(ctl, "_fsync_dir", fail)
    plan = [{"id": "core.copy", "kind": "copy", "feature": "core", "detail": "copy"}]
    for _ in range(2):
        with pytest.raises(OSError, match="directory sync"):
            ctl.run_install(plan, ctx, action_for=step)
    step.assert_not_called()
    assert ctl.unfinished_steps(ctl.load_install_meta()) == ["core.copy"]


def test_invalid_controller_never_displaces_usable_rollback(staged):
    source, installed, _, ctx = staged
    old = installed.read_bytes()
    source.write_bytes(b"def incomplete(")
    assert ctl._act_core_copy({}, ctx)[0] == "failed"
    assert installed.read_bytes() == old
    backup = Path(ctl._backup_path(installed))
    backup.write_bytes(b"def incomplete(")
    assert not ctl.restore_previous(installed)
    assert installed.read_bytes() == old
    backup.write_bytes(old)
    installed.write_bytes(b"def incomplete(")
    source.write_bytes(b"revision = 3\n")
    assert ctl._act_core_copy({}, ctx)[0] == "done"
    assert backup.read_bytes() == old
    assert installed.with_name("aiov2_ctl.corrupt").read_bytes() == b"def incomplete("


def test_controller_config_strict_sync_and_path_validation(staged, monkeypatch):
    _, _, config, _ = staged
    backup = Path(ctl._backup_path(config))
    backup.write_bytes(b'{"broken"')
    assert not ctl.restore_previous(config)
    assert json.loads(config.read_text()) == {"previous": True}
    actual = ctl._fsync_dir

    def fail_after_primary(directory, *, strict=False):
        if strict and json.loads(config.read_text()) == {"new": True}:
            raise OSError("sync after rename")
        actual(directory, strict=strict)

    with monkeypatch.context() as patch:
        patch.setattr(ctl, "_fsync_dir", fail_after_primary)
        assert not ctl.save_config({"new": True})
    assert ctl.read_config_object(config) == {"new": True}
    assert ctl.read_config_object(backup) == {"previous": True}
    assert ctl.restore_previous(config)
    assert ctl.read_config_object(config) == {"previous": True}


def test_result_and_restore_sync_failures_are_reported(staged, monkeypatch, tmp_path):
    _, installed, _, ctx = staged
    assert ctl._act_core_copy({}, ctx)[0] == "done"
    monkeypatch.setattr(ctl, "_fsync_dir", Mock(side_effect=OSError("sync lost")))
    said = []
    assert ctl.restore_command(["controller"], euid=0, say=said.append) == 1
    assert "Could not confirm" in said[-1]
    ctl.release_lock(ctl.acquire_privileged_lock(environ={}))
    assert installed.read_bytes() == b"revision = 1\n"
    assert not ctl.write_install_result({"outcome": "ok"}, tmp_path / "result.json")


def test_config_first_save_syncs_new_parents(staged, monkeypatch, tmp_path):
    target = tmp_path / "fresh" / "nested" / "config.json"
    monkeypatch.setattr(ctl, "CONFIG_PATH", str(target))
    sync = Mock(wraps=ctl._fsync_dir)
    monkeypatch.setattr(ctl, "_fsync_dir", sync)
    assert ctl.save_config({"theme": "light"})
    assert [Path(call.args[0]) for call in sync.call_args_list] == [
        tmp_path, target.parent.parent, target.parent, target.parent]
    assert all(call.kwargs["strict"] for call in sync.call_args_list)


@pytest.mark.parametrize("target", ["controller", "config"])
def test_explicit_restore_serialises_with_upgrade(staged, monkeypatch, target):
    _, installed, config, ctx = staged
    assert ctl._act_core_copy({}, ctx)[0] == "done"
    config.write_bytes(b'{"next": true}')
    current = installed if target == "controller" else config
    before = current.read_bytes()
    previous = Path(ctl._backup_path(current)).read_bytes()
    # Manual recovery is never a nested install, even if this marker leaked into the environment.
    monkeypatch.setenv(ctl.PRIV_LOCK_ENV, "1")
    held = ctl.acquire_privileged_lock(environ={})
    said = []
    try:
        assert ctl.restore_command([target], euid=0, say=said.append) == 1
        assert "already running" in said[-1]
        assert current.read_bytes() == before
        assert Path(ctl._backup_path(current)).read_bytes() == previous
    finally:
        ctl.release_lock(held)

    restore = ctl.restore_previous

    def verify_lock(path):
        with pytest.raises(ctl.AlreadyRunning):
            ctl.acquire_privileged_lock(environ={})
        return restore(path)

    monkeypatch.setattr(ctl, "restore_previous", verify_lock)
    assert ctl.restore_command([target], euid=0, say=said.append) == 0
    assert current.read_bytes() == previous
    ctl.release_lock(ctl.acquire_privileged_lock(environ={}))


def test_explicit_restore_requires_usable_lock(staged, monkeypatch, tmp_path):
    _, installed, _, ctx = staged
    assert ctl._act_core_copy({}, ctx)[0] == "done"
    before = installed.read_bytes()
    monkeypatch.setattr(ctl, "privileged_lock_path", lambda: str(tmp_path / "missing" / "lock"))
    said = []
    assert ctl.restore_command(["controller"], euid=0, say=said.append) == 1
    assert "lock" in said[-1].lower()
    assert installed.read_bytes() == before


def test_path_objects_and_aliases_share_one_checkout_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    checkout = tmp_path / "checkout with spaces"
    checkout.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(checkout, target_is_directory=True)
    path = ctl.checkout_lock_path(checkout)
    assert isinstance(path, str) and path == ctl.checkout_lock_path(str(alias))
    assert Path(path).parent == tmp_path
    held = ctl.acquire_checkout_lock(checkout, path=Path(path))
    try:
        with pytest.raises(ctl.AlreadyRunning):
            ctl.acquire_checkout_lock(alias)
    finally:
        ctl.release_lock(held)
    ctl.release_lock(ctl.acquire_checkout_lock(alias))


def test_rollback_keeps_sibling_name_and_mode_for_path_objects(tmp_path):
    target = tmp_path / "configuration files" / "system.config.json"
    ctl._atomic_write(target, b"previous", binary=True, mode=0o640, strict_sync=True)
    assert ctl._keep_previous(target)
    assert ctl._backup_path(target) == str(target) + ctl.BACKUP_SUFFIX
    ctl._atomic_write(target, "replacement")
    assert ctl.restore_previous(target)
    assert target.read_bytes() == b"previous"
    assert target.stat().st_mode & 0o777 == 0o640


def test_update_paths_keep_aliases_missing_and_looping_links(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    repo = tmp_path / "source files"
    alias = tmp_path / "alias"
    alias.symlink_to(repo, target_is_directory=True)
    assert ctl.source_stamp({"repo_path": alias}) is None
    assert ctl.checkout_lock_path(alias) == ctl.checkout_lock_path(str(repo))
    repo.mkdir()
    program = repo / "aiov2_ctl.py"
    program.write_bytes(b"source fixture")
    assert ctl.source_stamp({"repo_path": str(alias)}) == ctl.file_stamp(program)
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    assert ctl.source_stamp({"repo_path": loop}) is None
    assert not ctl.is_trusted_dir(loop)
    assert isinstance(ctl.checkout_lock_path(loop), str)
    assert isinstance(ctl.FINISH_ASKED_PATH, str)


def test_update_trust_checks_resolved_parent_and_refuses_unreadable(tmp_path, monkeypatch):
    from types import SimpleNamespace

    parent = tmp_path / "staging"
    tree = parent / "tree"
    tree.mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(tree, target_is_directory=True)
    original = Path.stat

    def info(path, *args, **kwargs):
        if kwargs.get("follow_symlinks", True):
            if path == alias:
                return SimpleNamespace(st_mode=0o40755, st_uid=0)
            if path == parent:
                return SimpleNamespace(st_mode=0o40755, st_uid=owner)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", info)
    owner = 0
    assert ctl.is_trusted_dir(str(alias))
    owner = 1000
    assert not ctl.is_trusted_dir(alias)
    assert not ctl.is_trusted_dir("")
    monkeypatch.setattr(Path, "stat", Mock(side_effect=PermissionError))
    assert not ctl.is_trusted_dir(tree)
