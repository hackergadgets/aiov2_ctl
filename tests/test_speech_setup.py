"""A speech install stays local to its user and publishes a tested pair or nothing."""
import hashlib
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import speech_setup as setup, transcribe as tr


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "ROOT", tmp_path / "speech")
    monkeypatch.setattr(setup.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(setup, "missing_packages", lambda: [])
    monkeypatch.setattr(setup.shutil, "disk_usage", lambda _: SimpleNamespace(free=2 ** 31))
    monkeypatch.setattr(setup, "MODEL", ("https://example.invalid", 5, ""))
    monkeypatch.setattr(setup, "_download", lambda spec, file: file.write_bytes(b"model"))

    def build(work):
        tool = work / "tool"
        tool.write_bytes(b"stub")
        return tool, work / "sample.wav"

    monkeypatch.setattr(setup, "_build", build)
    monkeypatch.setattr(tr, "_recognise", Mock(return_value=[(0, 1, "checked")]))
    return setup.ROOT


@pytest.mark.parametrize("body", [b"ok", b"x", b"no", b"excess"])
def test_download_only_accepts_expected_content(tmp_path, monkeypatch, body):
    response = BytesIO(body)
    response.geturl = lambda: "https://example.invalid"
    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda *a, **kw: response)
    spec = (response.geturl(), 2, hashlib.sha256(b"ok").hexdigest())
    if body == b"ok":
        setup._download(spec, tmp_path / "model")
        assert (tmp_path / "model").read_bytes() == b"ok"
    else:
        with pytest.raises(ValueError):
            setup._download(spec, tmp_path / "model")


@pytest.mark.parametrize("stage", ["download", "build", "test"])
def test_failure_keeps_previous_pair(local, monkeypatch, stage):
    setup.install()
    original = setup.installed()
    assert original and tr._recognise.call_count == 1
    if stage == "test":
        tr._recognise.side_effect = tr.TranscribeError("failed")
    else:
        monkeypatch.setattr(setup, "_" + stage, Mock(side_effect=tr.TranscribeError("failed")))
    with pytest.raises(tr.TranscribeError):
        setup.install()
    assert setup.installed() == original
    assert not list(local.glob(".build-*"))


def test_no_implicit_install_and_explicit_cli(local, tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "find_tool", lambda *a: None)
    monkeypatch.delenv("AIO_WHISPER_MODEL", raising=False)
    recording = tmp_path / "sample.wav"
    recording.write_bytes(b"stub")
    with pytest.raises(tr.SpeechSetupRequired):
        tr.transcribe(recording)
    assert not local.exists()
    assert tr.main(["--install", "file"]) == 2
    assert not local.exists()
    assert tr.main(["--install"]) == 0
    monkeypatch.setattr(tr, "prepare_wav", Mock())
    tr.transcribe(recording)
    tool, model = setup.installed()
    assert tr._recognise.call_args.args[0][:3] == [tool, "-m", model]


def test_refuse_root_or_missing_packages_before_download(local, monkeypatch):
    monkeypatch.setattr(setup.os, "geteuid", lambda: 0)
    with pytest.raises(PermissionError):
        setup.install()
    monkeypatch.setattr(setup.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(setup, "missing_packages", lambda: ["cmake"])
    with pytest.raises(RuntimeError, match="cmake"):
        setup.install()
    assert not local.exists()


def test_controller_preview_restricts_elevation_and_handles_changed_plan(monkeypatch):
    import json
    token = "a"*64
    report = {"version": 1, "token": token, "root": "pkexec", "notes": ["Install cmake"],
              "errors": [], "transactions": [{}]}
    runner = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(report)))
    monkeypatch.setattr(setup.subprocess, "run", runner)
    install = Mock()
    monkeypatch.setattr(setup, "install", install)
    details, command = setup.package_review()
    assert details == "Install cmake"
    assert command == ["/usr/bin/pkexec", setup.CONTROLLER, "--features", "speech-build", "--approve-plan=" + token]
    runner.return_value = SimpleNamespace(returncode=1, stdout="Plan changed", stderr="")
    with pytest.raises(RuntimeError, match="Plan changed"):
        setup.install_reviewed(command)
    install.assert_not_called()
    runner.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(dict(report, root="bad")))
    with pytest.raises(RuntimeError, match="authentication"):
        setup.package_review()
    runner.return_value = SimpleNamespace(returncode=1, stdout=json.dumps(dict(report, errors=["Connect power"])))
    with pytest.raises(RuntimeError, match="Connect power"):
        setup.package_review()
    install.assert_not_called()
