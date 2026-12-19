"""The Apps tab's plain parts (ops_gui/apps.py): finding programs in the menu, sorting them into its sections,
moving round a grid, and what is run to start one."""
import unittest

from ops_gui import apps, data

TETRIS = """[Desktop Entry]
Name=Tetris CLI
Name[de]=Tetris im Terminal
Comment=Ascii/cli rendition of tetris.
Exec=/usr/games/tetris/tetris
Icon=tetris
Terminal=true
Type=Application
Categories=Game;BlocksGame;
"""
STEAMLINK = """[Desktop Entry]
Name=Steam Link
Exec=/usr/bin/steamlink %u
Icon=steamlink
Terminal=false
Type=Application
Categories=Game;
"""
SNES = """[Desktop Entry]
Name=Snes9x
Comment=A Super Nintendo emulator
Type=Application
Categories=Game;Emulator;
Exec=/usr/bin/flatpak run --branch=stable --arch=aarch64 --command=snes9x-gtk --file-forwarding com.snes9x.Snes9x @@ %F @@
Icon=com.snes9x.Snes9x
"""
EDITOR = """[Desktop Entry]
Name=Text Editor
Exec=editor %F
Type=Application
Categories=Utility;TextEditor;
"""
BROWSER = """[Desktop Entry]
Name=Web Browser
Exec=browser %U
Type=Application
Categories=Network;WebBrowser;
"""
PLAYER = """[Desktop Entry]
Name=Player
Exec=player
Type=Application
Categories=Audio;Video;
"""
ODD = """[Desktop Entry]
Name=Odd One
Exec=odd
Type=Application
"""


def tree(files):
    def listdir(folder):
        names = [p[len(folder) + 1:] for p in files if p.startswith(folder + "/") and "/" not in p[len(folder) + 1:]]
        if not names:
            raise FileNotFoundError(folder)
        return names
    return listdir, files.get


def found(files, gone=(), session=()):
    listdir, read = tree(files)
    dirs = ["/home/u/.local/share", "/usr/share", "/var/lib/flatpak/exports/share"]
    return apps.find_apps(dirs, listdir, read, lambda program: None if program in gone else program, session)


def app(name, *categories):
    return {"id": name.lower(), "name": name, "categories": list(categories)}


class EntryTests(unittest.TestCase):
    def test_an_exec_line_is_read_by_the_desktop_rules(self):
        self.assertEqual(apps.unescape(r'a \\\\ b \\n'), r'a \\ b \n')
        self.assertEqual(apps.command(r'sh -c "echo \\$HOME \\`x\\` \\"q\\" \\\\\\\\ 100%%"'),
                         ["sh", "-c", r'echo $HOME `x` "q" \\ 100%'])
        self.assertEqual(apps.command("plain --flag  'two words' \"\""), ["plain", "--flag", "two words", ""])
        self.assertEqual(apps.command('broken "never closed'), [])

    def test_only_the_main_part_is_read_and_translations_are_left(self):
        entry = apps.parse_entry("# note\n[Other]\nName=No\n" + TETRIS + "[Desktop Action x]\nName=Also no\n")
        self.assertEqual(entry["Name"], "Tetris CLI")
        self.assertEqual(entry["Exec"], "/usr/games/tetris/tetris")
        self.assertNotIn("Name[de]", entry)

    def test_any_program_with_a_name_and_something_to_run_is_shown(self):
        for text in (TETRIS, SNES, EDITOR, ODD):
            self.assertTrue(apps.is_shown(apps.parse_entry(text)))

    def test_hidden_entries_links_and_ones_with_nothing_to_run_are_not_shown(self):
        base = apps.parse_entry(TETRIS)
        self.assertFalse(apps.is_shown(dict(base, NoDisplay="true")))
        self.assertFalse(apps.is_shown(dict(base, Hidden="True")))
        self.assertFalse(apps.is_shown(dict(base, Type="Link")))
        self.assertFalse(apps.is_shown({k: v for k, v in base.items() if k != "Exec"}))
        self.assertFalse(apps.is_shown({k: v for k, v in base.items() if k != "Name"}))

    def test_an_entry_kept_for_another_desktop_is_not_shown(self):
        base = apps.parse_entry(EDITOR)
        self.assertFalse(apps.is_shown(dict(base, OnlyShowIn="KDE;"), ["LXQt"]))
        self.assertFalse(apps.is_shown(dict(base, OnlyShowIn="KDE;"), []), "no desktop known: not this one's either")
        self.assertTrue(apps.is_shown(dict(base, OnlyShowIn="KDE;LXQt;"), ["LXQt"]))
        self.assertFalse(apps.is_shown(dict(base, NotShowIn="LXQt;"), ["LXQt"]))
        self.assertTrue(apps.is_shown(dict(base, NotShowIn="KDE;"), ["LXQt"]))

    def test_the_sessions_desktop_names(self):
        self.assertEqual(apps.desktops({"XDG_CURRENT_DESKTOP": "labwc:wlroots"}), ["labwc", "wlroots"])
        self.assertEqual(apps.desktops({}), [])


