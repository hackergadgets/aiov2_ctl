"""Restart the primary Ops process after normal window cleanup."""
import os
from pathlib import Path
import sys

from . import startup


def request(window, app):
    """Let Files veto the exit. Never start a second copy during shutdown."""
    if window._closing or getattr(window, "_restart_plan", None) is not None:
        return False
    root = Path(__file__).resolve().parent.parent
    python = sys.executable
    if not python or not os.access(python, os.X_OK) or not os.access(root / "ops_gui" / "__main__.py", os.R_OK):
        window.say("Cannot start Ops from this installation. Check the installation and try again.", 12)
        return False
    full = window.isFullScreen() or window.peek.get("peeking", False)
    argv = [python, "-m", "ops_gui"]
    if full:
        argv.append(startup.FLAG)
    if not window.close():
        return False
    window._restart_plan = root, argv
    app.quit()
    return True


def after_loop(window, app, code):
    """Keep the service's main PID. A child spawned before exit can die with the service."""
    plan = getattr(window, "_restart_plan", None)
    if code or plan is None:
        return code
    root, argv = plan
    server = getattr(app, "_single_instance_server", None)
    if server is not None:
        server.close()
    try:
        os.chdir(root)
        os.execv(argv[0], argv)
    except OSError as exc:
        from PyQt6.QtWidgets import QMessageBox
        text = f"Ops could not restart. Open uConsole Ops from the Apps menu.\n\n{exc}"
        print(text, file=sys.stderr)
        QMessageBox.critical(None, "Restart Ops", text)
    return 1
