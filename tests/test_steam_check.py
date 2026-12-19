"""Synthetic menu, settings and streaming evidence. Never launch a client."""
import json
import subprocess

from ops_gui import steam_check as check


def test_entire_check_is_read_only_and_redacted(tmp_path, capsys, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("No subprocess permitted")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(check.data, "load_settings", forbidden)
    monkeypatch.setattr(check.apps, "data_dirs", lambda *args: [str(tmp_path)])
    monkeypatch.setattr(check.shutil, "which", lambda name: "/private/bin" if name in ("steamlink", "flatpak") else None)
    monkeypatch.setattr(check.steamlink, "read_process_names", lambda: ["steamlink", "private"])
    monkeypatch.setattr(check.steamlink, "read_udp_ports", lambda: [])
    monkeypatch.setattr(check.pad, "pad_identity", lambda _: ("03000000af1e00002400000010010000", b"uConsole"))
    monkeypatch.setenv(check.pad.SDL_CONFIG, "different,private,")
    menu = tmp_path / "applications"
    menu.mkdir()
    (menu / "private.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=private\nExec=flatpak run com.valvesoftware.SteamLink private\n")
    prefs = tmp_path / "settings.json"
    prefs.write_text(json.dumps({"apps_tab": True, "steamlink_gamepad": True, "private": "private"}))
    monkeypatch.setattr(check.data, "settings_path", lambda: prefs)
    check.main()
    out = capsys.readouterr().out
    assert "private" not in out and str(tmp_path) not in out
    assert "steamlink (Flatpak)" in out and "Apps can supply" in out
    assert "Streaming signal: detected" in out and "Wi-Fi hint: off" in out
    prefs.write_text("{")
    check.main()
    assert "Steam gamepad: unknown" in capsys.readouterr().out
    assert prefs.read_text() == "{" and set(tmp_path.iterdir()) == {menu, prefs}


def test_readiness_respects_wrappers_and_existing_mapping():
    guid = "03000000af1e00002400000010010000"
    entry = {"id": "steamlink", "terminal": False, "argv": ["env", "private", "steamlink"]}
    prefs = {"apps_tab": True, "steamlink_gamepad": True}

    def inspect(pad, env):
        return "\n".join(check.report(prefs, [entry], pad, env, [], [], lambda _: None))

    assert "no matching USB joystick" in inspect(None, {})
    assert "no recognised Apps launcher" in inspect(guid, {})
    entry["argv"] = ["/private/steamlink", "secret"]
    output = inspect(guid, {check.pad.SDL_CONFIG: guid + ",private,"})
    assert "existing SDL mapping" in output and "steamlink (direct)" in output
    assert "private" not in output and "secret" not in output


def test_native_bootstrap_reports_payload_and_conflicting_file_without_writes(tmp_path):
    guid = "03000000af1e00002400000010010000"
    launcher = tmp_path / "steamlink"
    launcher.write_text("#!/bin/bash\nSTEAMLINK=steamlink.sh\nSTEAMLINK_DATA_HOME=private\n")
    assert "download" in check.native_link_status(launcher, tmp_path, guid)[0]
    client = tmp_path / "SteamLink"
    (client / "bin").mkdir(parents=True)
    for file in (client / "steamlink.sh", client / "bin/shell"):
        file.write_text("export SDL_GAMECONTROLLERCONFIG_FILE=private")
        file.chmod(0o700)
    mapping = tmp_path / "Valve Corporation/SteamLink/controller_map.txt"
    mapping.parent.mkdir(parents=True)
    original = guid[:4] + "face" + guid[8:] + ",private,b:b0,x:b2,\n"
    mapping.write_text(original)
    result = " ".join(check.native_link_status(launcher, tmp_path, guid))
    assert "face button differs" in result and "private" not in result
    assert mapping.read_text() == original
    mapping.write_text(check.pad.mapping(guid))
    result = " ".join(check.native_link_status(launcher, tmp_path, guid))
    assert "saved mapping" in result and "differs" not in result
    assert len(check.native_link_status(launcher, tmp_path, "0" * 32)) == 1
    launcher.write_text("other wrapper")
    assert check.native_link_status(launcher, tmp_path, guid) == []
