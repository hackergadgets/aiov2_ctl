from ops_gui import apps, gamepad_mapping as pad

ON = {pad.SETTING: True}
GUID = "03000000af1e00002400000000010000"


def joystick(root, name="ClockworkPI DevTerm Joystick"):
    device = root / "js0/device"
    (device / "id").mkdir(parents=True)
    (device / "name").write_text(name)
    for key, value in zip(("bustype", "vendor", "product", "version"), ("0003", "1eaf", "0024", "0100")):
        (device / "id" / key).write_text(value)


def test_mapping_is_scoped_to_games_and_stock_buttons(tmp_path):
    joystick(tmp_path)
    original = {pad.SDL_CONFIG: "other,pad,a:b1,", "HOME": "/home/player"}
    for game in ("/usr/bin/steamlink", "steam", "proton", "umu-run"):
        argv = [game, "game"]
        command, env = pad.launch(argv, ON, original, tmp_path)
        assert command == argv
        assert env["HOME"] == original["HOME"]
        assert env[pad.SDL_CONFIG] == ("other,pad,a:b1,\n" + GUID + ",uConsole,x:b0,a:b1,b:b2,y:b3,"
                                       "dpleft:-a0,dpright:+a0,dpup:-a1,dpdown:+a1,platform:Linux,")
    crc_guid = GUID[:4] + "a31f" + GUID[8:]
    assert pad.launch(["steam"], ON, {pad.SDL_CONFIG: crc_guid + ",custom,"}, tmp_path)[1] is None
    assert original[pad.SDL_CONFIG] == "other,pad,a:b1,"
    assert pad.launch(["steamlink"], {}, original, tmp_path)[1] is None
    assert pad.launch(["editor", "steamlink"], ON, original, tmp_path)[1] is None
    assert pad.launch(["steam"], ON, {pad.SDL_CONFIG: GUID + ",custom,"}, tmp_path)[1] is None


def test_no_device_or_unrelated_pad(tmp_path):
    assert pad.pad_guid(tmp_path) is None
    joystick(tmp_path, "Another controller")
    assert pad.launch(["steamlink"], ON, {}, tmp_path)[1] is None


def test_apps_uses_existing_ace_os_steam_setup_only_for_plain_steam(monkeypatch):
    monkeypatch.setattr(pad, "pad_guid", lambda _: GUID)
    monkeypatch.setattr(pad.Path, "is_file", lambda path: True)
    monkeypatch.setattr(apps.subprocess, "Popen", lambda argv, **kw: (argv, kw["env"]))
    monkeypatch.delenv(pad.SDL_CONFIG, raising=False)
    command, env = apps._spawn(["steam"], "/", ON)
    assert command == list(pad.ACE_STEAM)
    assert env[pad.SDL_CONFIG] == pad.mapping(GUID)
    assert apps._spawn(["steam"], "/") == (["steam"], None)
    uri = ["steam", "steam://rungameid/123"]
    assert apps._spawn(uri, "/", ON)[0] == uri
