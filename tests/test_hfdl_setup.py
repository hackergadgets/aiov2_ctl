"""No network, package installation or radio use."""
import io
import json
from types import SimpleNamespace
from pathlib import Path

import pytest

from ops_agent import hfdl_setup as setup


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "ROOT", tmp_path / "local")
    monkeypatch.setattr(setup.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(setup.shutil, "disk_usage", lambda path: SimpleNamespace(free=2**30))
    return setup.ROOT


@pytest.mark.parametrize("root_kind", ["sudo", "pkexec", None])
def test_review(monkeypatch, root_kind):
    report = dict(version=1, token="f"*64, transactions=[{"argv": ["apt-get", "install", "cmake"],
                                                          "changes": {"install": [{"name": "cmake"}]}}] if root_kind else [],
                  root=root_kind, notes=["library changes"], errors=[])
    def run(argv, **kwargs):
        assert argv == [setup.CONTROLLER, "--features", "hfdl-build", "--preview"]
        return SimpleNamespace(returncode=0, stdout=json.dumps(report))
    monkeypatch.setattr(setup.subprocess, "run", run)
    details, command = setup.preview()
    for name, version, rev, _, digest in setup.SOURCES:
        assert setup._url(name, rev) in details and version in details and digest in details
    assert "library changes" in details
    if root_kind:
        assert command[0] == "/usr/bin/" + root_kind
        assert command[-1] == "--approve-plan=" + "f"*64
    else:
        assert not command
    report["errors"] = ["no space"]
    with pytest.raises(RuntimeError, match="no space"):
        setup.preview()


def test_corrupt_source_is_never_extracted(root, monkeypatch):
    stream = io.BytesIO(bytes(setup.SOURCES[0][3]))
    stream.geturl = lambda: "https://example.invalid"
    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda *a, **kw: stream)
    with pytest.raises(ValueError, match="checksum"):
        setup.install([])
    assert not list(root.iterdir())


def test_only_a_successful_build_replaces_the_previous_binary(root, monkeypatch):
    def build(work, target):
        for name in ("bin/dumphfdl", "lib/libacars-2.so.2"):
            path = target / name
            path.parent.mkdir()
            path.write_bytes(b"fixture")
            path.chmod(0o700)
    monkeypatch.setattr(setup, "_build", build)
    path = setup.install([])
    assert Path(path).is_file() and setup.local_binary() == path
    def broken(work, target):
        raise RuntimeError("failed smoke test")
    monkeypatch.setattr(setup, "_build", broken)
    with pytest.raises(RuntimeError, match="smoke"):
        setup.install([])
    assert setup.local_binary() == path
    with pytest.raises(ValueError, match="Review"):
        setup.install(["unreviewed"])
    monkeypatch.setattr(setup.os, "geteuid", lambda: 0)
    with pytest.raises(PermissionError):
        setup.install([])


def test_disabled_soapy_cannot_publish(root, monkeypatch):
    monkeypatch.setattr(setup, "_source", lambda work, spec: work / spec[0])
    monkeypatch.setattr(setup, "_run", lambda *args: "soapysdr: requested: ON, enabled: FALSE")
    with pytest.raises(RuntimeError, match="SoapySDR"):
        setup.install([])
    assert not setup.local_binary()
