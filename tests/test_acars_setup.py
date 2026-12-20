"""Exercise setup without touching the system or opening a receiver."""
import io
from pathlib import Path

import pytest

from ops_agent import acars_setup as setup


@pytest.fixture
def root(monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "ROOT", tmp_path / "local")
    monkeypatch.setattr(setup.os, "geteuid", lambda: 1000)
    return setup.ROOT


def test_review(root, monkeypatch):
    def review(kind, label):
        assert kind == "acars-build"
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


def test_failed_playback_cannot_publish(root, monkeypatch):
    def source(work, spec):
        if spec[0] == "acarsdec":
            (work / "soundfile.c").write_text("if (nbi == 0) {\n\t\t\treturn -1;")
        return work

    def run(argv, env, timeout=None):
        if "-f" in argv:
            with setup.wave.open(argv[-1], "rb") as audio:
                assert audio.getframerate() == audio.getnframes() == 12500
                assert audio.readframes(12500) == bytes(25000)
            assert "sf_error(insnd)" in Path(argv[-1]).with_name("soundfile.c").read_text()
            raise RuntimeError("playback failed")
        return "Using libacars and Using libsnd"

    monkeypatch.setattr(setup.common, "_source", source)
    monkeypatch.setattr(setup.common, "_run", run)
    with pytest.raises(RuntimeError, match="playback failed"):
        setup.install([])
    assert not setup.local_binary() and not list(root.iterdir())
