"""The Apps tab: the programs installed on this computer, as a grid of tiles to start them from the app.

Optional, off until it is switched on in Settings > General. A program is listed when it has a menu entry (a
.desktop file), which is how the desktop's own menu knows it, so this shows what that menu shows: packages,
Flatpaks, Snaps and anything a person added themselves. They are sorted into the menu's own sections, Games
first, one sub-tab each. Starting a program runs the command its menu entry gives, exactly as the menu would.
The Store sub-tab searches apt and Flathub and lets the user manage packages.

Everything above build() is plain Python and is tested without a screen."""
import os
import re
import shutil
import subprocess
import shlex

SETTING = "apps_tab"
OLD_SETTING = "games_tab"                      # the tab's first name; someone who switched that on keeps the tab
FIELD_CODES = "fFuUdDnNickvm"                  # %f, %U and the rest: places for a file or an address; none here
FLATPAK_MARKS = ("@@", "@@u")                  # Flatpak wraps those places in these; with no file they go too
ICON_SIZES = ("scalable", "512x512", "256x256", "128x128", "96x96", "64x64", "48x48", "32x32")
ICON_TYPES = (".png", ".svg")
# The sections of the desktop's menu, in the order of the sub-tabs, with the categories that put a program there.
SECTIONS = (
    ("Games", ("Game",)),
    ("Internet", ("Network",)),
    ("Office", ("Office",)),
    ("Graphics", ("Graphics",)),
    ("Sound & Video", ("AudioVideo", "Audio", "Video")),
    ("Programming", ("Development",)),
    ("Education", ("Education", "Science")),
    ("Accessories", ("Utility",)),
    ("System", ("System",)),
    ("Settings", ("Settings",)),
)
OTHER = "Other"
NONE_FOUND = "No programs found. A program shows here when it is installed with an entry in the desktop's menu."
HINT = "A or Enter  open        X or R  look again"


def wanted(settings):
    """Whether the tab is switched on, under its name now or its first one."""
    return bool(settings.get(SETTING) or settings.get(OLD_SETTING))


def parse_entry(text):
    """The keys of a menu entry's [Desktop Entry] part. Translated names (Name[de]) and other parts are left."""
    values, here = {}, False
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            here = line == "[Desktop Entry]"
            continue
        if here and "=" in line:
            key, value = line.split("=", 1)
            key = key.strip()
            if "[" not in key:
                values.setdefault(key, value.strip())
    return values


def _yes(value):
    return str(value or "").strip().lower() == "true"


def _listed(value):
    return [part.strip() for part in (value or "").split(";") if part.strip()]


def is_shown(entry, desktops=()):
    """A program the menu shows: not hidden, with a name and something to run, and not kept for a desktop
    other than this one. `desktops` are the names this session goes by (XDG_CURRENT_DESKTOP)."""
    if entry.get("Type", "Application") != "Application" or _yes(entry.get("NoDisplay")) or _yes(entry.get("Hidden")):
        return False
    if not entry.get("Name") or not entry.get("Exec"):
        return False
    only, never = _listed(entry.get("OnlyShowIn")), _listed(entry.get("NotShowIn"))
    if only and not set(only) & set(desktops):
        return False
    return not set(never) & set(desktops)


def unescape(value):
    """A desktop file's string value with its doubled backslashes read as one, which is the first of the two
    layers of quoting an Exec line carries (the second is the quoted argument, which split_exec reads)."""
    out, i = [], 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value) and value[i + 1] == "\\":
            out.append("\\")
            i += 2
        else:
            out.append(value[i])
            i += 1
    return "".join(out)


def split_exec(text):
    """The arguments of an Exec line. In double quotes a backslash takes the next character as it is, which
    is how the Desktop Entry rules write " ` $ and backslash; single quotes are not in the rules but many
    files use them, so they are read as plain text up to the next one. ValueError when a quote never closes."""
    parts, now, started, i = [], "", False, 0
    while i < len(text):
        c = text[i]
        if c in " \t":
            if started:
                parts.append(now)
                now, started = "", False
        elif c in "\"'":
            end, started = i + 1, True
            while end < len(text) and text[end] != c:
                if c == '"' and text[end] == "\\" and end + 1 < len(text):
                    end += 1
                now += text[end]
                end += 1
            if end >= len(text):
                raise ValueError("no closing quote")
            i = end
        else:
            now, started = now + c, True
        i += 1
    if started:
        parts.append(now)
    return parts


def command(exec_line):
    """The program and its arguments from an entry's Exec line, with the places for a file taken out. [] when
    the line cannot be read."""
    try:
        parts = split_exec(unescape(exec_line or ""))
    except ValueError:
        return []
    out = []
    for part in parts:
        if part in FLATPAK_MARKS:
            continue
        kept, i, had_code = "", 0, False
        while i < len(part):
            if part[i] == "%" and i + 1 < len(part):
                code = part[i + 1]
                if code == "%":
                    kept += "%"
                elif code in FIELD_CODES:
                    had_code = True
                else:
                    kept += "%" + code
                i += 2
            else:
                kept += part[i]
                i += 1
        if kept or not had_code:
            out.append(kept)
    return out