class CommandTests(unittest.TestCase):
    def test_a_plain_command_is_kept(self):
        self.assertEqual(apps.command("/usr/games/tetris/tetris"), ["/usr/games/tetris/tetris"])

    def test_the_place_for_a_file_is_taken_out(self):
        self.assertEqual(apps.command("/usr/bin/steamlink %u"), ["/usr/bin/steamlink"])

    def test_flatpaks_wrapping_goes_with_it(self):
        self.assertEqual(apps.command(apps.parse_entry(SNES)["Exec"]),
                         ["/usr/bin/flatpak", "run", "--branch=stable", "--arch=aarch64", "--command=snes9x-gtk",
                          "--file-forwarding", "com.snes9x.Snes9x"])

    def test_quotes_a_real_percent_sign_and_an_empty_argument_survive(self):
        self.assertEqual(apps.command('game "two words" --rate=50%% "" %i'), ["game", "two words", "--rate=50%", ""])

    def test_a_line_that_cannot_be_read_gives_nothing(self):
        self.assertEqual(apps.command('game "unfinished'), [])
        self.assertEqual(apps.command(""), [])
        self.assertEqual(apps.command(None), [])


class FindingTests(unittest.TestCase):
    def test_programs_are_found_in_every_folder_and_listed_by_name(self):
        got = found({"/usr/share/applications/tetris.desktop": TETRIS,
                     "/usr/share/applications/steamlink.desktop": STEAMLINK,
                     "/usr/share/applications/editor.desktop": EDITOR,
                     "/usr/share/applications/notes.txt": TETRIS,
                     "/var/lib/flatpak/exports/share/applications/com.snes9x.Snes9x.desktop": SNES})
        self.assertEqual([a["name"] for a in got], ["Snes9x", "Steam Link", "Tetris CLI", "Text Editor"])
        tetris = got[2]
        self.assertEqual((tetris["id"], tetris["terminal"], tetris["icon"], tetris["about"], tetris["categories"]),
                         ("tetris", True, "tetris", "Ascii/cli rendition of tetris.", ["Game", "BlocksGame"]))
        self.assertFalse(got[1]["terminal"])

    def test_a_persons_own_entry_wins_over_the_systems_and_can_hide_it(self):
        mine = TETRIS.replace("Name=Tetris CLI", "Name=My Tetris")
        got = found({"/home/u/.local/share/applications/tetris.desktop": mine,
                     "/usr/share/applications/tetris.desktop": TETRIS})
        self.assertEqual([a["name"] for a in got], ["My Tetris"])
        got = found({"/home/u/.local/share/applications/tetris.desktop": TETRIS + "Hidden=true\n",
                     "/usr/share/applications/tetris.desktop": TETRIS})
        self.assertEqual(got, [])

    def test_a_program_that_has_gone_is_not_listed(self):
        files = {"/usr/share/applications/tetris.desktop": TETRIS,
                 "/usr/share/applications/steamlink.desktop": STEAMLINK + "TryExec=steamlink-check\n"}
        self.assertEqual([a["name"] for a in found(files, gone=("/usr/games/tetris/tetris",))], ["Steam Link"])
        self.assertEqual([a["name"] for a in found(files, gone=("steamlink-check",))], ["Tetris CLI"])
        # A successful TryExec check cannot launch a missing Exec program.
        self.assertEqual([a["name"] for a in found(files, gone=("/usr/bin/steamlink",))], ["Tetris CLI"])

    def test_the_sessions_desktop_decides_entries_kept_for_one(self):
        files = {"/usr/share/applications/editor.desktop": EDITOR + "OnlyShowIn=KDE;\n"}
        self.assertEqual(found(files, session=["LXQt"]), [])
        self.assertEqual(len(found(files, session=["KDE"])), 1)

    def test_no_folders_at_all_is_no_programs_not_an_error(self):
        self.assertEqual(found({}), [])

    def test_a_file_that_cannot_be_read_is_passed_over(self):
        def listdir(folder):
            if folder == "/usr/share/applications":
                return ["a.desktop"]
            raise OSError()
        self.assertEqual(apps.find_apps(["/usr/share"], listdir, lambda path: None, lambda p: p), [])


class SectionTests(unittest.TestCase):
    def test_games_come_first_and_empty_sections_are_left_out(self):
        got = apps.sections([app("Browser", "Network"), app("Editor", "Utility", "TextEditor"), app("Tetris", "Game")])
        self.assertEqual([(title, [a["name"] for a in members]) for title, members in got],
                         [("Games", ["Tetris"]), ("Internet", ["Browser"]), ("Accessories", ["Editor"])])

    def test_a_program_is_in_every_section_its_categories_name_but_once_in_each(self):
        got = dict(apps.sections([app("Player", "Audio", "Video", "AudioVideo"), app("Tool", "System", "Settings")]))
        self.assertEqual([a["name"] for a in got["Sound & Video"]], ["Player"])
        self.assertEqual([a["name"] for a in got["System"]], ["Tool"])
        self.assertEqual([a["name"] for a in got["Settings"]], ["Tool"])

    def test_a_program_with_no_known_category_goes_in_other_at_the_end(self):
        got = apps.sections([app("Odd"), app("Niche", "X-Made-Up"), app("Tetris", "Game")])
        self.assertEqual([title for title, _ in got], ["Games", "Other"])
        self.assertEqual([a["name"] for a in got[1][1]], ["Odd", "Niche"])

    def test_no_programs_is_no_sections(self):
        self.assertEqual(apps.sections([]), [])

    def test_real_entries_land_where_the_menu_puts_them(self):
        got = dict(apps.sections(found({"/usr/share/applications/a.desktop": TETRIS, "/usr/share/applications/b.desktop": BROWSER,
                                        "/usr/share/applications/c.desktop": PLAYER, "/usr/share/applications/d.desktop": ODD})))
        self.assertEqual({title: [a["name"] for a in members] for title, members in got.items()},
                         {"Games": ["Tetris CLI"], "Internet": ["Web Browser"], "Sound & Video": ["Player"], "Other": ["Odd One"]})


