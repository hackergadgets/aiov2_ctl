from pathlib import Path

import pytest

from ops_gui import gamepad_mapping as pad, steam_check

GUID = "03000000af1e00002400000010010000"
NAME = b"ClockworkPI uConsole"
ROW = f"{GUID},private,platform:Linux,crc:{pad._name_crc(NAME)},a:b1,b:b0,x:b2,y:b3,"


def test_shared_controls_need_unique_linux_layout():
    row = ROW + "dpleft:b1,dpright:b1,dpup:h0.1,dpdown:h0.1,"
    assert pad.shared_inputs(GUID, NAME, row) == ("A + left + right", "up + down")
    for other in (row + "\n" + row, row.replace("Linux", "Windows"), row + "dpup:b1,",
                  ROW + "dpleft:-a0,dpright:+a0,dpup:h0.1,dpdown:h0.4,"):
        assert not pad.shared_inputs(GUID, NAME, other)


@pytest.mark.parametrize("suffix", [b"\xff", b" " * (1024 * 1024)])
def test_never_trust_partial_mapping(tmp_path, monkeypatch, suffix):
    launcher = tmp_path / "steamlink"
    launcher.write_text("STEAMLINK=steamlink.sh\nSTEAMLINK_DATA_HOME=private")
    for name in ("SteamLink/steamlink.sh", "SteamLink/bin/shell"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("SDL_GAMECONTROLLERCONFIG_FILE=private")
        path.chmod(0o700)
    saved = tmp_path / "Valve Corporation/SteamLink/controller_map.txt"
    saved.parent.mkdir(parents=True)
    monkeypatch.setattr(pad, "pad_identity", lambda _: (GUID, NAME))
    env = {"XDG_DATA_HOME": str(tmp_path)}

    def review():
        result = " ".join(steam_check.native_link_status(launcher, tmp_path, GUID, NAME))
        assert "private" not in result and str(tmp_path) not in result
        return result

    data = (ROW + "dpup:b4,dpdown:b4,\n").encode()
    saved.write_bytes(data)
    assert "Shared inputs: up + down." in review()
    assert "both gamepad options" in review()
    assert pad._preference_tag(GUID, Path("/sys/class/input"), env)
    saved.write_bytes(data + suffix)
    text = review()
    assert "checked in full" in text and "Different face" not in text and "Shared inputs" not in text
    assert pad._preference_tag(GUID, tmp_path, env) is None
    assert saved.read_bytes() == data + suffix
