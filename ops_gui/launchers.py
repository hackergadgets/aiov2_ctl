"""
Start menu entries for the Ops GUI and the Ops console (CLI).

`python3 -m ops_gui --install-launchers` writes two .desktop files into the user's applications folder (so they
appear under the start menu's applications, no root needed) pointing at this checkout, so updating with git pull
is all that is ever needed. `--remove-launchers` takes them away again. Nothing here runs as root.
"""
import glob
import os
import shlex
import sys

GUI_FILE = "uconsole-ops-gui.desktop"
CLI_FILE = "uconsole-ops-console.desktop"
IGA_FILE = "iga-browser.desktop"          # only for the optional IGA browser feature, written by its install step


def quote(path):
    """A path as the Exec key of a desktop file wants it."""
    if any(c in path for c in ' \t"\'\\$`'):
        return '"' + path.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$") + '"'
    return path


def icon_for(repo, name, fallback, isfile=os.path.isfile):
    """What a launcher's Icon line says: the project's own icon, by its full path, when this checkout has it
    (img/ in the repository, drawn by tools/icons.py), otherwise a name from the desktop's icon theme."""
    path = os.path.join(repo, "img", name)
    if isfile(path):
        return path
    # A pip install keeps img/ inside the package, as ops_gui/_assets/img.
    path = os.path.join(repo, "ops_gui", "_assets", "img", name)
    return path if isfile(path) else fallback


def launcher_python(repo, executable=None):
    """The Python a launcher runs: the system one for a checkout, as always, but the interpreter this is running
    under for a pip install (a venv or ~/.local), since only that one can import the package."""
    if os.path.exists(os.path.join(repo, ".git")):
        return "/usr/bin/python3"
    return executable or sys.executable or "/usr/bin/python3"


def entries(repo, python="/usr/bin/python3", isfile=os.path.isfile):
    """{file name: contents} for the two launchers."""
    repo = os.path.realpath(repo)
    app_icon = icon_for(repo, "ops-app.png", "utilities-system-monitor", isfile)
    console_icon = icon_for(repo, "ops-console.png", "utilities-terminal", isfile)
    gui = (
        "[Desktop Entry]\nType=Application\nName=uConsole Ops\n"
        "Comment=Rails, radios, GPS, LoRa and SDR in one window\n"
        f"Exec={quote(python)} -m ops_gui\nPath={repo}\nIcon={app_icon}\nTerminal=false\n"
        "Categories=System;Utility;\nStartupNotify=false\n"
    )
    cli = (
        "[Desktop Entry]\nType=Application\nName=uConsole Ops Console\n"
        "Comment=The same tools in a terminal\n"
        f"Exec={quote(python)} {quote(os.path.join(repo, 'ops.py'))}\nPath={repo}\nIcon={console_icon}\nTerminal=true\n"
        "Categories=System;Utility;ConsoleOnly;\nStartupNotify=false\n"
    )
    return {GUI_FILE: gui, CLI_FILE: cli}


def iga_entry(repo, python="/usr/bin/python3", isfile=os.path.isfile):
    """The optional IGA browser window, with an optional web address."""
    repo = os.path.realpath(repo)
    icon = icon_for(repo, "iga.png", "web-browser", isfile)
    return (
        "[Desktop Entry]\nType=Application\nName=IGA browser\n"
        "Comment=A small web browser for the uConsole\n"
        f"Exec={quote(python)} -m ops_gui --iga %u\nPath={repo}\nIcon={icon}\nTerminal=false\n"
        "Categories=Network;WebBrowser;\nStartupNotify=false\n"
    )