class GridTests(unittest.TestCase):
    """Ten tiles in rows of four:  0 1 2 3 / 4 5 6 7 / 8 9"""

    def step(self, index, direction, count=10, columns=4):
        return apps.grid_step(index, count, columns, direction)

    def test_left_and_right_move_along_a_row_and_stop_at_its_ends(self):
        self.assertEqual(self.step(1, "left"), 0)
        self.assertEqual(self.step(1, "right"), 2)
        self.assertIsNone(self.step(4, "left"), "the row's first tile: the highlight may leave")
        self.assertIsNone(self.step(3, "right"), "the row's last tile does not wrap to the next row")
        self.assertIsNone(self.step(9, "right"), "the last tile of all")

    def test_up_and_down_move_between_rows_and_stop_at_the_first_and_last(self):
        self.assertEqual(self.step(5, "up"), 1)
        self.assertEqual(self.step(1, "down"), 5)
        self.assertIsNone(self.step(2, "up"), "top row: up leaves for the sub-tabs")
        self.assertIsNone(self.step(8, "down"), "bottom row: down leaves for the buttons")

    def test_down_above_a_gap_in_a_short_last_row_lands_on_the_last_tile(self):
        self.assertEqual(self.step(6, "down"), 9)
        self.assertEqual(self.step(7, "down"), 9)
        self.assertEqual(self.step(4, "down"), 8)

    def test_one_row_and_one_column(self):
        self.assertIsNone(self.step(1, "down", count=3, columns=4))
        self.assertIsNone(self.step(1, "up", count=3, columns=4))
        self.assertEqual(self.step(1, "down", count=3, columns=1), 2)
        self.assertIsNone(self.step(1, "left", count=3, columns=1))
        self.assertIsNone(self.step(1, "right", count=3, columns=1))

    def test_nothing_sensible_to_move_from_is_no_move(self):
        self.assertIsNone(self.step(-1, "down"))
        self.assertIsNone(self.step(10, "up"))
        self.assertIsNone(apps.grid_step(0, 0, 4, "right"))
        self.assertIsNone(apps.grid_step(0, 5, 0, "right"))
        self.assertIsNone(self.step(1, "sideways"))


class FolderTests(unittest.TestCase):
    def test_the_persons_own_folder_comes_first_and_flatpak_and_snap_are_always_looked_in(self):
        dirs = apps.data_dirs({}, "/home/u")
        self.assertEqual(dirs[:3], ["/home/u/.local/share", "/usr/local/share", "/usr/share"])
        self.assertIn("/var/lib/flatpak/exports/share", dirs)
        self.assertIn("/home/u/.local/share/flatpak/exports/share", dirs)
        self.assertIn("/var/lib/snapd/desktop", dirs)

    def test_the_sessions_own_list_is_used_without_repeats(self):
        dirs = apps.data_dirs({"XDG_DATA_HOME": "/data", "XDG_DATA_DIRS": "/a/:/var/lib/flatpak/exports/share::/a"},
                              "/home/u")
        self.assertEqual(dirs[:3], ["/data", "/a", "/var/lib/flatpak/exports/share"])
        self.assertEqual(len(dirs), len(set(dirs)))
        self.assertNotIn("", dirs)


class StartingTests(unittest.TestCase):
    def game(self, terminal, about=""):
        return {"name": "Tetris CLI", "argv": ["/usr/games/tetris/tetris"], "terminal": terminal, "about": about}

    def test_a_windowed_program_is_run_as_its_entry_says(self):
        self.assertEqual(apps.launch_argv(self.game(False), "/usr/bin/x-terminal-emulator"), ["/usr/games/tetris/tetris"])

    def test_a_terminal_program_is_given_a_terminal(self):
        self.assertEqual(apps.launch_argv(self.game(True), "/usr/bin/x-terminal-emulator"),
                         ["/usr/bin/x-terminal-emulator", "-e", "/usr/games/tetris/tetris"])

    def test_with_no_terminal_program_a_terminal_program_is_not_started(self):
        self.assertIsNone(apps.launch_argv(self.game(True), None))

    def test_what_the_page_says_afterwards(self):
        g = self.game(True)
        self.assertEqual(apps.started_text(g), "Started Tetris CLI.")
        self.assertIn("Permission denied", apps.started_text(g, error="Permission denied"))
        self.assertIn("no terminal program", apps.started_text(g, no_terminal=True))

    def test_the_line_under_the_grid(self):
        self.assertEqual(apps.about_text(None, 0, ""), apps.NONE_FOUND)
        self.assertEqual(apps.about_text(None, 3, "Games"), "Games: 3 programs")
        self.assertEqual(apps.about_text(None, 1, "Games"), "Games: 1 program")
        self.assertEqual(apps.about_text(self.game(True), 3, "Games"), "Tetris CLI")
        self.assertEqual(apps.about_text(self.game(True, "Falling blocks."), 3, "Games"), "Tetris CLI: Falling blocks.")


