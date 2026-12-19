#!/usr/bin/env python3
"""aiov2-ctl-setup: the system step after `pip install aiov2-ctl`.

pip only puts Python files in place. The rest (apt packages, systemd units, udev and sudo rules, the
/usr/local/bin/aiov2_ctl command, desktop files) needs root, so this hands over to the controller's own
installer, `aiov2_ctl --install`, under sudo, exactly as install.sh does for a checkout. It then writes the
Ops app's start-menu entries and the bundled fonts as you, pointing them at this Python.

    aiov2-ctl-setup                  every feature (the installer asks once before changing anything)
    aiov2-ctl-setup --dry-run        show the plan and change nothing (no root needed)
    aiov2-ctl-setup --only core,app  any other flags are passed on to: aiov2_ctl --install
    aiov2-ctl-setup --user-only      only the start-menu entries and fonts, no root step
"""

import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SELECTION_FLAGS = ("--all", "--only", "--without", "--pick", "--repair")


def installer_command(argv, python=None, controller=None):
    """The command that runs the controller's installer: --all unless a flag already chooses what to install,
    under sudo unless it is a dry run or this is root already."""
    python = python or sys.executable
    controller = controller or os.path.join(HERE, "aiov2_ctl.py")
    args = list(argv)
    if not any(flag in args for flag in SELECTION_FLAGS):
        args.append("--all")
    command = [python, controller, "--install", *args]
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    if "--dry-run" not in args and not root:
        command = ["sudo", *command]
    return command


def fonts_folder(environ=None):
    env = os.environ if environ is None else environ
    base = env.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "fonts", "aiov2_ctl")


def install_fonts(source=None, target=None):
    """Copy the bundled fonts into the user's fonts folder, leaving any already there. Returns those copied."""
    source = source or os.path.join(HERE, "ops_gui", "_assets", "fonts")
    target = target or fonts_folder()
    if not os.path.isdir(source):
        return []
    copied = []
    for name in sorted(os.listdir(source)):
        if not name.endswith((".ttf", ".otf", ".txt")):
            continue
        destination = os.path.join(target, name)
        if os.path.exists(destination):
            continue
        os.makedirs(target, exist_ok=True)
        shutil.copyfile(os.path.join(source, name), destination)
        copied.append(destination)
    if copied and shutil.which("fc-cache"):
        subprocess.run(["fc-cache", "-f", target], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return copied


def user_step():
    """The start-menu entries and fonts, as the desktop user. Never as root: they belong in your home."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("Skipping the start-menu entries and fonts: run aiov2-ctl-setup as yourself for those.")
        return 0
    from ops_gui import launchers

    try:
        for path in launchers.install(HERE, python=sys.executable):
            print(f"Wrote {path}")
    except (OSError, ValueError) as exc:
        print(f"Could not write the start-menu entries: {exc}", file=sys.stderr)
        return 1
    for path in install_fonts():
        print(f"Installed {path}")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] in (["--help"], ["-h"]):
        print(__doc__.strip())
        return 0
    if "--user-only" in argv:
        return user_step()
    command = installer_command(argv)
    print("About to run: " + " ".join(command))
    if command[0] == "sudo":
        print("It prints its plan and asks before changing anything.\n")
    code = subprocess.call(command)
    if code != 0 or "--dry-run" in argv:
        return code
    return user_step()


if __name__ == "__main__":
    sys.exit(main())
