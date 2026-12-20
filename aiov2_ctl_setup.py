#!/usr/bin/env python3
"""aiov2-ctl-setup: the system step after `pip install aiov2-ctl`.

pip only puts Python files in place. The rest (apt packages, systemd units, udev and sudo rules, the
/usr/local/bin/aiov2_ctl command, desktop files) needs root, so this hands over to the controller's own
installer, `aiov2_ctl --install`, under sudo, exactly as install.sh does for a checkout. It then writes the
Ops app's start-menu entries and the bundled fonts as you, pointing them at this Python.

    aiov2-ctl-setup                  keep your selection, or start with public features except IGA
    aiov2-ctl-setup --all            all public features, including IGA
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
    """The command that runs the controller's installer: --bootstrap unless a flag already chooses what to install,
    under sudo unless it is a dry run or this is root already."""
    python = python or sys.executable
    controller = controller or os.path.join(HERE, "aiov2_ctl.py")
    args = list(argv)
    if not any(flag in args for flag in SELECTION_FLAGS):
        args.append("--bootstrap")
    # Never elevate a venv interpreter or load its startup hooks as root.
    if "--dry-run" in args:
        return [python, controller, "--install", *args]
    command = ["/usr/bin/python3", "-I", "-S", controller, "--install", *args]
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    if not root:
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
        subprocess.run(["fc-cache", "-f", target], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    return copied


def user_step(only=None):
    """The start-menu entries and fonts, as the desktop user. Never as root: they belong in your home."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        print("Skipping the start-menu entries and fonts: run aiov2-ctl-setup as yourself for those.")
        return 0
    from ops_gui import launchers

    try:
        for path in launchers.install(HERE, python=sys.executable, only=only):
            print(f"Wrote {path}")
    except (OSError, ValueError) as exc:
        print(f"Could not write the start-menu entries: {exc}", file=sys.stderr)
        return 1
    if only != "console":
        for path in install_fonts():
            print(f"Installed {path}")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] in (["--help"], ["-h"]):
        print(__doc__.strip())
        return 0
    if "--user-only" in argv:
        if "--dry-run" in argv:
            print("Would install user menu entries and bundled fonts.")
            return 0
        if argv != ["--user-only"]:
            print("Use --user-only on its own or with --dry-run.", file=sys.stderr)
            return 2
        return user_step()
    command = installer_command(argv)
    print("About to run: " + " ".join(command))
    if command[0] == "sudo":
        print("It prints its plan and asks before changing anything.\n")
    import aiov2_ctl as controller

    previous = controller.load_install_result()
    code = subprocess.call(command)
    if code != 0 or "--dry-run" in argv:
        return code
    result = controller.load_install_result()
    # The installer also returns zero when the user declines its plan.
    if not result or result == previous or result.get("phase") != "install":
        print("No new install record. To add your menu entries and fonts, use --user-only.")
        return 0
    selected = set(result.get("features", ())) & {"app", "console"}
    if "--only" in argv or "--without" in argv:
        opts = controller.parse_install_args(argv)
        if opts["only"] is not None:
            selected.intersection_update(opts["only"])
        selected.difference_update(opts["without"])
    if not selected:
        return 0
    return user_step(only=next(iter(selected)) if len(selected) == 1 else None)


if __name__ == "__main__":
    sys.exit(main())