class IconTests(unittest.TestCase):
    DIRS = ["/home/u/.local/share", "/usr/share"]

    def test_the_largest_picture_in_the_first_folder_that_has_one(self):
        there = {"/usr/share/icons/hicolor/48x48/apps/tetris.png", "/usr/share/icons/hicolor/128x128/apps/tetris.png",
                 "/usr/share/pixmaps/tetris.xpm"}
        self.assertEqual(apps.icon_file("tetris", self.DIRS, there.__contains__),
                         "/usr/share/icons/hicolor/128x128/apps/tetris.png")

    def test_the_old_pixmaps_folder_is_the_last_place_looked(self):
        there = {"/usr/share/pixmaps/tetris.xpm"}
        self.assertEqual(apps.icon_file("tetris", self.DIRS, there.__contains__), "/usr/share/pixmaps/tetris.xpm")

    def test_a_full_path_is_used_as_it_is_when_it_is_there(self):
        self.assertEqual(apps.icon_file("/opt/g/icon.png", self.DIRS, {"/opt/g/icon.png"}.__contains__), "/opt/g/icon.png")
        self.assertIsNone(apps.icon_file("/opt/g/icon.png", self.DIRS, lambda p: False))

    def test_a_program_with_no_picture_gets_its_first_letter(self):
        self.assertEqual(apps.initial("xgps"), "X")
        self.assertEqual(apps.initial("  (beta) tool"), "B")
        self.assertEqual(apps.initial("7zip"), "7")
        self.assertEqual(apps.initial("---"), "?")
        self.assertEqual(apps.initial(""), "?")

    def test_no_name_or_no_file_is_no_picture(self):
        self.assertIsNone(apps.icon_file("", self.DIRS, lambda p: True))
        self.assertIsNone(apps.icon_file("tetris", self.DIRS, lambda p: False))


class ThemeTests(unittest.TestCase):
    """Finding a picture in the desktop's icon theme, for entries that name one from it."""

    def test_the_theme_named_in_a_desktop_settings_file(self):
        self.assertEqual(apps.theme_from_settings("[Settings]\ngtk-theme-name=PiXnoir\ngtk-icon-theme-name=PiXtrix\n"), "PiXtrix")
        self.assertEqual(apps.theme_from_settings('[Appearance]\nicon_theme="breeze-dark"\n'), "breeze-dark")
        self.assertIsNone(apps.theme_from_settings("[Settings]\ngtk-icon-theme-name=\n"))
        self.assertIsNone(apps.theme_from_settings("icon_theme_fallback=x\n"), "a longer key is not the key")
        self.assertIsNone(apps.theme_from_settings(None))

    def test_a_themes_fallbacks_come_from_its_index(self):
        self.assertEqual(apps.theme_parents("[Icon Theme]\nName=PiXtrix\nInherits=Adwaita, gnome,hicolor\n"),
                         ["Adwaita", "gnome", "hicolor"])
        self.assertEqual(apps.theme_parents("[Icon Theme]\nName=x\n"), [])
        self.assertEqual(apps.theme_parents(None), [])

    def test_the_themes_to_look_in_end_with_hicolor_and_never_loop(self):
        index = {"PiXtrix": "Inherits=Adwaita,hicolor", "Adwaita": "Inherits=AdwaitaLegacy,PiXtrix", "AdwaitaLegacy": None}
        self.assertEqual(apps.theme_chain("PiXtrix", index.get), ["PiXtrix", "Adwaita", "AdwaitaLegacy", "hicolor"])
        self.assertEqual(apps.theme_chain(None, index.get), ["hicolor"])
        self.assertEqual(apps.theme_chain("hicolor", index.get), ["hicolor"])

    def test_a_folders_size_is_read_from_either_layout(self):
        self.assertEqual(apps.icon_size("/usr/share/icons/PiXtrix/48x48/apps/x.png"), 48)
        self.assertEqual(apps.icon_size("/usr/share/icons/breeze-dark/apps/64/x.svg"), 64)
        self.assertEqual(apps.icon_size("/usr/share/icons/Adwaita/scalable/apps/x.svg"), 512)
        self.assertEqual(apps.icon_size("/usr/share/icons/odd/apps/x.png"), 0)

    def test_the_file_chosen_is_the_smallest_that_fills_the_tile(self):
        t = "/usr/share/icons/PiXtrix/"
        index = apps.theme_index([t + "24x24/apps/utilities-system-monitor.png", t + "96x96/apps/utilities-system-monitor.png",
                                  t + "64x64/apps/utilities-system-monitor.png", t + "48x48/apps/utilities-system-monitor.png",
                                  t + "index.theme", t + "64x64/apps/readme"])
        self.assertEqual(index, {"utilities-system-monitor": t + "64x64/apps/utilities-system-monitor.png"})

    def test_with_nothing_big_enough_the_largest_is_used(self):
        t = "/usr/share/icons/small/"
        index = apps.theme_index([t + "16x16/apps/a.png", t + "48x48/apps/a.png", t + "32x32/apps/a.png"])
        self.assertEqual(index["a"], t + "48x48/apps/a.png")

    def test_outline_pictures_are_left_out_and_any_part_of_the_theme_counts(self):
        t = "/usr/share/icons/breeze-dark/"
        index = apps.theme_index([t + "devices/24/media-removable-symbolic.svg", t + "devices/64/media-removable.svg"])
        self.assertEqual(index, {"media-removable": t + "devices/64/media-removable.svg"})

    def test_this_projects_launchers_name_pictures_from_the_theme(self):
        from ops_gui import launchers
        named = {apps.parse_entry(text)["Icon"] for text in launchers.entries("/repo").values()}
        self.assertEqual(named, {"utilities-system-monitor", "utilities-terminal"})


