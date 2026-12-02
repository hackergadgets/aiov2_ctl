"""Launch an installed Tor Browser in a separate process."""
import os
from pathlib import Path
from shutil import which
from subprocess import Popen
import sys

from .browser import external_address

DOWNLOADS = "https://www.torproject.org/download/"


def command():
    if sys.platform == "darwin":
        for directory in (Path("/Applications"), Path.home() / "Applications"):
            app = directory / "Tor Browser.app"
            if app.is_dir():
                return ["/usr/bin/open", "-a", str(app)]
    elif sys.platform == "win32":
        desktop = Path.home() / "Desktop"
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        for directory in (desktop, Path.home() / "Downloads", local, local / "Programs"):
            browser = directory / "Tor Browser" / "Browser"
            launcher = browser / "firefox.exe"
            if launcher.is_file() and (browser / "TorBrowser").is_dir():
                return [str(launcher)]
    else:
        launcher = which("torbrowser-launcher") or which("start-tor-browser")
        if launcher:
            return [launcher]
        home = Path.home()
        data = Path(os.environ.get("XDG_DATA_HOME", home / ".local" / "share"))
        for directory in (data, home, home / "Downloads", Path("/opt")):
            launcher = directory / "tor-browser" / "Browser" / "start-tor-browser"
            if launcher.is_file() and os.access(launcher, os.X_OK):
                return [str(launcher), "--detach"]
    return None


def open_browser(address=None):
    if address is not None:
        address = external_address(address)
        if not address:
            raise ValueError("Enter a full HTTP or HTTPS address.")
    args = command()
    if args is None:
        return False
    if address is not None:
        args = [*args, address]
    Popen(args)
    return True


def open_from_ui(window, *, enter_address=False):
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QDesktopServices
    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    address = None
    if enter_address:
        address, accepted = QInputDialog.getText(
            window, "Open an address in Tor Browser", "HTTP or HTTPS address")
        if not accepted:
            return
    try:
        if open_browser(address):
            return
    except ValueError as error:
        QMessageBox.warning(window, "Tor Browser", str(error))
        return
    except OSError:
        QMessageBox.warning(window, "Tor Browser", "Could not start the installed Tor Browser.")
        return
    answer = QMessageBox.question(window, "Tor Browser",
                                  "IGA could not find Tor Browser. Open the official download page?")
    if answer == QMessageBox.StandardButton.Yes:
        QDesktopServices.openUrl(QUrl(DOWNLOADS))


def add_menu(window, menu):
    privacy = menu.addMenu("Privacy")
    privacy.addAction("Open Tor Browser").triggered.connect(lambda: open_from_ui(window))
    privacy.addAction("Open an address in Tor Browser").triggered.connect(
        lambda: open_from_ui(window, enter_address=True))