def data_dirs(env, home):
    """Where menu entries and icons live, the person's own first so that theirs wins. Flatpak's and Snap's are
    always looked in: an app started outside the desktop session is not told about them."""
    own = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    shared = (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    extra = [os.path.join(own, "flatpak", "exports", "share"), "/var/lib/flatpak/exports/share",
             "/var/lib/snapd/desktop"]
    out = []
    for d in [own] + shared + extra:
        d = d.rstrip("/") if len(d) > 1 else d
        if d and d not in out:
            out.append(d)
    return out


def desktops(env):
    return [d for d in (env.get("XDG_CURRENT_DESKTOP") or "").split(":") if d]


def find_apps(dirs, listdir, read, which, session=()):
    """Every program the menu shows, by name. `listdir(folder)` gives file names or raises OSError,
    `read(path)` gives the text or None, `which(program)` gives its path or None. The first folder to have an
    entry of a given file name decides it, as on the desktop: a person's own copy can change or hide the
    system's."""
    seen, apps = set(), []
    for d in dirs:
        folder = os.path.join(d, "applications")
        try:
            names = sorted(listdir(folder))
        except OSError:
            continue
        for name in names:
            if not name.endswith(".desktop") or name in seen:
                continue
            text = read(os.path.join(folder, name))
            if text is None:
                continue
            seen.add(name)
            entry = parse_entry(text)
            if not is_shown(entry, session):
                continue
            argv = command(entry["Exec"])
            if not argv or which(argv[0]) is None:
                continue                                # Apps launches Exec directly
            probe = entry.get("TryExec")
            if probe and probe != argv[0] and which(probe) is None:
                continue
            apps.append({"id": name[:-len(".desktop")], "name": entry["Name"], "about": entry.get("Comment", ""),
                         "argv": argv, "icon": entry.get("Icon", ""), "terminal": _yes(entry.get("Terminal")),
                         "folder": entry.get("Path", ""), "categories": _listed(entry.get("Categories"))})
    return sorted(apps, key=lambda a: (a["name"].casefold(), a["id"]))


def sections(apps):
    """[(section, its programs)] in the order of the sub-tabs, empty sections left out. A program is in every
    section its categories name, as in the desktop's menu, and in Other when they name none."""
    out, placed = [], set()
    for title, cats in SECTIONS:
        members = [a for a in apps if set(cats) & set(a["categories"])]
        if members:
            out.append((title, members))
            placed.update(a["id"] for a in members)
    rest = [a for a in apps if a["id"] not in placed]
    if rest:
        out.append((OTHER, rest))
    return out


def grid_step(index, count, columns, direction):
    """Which tile an arrow moves to in a grid filled row by row, or None at the edge, where the highlight is
    free to leave the grid. Down from above a short last row lands on the last tile."""
    if count <= 0 or columns <= 0 or not 0 <= index < count:
        return None
    if direction == "left":
        return index - 1 if index % columns else None
    if direction == "right":
        return index + 1 if index + 1 < count and (index + 1) % columns else None
    if direction == "up":
        return index - columns if index >= columns else None
    if direction == "down":
        if index + columns < count:
            return index + columns
        return count - 1 if (count - 1) // columns > index // columns else None
    return None


def launch_argv(app, terminal):
    """What to run to start a program. One that draws in a terminal is given one; None when there is none."""
    if not app["terminal"]:
        return list(app["argv"])
    if not terminal:
        return None
    return [terminal, "-e"] + list(app["argv"])


def icon_file(name, dirs, exists):
    """A picture file for an entry's Icon, for when the desktop's icon theme does not know it."""
    if not name:
        return None
    if os.path.isabs(name):
        return name if exists(name) else None
    for d in dirs:
        for size in ICON_SIZES:
            for kind in ICON_TYPES:
                path = os.path.join(d, "icons", "hicolor", size, "apps", name + kind)
                if exists(path):
                    return path
    for d in dirs:
        for kind in ICON_TYPES + (".xpm",):
            path = os.path.join(d, "pixmaps", name + kind)
            if exists(path):
                return path
    return None


# ---- the desktop's icon theme
# Many entries name a picture from the desktop's icon theme rather than their own (this project's launchers ask
# for "utilities-system-monitor"). Qt only knows that theme when the desktop tells it, which it does not for an
# app started outside the session's own launcher, so the theme is found and searched here.

THEME_KEYS = ("gtk-icon-theme-name", "icon_theme", "icon-theme")
THEME_SETTINGS = (".config/gtk-3.0/settings.ini", ".config/gtk-4.0/settings.ini", ".config/qt6ct/qt6ct.conf",
                  ".config/qt5ct/qt5ct.conf", ".config/lxqt/lxqt.conf")
WANTED_SIZE = 64


def theme_from_settings(text):
    """The icon theme a desktop settings file names, or None."""
    for line in (text or "").splitlines():
        line = line.strip()
        for key in THEME_KEYS:
            if line.startswith(key) and "=" in line and line.split("=", 1)[0].strip() == key:
                value = line.split("=", 1)[1].strip().strip("\"'")
                if value:
                    return value
    return None


def theme_parents(index_text):
    """The themes an icon theme falls back on: the Inherits line of its index.theme."""
    for line in (index_text or "").splitlines():
        line = line.strip()
        if line.startswith("Inherits") and "=" in line:
            return [t.strip() for t in line.split("=", 1)[1].split(",") if t.strip()]
    return []


def theme_chain(name, read_index, limit=8):
    """The themes to look in, in order: the desktop's, the ones it falls back on, and hicolor last.
    `read_index(theme)` gives that theme's index.theme text, or None."""
    chain, queue = [], [name] if name else []
    while queue and len(chain) < limit:
        theme = queue.pop(0)
        if theme in chain or theme == "hicolor":
            continue
        chain.append(theme)
        queue.extend(theme_parents(read_index(theme)))
    return chain + ["hicolor"]


def icon_size(path):
    """The size of the pictures in a theme folder, read from the path: .../48x48/apps/x.png and .../apps/48/x.svg
    are both 48. A folder of drawings that scale counts as large; an unknown one as 0."""
    for part in reversed(path.split("/")[:-1]):
        if part == "scalable":
            return 512
        digits = ""
        for ch in part:
            if not ch.isdigit():
                break
            digits += ch
        if digits:
            return int(digits)
    return 0


def _rank(path):
    size = icon_size(path)
    return (size >= WANTED_SIZE, -size if size >= WANTED_SIZE else size, path.endswith(".png"))


def theme_index(paths):
    """{icon name: the best file for a tile} from every file of a theme. Best is the smallest that is at least
    the tile's size, else the largest there is. Outline-only ("symbolic") pictures are left out."""
    best = {}
    for path in paths:
        file = path.rsplit("/", 1)[-1]
        name, dot, kind = file.rpartition(".")
        if not dot or "." + kind not in ICON_TYPES or name.endswith("-symbolic"):
            continue
        if name not in best or _rank(path) > _rank(best[name]):
            best[name] = path
    return best


def initial(name):
    """The letter drawn on the tile of a program that has no picture: its name's first letter or digit."""
    for ch in name or "":
        if ch.isalnum():
            return ch.upper()
    return "?"


def about_text(app, count, section):
    """The line under the grid: what the chosen program is, and how many are in this section."""
    many = "1 program" if count == 1 else f"{count} programs"
    if app is None:
        return NONE_FOUND if not count else f"{section}: {many}"
    return f"{app['name']}: {app['about']}" if app["about"] else app["name"]


def started_text(app, error=None, no_terminal=False):
    if no_terminal:
        return f"{app['name']} draws in a terminal, and no terminal program was found to give it."
    if error:
        return f"Could not start {app['name']}: {error}"
    return f"Started {app['name']}."


def start_app(app, terminal, spawn):
    """Launch `app`, using `spawn(argv, cwd)` to start it. Returns (text, process); process is None when
    nothing started (no terminal program, or the launch failed), so the caller only steps aside on a real
    launch."""
    argv = launch_argv(app, terminal)
    if argv is None:
        return started_text(app, no_terminal=True), None
    try:
        proc = spawn(argv, app["folder"] or os.path.expanduser("~"))
    except OSError as e:
        return started_text(app, error=e.strerror or str(e)), None
    return started_text(app), proc


def _spawn(argv, cwd, settings=None):
    from . import gamepad_mapping
    argv, env = gamepad_mapping.launch(argv, settings or {}, os.environ)
    return subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)



