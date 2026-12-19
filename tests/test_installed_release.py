"""Local release identity from a synthetic checkout and an installed file in tmp_path."""
import hashlib
import subprocess

import pytest

from ops_gui import installed_release as release


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repository = tmp_path / "repo"
    repository.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
                                        *args], cwd=repository, text=True).strip()

    git("init", "-q")
    controller = tmp_path / "installed"
    controller.write_bytes(b"local fixture")
    (repository / "aiov2_ctl.py").write_bytes(controller.read_bytes())
    git("add", "aiov2_ctl.py")
    git("commit", "-qm", "fixture")
    build = dict(app=git("rev-parse", "--short", "HEAD"),
                 controller_sha256=hashlib.sha256(controller.read_bytes()).hexdigest())
    return git, build, repository, controller


def test_exact_cached_and_annotated_refs_agree(checkout):
    git, build, root, installed = checkout
    assert release.label(build, root, installed) == "no exact local release"
    git("update-ref", "refs/aiov2-releases/origin/v0.1.0-beta.13", "HEAD")
    assert release.label(build, root, installed) == "v0.1.0-beta.13"
    git("tag", "-a", "v0.1.0-beta.13", "-m", "beta")
    assert release.label(build, root, installed) == "v0.1.0-beta.13"
    git("update-ref", "-d", "refs/aiov2-releases/origin/v0.1.0-beta.13")
    assert release.label(build, root, installed) == "v0.1.0-beta.13"
    git("tag", "v0.1.0")
    assert release.label(build, root, installed) == "conflicting release labels"


def test_ignore_lookalikes_and_ancestor_tags(checkout):
    git, build, root, installed = checkout
    for name in ("v0.1.0-beta.014", "v0.1.0-beta.14-rc", "vendor/v9.9.9", "v1.0"):
        git("tag", name)
    assert release.label(build, root, installed) == "no exact local release"
    git("tag", "v1.2.3")
    assert release.label(build, root, installed) == "v1.2.3"
    git("commit", "--allow-empty", "-qm", "next")
    assert release.label(build, root, installed) == "checkout changed"
    build["app"] = git("rev-parse", "--short", "HEAD")
    assert release.label(build, root, installed) == "no exact local release"


def test_modified_and_mismatched_installs(checkout):
    git, build, root, installed = checkout
    git("tag", "v0.1.0-beta.14")
    assert release.label(build, root, installed) == "v0.1.0-beta.14"
    assert release.label(dict(build, controller_sha256="unknown"), root, installed) == "controller fingerprint unavailable"
    installed.write_bytes(b"older version")
    assert release.label(build, root, installed) == "controller mismatch"
    build["controller_sha256"] = hashlib.sha256(installed.read_bytes()).hexdigest()
    assert release.label(build, root, installed) == "controller mismatch"
    extra = root / "private-file"
    extra.write_text("fixture")
    assert release.label(build, root, installed) == "local changes"
    extra.unlink()
    (root / "aiov2_ctl.py").write_bytes(b"another version")
    assert release.label(build, root, installed) == "local changes"
    git("add", "aiov2_ctl.py")
    assert release.label(build, root, installed) == "local changes"
    assert release.label(build, root.parent, installed) == "no local checkout"


def test_settings_and_report_show_the_same_release(checkout, monkeypatch):
    import threading
    from unittest.mock import Mock
    from PyQt6.QtCore import QCoreApplication, QEvent
    from PyQt6.QtWidgets import QLabel
    from ops_agent import selfcheck
    from ops_gui import app, data, reports

    git, build, root, installed = checkout
    git("tag", "v0.1.0-beta.14")
    build["controller_version"] = "0.1.0.dev0"
    real_label = release.label
    monkeypatch.setattr(release, "label", lambda info: real_label(info, root, installed))
    monkeypatch.setattr(reports, "build_info", lambda: build)
    monkeypatch.setattr(reports, "_run", lambda *args: "")
    monkeypatch.setattr(selfcheck, "run_all", lambda: [])
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root.parent / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(root.parent / "state"))
    text = reports.build_report()
    assert "Installed release: v0.1.0-beta.14" in text
    assert build["controller_sha256"] in text and "Controller version: 0.1.0.dev0" in text
    monkeypatch.setattr(data, "has_ethernet", lambda: False)
    monkeypatch.setattr(data, "fetch_snapshot", Mock(side_effect=AssertionError))
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    data.save_settings({"guided_tour_seen": True, "theme": "dark"})
    with monkeypatch.context() as startup:
        startup.setattr(subprocess, "Popen", Mock(side_effect=FileNotFoundError))
        win = app.build_window()
    try:
        jobs = []
        monkeypatch.setattr(threading.Thread, "start", lambda self: jobs.append(self))
        win.settings_refresh()
        job = next(t for t in jobs if t._target.__name__ == "local_build")
        job.run()
        labels = win.pages["Settings"].findChildren(QLabel)
        assert any("Installed release: v0.1.0-beta.14" in lab.text()
                   and build["controller_sha256"][:12] in lab.text() for lab in labels)
    finally:
        win.close()
        win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
