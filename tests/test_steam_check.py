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
    checked = []
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(check, "decoder_log_status", lambda path: checked.append(path) or "historical summary")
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
    assert not checked
    check.main(["--decoder-log"])
    assert checked == [str(tmp_path)] and "historical summary" in capsys.readouterr().out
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
    name = b"ClockworkPi fixture"
    exact = guid + ",private,platform:Linux,crc:" + check.pad._name_crc(name) + ",a:b1,b:b2,"

    def inspect_saved(text):
        mapping.write_text(text)
        result = " ".join(check.native_link_status(launcher, tmp_path, guid, name))
        assert mapping.read_text() == text and "private" not in result
        return result

    assert "Missing D-pad directions: left, right, up, down." in inspect_saved(exact)
    assert "Missing D-pad directions: left, right." in inspect_saved(exact + "dpup:h0.1,dpdown:h0.4,")
    assert "Missing D-pad" not in inspect_saved(exact + "dpup:h0.1,dpdown:h0.4,dpright:h0.2,dpleft:h0.8,")
    assert "Missing D-pad" not in inspect_saved(exact + "\n" + exact)
    assert "Missing D-pad" not in inspect_saved(exact.replace("Linux", "Windows"))
    assert "Missing face buttons: X, Y." in inspect_saved(exact)
    complete = exact + "x:b0,y:b3,"
    windows = complete.replace("Linux", "Windows").replace("x:b0", "x:b2")
    assert "saved mapping" not in inspect_saved(windows)
    other = windows.replace("Windows", "Linux").replace(check.pad._name_crc(name), "ffff")
    assert "saved mapping" not in inspect_saved(other)
    assert "face button" not in inspect_saved(other + "\n" + complete)
    assert "face button" not in inspect_saved(windows + "\n" + complete)
    assert "Missing face buttons" not in inspect_saved(exact + "\n" + exact)
    assert "Different face buttons: X." in inspect_saved(complete.replace("x:b0", "x:b2"))
    axes = complete + "dpleft:-a0,dpright:+a0,dpup:-a1,dpdown:+a1,"
    swapped = axes.replace("dpleft:-a0,dpright:+a0", "dpleft:+a0,dpright:-a0")
    assert "Reversed D-pad directions: left, right." in inspect_saved(swapped)
    hats = complete + "dpup:h0.4,dpdown:h0.1,dpleft:h0.8,dpright:h0.2,"
    assert "Reversed D-pad directions: up, down." in inspect_saved(hats)
    for text in (axes, swapped + "\n" + axes, swapped.replace("Linux", "Windows"),
                 swapped.replace(check.pad._name_crc(name), "ffff"), complete + "dpup:b12,"):
        assert "Reversed D-pad" not in inspect_saved(text)
    launcher.write_text("other wrapper")
    assert check.native_link_status(launcher, tmp_path, guid) == []


def test_decoder_log_limits_redacts_and_separates_sessions(tmp_path):
    root = tmp_path / "Valve Corporation/SteamLink"
    root.mkdir(parents=True)
    target = root / "private.log"
    sample = b"private 192.0.2.1 failed H264 V4L2 codec\nWayland software decoder /private\n"
    source = tmp_path / "private"
    source.write_bytes(sample)
    (root / "linked.log").symlink_to(source)
    assert "no readable" in check.decoder_log_status(tmp_path)
    target.write_bytes(sample)
    result = check.decoder_log_status(tmp_path)
    assert "historical" in result and "V4L2 failed, followed by software decoding" in result
    assert "30 fps" in result and "private" not in result and "192.0.2.1" not in result
    assert target.read_bytes() == sample
    target.write_bytes(sample + b"starting stream\nhardware decoder\n")
    assert "Hardware decoding" in check.decoder_log_status(tmp_path)
    target.write_bytes(sample + b"x" * (256 * 1024) + b"\n")
    assert "No decoder selection" in check.decoder_log_status(tmp_path)


def test_decoder_log_never_assumes_fallback_or_connection_success():
    failure = "Failed to initialise V4L2 H264\n"
    for line in ("", "software decoder failed", "software decoder disabled"):
        assert "No fallback" in check.decoder_summary(failure + line)
    for boundary in ("Disconnected", "Connecting to another host", "Streaming stopped", "x\n" * 15):
        result = check.decoder_summary(failure + boundary + "\nsoftware decoder")
        assert result == "Software decoding mentioned."


def test_watcher_sequence_retains_fallback_on_repeated_software_lines():
    sample = "+5s decoder_error\n+5s v4l2_failed\n+5s software_decoder\n+7s software_decoder"
    assert "V4L2 failed, followed by software decoding" in check.decoder_summary(sample)


def test_cancel_or_client_exit_separates_decoder_attempts(tmp_path):
    folder = tmp_path / "Valve Corporation/SteamLink"
    folder.mkdir(parents=True)
    log = folder / "client.log"
    for boundary in ("Connection canceled by user", "Stream cancelled", "Exiting Steam Link",
                     "Steam Link exited", "Client exiting", "Connection failed", "Stream ended"):
        original = f"V4L2 failed\n+5s {boundary}\n+6s software decoder\n"
        log.write_text(original)
        assert check.decoder_log_status(tmp_path).endswith("Software decoding mentioned.")
        assert log.read_text() == original
    # The last completed attempt stays visible after quitting.
    assert "followed by software" in check.decoder_summary("V4L2 failed\nsoftware decoder\nSteam Link exited")


def test_negated_decoder_availability_cannot_claim_fallback():
    for row in ("Software decoding not available", "No software decoder found",
                "Software decoder unavailable", "software_decoder=false",
                "Software decoding is not supported", "software decoding: off"):
        assert "No fallback" in check.decoder_summary("V4L2 failed\n" + row)
    for row in ("Hardware decoding unavailable", "No hardware decoder",
                "hardware decoding: false", "hardware decoder not found"):
        assert "Software decoding mentioned" in check.decoder_summary("software decoder\n" + row)


def test_zero_error_counter_does_not_report_hardware_failure():
    for row in ("V4L2 decoder errors: 0", "V4L2 no errors", "V4L2 failures=0"):
        assert "V4L2 failed" not in check.decoder_summary(row + "\nsoftware decoder")