# Recognise existing Valve Flatpaks without adding remote searches on the Suggested page.
VALVE_FLATPAKS = {"Steam": "com.valvesoftware.Steam", "Steam Link": "com.valvesoftware.SteamLink"}

# Alternatives are ordered by preference, with an already installed package taking precedence.
SUGGESTED = (
    ("Steam", (("apt", "steam-installer"), ("apt", "steam-launcher"), ("apt", "steam")), "Play and test PC games with Steam."),
    ("Steam Link", (("apt", "steamlink"),), "Stream games from your PC. Try 720p at 60 FPS over Ethernet or strong Wi-Fi, or 30 FPS if it stutters. Enable the Steam Link Wi-Fi hint in Settings."),
    ("Xbox Game Streaming (Greenlight)", (("flatpak", "io.github.unknownskl.greenlight"),),
     "Stream Xbox and Game Pass games over xCloud, or your own Xbox console, with Greenlight. Best on a wired or strong Wi-Fi link."),
    ("Moonlight", (("apt", "moonlight-qt"), ("flatpak", "com.moonlight_stream.Moonlight")),
     "Stream games from your own NVIDIA/Sunshine PC at low latency."),
    ("VLC", (("apt", "vlc"),), "Play local media and network streams."),
    ("GParted", (("apt", "gparted"),), "Inspect and manage storage partitions."),
    ("Geany", (("apt", "geany"),), "A lightweight editor for code and scripts."),
    ("Mosh", (("apt", "mosh"),), "Keep remote terminal sessions working on patchy connections."),
    ("PrBoom+", (("apt", "prboom-plus"), ("apt", "dsda-doom")), "Play Doom using your own game data."),
)
RELATED = ("Related: Shane's Xbox-inspired AceMedia/nexus-launcher project is for Microsoft Store games on x86 Linux. "
           "On the ARM uConsole, use Steam Link for PC game streaming or Greenlight/xCloud for Xbox streaming.")
FLATPAK_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*){2,}")
PACKAGE_NAME = re.compile(r"[a-z0-9][a-z0-9+.-]+(?::[a-z0-9-]+)?")
SEARCH_LIMIT = 100


def parse_search(text, query):
    """Package names and descriptions from apt-cache search, ranked by name match."""
    query = query.strip().casefold()
    results = {}
    for line in text.splitlines():
        name, sep, description = line.partition(" - ")
        if sep and PACKAGE_NAME.fullmatch(name) and query in name:
            results.setdefault(name, description.strip())
    return sorted(results.items(), key=lambda row: (row[0] != query, not row[0].startswith(query), row[0]))


