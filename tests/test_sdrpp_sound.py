"""Giving SDR++ its sound output on Debian 13 (#549). A temporary home and fake processes: no real SDR++ is touched."""
import json
import os
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import aiov2_ctl as a
from ops_gui import sdr_owner as gui

SDRPP = {"pid": 9, "ppid": 1, "name": "sdrpp", "args": ["sdrpp"]}


@pytest.fixture
def home(tmp_path, monkeypatch):
    modules = tmp_path / "plugins"
    modules.mkdir()
    (modules / "linux_pulseaudio_sink.so").write_bytes(b"")
    config = tmp_path / ".config/sdrpp-brown/config.json"
    config.parent.mkdir(parents=True)
    conf = {"modulesDirectory": str(modules), "moduleInstances": {
        "Audio Sink": {"enabled": True, "module": "audio_sink"}, "Radio": "radio"},
        "streams": {"Radio": {"volume": 0.1, "sink": "Audio"}}, "place": "\u00e9"}
    config.write_text(json.dumps(conf), encoding="utf-8")
    config.chmod(0o600)
    running = []
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(a, "read_os_release", lambda: {"ID": "debian", "VERSION_ID": "13"})
    monkeypatch.setattr(a, "sdr_process_list", lambda: list(running))
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    return NS(config=config, conf=conf, running=running, modules=modules,
              backups=lambda: sorted(config.parent.glob("config.json.aio-backup-*")))


def test_it_shows_first_then_adds_one_module_and_keeps_a_copy(home, capsys):
    before = home.config.read_bytes()
    assert a.sdrpp_sound_offer()
    assert a.sdrpp_sound_command([]) == 0
    said = capsys.readouterr().out
    assert "Nothing has been changed" in said and "linux_pulseaudio_sink" in said
    assert home.config.read_bytes() == before and not home.backups()
    assert a.sdrpp_sound_command(["--yes"]) == 0
    now = json.loads(home.config.read_text(encoding="utf-8"))
    assert now["moduleInstances"].pop("PulseAudio Sink") == {"enabled": True, "module": "linux_pulseaudio_sink"}
    assert now == home.conf and home.config.stat().st_mode & 0o777 == 0o600
    (copy,) = home.backups()
    assert copy.read_bytes() == before and copy.stat().st_mode & 0o777 == 0o600
    assert "pick PulseAudio under Sinks" in capsys.readouterr().out
    assert a.sdr_sound_note() == "" and not a.sdrpp_sound_offer()
    assert a.sdrpp_sound_command(["--yes"]) == 0 and len(home.backups()) == 1            # nothing left to do


@pytest.mark.parametrize("what, words", [
    ("running", "Close it first"), ("no module", "does not have the module"), ("no config", "Open it once"),
    ("broken", "could not be understood"), ("odd", "could not be understood"), ("taken", "already has something")])
def test_it_refuses_and_changes_nothing(home, capsys, what, words):
    if what == "running":
        home.running.append(SDRPP)
    elif what == "no module":
        (home.modules / "linux_pulseaudio_sink.so").unlink()
    elif what == "no config":
        home.config.unlink()
    elif what == "taken":
        home.conf["moduleInstances"]["PulseAudio Sink"] = {"enabled": True, "module": "other"}
        home.config.write_text(json.dumps(home.conf))
    else:
        home.config.write_text("{" if what == "broken" else '{"moduleInstances": [], "modulesDirectory": "/x"}')
    before = home.config.read_bytes() if home.config.exists() else None
    assert not a.sdrpp_sound_offer()
    assert a.sdrpp_sound_command(["--yes"]) == 1
    err = capsys.readouterr().err
    assert words in err and "Nothing was changed" in err
    assert (home.config.read_bytes() if home.config.exists() else None) == before and not home.backups()


def test_opening_sdrpp_at_the_last_moment_or_a_failed_write_changes_nothing(home, monkeypatch, capsys):
    before, looks = home.config.read_bytes(), [[], [SDRPP]]
    monkeypatch.setattr(a, "sdr_process_list", lambda: looks.pop(0))
    assert a.sdrpp_sound_command(["--yes"]) == 1 and "just been opened" in capsys.readouterr().err
    monkeypatch.setattr(a, "sdr_process_list", list)
    monkeypatch.setattr(a, "_atomic_write", Mock(side_effect=OSError("disk full")))
    assert a.sdrpp_sound_command(["--yes"]) == 1 and "disk full" in capsys.readouterr().err
    assert home.config.read_bytes() == before


def test_not_as_root_not_elsewhere_and_usage(home, monkeypatch, capsys):
    monkeypatch.setattr(a, "read_os_release", lambda: {"ID": "debian", "VERSION_ID": "12"})
    assert not a.sdrpp_sound_offer() and a.sdrpp_sound_command(["--yes"]) == 0 and not home.backups()
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    assert a.sdrpp_sound_command(["--yes"]) == 1 and "without sudo" in capsys.readouterr().err
    assert a.sdrpp_sound_command(["now"]) == 2


def test_the_settings_written_last_are_the_ones_in_use(home, tmp_path):
    other = tmp_path / ".config/sdrpp/config.json"
    other.parent.mkdir()
    other.write_text("{}")
    os.utime(other, (1, 1))
    assert a.sdrpp_config() == home.config
    os.utime(home.config, (0, 0))
    assert a.sdrpp_config() == other


# ---- the app's question
PLAN = {"stops": [], "app": False, "lines": ["Opens SDR++."], "after": "", "problem": "", "note": "By hand.", "sound": True}


def hand_over(answers, wrong=""):
    done, asked, said = [], [], []

    def ask_with(args, timeout=20):
        done.append(args[1])
        return True, json.dumps(PLAN) if args[1] == "--json" else ""

    win = NS(ask=lambda text: (asked.append(text), answers.pop(0))[1], say=lambda text, *_: said.append(text), pages={},
             auto_rails=set())
    gui.choose(win, "sdrpp", None, ask_with, lambda work, then: then(work()),
               lambda: (done.append("sound"), wrong)[1])
    return done, asked, said


def test_the_app_asks_about_the_sound_and_adds_it_before_opening():
    done, asked, said = hand_over([True, True])
    assert done == ["--json", "sound", "--yes"] and "By hand." not in asked[0] and asked[1] == gui.SOUND
    assert said == ["SDR++ has the dongle now. Pick PulseAudio under Sinks."]


def test_no_to_the_sound_still_hands_over_and_a_failure_is_said():
    assert hand_over([True, False])[0] == ["--json", "--yes"]
    assert hand_over([False])[0] == ["--json"]
    assert hand_over([True, True], "SDR++ was not changed: disk full")[2] == [
        "SDR++ has the dongle now. SDR++ was not changed: disk full"]


def test_the_command_the_app_runs():
    run = Mock(return_value=NS(returncode=0, stdout="Added.", stderr=""))
    assert gui.add_sound(run) == "" and run.call_args.args[0] == ["aiov2_ctl", "--sdrpp-sound", "--yes"]
    assert gui.add_sound(Mock(return_value=NS(returncode=1, stdout="", stderr="a\nClose it first."))) == "Close it first."
    assert "gone" in gui.add_sound(Mock(side_effect=OSError("gone")))
