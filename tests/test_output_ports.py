"""Synthetic /sys and /proc only."""
import pytest

from ops_gui.output_ports import sample


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")


ACTIVE = {("output", "pcm"): (0, -1)}
ANALOGUE = {("output", "pcm", "analogue"): (0, -1)}


def test_jack_and_playback_are_independent(tmp_path):
    root = tmp_path / "sys"
    card = tmp_path / "proc/asound/card4"
    status = card / "pcm1p/sub0/status"
    plug = root / "class/extcon/extcon0/state"
    assert sample(root) == {}
    put(card / "id", "RP1AudioOut")
    put(status, "closed")
    assert sample(root) == {}
    put(status, "state: RUNNING\ntrigger_time: 123")
    assert sample(root) == {"audio": ANALOGUE}
    put(plug, "HEADPHONE=1\nMICROPHONE=0")
    assert sample(root) == {"audio": ACTIVE}
    put(status, "state: PAUSED")
    assert sample(root) == {"audio": {}}
    put(plug, "HEADPHONE=0\nMICROPHONE=1")
    put(status, "state: RUNNING")
    assert sample(root) == {}


@pytest.mark.parametrize("card,pcm,state", [
    ("RP1AudioOut", "pcm0c", "RUNNING"), ("vc4hdmi0", "pcm0p", "RUNNING"),
    ("Device", "pcm0p", "RUNNING"), ("RP1AudioOut", "pcm0p", "PREPARED"),
    ("RP1AudioOut", "pcm0p", "XRUN"), ("RP1AudioOut", "pcm0p", "RUNNING?")])
def test_unrelated_or_idle_streams(tmp_path, card, pcm, state):
    base = tmp_path / "proc/asound/card1"
    put(base / "id", card)
    put(base / pcm / "sub0/status", f"state: {state}")
    assert sample(tmp_path / "sys") == {}


def test_headphone_switch_and_sysfs_card_id(tmp_path):
    root = tmp_path / "sys"
    plug = root / "class/switch/h2w/state"
    put(plug, "2")
    assert sample(root) == {"audio": {}}
    put(root / "class/sound/card3/id", "Headphones")
    put(tmp_path / "proc/asound/card3/pcm0p/sub1/status", "state: RUNNING")
    assert sample(root) == {"audio": ACTIVE}
    put(plug, "0")
    assert sample(root) == {}


def test_hdmi_link_and_enabled_output(tmp_path):
    root = tmp_path / "sys"
    first = root / "class/drm/card2-HDMI-A-1"
    second = root / "class/drm/card2-HDMI-A-2"
    put(first / "status", "disconnected")
    put(second / "status", "connected")
    assert sample(root) == {"hdmi": {}}
    put(second / "enabled", "disabled")
    assert sample(root) == {"hdmi": {}}
    put(second / "enabled", "enabled")
    assert sample(root) == {"hdmi": ACTIVE}
    for status in ("connected", "unknown"):
        put(first / "status", status)
        assert sample(root) == {}
    put(second / "status", "disconnected")
    put(first / "status", "disconnected")
    assert sample(root) == {}
