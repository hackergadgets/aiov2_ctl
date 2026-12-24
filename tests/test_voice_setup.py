"""Fetching a voice: pinned, checked, tried, and all or nothing. Every download here is made up."""
import base64
import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.error
import zipfile
from types import SimpleNamespace

import pytest

from ops_agent import voice_setup as setup

SPEAKS = b'{"id": 1, "rate": 16000, "bytes": 4}\nabcd'


def pin(url, data):
    return url, len(data), hashlib.sha256(data).hexdigest()


def pack(files):
    held = io.BytesIO()
    with tarfile.open(fileobj=held, mode="w:bz2") as out:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            out.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("pack/link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        out.addfile(link)
    return held.getvalue()


@pytest.fixture
def kit(tmp_path, monkeypatch):
    """Two small voices that share an engine. `web` is what the internet holds, `ran` the commands that were run."""
    model, other, wheel = b"m" * 5000, pack({"pack/model.onnx": b"k" * 900, "pack/data/a": b"1"}), b"w" * 300
    web = {"https://a.example/cori.onnx": model, "https://a.example/kit.tar.bz2": other, "https://a.example/engine.whl": wheel}
    pins = {url: pin(url, data) for url, data in web.items()}
    monkeypatch.setattr(setup, "ROOT", tmp_path / "voices")
    monkeypatch.setattr(setup, "VOICES", {
        "one": ("eng", "piper", (pins["https://a.example/cori.onnx"],)), "two": ("eng", "kitten", (pins["https://a.example/kit.tar.bz2"],))})
    listed = tmp_path / "packages.json"
    url, size, sha = pins["https://a.example/engine.whl"]
    listed.write_text(json.dumps({"engines": {"eng": [{"name": "engine", "wheels": [
        {"runs": [setup.run_key()], "url": url, "size": size, "sha256": sha}]}]}}))
    monkeypatch.setattr(setup, "PACKAGES", listed)

    class Answer(io.BytesIO):
        pass

    def open_(url):
        kit.got.append(url)
        if isinstance(web[url], Exception):
            raise web[url]
        return Answer(web[url])

    def run(argv, **options):
        kit.ran.append(argv)
        if "venv" in argv:
            home = setup.Path(argv[-1])
            (home / "bin").mkdir(parents=True)
            (home / "bin/python").write_text("#!/bin/sh\n")
            (home / "bin/python").chmod(0o700)
            (home / f"lib/python{sys.version_info[0]}.{sys.version_info[1]}/site-packages").mkdir(parents=True)
        return SimpleNamespace(returncode=0, stdout=kit.speaks if "input" in options else b"", stderr=b"")
    monkeypatch.setattr(setup, "_open", open_)
    kit = SimpleNamespace(web=web, got=[], ran=[], speaks=SPEAKS, run=run, root=tmp_path / "voices")
    kit.add = lambda name, **more: setup.install(name, run=run, **more)
    kit.names = lambda: sorted(p.name for p in kit.root.iterdir()) if kit.root.exists() else []
    return kit


def test_a_voice_brings_its_engine_once_and_both_go_when_the_last_is_removed(kit):
    assert not setup.installed("one") and setup.size("one") == 5300
    moved = []
    kit.add("one", moved=moved.append)
    assert setup.installed("one") and not setup.installed("two") and sum(moved) == 5300
    argv = setup.command("one")
    assert argv[1:4] == ["-I", str(setup.WORKER), "piper"] and argv[0].startswith(str(kit.root)) and argv[0].endswith("venv/bin/python")
    assert setup.size("two") == kit.web["https://a.example/kit.tar.bz2"].__len__()       # the engine is there already
    kit.add("two")
    folder = setup._current("voice-two")
    assert (folder / "model.onnx").read_bytes() == b"k" * 900 and (folder / "data/a").exists() and not (folder / "link").exists()
    assert kit.got.count("https://a.example/engine.whl") == 1
    assert [name for name in kit.names() if name.startswith(".")] == []
    setup.remove("one")
    assert not setup.installed("one") and setup.installed("two")
    setup.remove("two")
    assert kit.names() == []


def test_pip_is_kept_off_the_network_and_checks_the_hash_again(kit):
    kit.add("one")
    pip = next(argv for argv in kit.ran if "pip" in argv)
    assert {"--no-index", "--no-deps", "--require-hashes", "--only-binary=:all:"} <= set(pip)
    assert "/bin/python" in pip[0] and pip[0] != sys.executable             # never the app's own Python


@pytest.mark.parametrize("url", ["https://a.example/cori.onnx", "https://a.example/engine.whl"])
@pytest.mark.parametrize("spoil", [lambda data: b"x" + data[1:], lambda data: data[:-1], lambda data: data + b"x",
                                   lambda data: urllib.error.URLError("offline")], ids=["changed", "short", "long", "offline"])
def test_a_wrong_or_missing_file_is_refused_and_changes_nothing(kit, url, spoil):
    kit.web[url] = spoil(kit.web[url])
    with pytest.raises((ValueError, RuntimeError)):
        kit.add("one")
    assert kit.names() == [] and not setup.installed("one")


def test_a_voice_that_will_not_speak_here_is_not_kept(kit):
    for kit.speaks in (b"", b'{"id": 1, "error": "ImportError"}\n', b'{"id": 1, "rate": 16000, "bytes": 0}\n'):
        with pytest.raises(RuntimeError, match="did not work here"):
            kit.add("one")
        assert kit.names() == []


def test_a_failed_second_voice_leaves_the_first_as_it_was(kit):
    kit.add("one")
    before = kit.names(), setup.command("one")
    kit.web["https://a.example/kit.tar.bz2"] = b"nonsense"
    with pytest.raises(ValueError):
        kit.add("two")
    assert (kit.names(), setup.command("one")) == before


def test_too_little_space_is_said_before_anything_is_fetched(kit, monkeypatch):
    monkeypatch.setattr(setup, "free", lambda: setup.needs_free("one") - 1)
    with pytest.raises(RuntimeError, match="not enough free space"):
        kit.add("one")
    assert kit.got == [] and kit.names() == []


def test_a_download_can_be_stopped(kit):
    seen = []
    with pytest.raises(setup.Stopped):
        kit.add("one", moved=seen.append, stop=lambda: bool(seen))
    assert kit.names() == []


def test_only_one_download_at_a_time_and_never_as_root(kit, monkeypatch):
    with setup.ONE_AT_A_TIME:
        with pytest.raises(RuntimeError, match="Another voice"):
            kit.add("one")
        with pytest.raises(RuntimeError, match="Another voice"):
            setup.remove("one")
    monkeypatch.setattr(setup.os, "geteuid", lambda: 0)
    with pytest.raises(PermissionError):
        kit.add("one")
    assert kit.got == []


def test_an_engine_from_another_python_or_a_folder_of_someone_elses_is_not_used(kit, tmp_path, monkeypatch):
    kit.add("one")
    link = kit.root / "voice-one"
    was = link.readlink()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link.unlink()
    link.symlink_to(elsewhere)
    assert not setup.installed("one")
    link.unlink()
    link.symlink_to(was)
    assert setup.installed("one")
    monkeypatch.setattr(setup.sys, "version_info", (3, 99, 0))
    assert not setup.installed("one")


def test_a_computer_that_is_not_listed_is_told_so(kit, monkeypatch):
    monkeypatch.setattr(setup.platform, "machine", lambda: "riscv64")
    assert "not offered" in setup.unavailable("one")
    with pytest.raises(RuntimeError, match="not offered"):
        kit.add("one")
    assert kit.got == []


def test_a_pack_cannot_write_outside_its_folder(tmp_path):
    for name in ("pack/../../evil", "/evil"):
        path = tmp_path / "bad.tar.bz2"
        path.write_bytes(pack({name: b"x"}))
        with pytest.raises(ValueError, match="path"):
            setup._unpack(path, tmp_path / "out")


def test_the_download_never_leaves_https():
    with pytest.raises(ValueError):
        setup._open("http://a.example/x")
    with pytest.raises(ValueError):
        setup._HttpsOnly().redirect_request(None, None, 302, "", {}, "http://a.example/x")


def test_every_real_pin_is_exact_and_covers_the_uconsole():
    held = json.loads(setup.PACKAGES.read_text())["engines"]
    assert set(held) == {row[0] for row in setup.VOICES.values()}
    for engine, packages in held.items():
        for arch in ("aarch64", "x86_64"):
            for python in ("3.11", "3.12", "3.13", "3.14"):
                assert len(setup.wheels(engine, f"{arch}-{python}")) == len(packages)
        for package in packages:
            assert package["licence"] and re.fullmatch(r"[0-9.]+", package["version"])
            for wheel in package["wheels"]:
                assert wheel["url"].startswith("https://files.pythonhosted.org/") and wheel["url"].endswith(".whl")
                assert re.fullmatch("[0-9a-f]{64}", wheel["sha256"]) and wheel["size"] > 0
    for _engine, _word, files in setup.VOICES.values():
        for url, size, sha in files:
            assert url.startswith("https://") and size > 0 and re.fullmatch("[0-9a-f]{64}", sha) and "/main/" not in url


def test_a_real_private_python_takes_a_small_wheel_with_no_network(tmp_path, monkeypatch):
    """The real venv and pip, with a wheel made here."""
    pytest.importorskip("ensurepip")
    files = {"tiny_voice.py": b"WORD = 'hello'\n", "tiny_voice-1.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: tiny-voice\nVersion: 1.0\n",
             "tiny_voice-1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    record = "".join(f"{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()},{len(data)}\n"
                     for name, data in files.items()) + "tiny_voice-1.0.dist-info/RECORD,,\n"
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as out:
        for name, data in {**files, "tiny_voice-1.0.dist-info/RECORD": record.encode()}.items():
            out.writestr(name, data)
    url = "https://a.example/tiny_voice-1.0-py3-none-any.whl"
    monkeypatch.setattr(setup, "wheels", lambda _engine: [pin(url, held.getvalue())])
    bundle, work = tmp_path / "work/engine", tmp_path / "work"
    bundle.mkdir(parents=True)
    import subprocess
    setup._build_engine("eng", bundle, work, lambda _spec, path: path.write_bytes(held.getvalue()), subprocess.run)
    moved = tmp_path / "moved"
    bundle.rename(moved)                                                    # it is built aside, then moved into place
    said = subprocess.run([setup.engine_python("eng", moved), "-I", "-c", "import tiny_voice; print(tiny_voice.WORD)"], capture_output=True, text=True)
    assert said.stdout == "hello\n"
