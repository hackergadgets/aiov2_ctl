"""Synthetic sysfs routes and ALSA status files only."""
import pytest

from ops_gui import usb_pcm


def attach(root, name, parent):
    card = root / "class/sound" / name
    card.mkdir(parents=True)
    interface = parent / (parent.name + ":1.0")
    interface.mkdir(parents=True)
    (card / "device").symlink_to(interface)
    return card


def status(root, path, text):
    file = root.parent / "proc/asound" / path / "status"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


@pytest.mark.parametrize("text", ["closed", "state: PREPARED", "state: PAUSED", "state: XRUN",
                                  "state: RUNNING_LATE", "state: SETUP\nowner_pid: RUNNING"])
def test_idle_is_not_audio_transfer(tmp_path, text):
    root = tmp_path / "sys"
    parent = root / "devices/usb1/1-1/1-1.2"
    attach(root, "card1", parent)
    status(root, "card1/pcm0c/sub0", text)
    counters = {}
    usb_pcm.sample(parent, root, counters, "5")
    assert counters == {("5", "pcm", "card1"): (0, 0)}


def test_only_mapped_running_streams_count(tmp_path):
    root = tmp_path / "sys"
    parent = root / "devices/usb1/1-1/1-1.2"
    attach(root, "card1", parent)
    attach(root, "card2", parent.with_name("1-1.20"))
    status(root, "card2/pcm0p/sub0", "state: RUNNING")
    status(root, "card1/pcm0c/sub0", "closed")
    status(root, "card1/pcm0c/sub1", "state:  RUNNING\ntrigger_time: 0")
    status(root, "card1/pcm1p/sub0", "state: PAUSED")
    counters = {("5", "urbnum"): (8,)}
    usb_pcm.sample(parent, root, counters, "5")
    assert counters == {("5", "urbnum"): (8,), ("5", "pcm", "card1"): (-1, 0)}
    status(root, "card1/pcm1p/sub0", "state: RUNNING")
    usb_pcm.sample(parent, root, counters, "5")
    assert counters["5", "pcm", "card1"] == (-1, -1)
    status(root, "card1/pcm0c/sub1", "closed")
    usb_pcm.sample(parent, root, counters, "5")
    assert counters["5", "pcm", "card1"] == (0, -1)


def test_disconnected_or_reused_card(tmp_path, monkeypatch):
    root = tmp_path / "sys"
    parent = root / "devices/usb1/1-2"
    counters = {}
    usb_pcm.sample(parent, root, counters, "2")
    assert not counters
    card = attach(root, "card1", parent)
    status(root, "card1/pcm0p/sub0", "state: RUNNING")

    def unplug(pcm):
        (card / "device").unlink()
        return True

    monkeypatch.setattr(usb_pcm, "_running", unplug)
    usb_pcm.sample(parent, root, counters, "2")
    assert not counters
