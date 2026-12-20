"""Local checkout selection with synthetic trees and no Git or installer commands."""
from pathlib import Path

import pytest

import aiov2_ctl as standalone
from aio_controller import install


@pytest.fixture(params=[install, standalone], ids=["module", "standalone"])
def controller(request, monkeypatch, tmp_path):
    ctl = request.param
    script = tmp_path / "running.py"
    script.touch()
    installed = tmp_path / "installed"
    installed.symlink_to(script)
    monkeypatch.setattr(ctl, "CONTROLLER_PATH", str(script))
    monkeypatch.setattr(ctl, "INSTALLED_PATH", str(installed))
    monkeypatch.setattr(ctl, "get_git_root", lambda: None)
    monkeypatch.setattr(ctl, "get_git_branch", lambda repo: "beta")
    monkeypatch.setattr(ctl, "checked_output", lambda *args, **kwargs: "example")
    monkeypatch.setattr(ctl, "load_install_meta", lambda: {})
    return ctl


def test_app_probe_preserves_caller_types(controller, tmp_path):
    assert controller.app_source(None) is None
    repo = tmp_path / "app"
    (repo / "ops_gui").mkdir(parents=True)
    (repo / "ops.py").touch()
    marker = repo / "ops_gui" / "__main__.py"
    marker.symlink_to(repo / "missing")
    assert controller.app_source(repo) is None
    (repo / "missing").touch()
    assert controller.app_source(repo) is repo
    seen = []
    assert controller.app_source(str(repo), lambda name: seen.append(name) or True) == str(repo)
    assert seen == [str(repo / name) for name in controller.APP_FILES]


def test_saved_checkout_resolves_links_and_loose_file_wins(controller, tmp_path, monkeypatch):
    repo = tmp_path / "checkout"
    repo.mkdir()
    (repo / "aiov2_ctl.py").touch()
    link = tmp_path / "link"
    link.symlink_to(repo)
    monkeypatch.setattr(controller, "load_install_meta", lambda: {"repo_path": str(link), "branch": "old"})
    assert controller.source_repo() == str(repo)
    script, img, meta = controller.install_source()
    assert script == str(repo / "aiov2_ctl.py")
    assert img == str(repo / "img")
    assert meta["repo_path"] == str(repo)
    monkeypatch.setattr(controller, "CONTROLLER_PATH", str(tmp_path / "loose.py"))
    assert controller.source_repo() is None
    assert controller.install_source() == (controller.CONTROLLER_PATH, None, {})
    monkeypatch.setattr(controller, "get_git_root", lambda: link)
    assert controller.source_repo() == str(repo)


def test_damaged_saved_directory_is_not_a_source(controller, tmp_path, monkeypatch):
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    for value in (True, [], "", ".", "bad\0path", str(loop), str(tmp_path / "gone"), controller.CONTROLLER_PATH):
        monkeypatch.setattr(controller, "load_install_meta", lambda: {"repo_path": value})
        assert controller.source_repo() is None
        assert controller.install_source()[0] == controller.CONTROLLER_PATH
    assert controller._update_checkout_path(loop) == loop


def test_denied_probe_is_unavailable(controller, tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError()

    monkeypatch.setattr(controller, "load_install_meta", lambda: {"repo_path": str(tmp_path)})
    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", denied)
        assert controller.app_source(tmp_path) is None
        assert controller.source_repo() is None
        assert controller.install_source(staged=tmp_path)[1] is None
        assert not controller._checkout_file(tmp_path / "aiov2_ctl.py", staged=True)


def test_staged_controller_must_not_be_a_link(controller, tmp_path):
    staged = tmp_path / "aiov2_ctl.py"
    staged.symlink_to(controller.CONTROLLER_PATH)
    assert controller._checkout_file(staged)
    assert not controller._checkout_file(staged, staged=True)
    staged.unlink()
    staged.touch()
    assert controller._checkout_file(staged, staged=True)


def test_staged_link_is_refused_before_the_privileged_lock(controller, tmp_path, monkeypatch):
    (tmp_path / "aiov2_ctl.py").symlink_to(controller.CONTROLLER_PATH)
    monkeypatch.setattr(controller, "is_trusted_dir", lambda _: True)
    monkeypatch.setattr(controller, "acquire_privileged_lock", lambda: pytest.fail("requested lock"))
    messages = []
    code = controller.install_command(
        ["--yes", "--only", "core", "--source", str(tmp_path)],
        facts={}, state={"user": "u", "home": str(tmp_path), "installed": (), "present": ()},
        execute=controller.run_install, euid=0, isatty=False, say=messages.append,
    )
    assert code == 1
    assert "staged copy" in messages[-1]
