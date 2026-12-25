"""Meshtastic by itself, from its own source, with the board's radio when none is set up."""
import pytest

from aio_controller import extras, gpio, install

MESH = extras.EXTRAS_BY_KEY["meshtasticd"]
PI = "Raspberry Pi Compute Module 5"


@pytest.mark.parametrize("release,folder", [("bookworm", "Debian_12"), ("trixie", "Debian_13"), ("kali", "Debian_13")])
def test_its_source_is_a_flat_one_for_each_release(tmp_path, release, folder):
    plan = extras.extra_plan(MESH, release, "arm64", tmp_path)
    assert not plan.problem and f"/beta/{folder}/\nSuites: /\nArch" in plan.source_text and "Components" not in plan.source_text
    assert "--no-remove" in plan.commands[-1] and plan.commands[-1][-1] == "meshtasticd"


def test_a_source_that_is_already_there_is_used(tmp_path):
    (tmp_path / "sources.list.d").mkdir()
    (tmp_path / "sources.list.d/network:Meshtastic:beta.list").write_text(
        "deb http://download.opensuse.org/repositories/network:/Meshtastic:/beta/Debian_13/ /\n")
    assert not extras.extra_plan(MESH, "trixie", "arm64", tmp_path).source_path


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(gpio, "_found_chip", ["gpiochip0"])
    (tmp_path / "config.d").mkdir()
    (tmp_path / "config.yaml").write_text("Lora:\n  Module: auto\n#  Module: sx1262\nGPS:\n")
    return tmp_path


def finish(folder, was_here=False, board=PI):
    calls = []
    return extras.finish_meshtasticd(was_here, folder, board, lambda argv, **_k: calls.append(argv) or 0), calls


def test_a_new_one_gets_the_boards_radio_and_stays_off(folder):
    words, calls = finish(folder)
    text = (folder / "config.d/aiov2-lora.yaml").read_text()
    assert "  Module: sx1262\n" in text and "  spidev: spidev1.0\n" in text and "gpiochip" not in text
    assert calls == [["systemctl", "disable", "--now", "meshtasticd.service"]] and "not running" in words


def test_the_chip_is_named_when_it_is_not_the_first(folder, monkeypatch):
    monkeypatch.setattr(gpio, "_found_chip", ["gpiochip4"])
    finish(folder)
    assert "  gpiochip: 4\n" in (folder / "config.d/aiov2-lora.yaml").read_text()


@pytest.mark.parametrize("name", ["config.yaml", "config.d/mine.yaml"])
def test_a_radio_somebody_chose_is_left_alone(folder, name):
    (folder / name).write_text("Lora:\n  Module: sx1268  # mine\n")
    words, _ = finish(folder)
    assert not (folder / "config.d/aiov2-lora.yaml").exists() and "left as they are" in words


def test_one_that_was_here_already_is_not_touched(folder):
    words, calls = finish(folder, was_here=True)
    assert not (folder / "config.d/aiov2-lora.yaml").exists() and not calls and "not running" not in words


def test_another_computer_is_given_no_radio(folder):
    words, _ = finish(folder, board="")
    assert not (folder / "config.d/aiov2-lora.yaml").exists() and "No radio" in words


def test_the_older_command_keeps_or_replaces_this_source_and_never_doubles_it(tmp_path, monkeypatch):
    for name in ("sources.list.d", "keyrings", "trusted.gpg.d"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(install, "meshtastic_repo_dir", lambda *a, **k: "Debian_13")
    plan = extras.extra_plan(MESH, "trixie", "arm64", tmp_path)
    ours = tmp_path / "sources.list.d/aiov2-extra-meshtasticd.sources"
    ours.write_text(plan.source_text)
    (tmp_path / "keyrings/aiov2-extra-meshtasticd.asc").write_text("key")
    assert install.ensure_meshtastic_repo(tmp_path) is False and ours.exists()
    legacy = tmp_path / "sources.list.d/network:Meshtastic:beta.list"
    legacy.write_text("deb http://download.opensuse.org/repositories/network:/Meshtastic:/beta/Debian_13/ /\n")

    class Done:
        stdout = b"key"
    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k: Done)
    assert install.ensure_meshtastic_repo(tmp_path) is True
    assert not ours.exists() and not legacy.exists()
    assert (tmp_path / "sources.list.d/network_Meshtastic_beta.sources").exists()