def suggested_apps(policy):
    """Choose the installed or available variant of each suggestion on this OS."""
    rows = []
    for title, alternatives, description in SUGGESTED:
        if title in VALVE_FLATPAKS:
            alternatives = (*alternatives, ("flatpak", VALVE_FLATPAKS[title]))
        package = next((p for p in alternatives if policy.get(p, {}).get("installed")), None)
        package = package or next((p for p in alternatives if policy.get(p, {}).get("candidate")), alternatives[0])
        source, name = package
        rows.append((name, title, description, source))
    return rows


def install_state_text(info, operation=None):
    if operation == "install":
        return "Installing…"
    if operation == "remove":
        return "Removing…"
    if info.get("installed"):
        return "Installed"
    return "Available" if info.get("candidate") else "Unavailable"


def apt_read(argv, timeout=60):
    result = subprocess.run(argv, env=dict(os.environ, LC_ALL="C"), stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"{argv[0]} exited with {result.returncode}")
    return result.stdout


def flatpak_search(query, read):
    """Read Flathub results by application ID, ignoring duplicate branches and other remotes."""
    output = read(["flatpak", "search", "--columns=application,name,description,remotes", "--", query])
    matches = {}
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) != 4:
            continue
        package, title, description, remotes = (field.strip() for field in fields)
        if FLATPAK_ID.fullmatch(package) and "flathub" in remotes.replace(",", " ").split():
            matches.setdefault(package, (package, title or package, description, "flatpak"))
    return list(matches.values())


def store_results(query, read=None, which=None, preview=None):
    from .battery_guard import controller
    read = read or apt_read
    which = which or shutil.which
    ctl = controller()
    if ctl is None:
        raise RuntimeError("The package controller is unavailable.")
    alternatives = [key for _, keys, _ in SUGGESTED for key in keys]
    apt_rows, flatpak_rows = [], []
    policy = {}
    if query:
        matches = parse_search(read(["apt-cache", "search", "--names-only", "--", re.escape(query.casefold())]), query)
        apt_rows = [(name, name, description, "apt") for name, description in matches]
    else:
        names = [name for source, name in alternatives if source == "apt"]
        local = ctl.parse_apt_policy(read(["apt-cache", "policy", *names]))
        policy.update({("apt", name): info for name, info in local.items()})
    flatpak_note = ""
    if which("flatpak") is None:
        flatpak_note = "Flatpak unavailable."
    else:
        try:
            installed = set(read(["flatpak", "list", "--app", "--columns=application"]).split())
            # Preserve local results if the remote search fails or the installed branch has disappeared.
            for name in installed:
                policy["flatpak", name] = {"installed": True}
            if query:
                flatpak_rows = flatpak_search(query, read)
            else:
                if preview:
                    preview(suggested_apps(policy), {k: dict(v) for k, v in policy.items()})
                for source, name in alternatives:
                    if source == "flatpak" and name not in installed:
                        flatpak_rows.extend(row for row in flatpak_search(name, read) if row[0] == name)
            for name, _, _, _ in flatpak_rows:
                policy.setdefault(("flatpak", name), {})["candidate"] = True
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            flatpak_rows = []
            flatpak_note = "Flatpak search unavailable."
    if query:
        matched = {row[0] for row in flatpak_rows}
        for title, _, description in SUGGESTED:
            name = VALVE_FLATPAKS.get(title)
            if (name and name not in matched and policy.get(("flatpak", name), {}).get("installed")
                    and query.casefold() in (title + " " + name).casefold()):
                flatpak_rows.append((name, title, description, "flatpak"))
        # Alternate sources so both remain accessible when either has many matches.
        from itertools import zip_longest
        matches = [row for pair in zip_longest(apt_rows, flatpak_rows) for row in pair if row is not None]
        rows = matches[:SEARCH_LIMIT]
        names = [name for name, _, _, source in rows if source == "apt"]
        note = f"{len(matches)} packages found" + (f" (showing {SEARCH_LIMIT})" if len(matches) > SEARCH_LIMIT else "")
    else:
        note = "Suggested apps for your uConsole"
    if query and names:
        apt_policy = ctl.parse_apt_policy(read(["apt-cache", "policy", *names]))
        policy.update({("apt", name): info for name, info in apt_policy.items()})
    if not query:
        rows = suggested_apps(policy)
    return rows, policy, "  ".join(part for part in (note, flatpak_note) if part)


def change_package(package, action, ctl=None, source="apt"):
    """Change a Flatpak or use the controller's quiet apt commands after a read-only simulation."""
    if source == "flatpak":
        if not FLATPAK_ID.fullmatch(package) or action not in ("install", "remove"):
            raise ValueError("Invalid package or action.")
        argv = (["flatpak", "install", "-y", "flathub", package] if action == "install"
                else ["flatpak", "uninstall", "-y", package])
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, text=True, capture_output=True)
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout).strip() or f"flatpak exited with {result.returncode}")
        return
    if source != "apt" or not PACKAGE_NAME.fullmatch(package) or action not in ("install", "remove"):
        raise ValueError("Invalid package or action.")
    base = package.split(":")[0]
    if action == "remove" and (base in ctl.PROTECTED_PACKAGES or ctl.needs_restart(base)):
        raise RuntimeError("This system package is protected.")
    policy = ctl.parse_apt_policy(apt_read(["apt-cache", "policy", package]))
    info = policy.get(package, {})
    if (action == "install" and not info.get("candidate")
            or action == "remove" and not info.get("installed")):
        raise RuntimeError("The package state has changed. Search again.")
    argv = ctl.apt_install_argv([package]) if action == "install" else ctl.apt_remove_argv([package])
    if action == "install":
        argv.insert(2, "--no-remove")
    else:
        argv.insert(2, "--no-auto-remove")
    changes = ctl.feature_simulation(argv)
    if action == "install" and changes["remove"]:
        raise RuntimeError("This install would remove packages.")
    if action == "remove" and any(name != package for name in changes["remove"]):
        raise RuntimeError("This would remove other packages. Review the transaction in a terminal.")
    if os.geteuid() == 0:
        lead = []
    else:
        how = ctl.elevation(ctl._run_text(["sudo", "-n", "true"], timeout=10)[0] == 0, shutil.which("pkexec"))
        if how is None:
            raise RuntimeError("Administrator access is unavailable. Use apt in a terminal.")
        lead = ["sudo", "-n"] if how == "sudo" else ["pkexec"]
    # sudo/pkexec may clear the caller's environment. Set the quiet frontend after elevation.
    result = subprocess.run([*lead, "env", "DEBIAN_FRONTEND=noninteractive", *argv],
                            env=ctl.apt_quiet_env(), stdin=subprocess.DEVNULL,
                            text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip() or f"apt exited with {result.returncode}")