class TabTests(unittest.TestCase):
    def test_the_apps_tab_is_only_there_when_asked_for_and_sits_before_settings(self):
        self.assertNotIn("Apps", data.tab_names({}, False))
        names = data.tab_names({}, False, apps=True, wiki=True)
        self.assertEqual(names[-5:], ["Apps", "Settings", "Credits", "Help", "Wiki"])
        self.assertNotIn("Games", names)

    def test_someone_who_switched_on_the_games_tab_keeps_it_as_the_apps_tab(self):
        self.assertFalse(apps.wanted({}))
        self.assertTrue(apps.wanted({"apps_tab": True}))
        self.assertTrue(apps.wanted({"games_tab": True}))
        self.assertFalse(apps.wanted({"apps_tab": False, "games_tab": False}))


class StartAppTests(unittest.TestCase):
    def game(self, terminal=False):
        return {"name": "Tetris CLI", "argv": ["/usr/games/tetris"], "terminal": terminal, "about": "",
                "folder": "/usr/games"}

    def test_a_real_launch_returns_the_process_so_the_app_steps_aside(self):
        calls = []
        proc = object()
        def spawn(argv, cwd):
            calls.append((argv, cwd))
            return proc
        text, got = apps.start_app(self.game(), "/usr/bin/xterm", spawn)
        self.assertIs(got, proc)
        self.assertEqual(text, "Started Tetris CLI.")
        self.assertEqual(calls, [(["/usr/games/tetris"], "/usr/games")])

    def test_nothing_to_launch_does_not_step_aside(self):
        def spawn(argv, cwd):
            raise AssertionError("should not be called")
        text, got = apps.start_app(self.game(terminal=True), None, spawn)
        self.assertIsNone(got)
        self.assertIn("no terminal program", text)

    def test_a_failed_launch_does_not_step_aside(self):
        def spawn(argv, cwd):
            raise OSError("Permission denied")
        text, got = apps.start_app(self.game(), "/usr/bin/xterm", spawn)
        self.assertIsNone(got)
        self.assertIn("Permission denied", text)


def test_package_search_parsing():
    output = """steamlink - Stream games - over Wi-Fi
steam - PC games
libsteam - Steam library
steam - Duplicate
vlc - Steam in description only
invalid package - Ignore
warning without separator
"""
    assert apps.parse_search(output, " Steam ") == [
        ("steam", "PC games"), ("steamlink", "Stream games - over Wi-Fi"), ("libsteam", "Steam library")]
    assert apps.parse_search(output, "unknown") == []
    assert apps.parse_search("g++ - Compiler\ngcc - Compiler", "g++") == [("g++", "Compiler")]


def test_suggestions_prefer_installed_then_available():
    policy = {("apt", "steam-installer"): {"candidate": "1"}, ("apt", "steam-launcher"): {"installed": "2"},
              ("apt", "steamlink"): {"candidate": "3"}}
    rows = apps.suggested_apps(policy)
    assert rows[0][:2] == ("steam-launcher", "Steam")
    assert rows[1][:2] == ("steamlink", "Steam Link")
    assert "Steam Link Wi-Fi hint" in rows[1][2]
    assert len({row[0] for row in rows}) == len(rows)
    assert all(row[2] for row in rows)
    assert apps.suggested_apps({("apt", "steam"): {"candidate": "1"}})[0][0] == "steam"
    assert apps.suggested_apps({})[0][0] == "steam-installer"