def install_iga(repo, target=None, python="/usr/bin/python3"):
    """Write the IGA launcher. Returns its path. Refuses to run as root."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise PermissionError("Run this as your own user, not root: the launcher belongs to your menu.")
    if not os.path.isdir(os.path.join(repo, "ops_gui")):
        raise FileNotFoundError(f"{repo} does not look like the Ops checkout.")
    from ops_agent.persistence import atomic_write_text
    target = target or applications_dir()
    path = os.path.join(target, IGA_FILE)
    atomic_write_text(path, iga_entry(repo, python), mode=0o755)
    return path


def refresh_iga(repo):
    """Upgrade the old generated entry while preserving locally customised launchers."""
    path = os.path.join(applications_dir(), IGA_FILE)
    try:
        with open(path, encoding="utf-8") as stream:
            current = stream.read()
    except FileNotFoundError:
        return
    if "Exec=/usr/bin/python3 -m ops_gui --tab IGA\n" in current and ("Path=" + os.path.realpath(repo) + "\n") in current:
        install_iga(repo, python=launcher_python(repo))


def remove_iga(target=None):
    path = os.path.join(target or applications_dir(), IGA_FILE)
    if os.path.isfile(path):
        os.remove(path)
        return [path]
    return []


def applications_dir(environ=None):
    env = os.environ if environ is None else environ
    base = env.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "applications")


def install(repo, target=None, python="/usr/bin/python3", only=None):
    """Write both launchers by default, or only the requested app/console shortcut. Never runs as root."""
    if only is not None and only not in ("app", "console"):
        raise ValueError("--only needs app or console")
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise PermissionError("Run this as your own user, not root: the launchers belong to your menu.")
    if not os.path.isfile(os.path.join(repo, "ops.py")) or not os.path.isdir(os.path.join(repo, "ops_gui")):
        raise FileNotFoundError(f"{repo} does not look like the Ops checkout.")
    target = target or applications_dir()
    os.makedirs(target, exist_ok=True)
    written = []
    chosen = GUI_FILE if only == "app" else CLI_FILE if only == "console" else None
    for name, text in entries(repo, python).items():
        if chosen is not None and name != chosen:
            continue
        path = os.path.join(target, name)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o755)
        written.append(path)
    return written


def _line(text, key):
    return next((line for line in text.splitlines() if line.startswith(key + "=")), "")


def _moved(name, text, repo):
    """One of the app's own entries, as `text`, made to start the app in `repo`. The same text when it already does,
    or when it is not one the app wrote. Every other line stays, so an entry switched off by hand stays off."""
    from . import startup
    if name == startup.FILE:
        have = _line(text, "Exec")
        old = startup.exec_repo_path(have[5:])
        if not old or startup.FLAG not in have or os.path.realpath(old) == repo:
            return text
        return text.replace(have, _line(startup.entry(repo, launcher_python(repo)), "Exec"))
    have = _line(text, "Path")
    if not have or "ops_gui.desktop_saver" not in _line(text, "Exec"):
        return text
    want = "Path=" + repo.replace("\\", "\\\\").replace("\n", "\\n")
    return text if have == want else text.replace(have, want)


def follow(repo, target=None, autostart=None):
    """Point the entries that open the app at login, and its screensavers, at `repo`, as the start menu's are.
    Only ones that are already there: none is ever added. Returns the paths changed."""
    from ops_agent.persistence import atomic_write_text
    from . import startup
    repo = os.path.realpath(repo)
    if startup.temporary_repo(repo):
        return []
    target, autostart = target or applications_dir(), autostart or startup.autostart_dir()
    paths = [os.path.join(autostart, name) for name in (startup.FILE, "aiov2-desktop-idle.desktop")]
    paths += sorted(glob.glob(os.path.join(glob.escape(target), "aiov2-screensaver-*.desktop")))
    changed = []
    for path in paths:
        try:
            if os.path.islink(path):
                continue
            with open(path, encoding="utf-8") as stream:
                text = stream.read()
            new = _moved(os.path.basename(path), text, repo)
            if new != text:
                atomic_write_text(path, new, mode=os.stat(path).st_mode & 0o777)
                changed.append(path)
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError) as exc:
            print(f"Could not update {path}: {exc}", file=sys.stderr)
    return changed


def remove(target=None):
    target = target or applications_dir()
    gone = []
    for name in (GUI_FILE, CLI_FILE):
        path = os.path.join(target, name)
        if os.path.isfile(path):
            os.remove(path)
            gone.append(path)
    return gone


def command(argv, repo=None):
    """Handle --install-launchers and --remove-launchers. Returns an exit code, or None for any other arguments."""
    repo = repo or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        if "--install-launchers" in argv:
            only = None
            if "--only" in argv:
                at = argv.index("--only")
                if at + 1 >= len(argv):
                    raise ValueError("--only needs app or console")
                only = argv[at + 1]
            for path in install(repo, python=launcher_python(repo), only=only):
                print(f"Wrote {path}")
            if only != "console":
                for path in follow(repo):
                    print(f"Updated {path}")
            title = "uConsole Ops" if only == "app" else "uConsole Ops Console" if only == "console" else "uConsole Ops and uConsole Ops Console"
            print(f"Find {'it' if only else 'them'} in the start menu under Applications > System: {title}.")
            return 0
        if "--install-iga-launcher" in argv:
            print(f"Wrote {install_iga(repo, python=launcher_python(repo))}")
            return 0
        if argv == ["--purge-iga-profile"]:
            from .iga import purge_profile
            purge_profile()
            return 0
        if "--remove-iga-launcher" in argv:
            for path in remove_iga():
                print(f"Removed {path}")
            return 0
        if "--remove-launchers" in argv:
            for path in remove():
                print(f"Removed {path}")
            return 0
    except (OSError, PermissionError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return None