def steam_pad_review(entry, settings):
    """Inspect the selected launcher and saved layout without starting a client."""
    from . import gamepad_mapping as pad, steam_check
    guid, name = pad.pad_identity("/sys/class/input")
    if not guid:
        return "No uConsole joystick detected. Switch to gamepad mode and check again."
    argv = entry.get("argv") or []
    if entry.get("terminal") or pad.client_name(argv) not in ("steamlink", "steam-link"):
        return "Joystick detected. Apps cannot supply its layout to this launcher."
    lines = ["uConsole joystick detected."]
    existing = pad.has_mapping(guid, os.environ.get(pad.SDL_CONFIG, ""))
    if existing:
        lines.append("An existing SDL layout takes priority over Apps.")
    elif settings.get(pad.SETTING) is not True:
        lines.append("Apps mapping is off. See Settings > Platform > uConsole gamepad for Steam.")
    else:
        lines.append("Apps will supply its D-pad and face buttons on the next launch.")
    if shutil.which(argv[0]) == "/usr/bin/steamlink":
        home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        lines.extend(steam_check.native_link_status("/usr/bin/steamlink", home, guid, name))
        if (not existing and pad.SDL_CONFIG + "_FILE" in os.environ
                and settings.get(pad.SETTING) is True and settings.get(pad.PREFER_LINK) is True):
            lines.append("An existing SDL mapping file is configured. Apps cannot override saved face buttons.")
        elif (not existing and pad.SDL_CONFIG + "_FILE" not in os.environ
                and settings.get(pad.SETTING) is True and settings.get(pad.PREFER_LINK) is not True):
            lines.append("If B and X are swapped, see Settings > Platform > Prefer uConsole buttons in Steam Link.")
    else:
        lines.append("Saved layouts are checked only for the native Raspberry Pi launcher.")
    lines.append("Quit and reopen Steam Link from Apps after changes. Test the controls in the client.")
    return "\n\n".join(lines)


