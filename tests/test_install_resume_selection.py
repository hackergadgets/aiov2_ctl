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
