"""Exercise interrupted journal recovery without installing any files outside tmp_path."""
import json

import aiov2_ctl as ctl


def test_excluding_recorded_feature_preserves_pending_work_until_repair(tmp_path, monkeypatch):
    path = tmp_path / "install.json"
    monkeypatch.setattr(ctl, "INSTALL_META_PATH", str(path))
    original = {"installed_by": "old", "features": ["core", "gps"],
                "journal": {"completed": False, "revision": "new", "requested": ["core", "gps"],
                            "steps": [{"id": "gps.apt", "feature": "gps", "status": "pending"}]}}
    path.write_text(json.dumps(original))
    monkeypatch.setattr(ctl, "default_features", lambda: ["core", "gps"])
    monkeypatch.setattr(ctl, "install_plan", lambda keys, *_: [
        {"id": "core.meta", "feature": "core", "kind": "copy", "detail": "record selection"},
        *([{"id": "gps.apt", "feature": "gps", "kind": "apt", "detail": "fixture"}] if "gps" in keys else []),
    ])
    monkeypatch.setattr(ctl, "format_plan", lambda *_: "fixture plan")
    messages = []
    activations = []

    def execute(plan, ctx, say):
        activations.append(ctx["full_install"])
        ctx.update(source=(None, None, ctl.load_install_meta()), stamp="new")
        outcomes = ctl.run_install(plan, ctx, say, action_for=lambda step:
                                   ctl._act_core_meta if step["id"] == "core.meta" else lambda *_: ("done", ""))
        if ctx["full_install"]:
            ctl._finalize_install_meta(ctx, outcomes, completed=True)
        return outcomes

    def install(*args):
        assert ctl.install_command(["--yes", *args], facts={}, state={}, execute=execute,
                                   isatty=False, euid=0, say=messages.append) == 0
        return ctl.load_install_meta()

    partial = install("--without", "gps")
    assert partial == original
    assert ctl.unfinished_steps(partial) == ["gps.apt"]
    assert ctl.update_state(partial, "new") == "installer"
    assert any("--repair" in line for line in messages)
    repaired = install("--repair")
    assert ctl.update_state(repaired, "new") == ""
    assert repaired["journal"]["completed"] and repaired["installed_by"] == "new"
    assert ctl.unfinished_steps(repaired) == []
    assert activations == [False, True]


def test_without_still_checkpoints_when_no_recorded_feature_is_omitted(monkeypatch):
    monkeypatch.setattr(ctl, "install_plan", lambda *_: [])
    monkeypatch.setattr(ctl, "format_plan", lambda *_: "fixture plan")
    observed = []

    def execute(plan, ctx, say):
        observed.append(ctx["full_install"])
        return []

    ctl.install_command(["--yes", "--without", "gps"], facts={}, state={}, known=["core"],
                        execute=execute, isatty=False, euid=0, say=lambda _: None)
    assert observed == [True]


def test_repair_does_not_replace_a_newer_journal_after_review(tmp_path, monkeypatch):
    path = tmp_path / "install.json"
    monkeypatch.setattr(ctl, "INSTALL_META_PATH", str(path))
    path.write_text(json.dumps({"features": ["core"], "installed_by": "old"}))
    interrupted = {"features": ["core", "gps"], "installed_by": "old",
                   "journal": {"completed": False, "requested": ["core", "gps"],
                               "steps": [{"id": "gps.apt", "feature": "gps", "status": "pending"}]}}
    released = []

    def take_lock():
        # Another installer won the lock and stopped after writing a checkpoint.
        path.write_text(json.dumps(interrupted))
        return "fixture"

    monkeypatch.setattr(ctl, "acquire_privileged_lock", take_lock)
    monkeypatch.setattr(ctl, "release_lock", released.append)
    monkeypatch.setattr(ctl, "install_plan", lambda *_: [
        {"id": "core.meta", "feature": "core", "kind": "copy", "detail": "record selection"}])
    monkeypatch.setattr(ctl, "format_plan", lambda *_: "fixture plan")
    monkeypatch.setattr(ctl, "plan_package_preview", lambda *_: {
        "transactions": [], "unavailable": [], "errors": [], "notes": [], "token": "fixture"})
    monkeypatch.setattr(ctl, "approve_preview", lambda *_: True)
    monkeypatch.setattr(ctl, "install_state", lambda **_: {})
    monkeypatch.setattr(ctl, "install_source", lambda *_: (None, None, ctl.load_install_meta()))
    monkeypatch.setattr(ctl, "file_stamp", lambda *_: "new")
    monkeypatch.setattr(ctl, "write_install_result", lambda *_: True)
    messages = []
    result = ctl.install_command(["--repair", "--yes"], facts={}, state={}, euid=0,
                                 isatty=False, say=messages.append)
    assert ctl.load_install_meta() == interrupted
    assert result == 1
    assert any("record changed" in line for line in messages)
    assert released == ["fixture"]


def test_removal_does_not_apply_plan_after_another_install(tmp_path, monkeypatch):
    path = tmp_path / "install.json"
    monkeypatch.setattr(ctl, "INSTALL_META_PATH", str(path))
    path.write_text(json.dumps({"features": ["core", "gps"]}))
    changed = {"features": ["core", "gps", "app"]}
    released, messages = [], []

    def lock():
        path.write_text(json.dumps(changed))
        return "lock"

    def forbidden(*args):
        raise AssertionError("stale plan executed")

    monkeypatch.setattr(ctl, "acquire_privileged_lock", lock)
    monkeypatch.setattr(ctl, "release_lock", released.append)
    monkeypatch.setattr(ctl, "run_install", forbidden)
    result = ctl.uninstall_command(["--only", "gps", "--yes"], state={}, euid=0, isatty=False,
                                   execute=forbidden, forget=forbidden, say=messages.append)
    assert result == 1
    assert any("record changed" in line for line in messages)
    assert ctl.load_install_meta() == changed
    assert released == ["lock"]
