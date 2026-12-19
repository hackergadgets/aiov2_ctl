"""Exercise the isolated one-shot chat worker without importing a real HTTP client."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from ops_gui import local_chat


_FAKE = """
import json
from pathlib import Path

def profile(path):
    return json.loads(Path(path).read_text())

def reply(endpoint, model, question):
    with Path("calls").open("a") as log:
        print(json.dumps([endpoint, model, question]), file=log)
    return "fixture reply"
"""

_DECOY = """
from pathlib import Path
Path("decoy-loaded").touch()
raise AssertionError("unexpected import")
"""


@pytest.fixture
def worker(tmp_path):
    root = tmp_path / "installed app"
    root.mkdir()
    cwd = tmp_path / "untrusted"
    cwd.mkdir()
    (cwd / "chat_remote.py").write_text(_DECOY)
    sibling = root / "chat_remote.py"
    sibling.write_text(_FAKE)
    script = root / "local_chat.py"
    marker = tmp_path / "silence.json"
    source = Path(local_chat.__file__).read_text()
    real_marker = "/usr/local/share/aiov2_ctl/radio-silence.json"
    assert real_marker in source
    script.write_text(source.replace(real_marker, str(marker)))
    profile = tmp_path / ".local/share/aiov2_ctl/models/test.remote.json"
    profile.parent.mkdir(parents=True)
    settings = {"endpoint": "https://example.invalid/v1/chat/completions", "model": "test-1"}
    profile.write_text(json.dumps(settings))
    payload = dict(settings, profile=str(profile), stamp=local_chat._model_stamp(profile),
                   question="Only this question")
    calls = cwd / "calls"

    def run():
        result = subprocess.run(
            [sys.executable, "-I", str(script), "--https-once"], cwd=cwd,
            env=dict(os.environ, HOME=str(tmp_path), PYTHONPATH=str(cwd)),
            input=json.dumps(payload), capture_output=True, text=True, timeout=10, check=False,
        )
        assert not (cwd / "decoy-loaded").exists()
        return result

    return SimpleNamespace(run=run, sibling=sibling, cwd=cwd, marker=marker, payload=payload,
                           profile=profile, calls=calls)


def test_isolated_worker_uses_only_the_sibling(worker):
    result = worker.run()
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == "fixture reply"
    assert json.loads(worker.calls.read_text()) == [
        worker.payload[key] for key in ("endpoint", "model", "question")
    ]


@pytest.mark.parametrize("case", [
    "missing sibling", "linked sibling", "silence", "dangling silence", "changed stamp",
    "missing stamp", "endpoint mismatch", "model mismatch", "deleted profile",
    "outside folder", "extra history", "linked profile",
])
def test_isolated_worker_refuses_before_sending(worker, case):
    if case in ("missing sibling", "linked sibling"):
        worker.sibling.unlink()
        if case == "linked sibling":
            worker.sibling.symlink_to(worker.cwd / "chat_remote.py")
    elif case == "silence":
        worker.marker.write_text("damaged")
    elif case == "dangling silence":
        worker.marker.symlink_to(worker.cwd / "missing")
    elif case == "changed stamp":
        worker.profile.write_text(worker.profile.read_text() + " ")
    elif case == "missing stamp":
        del worker.payload["stamp"]
    elif case == "endpoint mismatch":
        worker.payload["endpoint"] = "https://other.invalid/v1/chat/completions"
    elif case == "model mismatch":
        worker.payload["model"] = "other"
    elif case == "deleted profile":
        worker.profile.unlink()
    elif case == "outside folder":
        other = worker.profile.rename(worker.cwd / worker.profile.name)
        worker.payload.update(profile=str(other), stamp=local_chat._model_stamp(other))
    elif case == "extra history":
        worker.payload["messages"] = [{"role": "user", "content": "Local exchange"}]
    elif case == "linked profile":
        other = worker.profile.rename(worker.cwd / worker.profile.name)
        worker.profile.symlink_to(other)
        worker.payload["stamp"] = local_chat._model_stamp(other)
    result = worker.run()
    assert result.returncode == 2
    assert not worker.calls.exists()
    assert worker.payload["question"] not in result.stdout + result.stderr
