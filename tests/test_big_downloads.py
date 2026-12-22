"""Big downloads are agreed to one at a time, and the local model is installed only as the user. No network."""
import hashlib
import json
from pathlib import Path
import types

import pytest

import aiov2_ctl as a
from ops_agent import chat_setup
from ops_gui import features
from ops_gui.settings_ui import parse_package_preview

STATE = {"user": "u", "home": "/home/u", "app_source": "/src", "installed": (), "present": ()}
HERE = a.hardware_facts(usb_ids=set(), environ={"WAYLAND_DISPLAY": "w"}, exists=lambda p: True, listdir=lambda p: [])


def install(args, answers=(), **more):
    said, asked, ran, answers = [], [], [], list(answers)

    def ask(question):
        asked.append(question)
        return answers.pop(0)

    def execute(plan, ctx, say):
        ran.append((plan, ctx))
        return []
    code = a.install_command(args, facts=HERE, state=dict(STATE), execute=execute, ask=ask, euid=0, say=said.append,
                             known=[], **{"isatty": True, **more})
    return types.SimpleNamespace(code=code, said="\n".join(said), asked=asked, ran=ran)


def test_the_local_model_is_optional_and_never_in_the_usual_set():
    assert "localai" not in a.default_features() and a.feature_tier("localai") == "optional"


def test_the_installer_and_the_setup_agree_on_the_files():
    assert a.LOCAL_AI_MODEL == (chat_setup.MODEL_NAME, chat_setup.MODEL[1])
    assert a.LOCAL_AI_ENGINE_BYTES == chat_setup.ENGINE[1]
    for url, size, digest in (chat_setup.MODEL, chat_setup.ENGINE, *chat_setup.BUILD_TOOLS):
        assert url.startswith("https://") and size > 0 and len(digest) == 64


def test_a_big_download_has_its_own_question_before_the_usual_one():
    done = install(["--only", "localai"], ["y", "y"])
    assert len(done.asked) == 2 and "1.2 GB" in done.asked[0] and "Local AI model" in done.asked[0]
    assert "Continue?" in done.asked[1] and any(s["kind"] == "local-ai" for s in done.ran[0][0])


def test_a_no_leaves_only_that_one_out():
    done = install(["--only", "localai,gps"], ["n", "y"])
    plan, ctx = done.ran[0]
    assert not any(s["kind"] == "local-ai" for s in plan) and any(s["feature"] == "gps" for s in plan)
    assert "localai" not in ctx["features"] and "gps" in ctx["features"]


@pytest.mark.parametrize("tty", [True, False])
def test_yes_does_not_agree_to_a_big_extra_for_you(tty):
    done = install(["--all", "--yes"], ["n"], isatty=tty)
    assert len(done.asked) == int(tty) and "--allow-download localai" in done.said
    assert not any(s["kind"] == "local-ai" for s in done.ran[0][0])


def test_a_script_can_name_the_download_it_agrees_to():
    done = install(["--only", "localai", "--yes", "--allow-download", "localai"], isatty=False)
    assert not done.asked and any(s["kind"] == "local-ai" for s in done.ran[0][0])


def test_each_big_one_is_asked_about_separately():
    asked = []
    items = [{"key": "localai", "title": "A", "bytes": 2 * 10 ** 9}, {"key": "hamradio", "title": "B", "bytes": 3 * 10 ** 8}]
    left = a.refused_downloads(items, (), False, True, lambda q: asked.append(q) or ("y" if "A is" in q else ""), lambda s: 0)
    assert len(asked) == 2 and left == ["hamradio"]


def test_nothing_is_asked_when_the_model_is_already_here():
    plan = a.install_plan(["localai"], HERE, dict(STATE, present=("local-ai",)))
    assert a.big_downloads(plan) == []


def test_packages_count_towards_the_size():
    plan = a.install_plan(["hamradio"], HERE, STATE)
    assert a.big_downloads(plan, {"downloads": {"hamradio": 99 * 10 ** 6}}) == []
    assert a.big_downloads(plan, {"downloads": {"hamradio": 10 ** 8}})[0]["key"] == "hamradio"


def test_updating_a_feature_asks_about_a_big_download_too():
    assert a.update_download("hamradio", {"downloads": {"": 99 * 10 ** 6}}) == []
    item, = a.update_download("hamradio", {"downloads": {"": 25 * 10 ** 7}})
    assert "250 MB" in a.big_download_question(item) and "Updating" in item["title"]


def test_apply_settles_the_download_before_it_removes_anything(monkeypatch):
    calls = []
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    monkeypatch.setattr(a, "hardware_facts", lambda: HERE)
    monkeypatch.setattr(a, "plan_package_preview", lambda *_: {"errors": [], "notes": [], "token": "t", "risk": False})
    monkeypatch.setattr(a, "install_command", lambda args: calls.append(("install", args)) or 0)
    monkeypatch.setattr(a, "refused_downloads", lambda *_: calls.append("asked") or ["localai"])
    a.apply_command(["--keep", "app,localai", "--yes"], state=STATE, meta={"features": ["core", "app", "gps"]},
                    remove=lambda args: calls.append("removed") or 0, say=lambda s: None)
    assert calls[:2] == ["asked", "removed"] and "localai" not in calls[2][1][1]