def test_streaming_suggestions_choose_available_and_installed_sources():
    greenlight = ("flatpak", "io.github.unknownskl.greenlight")
    moonlight = ("flatpak", "com.moonlight_stream.Moonlight")
    policy = {greenlight: {"candidate": True}, moonlight: {"installed": True},
              ("apt", "moonlight-qt"): {"candidate": "1"}}
    rows = apps.suggested_apps(policy)
    assert rows[2] == (greenlight[1], "Xbox Game Streaming (Greenlight)",
                       "Stream Xbox and Game Pass games over xCloud, or your own Xbox console, with Greenlight. Best on a wired or strong Wi-Fi link.",
                       "flatpak")
    assert rows[3] == (moonlight[1], "Moonlight", "Stream games from your own NVIDIA/Sunshine PC at low latency.", "flatpak")
    assert apps.suggested_apps({("apt", "moonlight-qt"): {"candidate": True}})[3][0] == "moonlight-qt"


def test_store_search_combines_sources_and_caps_deduplicated_results(monkeypatch):
    monkeypatch.setattr(apps, "SEARCH_LIMIT", 3)
    calls = []

    def read(argv):
        calls.append(argv)
        if argv[:2] == ["apt-cache", "search"]:
            return "moonlight-qt - Stream PC games\nmoonlight-other - Other\nmoonlight-qt - Duplicate\nmoonlight-third - Third"
        if argv[:2] == ["apt-cache", "policy"]:
            return "moonlight-qt:\n  Installed: (none)\n  Candidate: 1\n"
        if argv[:2] == ["flatpak", "list"]:
            return "com.moonlight_stream.Moonlight\n"
        assert argv[:2] == ["flatpak", "search"]
        return ("com.moonlight_stream.Moonlight\tMoonlight\tStream PC games\tflathub\n"
                "com.moonlight_stream.Moonlight\tMoonlight\tDuplicate\tflathub\n"
                "org.example.Other\tOther\tOther\tother-remote\n")

    rows, policy, note = apps.store_results("Moonlight", read=read, which=lambda _: "/usr/bin/flatpak")
    assert len(rows) == 3
    assert {row[3] for row in rows} == {"apt", "flatpak"}
    assert len({(row[3], row[0]) for row in rows}) == 3
    assert policy["flatpak", "com.moonlight_stream.Moonlight"]["installed"]
    assert policy["apt", "moonlight-qt"]["candidate"] == "1"
    assert note == "4 packages found (showing 3)"
    assert calls[0][-1] == "moonlight"
    assert any(argv[-1] == "Moonlight" for argv in calls if argv[:2] == ["flatpak", "search"])


def test_store_search_without_flatpak():
    def read(argv):
        assert argv[0] == "apt-cache"
        return "vlc - Player" if argv[1] == "search" else "vlc:\n  Installed: (none)\n  Candidate: 1\n"

    rows, policy, note = apps.store_results("vlc", read=read, which=lambda _: None)
    assert rows == [("vlc", "vlc", "Player", "apt")]
    assert policy["apt", "vlc"]["candidate"] == "1"
    assert "Flatpak unavailable" in note


def test_store_search_with_failed_flatpak_keeps_apt():
    def read(argv):
        if argv[0] == "flatpak":
            raise RuntimeError("No remote metadata")
        return "vlc - Player" if argv[1] == "search" else "vlc:\n  Installed: (none)\n  Candidate: 1\n"

    rows, _, note = apps.store_results("vlc", read=read, which=lambda _: "/usr/bin/flatpak")
    assert rows == [("vlc", "vlc", "Player", "apt")]
    assert "Flatpak search unavailable" in note


def test_store_suggestions_check_flatpak_availability():
    def read(argv):
        if argv[:2] == ["flatpak", "list"]:
            return "com.moonlight_stream.Moonlight\n"
        if argv[:2] == ["flatpak", "search"]:
            return ("io.github.unknownskl.greenlight\tGreenlight\tXbox streaming\tflathub\n"
                    if argv[-1] == "io.github.unknownskl.greenlight" else "")
        assert argv[:2] == ["apt-cache", "policy"]
        assert "moonlight-qt" in argv
        assert "io.github.unknownskl.greenlight" not in argv
        return "moonlight-qt:\n  Installed: (none)\n  Candidate: 1\n"

    rows, policy, note = apps.store_results("", read=read, which=lambda _: "/usr/bin/flatpak")
    assert rows[2][3] == "flatpak"
    assert policy["flatpak", rows[2][0]]["candidate"]
    assert rows[3][3] == "flatpak"
    assert policy["flatpak", rows[3][0]]["installed"]
    assert note == "Suggested apps for your uConsole"


def test_flatpak_changes_use_application_id_and_flathub(monkeypatch):
    from types import SimpleNamespace
    import pytest

    calls = []
    monkeypatch.setattr(apps.subprocess, "run", lambda argv, **kwargs: (
        calls.append(argv) or SimpleNamespace(returncode=0)))
    package = "io.github.unknownskl.greenlight"
    apps.change_package(package, "install", source="flatpak")
    apps.change_package(package, "remove", source="flatpak")
    assert calls == [["flatpak", "install", "-y", "flathub", package],
                     ["flatpak", "uninstall", "-y", package]]
    with pytest.raises(ValueError, match="Invalid package"):
        apps.change_package("--all", "remove", source="flatpak")


