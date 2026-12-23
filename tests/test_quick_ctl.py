"""The app keeps a compiled copy of aiov2_ctl, and must never run an out of date or damaged one."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ops_agent import quick_ctl

SOURCE = """#!/usr/bin/python3
import dataclasses, sys
@dataclasses.dataclass
class Word:
    text: str = "%s"
def main():
    print(Word().text, __name__, __file__ == sys.argv[0], sys.path[0], sys.argv[1:])
    sys.exit(3)
if __name__ == "__main__":
    main()
"""


@pytest.fixture
def program(tmp_path, monkeypatch):
    path = tmp_path / "bin" / "aiov2_ctl"
    path.parent.mkdir()
    path.write_text(SOURCE % "one")
    path.chmod(0o755)
    monkeypatch.setenv("PATH", str(path.parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(quick_ctl.os, "geteuid", lambda: 1000)
    return path


def run(*args):
    done = subprocess.run(quick_ctl.argv(*args), capture_output=True, text=True, timeout=60)
    assert done.returncode == 3, done.stderr
    return done.stdout.strip()


def kept(program):
    return list((program.parents[1] / "cache" / "aiov2_ctl").iterdir())


def test_it_behaves_like_the_command_and_keeps_one_private_copy(program):
    want = subprocess.run([sys.executable, str(program), "--status", "x y"], capture_output=True, text=True).stdout.strip()
    assert run("--status", "x y") == want == f"one __main__ True {program.parent} ['--status', 'x y']"
    (copy,) = kept(program)
    before = copy.stat().st_mtime_ns
    assert copy.stat().st_mode & 0o777 == 0o600
    assert run("--status", "x y") == want and copy.stat().st_mtime_ns == before


def test_an_update_or_a_damaged_copy_is_compiled_again(program):
    assert run().startswith("one ")
    program.write_text(SOURCE % "two")                  # the same length, as an update can be
    assert run().startswith("two ")
    (copy,) = kept(program)
    for junk in (b"", b"junk", copy.read_bytes()[:200]):
        copy.write_bytes(junk)
        assert run().startswith("two ")


def test_a_cache_that_cannot_be_written_does_not_matter(program, monkeypatch, tmp_path):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "file"))
    assert run().startswith("one ")


def test_the_plain_command_is_used_when_this_cannot_help(program, monkeypatch):
    assert quick_ctl.argv("--status")[2:] == [str(program), "--status"]
    monkeypatch.setattr(quick_ctl.os, "geteuid", lambda: 0)
    assert quick_ctl.argv("--status") == ["aiov2_ctl", "--status"]
    monkeypatch.setattr(quick_ctl.os, "geteuid", lambda: 1000)
    program.write_text("#!/bin/sh\necho hi\n")
    assert quick_ctl.argv("--status") == ["aiov2_ctl", "--status"]
    monkeypatch.setenv("PATH", "/nowhere")
    assert quick_ctl.argv("--status") == ["aiov2_ctl", "--status"]


def test_it_runs_the_real_controller(program, monkeypatch, tmp_path):
    real = Path(__file__).resolve().parents[1] / "aiov2_ctl.py"
    program.write_text(real.read_text(encoding="utf-8"), encoding="utf-8")
    for _ in range(2):
        done = subprocess.run(quick_ctl.argv("--version"), capture_output=True, text=True, timeout=60)
        assert done.returncode == 0 and "controller SHA-256" in done.stdout, done.stderr
