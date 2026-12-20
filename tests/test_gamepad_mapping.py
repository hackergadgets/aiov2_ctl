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


def test_flatpak_desktop_exports_reach_spawn_without_changing_arguments(tmp_path, monkeypatch):
    monkeypatch.setattr(pad, "pad_guid", lambda _: GUID)
    monkeypatch.setattr(apps.subprocess, "Popen", lambda argv, **kw: (argv, kw["env"]))
    monkeypatch.setenv(pad.SDL_CONFIG, "other,pad,a:b1,")
    for client in ("Steam", "SteamLink"):
        app_id = "com.valvesoftware." + client
        command = "/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=" + client.lower()
        desktop = f"[Desktop Entry]\nName={client}\nExec={command} --file-forwarding {app_id} @@u %U @@\n"
        app, = apps.find_apps(["/var/lib/flatpak/exports/share"], lambda _: [app_id + ".desktop"],
                              lambda _: desktop, lambda program: program)
        assert app["id"] == app_id
        argv = apps.launch_argv(app, None)
        assert argv == command.split() + ["--file-forwarding", app_id]
        launched, env = apps._spawn(argv, "/", ON)
        assert launched == argv
        assert env[pad.SDL_CONFIG] == "other,pad,a:b1,\n" + pad.mapping(GUID)
        assert apps.os.environ[pad.SDL_CONFIG] == "other,pad,a:b1,"
        assert apps._spawn(argv, "/") == (argv, None)


def test_flatpak_only_matches_the_client_and_respects_overrides(tmp_path):
    joystick(tmp_path)
    steam = "com.valvesoftware.Steam"
    launch = ["flatpak", "run", steam, "steam://rungameid/123"]
    command, env = pad.launch(launch, ON, {}, tmp_path)
    assert command == launch and env == {pad.SDL_CONFIG: pad.mapping(GUID)}
    assert pad.launch(launch, ON, {pad.SDL_CONFIG: GUID + ",custom,"}, tmp_path)[1] is None
    for args in (["install", steam], ["run", "other.app", steam], ["run", steam + ".Utility"],
                 ["run", "--command=sh", steam], ["run", "--clear-env", steam],
                 ["run", "--env=" + pad.SDL_CONFIG + "=custom", steam],
                 ["run", "--unset-env=" + pad.SDL_CONFIG, steam], ["run", "--arch", steam],
                 ["run", "--command=steam", steam + "Link"], ["run", "--branch=stable"]):
        argv = ["flatpak", *args]
        assert pad.launch(argv, ON, {}, tmp_path) == (argv, None)


def test_prefer_native_steamlink_only_with_an_exact_saved_conflict(tmp_path):
    joystick(tmp_path, "ClockworkPI uConsole")
    source = tmp_path / "Valve Corporation/SteamLink/controller_map.txt"
    source.parent.mkdir(parents=True)
    name = b"ClockworkPI uConsole"
    crc = pad._name_crc(name)
    saved = f"{GUID},uConsole,platform:Linux,crc:{crc},a:b1,b:b0,x:b2,y:b3,\n"
    source.write_text(saved)
    env = {"XDG_DATA_HOME": str(tmp_path), pad.SDL_CONFIG: "other,custom,a:b0,"}
    native = ["/usr/bin/steamlink"]
    opts = {**ON, pad.PREFER_LINK: True}
    basic = env[pad.SDL_CONFIG] + "\n" + pad.mapping(GUID)
    assert set(pad.conflicting_buttons(GUID, name, saved)) == {"B", "X"}
    assert pad.launch(native, {pad.PREFER_LINK: True}, env, tmp_path)[1] is None
    for prefs in (ON, {**ON, pad.PREFER_LINK: "true"}):
        assert pad.launch(native, prefs, env, tmp_path)[1][pad.SDL_CONFIG] == basic
    assert pad.launch(native, opts, env, tmp_path)[1][pad.SDL_CONFIG] == basic + f"crc:{crc},"
    assert source.read_text() == saved
    assert env[pad.SDL_CONFIG] == "other,custom,a:b0,"
    for client in (["steam"], ["proton"], ["/other/steamlink"], ["flatpak", "run", "com.valvesoftware.SteamLink"]):
        assert pad.launch(client, opts, env, tmp_path)[1][pad.SDL_CONFIG] == basic
    protected = {**env, pad.SDL_CONFIG + "_FILE": "/custom"}
    assert pad.launch(native, opts, protected, tmp_path)[1] == {**protected, pad.SDL_CONFIG: basic}
    custom = {**env, pad.SDL_CONFIG: saved}
    assert pad.launch(native, opts, custom, tmp_path)[1] is None
    for other in ("", saved * 2, saved.replace(crc, "ffff"), saved.replace("Linux", "Windows"),
                  saved.replace(GUID, "0" * 32), saved.replace("b:b0,x:b2", "b:b2,x:b0")):
        source.write_text(other)
        assert pad.launch(native, opts, env, tmp_path)[1][pad.SDL_CONFIG] == basic
    source.unlink()
    assert pad.launch(native, opts, env, tmp_path)[1][pad.SDL_CONFIG] == basic


def test_apps_child_layout_lifetime_and_manual_edits(tmp_path, monkeypatch):
    name = b"ClockworkPI uConsole"
    crc = pad._name_crc(name)
    saved = tmp_path / "Valve Corporation/SteamLink/controller_map.txt"
    saved.parent.mkdir(parents=True)
    conflict = f"{GUID},uConsole,platform:Linux,crc:{crc},a:b1,b:b0,x:b2,y:b3,\n"
    saved.write_text(conflict)
    monkeypatch.setattr(pad, "pad_identity", lambda inputs: (GUID, name))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv(pad.SDL_CONFIG, "other,custom,a:b0,")
    monkeypatch.delenv(pad.SDL_CONFIG + "_FILE", raising=False)
    monkeypatch.setattr(apps.subprocess, "Popen", lambda argv, **kw: kw["env"])
    original = dict(apps.os.environ)
    prefs = {**ON, pad.PREFER_LINK: True}
    native = ["/usr/bin/steamlink"]
    first = apps._spawn(native, str(tmp_path), prefs)
    assert first[pad.SDL_CONFIG].endswith(f"crc:{crc},")
    assert saved.read_text() == conflict
    assert apps._spawn(["editor", "steamlink"], str(tmp_path), prefs) is None
    assert "crc:" not in apps._spawn(["proton"], str(tmp_path), prefs)[pad.SDL_CONFIG]

    # Editing the client file between launches must take effect without restarting Apps.
    matching = conflict.replace("b:b0,x:b2", "b:b2,x:b0")
    saved.write_text(matching)
    assert "crc:" not in apps._spawn(native, str(tmp_path), prefs)[pad.SDL_CONFIG]
    assert saved.read_text() == matching
    saved.write_text(conflict)
    prefs[pad.PREFER_LINK] = False
    assert "crc:" not in apps._spawn(native, str(tmp_path), prefs)[pad.SDL_CONFIG]
    prefs[pad.SETTING] = False
    assert apps._spawn(native, str(tmp_path), prefs) is None
    assert first[pad.SDL_CONFIG].endswith(f"crc:{crc},")
    assert dict(apps.os.environ) == original
    assert saved.read_text() == conflict
