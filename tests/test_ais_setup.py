"""Exercise setup without touching the system or opening a receiver."""
import io
from pathlib import Path

import pytest

from ops_agent import ais_setup as setup


@pytest.fixture
def root(monkeypatch, tmp_path):
    monkeypatch.setattr(setup, "ROOT", tmp_path / "local")
    monkeypatch.setattr(setup.os, "geteuid", lambda: 1000)
    return setup.ROOT


def test_review(root, monkeypatch):
    def review(kind, label):
        assert kind == "ais-build"
        return ["Plan"], []
    monkeypatch.setattr(setup.common, "review_packages", review)
    details, command = setup.preview()
    assert not command and str(root) in details
    for name, version, revision, _, digest in setup.SOURCES:
        assert all(value in details for value in (name, version, revision, digest))
    with pytest.raises(ValueError, match="Review"):
        setup.install(["sudo", "unreviewed"])


def test_bad_source(root, monkeypatch):
    stream = io.BytesIO(bytes(setup.SOURCES[0][3]))
    stream.geturl = lambda: "https://example.invalid"
    monkeypatch.setattr(setup.common.urllib.request, "urlopen", lambda *a, **kw: stream)
    with pytest.raises(ValueError, match="checksum"):
        setup.common._source(root.parent, setup.SOURCES[0])
    assert not setup.local_binary()


def test_private_build_checks_radio_and_offline_playback(root, monkeypatch):
    assert "jvde-github/AIS-catcher" in setup.common._url("AIS-catcher", setup.SOURCES[0][2])
    monkeypatch.setattr(setup.common, "_source", lambda work, spec: work)
    def run(argv, env, timeout=None):
        if "-S" in argv:
            assert {"-DRTLSDR=ON", "-DAPI=OFF", "-DDELIVERY=OFF", "-DWEBVIEWER=OFF"} <= set(argv)
            return "RTLSDR: found -" if enabled else "RTLSDR: not found"
        if "-r" in argv:
            assert argv[1:3] == ["-r", "CU8"]
            assert set(Path(argv[3]).read_bytes()) == {128}
            assert argv[4:] == ["-s", "288000", "-o", "1"]
            if failed:
                raise RuntimeError("playback failed")
            binary = Path(argv[0])
            binary.parent.mkdir()
            binary.write_bytes(b"fixture")
            binary.chmod(0o700)
        return ""
    monkeypatch.setattr(setup.common, "_run", run)
    enabled, failed = False, False
    with pytest.raises(RuntimeError, match="RTL-SDR"):
        setup.install([])
    assert not setup.local_binary()
    enabled = True
    previous = setup.install([])
    assert previous == setup.local_binary()
    failed = True
    with pytest.raises(RuntimeError, match="playback"):
        setup.install([])
    assert setup.local_binary() == previous