def test_install_state_text():
    assert apps.install_state_text({}) == "Unavailable"
    assert apps.install_state_text({"candidate": "1"}) == "Available"
    assert apps.install_state_text({"installed": "1", "candidate": "2"}) == "Installed"
    assert apps.install_state_text({"candidate": "1"}, "install") == "Installing…"
    assert apps.install_state_text({"installed": "1"}, "remove") == "Removing…"


def test_store_builds_and_refreshes_offscreen(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtTest import QTest
    from ops_gui import dialogs, style

    qt = QApplication.instance()
    changes = []
    monkeypatch.setattr(dialogs, "confirm", lambda *args, **kwargs: True)
    monkeypatch.setattr(apps, "change_package", lambda package, action, source: changes.append((package, action, source)))
    monkeypatch.setattr(apps, "find_apps", lambda *args: [])
    monkeypatch.setattr(apps, "store_results", lambda query, preview=None: (
        [("steamlink", "Steam Link", "Stream PC games", "apt"),
         ("io.github.unknownskl.greenlight", "Xbox Game Streaming (Greenlight)", "Stream Xbox games", "flatpak")],
        {("apt", "steamlink"): {"candidate": "1"}, ("flatpak", "io.github.unknownskl.greenlight"): {"candidate": True}}, "Suggested apps"))
    page = apps.build(object())
    page.resize(1280, 480)
    page.setStyleSheet(style.stylesheet(style.theme()))
    page.show()
    for _ in range(100):
        if not page.store.busy:
            break
        QTest.qWait(10)
    try:
        assert page.titles() == ["Store"]
        assert page.store.list.rowCount() == 2
        assert page.store.list.item(0, 0).text() == "[apt] Steam Link"
        assert page.store.list.item(1, 0).text().startswith("[flatpak]")
        assert page.store.related.isVisible()
        assert "AceMedia/nexus-launcher" in page.store.related.text()
        assert page.store.list.item(0, 2).text() == "Available"
        assert page.store.list.cellWidget(0, 3).text() == "Install"
        assert page.width() == 1280 and page.height() == 480
        assert page.store.list.height() > 100
        assert not page.open_button.isVisible()
        assert page.store.list.horizontalScrollBar().maximum() == 0
        page.store.list.cellWidget(1, 3).click()
        for _ in range(100):
            if not page.store.busy:
                break
            QTest.qWait(10)
        assert changes == [("io.github.unknownskl.greenlight", "install", "flatpak")]
        assert not page.store.busy
        page.store.search.setText("Greenlight")
        page.store.search_key.click()
        for _ in range(100):
            if not page.store.busy:
                break
            QTest.qWait(10)
        assert not page.store.related.isVisible()
        assert not page.store.busy
    finally:
        page.close()
        page.deleteLater()
        qt.processEvents()


def test_package_changes_use_quiet_controller_commands(monkeypatch):
    from types import SimpleNamespace
    import aiov2_ctl as ctl

    monkeypatch.setattr(apps, "apt_read", lambda argv: "vlc:\n  Installed: 1\n  Candidate: 2\n")
    monkeypatch.setattr(apps.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(ctl, "_run_text", lambda *args, **kwargs: (0, "", ""))
    monkeypatch.setattr(ctl, "feature_simulation", lambda argv: {"remove": ["vlc"] if "remove" in argv else []})
    commands = []

    def run(argv, **kwargs):
        commands.append((argv, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(apps.subprocess, "run", run)
    apps.change_package("vlc", "install", ctl)
    apps.change_package("vlc", "remove", ctl)
    install, options = commands[0]
    remove, _ = commands[1]
    assert install[:5] == ["sudo", "-n", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get"]
    assert "--no-remove" in install
    assert "--force-confold" in " ".join(install)
    assert options["stdin"] == apps.subprocess.DEVNULL
    assert options["env"]["DEBIAN_FRONTEND"] == "noninteractive"
    assert "--no-auto-remove" in remove
    assert "autoremove" not in remove and "purge" not in remove


def test_package_change_refuses_collateral_removal(monkeypatch):
    import aiov2_ctl as ctl
    import pytest

    monkeypatch.setattr(apps, "apt_read", lambda argv: "vlc:\n  Installed: 1\n  Candidate: 2\n")
    monkeypatch.setattr(ctl, "feature_simulation", lambda argv: {"remove": ["vlc", "desktop"]})
    monkeypatch.setattr(apps.subprocess, "run", lambda *args, **kwargs: pytest.fail("apt must not run"))
    with pytest.raises(RuntimeError, match="remove other packages"):
        apps.change_package("vlc", "remove", ctl)
    with pytest.raises(RuntimeError, match="protected"):
        apps.change_package("python3", "remove", ctl)
    with pytest.raises(ValueError, match="Invalid package"):
        apps.change_package("--purge", "remove", ctl)


if __name__ == "__main__":
    unittest.main()


def test_store_opens_installed_steam_link_and_yields_input(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication

    qt = QApplication.instance()
    installed = found({"/usr/share/applications/steamlink.desktop": STEAMLINK})
    monkeypatch.setattr(apps, "find_apps", lambda *args: list(installed))
    monkeypatch.setattr(apps, "store_results", lambda query, preview=None: ([], {}, "Suggested apps"))
    launched, yielded = [], []
    process = object()
    monkeypatch.setattr(apps, "_spawn", lambda argv, cwd, settings: launched.append(argv) or process)
    page = apps.build(SimpleNamespace(yield_to_app=yielded.append))
    page.show()
    try:
        page.subs.setCurrentIndex(page.titles().index("Store"))
        assert page.store.steamlink_open.isVisible()
        page.store.steamlink_open.click()
        assert launched == [["/usr/bin/steamlink"]]
        assert yielded == [process]
        installed.clear()
        page.refresh()
        assert not page.store.steamlink_open.isVisible()
    finally:
        page.close()
        page.deleteLater()
        qt.processEvents()


def test_installed_valve_flatpaks_survive_failed_catalogue_search():
    searches = []

    def read(argv):
        if argv[:2] == ["flatpak", "list"]:
            return "com.valvesoftware.Steam\ncom.valvesoftware.SteamLink\n"
        if argv[:2] == ["flatpak", "search"]:
            searches.append(argv[-1])
            raise RuntimeError("offline")
        if argv[:2] == ["apt-cache", "policy"]:
            return "steam-installer:\n  Installed: (none)\n  Candidate: 1\n"
        assert argv[:2] == ["apt-cache", "search"]
        return ""

    rows, policy, note = apps.store_results("", read=read, which=lambda _: "/usr/bin/flatpak")
    assert "Flatpak search unavailable" in note
    assert [(r[0], r[3]) for r in rows[:2]] == [
        ("com.valvesoftware.Steam", "flatpak"), ("com.valvesoftware.SteamLink", "flatpak")]
    assert not any(name.startswith("com.valvesoftware.") for name in searches)
    for package, _, _, source in rows[:2]:
        assert apps.install_state_text(policy[source, package]) == "Installed"
    rows, _, _ = apps.store_results("Steam Link", read=read, which=lambda _: "/usr/bin/flatpak")
    assert [row[0] for row in rows] == ["com.valvesoftware.SteamLink"]


def test_valve_results_preserve_installed_apt_preference_and_avoid_duplicates():
    package = "com.valvesoftware.SteamLink"
    installed = {"installed": True}
    rows = apps.suggested_apps({("apt", "steamlink"): installed, ("flatpak", package): installed})
    assert rows[1][0] == "steamlink"

    def read(argv):
        if argv[:2] == ["flatpak", "list"]:
            return package
        if argv[:2] == ["flatpak", "search"]:
            return package + "\tSteam Link\tStream games\tflathub"
        return ""

    rows, policy, _ = apps.store_results("steam", read=read, which=lambda _: "/usr/bin/flatpak")
    assert [row[0] for row in rows] == [package]
    assert policy["flatpak", package] == {"installed": True, "candidate": True}


def test_installed_apps_shown_before_slow_catalogue_without_duplicate_lookups():
    order = []
    seen = []
    def read(argv):
        order.append(argv[1])
        if argv[1] == "policy":
            return "steamlink:\n  Installed: 1\n  Candidate: 1\n"
        if argv[1] == "list":
            return "com.moonlight_stream.Moonlight"
        assert argv[1] == "search" and argv[-1] == "io.github.unknownskl.greenlight"
        return "io.github.unknownskl.greenlight\tGreenlight\tXbox\tflathub\n"

    def preview(rows, policy):
        order.append("preview")
        seen.append(policy)
        assert policy["apt", "steamlink"]["installed"]
        assert rows[3][3] == "flatpak"
    _, final, _ = apps.store_results("", read, lambda _: True, preview)
    assert order == ["policy", "list", "preview", "search"]
    greenlight = "flatpak", "io.github.unknownskl.greenlight"
    assert greenlight in final and greenlight not in seen[0]


def test_suggested_preview_keeps_package_changes_disabled(monkeypatch):
    from PyQt6.QtTest import QTest

    hold = []
    installed = found({"/usr/share/applications/steamlink.desktop": STEAMLINK})
    monkeypatch.setattr(apps, "find_apps", lambda *args: list(installed))

    def lookup(query, preview=None):
        policy = {("apt", "steamlink"): {"installed": True}}
        rows = apps.suggested_apps(policy)
        preview(rows, policy)
        hold.append((rows, policy))
        return rows, policy, "Ready"

    monkeypatch.setattr(apps, "store_results", lookup)
    page = apps.build(object())
    page.show()
    try:
        store = page.store
        def intercept(tag, work):
            store.busy = True
            work()
        monkeypatch.setattr(store, "run", intercept)
        page.subs.setCurrentIndex(page.titles().index("Store"))
        QTest.qWait(20)
        assert store.busy and store.list.item(1, 2).text() == "Installed"
        assert store.list.item(2, 2).text() == "Checking…"
        assert not store.list.cellWidget(1, 3).isEnabled()
        assert store.steamlink_open.isEnabled()
        store.finished("search", (*hold[0], "Ready"), "")
        assert not store.busy and store.list.cellWidget(1, 3).isEnabled()
    finally:
        page.close()
