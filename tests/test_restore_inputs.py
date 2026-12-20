import os
import subprocess
import sys

import pytest

import aiov2_ctl
from aio_controller import status
from ops_gui import radio_snapshot


@pytest.mark.parametrize("controller", [status, aiov2_ctl])
@pytest.mark.parametrize("damage", ["link", "dangling", "deep", "large"])
def test_uncertain_restore_data_is_never_reported_off_or_verified(controller, damage, tmp_path, monkeypatch):
    marker = tmp_path / "state"
    target = tmp_path / "target"
    if damage == "link":
        target.write_text('{"before":{"mesh":false,"lora":false}}')
    if damage in ("link", "dangling"):
        marker.symlink_to(target)
    elif damage == "deep":
        marker.write_text("[" * 5000 + "]" * 5000)
    else:
        marker.write_text('{"before":{"mesh":false,"lora":false}}' + " " * 1048576)
    monkeypatch.setattr(controller, "RADIO_SILENCE_PATH", str(marker))
    monkeypatch.setattr(controller, "radio_silence_snapshot", lambda: {"lora": False, "mesh": False})
    result = controller.radio_silence_status()
    assert result["engaged"] and not result["silent"]
    assert "restore data" in result["unknown"]
    assert radio_snapshot.radio_silent(marker)
    with pytest.raises((OSError, ValueError)):
        controller.load_radio_silence()


def test_restore_pipe_cannot_block_status(tmp_path):
    marker = tmp_path / "state"
    os.mkfifo(marker)
    subprocess.run([sys.executable, "-B", "-c", """
import sys, aiov2_ctl
from aio_controller import status
for ctl in (aiov2_ctl, status):
    ctl.RADIO_SILENCE_PATH = sys.argv[1]
    ctl.radio_silence_snapshot = lambda: {}
    assert ctl.radio_silence_status()["unknown"] == ["restore data"]
""", str(marker)], timeout=6, check=True)
