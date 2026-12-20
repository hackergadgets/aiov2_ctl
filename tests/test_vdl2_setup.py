"""Exercise setup without touching the system or opening a receiver."""
import io
from pathlib import Path

import pytest

from ops_agent import vdl2_setup as setup


@pytest.fixture
def root(monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "ROOT", tmp_path / "local")
    monkeypatch.setattr(setup.os, "geteuid", lambda: 1000)
    return setup.ROOT


def test_review(root, monkeypatch):
    def review(kind, label):
        assert kind == "vdl2-build"
        return ["Plan"], []
    monkeypatch.setattr(setup.common, "review_packages", review)
    details, command = setup.preview()
    assert not command and str(root) in details
    for name, version, revision, _, digest in setup.SOURCES:
        assert all(value in details for value in (name, version, revision, digest))
    with pytest.raises(ValueError, match="Review"):
        setup.install(["sudo", "unreviewed"])


def test_bad_source(root, monkeypatch):
    stream = io.BytesIO(bytes(setup.SOURCES[1][3]))
    stream.geturl = lambda: "https://example.invalid"
    monkeypatch.setattr(setup.common.urllib.request, "urlopen", lambda *a, **kw: stream)
    with pytest.raises(ValueError, match="checksum"):
        setup.common._source(root.parent, setup.SOURCES[1])
    assert not setup.local_binary()


def test_receiver_and_playback_required(root, monkeypatch):
    monkeypatch.setattr(setup.common, "_source", lambda work, spec: work / spec[0])
    def run(argv, env, timeout=None):
        if "--version" in argv:
            return "dumpvdl2 2.7.0 (libacars 2.2.3)"
        if "--iq-file" in argv:
            assert not any(Path(argv[2]).read_bytes())
            raise RuntimeError("playback")
        return "librtsdr: requested: ON, enabled: " + enabled
    monkeypatch.setattr(setup.common, "_run", run)
    for enabled, error in (("FALSE", "RTL-SDR"), ("TRUE", "playback")):
        with pytest.raises(RuntimeError, match=error):
            setup.install([])
        assert not setup.local_binary() and not list(root.iterdir())