def test_the_app_passes_on_only_what_was_agreed():
    assert features.change_arguments("add", "localai", ["localai"]) == [
        "--install", "--only", "localai", "--allow-download", "localai", "--yes"]
    assert "--allow-download" not in features.change_arguments("remove", "localai", ["localai"])


def test_the_app_reads_the_questions_and_refuses_damaged_ones():
    doc = {"version": 1, "transactions": [], "unavailable": [], "risk": False, "errors": [], "notes": ["x"]}
    doc["token"] = hashlib.sha256(json.dumps([[], []], sort_keys=True).encode()).hexdigest()
    assert parse_package_preview(json.dumps(doc)).downloads == ()
    doc["big_downloads"] = [{"key": "localai", "question": "Big?"}]
    assert parse_package_preview(json.dumps(doc)).downloads == (("localai", "Big?"),)
    doc["big_downloads"] = [{"key": "localai"}]
    assert parse_package_preview(json.dumps(doc)) is None


def test_removing_takes_only_our_two_things_and_as_the_user(tmp_path):
    root = Path(a.local_ai_home(tmp_path))
    (root / "chat-runtime").mkdir(parents=True)
    (root / "models").mkdir()
    (root / "models" / "mine.gguf").write_text("x")
    ran = []
    step = {"path": str(root)}
    assert a._un_local_ai(step, {"user": "u", "home": str(tmp_path)}, lambda *r, **k: ran.append(r[0]) or (0, "", ""))[0] == "done"
    assert ran[0][-1] == str(root / "chat-runtime") and "mine.gguf" not in " ".join(ran[0])
    assert a._un_local_ai({"path": "/"}, {"user": "u", "home": str(tmp_path)}, None)[0] == "failed"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_setup, "HOME", tmp_path)
    monkeypatch.setattr(chat_setup, "RUNTIME", tmp_path / "chat-runtime")
    monkeypatch.setattr(chat_setup, "MODELS", tmp_path / "models")
    monkeypatch.setattr(chat_setup, "memory", lambda: 8 * 10 ** 9)
    monkeypatch.setattr(chat_setup, "FREE", 0)
    return tmp_path


def test_it_refuses_root(home, monkeypatch):
    monkeypatch.setattr(chat_setup.os, "geteuid", lambda: 0)
    with pytest.raises(PermissionError):
        chat_setup.install()


def test_too_little_memory_is_said_and_is_not_a_failure(home, monkeypatch, capsys):
    monkeypatch.setattr(chat_setup.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(chat_setup, "memory", lambda: 10 ** 9)
    assert chat_setup.main(["install"]) == 3 and "4 GB" in capsys.readouterr().err
    step = {"source": "/src"}
    assert a._act_local_ai(step, {"user": "u"}, lambda *r, **k: (3, "", "too small"))[0] == "skipped"


def test_a_failed_build_puts_the_old_engine_back_and_skips_the_model(home, monkeypatch):
    monkeypatch.setattr(chat_setup.os, "geteuid", lambda: 1000)
    old = home / "chat-runtime"
    old.mkdir()
    (old / "keep").write_text("x")
    got = []
    monkeypatch.setattr(chat_setup.speech_setup, "_download", lambda spec, target: got.append(spec[0]))

    def broken(*_args, **_kwargs):
        raise RuntimeError("no compiler")
    monkeypatch.setattr(chat_setup, "_run", broken)
    with pytest.raises(RuntimeError, match="no compiler"):
        chat_setup.install(lambda s: None)
    assert (old / "keep").exists() and chat_setup.MODEL[0] not in got
    assert not list(home.glob(".chat-build-*")) and not (home / "chat-runtime.old").exists()


def test_a_failure_gives_the_cause_and_keeps_the_whole_output(home):
    with pytest.raises(RuntimeError, match="Could not find CMake"):
        chat_setup._run(["sh", "-c", "echo start; echo 'Could not find CMake'; echo 'hint: See above' >&2; exit 1"], 9, "It")
    assert "hint" in (home / "chat-setup.log").read_text()


@pytest.mark.parametrize("cores, ram, jobs", [(4, 16e9, 3), (4, 4e9, 2), (4, 2e9, 1), (1, 1e9, 1)])
def test_the_build_leaves_room_for_the_desktop(cores, ram, jobs):
    assert chat_setup.build_jobs(cores, ram) == jobs


def test_the_window_asks_and_leaves_out_what_was_refused(monkeypatch):
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(a, "plan_package_preview", lambda *_a: {"errors": [], "notes": [], "token": "t"})
    window = a.build_installer_window(state=dict(STATE), facts=HERE, how="sudo")
    try:
        if "localai" not in window.picker.ticked:
            window.picker.toggle("localai")
        window.show_plan("install")
        window.show_preview(window.preview_generation, {"errors": [], "notes": [], "token": "t"})
        assert [d["key"] for d in window.downloads] == ["localai"]
        asked = []
        monkeypatch.setattr(window, "agree_to_download", lambda item: asked.append(item["key"]) and False)
        window.start()
        assert asked == ["localai"] and window.process is None and "localai" not in window.picker.ticked
        assert "left out" in window.how_label.text()
    finally:
        window.close()
        app.processEvents()
