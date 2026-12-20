"""A damaged source path must never fall back to the launch directory."""
import pytest
import aiov2_ctl as ctl


@pytest.mark.parametrize("meta", [1, ["repo_path"], {"repo_path": None}, {"repo_path": ""},
                                   {"repo_path": "."}, {"repo_path": "/bad\x00name"},
                                   {"repo_path": [], "branch": "beta"}])
def test_bad_source_stops_before_git(meta, monkeypatch):
    monkeypatch.setattr(ctl, "load_install_meta", lambda: meta)
    monkeypatch.setattr(ctl, "get_git_branch", lambda path: pytest.fail("unexpected Git lookup"))
    assert ctl._update_source() == (None, None)


def test_symlinked_checkout_retains_recorded_branch(tmp_path, monkeypatch):
    folder = tmp_path / "working tree"
    folder.mkdir()
    link = tmp_path / "checkout"
    link.symlink_to(folder)
    monkeypatch.setattr(ctl, "load_install_meta", lambda: {"repo_path": str(link), "branch": "beta"})
    monkeypatch.setattr(ctl, "get_git_branch", lambda path: "HEAD")
    assert ctl._update_source() == (str(folder), "beta")


def test_damaged_origin_does_not_break_review(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_bytes(b"\xff")
    assert ctl.origin_url(tmp_path) is None


def test_invalid_metadata_cannot_stage_a_privileged_update(tmp_path, monkeypatch):
    monkeypatch.setattr(ctl, "load_install_meta", lambda: ["repo_path"])
    monkeypatch.setattr(ctl, "privileged_lock_path", lambda: str(tmp_path / "test.lock"))
    monkeypatch.setattr(ctl, "staging_base", lambda: pytest.fail("staging unexpected"))
    assert ctl.update_install_command(euid=0, trusted=True, args=["--commit", "c" * 40],
                                      run=lambda cmd: pytest.fail("installation unexpected")) == 1