def build(win):
    """The Apps page: a sub-tab per section, each a grid of tiles, and a button to open the chosen one. Qt is
    imported here."""
    import threading
    from PyQt6.QtCore import QObject, QRect, QSize, Qt, pyqtSignal
    from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
    from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QListView, QListWidget, QListWidgetItem, QPushButton,
                                 QVBoxLayout, QWidget, QLineEdit, QTableWidget, QTableWidgetItem, QHeaderView, QSizePolicy, QAbstractItemView)
    from .foldertabs import FolderTabWidget
    from . import ace_controls, style, dialogs

    state = {"apps": None, "dirs": [], "titles": [], "themes": {}, "theme": False}

    def read(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None

    def lettered(app):
        """A plain tile with the program's first letter, so one with no picture still lines up with the rest."""
        from PyQt6.QtCore import QPoint
        from PyQt6.QtGui import QPolygon
        pm = QPixmap(64, 64)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(style.TOKENS[style.theme()]["row"]))
        cut = 12                                                # the same top-left/bottom-right chamfer as the skin
        p.drawPolygon(QPolygon([QPoint(4 + cut, 4), QPoint(60, 4), QPoint(60, 60 - cut),
                                QPoint(60 - cut, 60), QPoint(4, 60), QPoint(4, 4 + cut)]))
        font = QFont(p.font())
        font.setPixelSize(32)                                   # on the Spleen ladder (12/16/24/32/64)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(style.TOKENS[style.theme()]["text"]))
        p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, initial(app["name"]))
        p.end()
        return QIcon(pm)

    def desktop_theme():
        """The desktop's icon theme: what Qt was told, else what the desktop's settings files say."""
        if state["theme"] is False:
            found = QIcon.themeName() if QIcon.themeName() not in ("", "hicolor") else None
            for file in THEME_SETTINGS:
                if found:
                    break
                found = theme_from_settings(read(os.path.join(os.path.expanduser("~"), file)))
            state["theme"] = found
        return state["theme"]

    def theme_files(theme):
        """Every file of one icon theme, across the folders it may be spread over. Read once."""
        if theme not in state["themes"]:
            paths = []
            for d in state["dirs"]:
                for folder, _dirs, files in os.walk(os.path.join(d, "icons", theme)):
                    paths.extend(folder + "/" + f for f in files)
            state["themes"][theme] = theme_index(paths)
        return state["themes"][theme]

    def themed(name):
        def index_of(theme):
            for d in state["dirs"]:
                text = read(os.path.join(d, "icons", theme, "index.theme"))
                if text is not None:
                    return text
            return None
        for theme in theme_chain(desktop_theme(), index_of):
            path = theme_files(theme).get(name)
            if path:
                return path
        return None

    def icon_of(app):
        name = app["icon"]
        if name and not os.path.isabs(name) and QIcon.hasThemeIcon(name):
            icon = QIcon.fromTheme(name)
        else:
            path = icon_file(name, state["dirs"], os.path.isfile)
            if path is None and name and not os.path.isabs(name):
                path = themed(name)
            icon = QIcon(path) if path else QIcon()
        return lettered(app) if icon.isNull() or icon.pixmap(64, 64).isNull() else icon

    class Grid(QListWidget):
        """One section. The arrows move tile to tile in all four directions (grid_step), and at an edge the
        highlight leaves for the sub-tabs above or the buttons below."""

        def __init__(self, members):
            super().__init__()
            self.members = members
            self.setViewMode(QListView.ViewMode.IconMode)
            self.setFlow(QListView.Flow.LeftToRight)
            self.setWrapping(True)
            self.setResizeMode(QListView.ResizeMode.Adjust)
            self.setMovement(QListView.Movement.Static)
            self.setWordWrap(True)                             # a long name takes a second line
            self.setTextElideMode(Qt.TextElideMode.ElideRight)
            self.setSpacing(0)
            self.setIconSize(QSize(64, 64))
            self.setGridSize(QSize(158, 132))                  # big enough to hit with the trackball
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setStyleSheet("QListWidget { font-size: 10pt; padding: 6px; }")
            for app in members:
                item = QListWidgetItem(icon_of(app), app["name"])
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
                item.setToolTip(app["about"])
                self.addItem(item)
            if members:
                self.setCurrentRow(0)

        def showEvent(self, event):                            # laid out while hidden, it had no width to go by
            super().showEvent(event)
            self.scheduleDelayedItemsLayout()

        def chosen(self):
            i = self.currentRow()
            return self.members[i] if 0 <= i < len(self.members) else None

        def columns(self):
            if not self.count():
                return 1
            top = self.visualItemRect(self.item(0)).top()
            n = 0
            while n < self.count() and self.visualItemRect(self.item(n)).top() == top:
                n += 1
            return max(1, n)

        def nav_enter(self):
            if self.currentRow() < 0 and self.count():
                self.setCurrentRow(0)

        def nav_move(self, direction):
            there = grid_step(self.currentRow(), self.count(), self.columns(), direction)
            if there is None:
                return False
            self.setCurrentRow(there)
            self.scrollToItem(self.item(there))
            return True

        def nav_rect(self):
            item = self.currentItem()
            if item is None:
                return None
            r = self.visualItemRect(item)
            return QRect(self.viewport().mapTo(self, r.topLeft()), r.size())

        def nav_activate(self):
            play()

    class Store(QWidget):
        class Signals(QObject):
            result = pyqtSignal(str, object, str)
            reviewed = pyqtSignal(object, str)

        def __init__(self):
            super().__init__()
            self.signals = self.Signals(self)
            self.signals.result.connect(self.finished)
            self.signals.reviewed.connect(self.show_review)
            self.busy = False
            self.loaded = False
            self.query = ""
            self.rows, self.policy = [], {}
            layout = QVBoxLayout(self)
            layout.setContentsMargins(6, 6, 6, 6)
            layout.setSpacing(4)
            search_row = QHBoxLayout()
            self.search = QLineEdit()
            self.search.setPlaceholderText("Search apt and Flathub packages")
            self.search.setMaxLength(100)
            self.search.returnPressed.connect(self.lookup)
            search_row.addWidget(self.search, 1)
            self.search_key = self.key("Search", self.lookup)
            self.suggested_key = self.key("Suggested", self.suggested)
            search_keys = QHBoxLayout()
            search_keys.setProperty("aceCassette", True)
            search_keys.addWidget(self.search_key)
            search_keys.addWidget(self.suggested_key)
            search_row.addLayout(search_keys)
            layout.addLayout(search_row)
            self.list = QTableWidget(0, 4)
            self.list.verticalHeader().hide()
            self.list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.list.nav_activate = self.activate_selected
            self.list.cellDoubleClicked.connect(lambda *_: self.activate_selected())
            self.list.setWordWrap(False)
            self.list.setHorizontalHeaderLabels(["Package", "Description", "Status", "Action"])
            self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
            header = self.list.horizontalHeader()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
            self.list.setColumnWidth(0, 365)
            self.list.setColumnWidth(2, 135)
            self.list.setColumnWidth(3, 110)
            layout.addWidget(self.list, 1)
            self.note = QLabel()
            self.note.setTextFormat(Qt.TextFormat.PlainText)
            self.note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            layout.addWidget(self.note)
            self.steamlink_open = self.key("Open Steam Link", lambda: launch(steamlink_app()))
            self.steamlink_open.hide()
            self.steamlink_check = self.key("Check controls", self.check_controls)
            self.steamlink_check.hide()
            steam_row = QHBoxLayout()
            steam_row.setProperty("aceCassette", True)
            steam_row.addWidget(self.steamlink_open)
            steam_row.addWidget(self.steamlink_check)
            layout.addLayout(steam_row)
            self.related = QLabel(RELATED)
            self.related.setWordWrap(True)
            self.related.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.related)

        @staticmethod
        def key(title, slot):
            button = ace_controls.DepthButton(title)
            button.setProperty("aceCompact", True)
            button.setMinimumHeight(34)
            button.setMaximumHeight(38)
            button.clicked.connect(slot)
            return button

        def showEvent(self, event):
            super().showEvent(event)
            if not self.loaded and not self.busy:
                self.lookup()

        def message(self, text):
            self.note.setText(text.splitlines()[0] if text else "")
            self.note.setToolTip(text)

        def check_controls(self):
            entry = steamlink_app()
            if not entry or not self.steamlink_check.isEnabled():
                return
            self.steamlink_check.setEnabled(False)
            settings = dict(getattr(win, "settings", None) or {})

            def worker():
                try:
                    text = steam_pad_review(entry, settings)
                except Exception:
                    text = "Could not check the controller. Check gamepad mode and try again."
                try:
                    self.signals.reviewed.emit(entry, text)
                except RuntimeError:
                    pass  # The page was closed during the check.

            threading.Thread(target=worker, daemon=True).start()

        def show_review(self, entry, text):
            self.steamlink_check.setEnabled(True)
            if self.steamlink_check.isVisible() and entry == steamlink_app():
                dialogs.info(self, text, "Steam Link controls", text_width=460)

        def run(self, tag, work):
            self.busy = True
            self.search.setEnabled(False)
            self.search_key.setEnabled(False)
            self.suggested_key.setEnabled(False)

            def worker():
                try:
                    result, error = work(), ""
                except Exception as exc:
                    result, error = None, str(exc)
                try:
                    self.signals.result.emit(tag, result, error)
                except RuntimeError:
                    pass  # The page was closed while apt was working.

            threading.Thread(target=worker, daemon=True).start()

        def lookup(self):
            if self.busy:
                return
            self.query = self.search.text().strip()
            related = getattr(self, "related", None)
            if related is not None:
                related.setVisible(not self.query)
            query = self.query
            self.message("Searching packages…" if query else "Checking suggested apps…")
            self.list.setRowCount(0)
            def preview(rows, policy):
                self.signals.result.emit("local", (rows, policy), "")

            self.run("search", lambda: store_results(query, preview=preview))

        def suggested(self):
            self.search.clear()
            self.lookup()

        def populate(self, active=None, checking=False):
            self.list.setRowCount(0)
            self.list.setRowCount(len(self.rows))
            for row, (package, title, description, source) in enumerate(self.rows):
                key = (source, package)
                info = self.policy.get(key, {})
                operation = active[1] if active and active[0] == key else None
                status = install_state_text(info, operation)
                if checking and status != "Installed":
                    status = "Checking…"
                for column, value in enumerate((f"[{source}] {title}", description, status)):
                    item = QTableWidgetItem(value)
                    tooltip = f"{title} ({source}: {package})" if column == 0 else value
                    if column == 2 and status == "Unavailable":
                        tooltip = "No candidate in this OS’s configured package sources."
                    item.setToolTip(tooltip)
                    self.list.setItem(row, column, item)
                self.list.setRowHeight(row, 42)
                action = "remove" if info.get("installed") else "install"
                button = self.key(action.capitalize(), lambda _, p=package, a=action, s=source: self.change(p, a, s))
                button.setEnabled(not self.busy and status in ("Installed", "Available"))
                self.list.setCellWidget(row, 3, button)
            if self.rows:
                self.list.selectRow(0)

        def activate_selected(self):
            row = self.list.currentRow()
            if row >= 0:
                button = self.list.cellWidget(row, 3)
                if button is not None and button.isEnabled():
                    button.click()

        def change(self, package, action, source="apt"):
            if self.busy:
                return
            if not dialogs.confirm(self, f"{action.capitalize()} {package} using {source}?",
                                   title=f"{action.capitalize()} package", yes=action.capitalize()):
                return
            self.message(f"{action.capitalize()} operation for {package}…")

            def work():
                if source == "flatpak":
                    return change_package(package, action, source=source)
                from .battery_guard import controller
                ctl = controller()
                if ctl is None:
                    raise RuntimeError("The package controller is unavailable.")
                change_package(package, action, ctl)

            self.run(action, work)
            self.populate(((source, package), action))

        def finished(self, tag, result, error):
            if tag == "local":
                self.rows, self.policy = result
                self.message("Local packages checked. Checking the Flatpak catalogue…")
                self.populate(checking=True)
                return
            self.busy = False
            self.search.setEnabled(True)
            self.search_key.setEnabled(True)
            self.suggested_key.setEnabled(True)
            if tag in ("search", "reload"):
                self.loaded = not error
                if error:
                    self.rows, self.policy = [], {}
                    prefix = self.pending_outcome + "\n" if tag == "reload" else ""
                    self.message(prefix + f"Package search failed: {error}")
                else:
                    self.rows, self.policy, note = result
                    self.message(self.pending_outcome + "  " + note if tag == "reload" else note)
                self.populate()
            else:
                self.message(f"{tag.capitalize()} failed: {error}" if error else f"{tag.capitalize()} completed.")
                activity = getattr(win, "activity", None)
                if activity is not None:
                    activity.add("Apps: " + self.note.toolTip())
                # Even a failed apt operation may have changed some package states.
                self.pending_outcome = self.note.toolTip()
                self.run("reload", lambda: store_results(self.query))
                refresh()

    class Page(QWidget):
        def showEvent(self, event):                     # a program installed since is there the next time
            super().showEvent(event)
            refresh()

    box = Page()
    outer = QVBoxLayout(box)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(6)
    subs = FolderTabWidget()
    outer.addWidget(subs, 1)
    store = Store()
    about = QLabel("")
    about.setWordWrap(True)
    about.setStyleSheet("font-size: 11pt;")
    outer.addWidget(about)
    row = QHBoxLayout()
    actions = QHBoxLayout()
    actions.setProperty("aceCassette", True)
    open_b, again_b = QPushButton("Open"), QPushButton("Look again")
    for b in (open_b, again_b):
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setProperty("aceCompact", True)
        b.setMinimumHeight(ace_controls.COMPACT_HEIGHT)
        b.setStyleSheet("font-size: 13pt; padding: 0px 12px;")
        actions.addWidget(b)
    row.addLayout(actions)
    row.addStretch(1)
    hint = QLabel(HINT)
    hint.setStyleSheet("font-size: 10pt;")
    row.addWidget(hint)
    outer.addLayout(row)

    def tile_menu_target_at(g, pos):
        """An Apps-grid tile: open it. The app id is captured now and the tile found again by it, as the
        grid refills."""
        r = g.indexAt(pos).row()
        if not (0 <= r < len(g.members)):
            return None
        g._pick = g.members[r].get("id")
        return ("app_tile", {})

    def tile_menu_do(g, item_id):
        if item_id != "open":
            return
        r = next((i for i, a in enumerate(g.members) if a.get("id") == getattr(g, "_pick", None)), -1)
        if r >= 0:
            g.setCurrentRow(r)
            play()

    def grid():
        current = subs.currentWidget()
        return current if isinstance(current, Grid) else None

    def chosen():
        g = grid()
        return g.chosen() if g is not None else None

    def show_about(*_):
        g, app = grid(), chosen()
        in_store = subs.currentWidget() is store
        for widget in (about, open_b, again_b, hint):
            widget.setVisible(not in_store)
        if in_store:
            return
        title = state["titles"][subs.currentIndex()] if 0 <= subs.currentIndex() < len(state["titles"]) else ""
        about.setText(about_text(app, len(g.members) if g is not None else 0, title))
        open_b.setEnabled(app is not None)

    def refresh():
        state["dirs"] = data_dirs(os.environ, os.path.expanduser("~"))
        found = find_apps(state["dirs"], os.listdir, read, shutil.which, desktops(os.environ))
        steamlink_button = getattr(store, "steamlink_open", None)
        if steamlink_button is not None:
            steamlink_button.setVisible(steamlink_app(found) is not None)
            store.steamlink_check.setVisible(steamlink_app(found) is not None)
        if found == state["apps"]:
            return
        was_title = state["titles"][subs.currentIndex()] if 0 <= subs.currentIndex() < len(state["titles"]) else None
        was_app = (chosen() or {}).get("id")
        state["apps"] = found
        subs.blockSignals(True)
        while subs.count():
            old = subs.widget(0)
            subs.removeTab(0)
            if old is not store:
                old.deleteLater()
        titles = []
        for title, members in sections(found):
            g = Grid(members)
            g.currentRowChanged.connect(show_about)
            g.itemActivated.connect(play)
            vp = g.viewport()
            vp.menu_target_at = (lambda pos, gg=g: tile_menu_target_at(gg, pos))
            vp.menu_do = (lambda item_id, gg=g: tile_menu_do(gg, item_id))
            subs.addTab(g, title.replace("&", "&&"))            # a lone & would be read as a shortcut mark
            titles.append(title)
        store_index = min(1, len(titles))
        subs.insertTab(store_index, store, "Store")
        titles.insert(store_index, "Store")
        state["titles"] = titles
        if was_title in titles:
            subs.setCurrentIndex(titles.index(was_title))
            ids = [a["id"] for a in grid().members] if grid() is not None else []
            if was_app in ids:
                grid().setCurrentRow(ids.index(was_app))
        subs.blockSignals(False)
        show_about()

    def steamlink_app(found=None):
        return next((a for a in (found if found is not None else state["apps"] or [])
                     if a["id"].lower() in ("steamlink", "steam-link", "com.valvesoftware.steamlink")), None)

    def play(*_):
        launch(chosen())

    def launch(app):
        if app is None:
            return
        def spawn(argv, cwd):
            return _spawn(argv, cwd, getattr(win, "settings", None))

        text, proc = start_app(app, shutil.which("x-terminal-emulator"), spawn)
        about.setText(text)
        if subs.currentWidget() is store:
            store.message(text)
        activity = getattr(win, "activity", None)
        if activity is not None:
            activity.add("Apps: " + text)
        if proc is not None:
            step_aside = getattr(win, "yield_to_app", None)
            if step_aside is not None:
                step_aside(proc)                        # minimise so the launched app gets the keyboard

    subs.currentChanged.connect(show_about)
    open_b.clicked.connect(play)
    again_b.clicked.connect(lambda: refresh())
    box.main_action, box.refresh, box.subs, box.grid, box.open_button = play, refresh, subs, grid, open_b
    box.icon_source = lambda app: ("theme" if app["icon"] and not os.path.isabs(app["icon"])
                                   and QIcon.hasThemeIcon(app["icon"]) else
                                   icon_file(app["icon"], state["dirs"], os.path.isfile)
                                   or (themed(app["icon"]) if app["icon"] and not os.path.isabs(app["icon"]) else None))
    box.store = store
    box.apps, box.note, box.titles = (lambda: list(state["apps"] or [])), about, (lambda: list(state["titles"]))
    return box
