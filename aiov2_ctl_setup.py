#!/usr/bin/env python3
"""aiov2-ctl-setup: the system step after `pip install aiov2-ctl`.

pip only puts Python files in place. The rest (apt packages, systemd units, udev and sudo rules, the
/usr/local/bin/aiov2_ctl command, desktop files) needs root, so this hands over to the controller's own
installer, `aiov2_ctl --install`, under sudo, exactly as install.sh does for a checkout. It then writes the
Ops app's start-menu entries and the bundled fonts as you, pointing them at this Python.

    aiov2-ctl-setup                  keep your selection, or start with public features except IGA and companion USB permissions
    aiov2-ctl-setup --all            all public features, including IGA
    aiov2-ctl-setup --dry-run        show the plan and change nothing (no root needed)
    aiov2-ctl-setup --only core,app  any other flags are passed on to: aiov2_ctl --install
    aiov2-ctl-setup --user-only      only the start-menu entries and fonts, no root step
"""

import os
import shutil
import subprocess
import sys

from collections.abc import Mapping, Sequence
from pathlib import Path

HERE = str(Path(__file__).absolute().parent)
SELECTION_FLAGS = ("--all", "--only", "--without", "--pick", "--repair")


def installer_command(argv: Sequence[str], python: str | None = None, controller: str | None = None) -> list[str]:
    """The command that runs the controller's installer: --bootstrap unless a flag already chooses what to install,
    under sudo unless it is a dry run or this is root already."""
    python = python or sys.executable
    controller = controller or str(Path(HERE) / "aiov2_ctl.py")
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


def fonts_folder(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    base = env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return str(Path(base) / "fonts" / "aiov2_ctl")


def install_fonts(source: str | Path | None = None, target: str | Path | None = None) -> list[str]:
    """Copy the bundled fonts into the user's fonts folder, leaving any already there. Returns those copied."""
    folder = Path(source) if source else Path(HERE) / "ops_gui" / "_assets" / "fonts"
    target_dir = Path(target or fonts_folder())
    if not folder.is_dir():
        return []
    copied = []
    for font in sorted(folder.iterdir()):
        if font.suffix not in (".ttf", ".otf", ".txt") or not font.is_file():
            continue
        destination = target_dir / font.name
        if destination.exists() or destination.is_symlink():
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(font, destination)
        copied.append(str(destination))
    if copied and shutil.which("fc-cache"):
        subprocess.run(["fc-cache", "-f", str(target_dir)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    return copied


def user_step(only: str | None = None) -> int:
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


def main(argv: Sequence[str] | None = None) -> int:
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
    # The interactive installer owns its individual deadlines. Killing it mid-apt
    # could interrupt a package transaction while it waits for a user decision.
    try:
        code = subprocess.run(command, check=False, timeout=None).returncode
    except OSError as exc:
        print(f"Could not start the installer: {exc}", file=sys.stderr)
        return 1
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
