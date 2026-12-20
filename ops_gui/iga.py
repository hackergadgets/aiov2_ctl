"""AIO adapter for the pinned IGA browser package."""
import fcntl
import os
import shutil
from types import SimpleNamespace

from vendor.iga.iga_browser import browser

PACKAGE = "python3-pyqt6.qtwebengine"
FIX_COMMAND = f"sudo apt install {PACKAGE}"


def __getattr__(name):
    return getattr(browser, name)


# ---- switched on or not
def user_folder(home=None):
    """Where the installer keeps this user's IGA switch; bookmarks, history and the browser profile go here too."""
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "iga")


def profile_lock(folder, mode):
    """Keep the lock alongside the browser directory so removing data cannot invalidate the lock."""
    parent = os.path.dirname(folder)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    fd = os.open(os.path.join(parent, ".iga-profile.lock"), os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    lock = os.fdopen(fd, "rb")
    try:
        fcntl.flock(lock, mode | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise
    return lock


def purge_profile(folder=None):
    """Called as the user, after removal of the feature switch."""
    if os.geteuid() == 0:
        raise PermissionError("Remove the IGA profile as its owner.")
    folder = folder or user_folder()
    if not os.path.lexists(folder):
        return
    try:
        lock = profile_lock(folder, fcntl.LOCK_EX)
    except BlockingIOError as exc:
        raise ValueError("Close IGA and the Ops app before deleting the profile.") from exc
    with lock:
        if enabled(folder):
            raise ValueError("Remove the IGA feature before deleting its profile.")
        shutil.rmtree(folder)


def clear_saved_history(*, standalone=False):
    """Delete only the chosen profile's visited-page list, without following directory links."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        root = os.open(user_folder(), flags)
        try:
            folder = os.open("standalone", flags, dir_fd=root) if standalone else root
            try:
                os.unlink(os.path.basename(browser.history_path("")), dir_fd=folder)
            finally:
                if standalone:
                    os.close(folder)
        finally:
            os.close(root)
    except FileNotFoundError:
        pass


def profile_folder(home=None):
    return os.path.join(user_folder(home), "profile")


def enabled(user=None, isfile=os.path.isfile):
    """True when the installer's IGA browser feature is on for this user: its switch file is there."""
    from . import feature_switch

    return feature_switch.enabled(user or user_folder(), isfile)


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the feature is installed; never otherwise."""
    return enabled(user, isfile)


def engine_missing_text(error, *, standalone=False):
    """What the tab or standalone window says when Qt WebEngine cannot be loaded."""
    why = str(error).strip() or type(error).__name__
    recovery = ("Close this window and reopen IGA. If you followed a link, open the link again."
                if standalone else "Please restart the ops app. The rest of the app is not affected.")
    return (f"IGA cannot start: Qt WebEngine is not installed or does not work here ({why}).\n\n"
            f"Install it with:\n{FIX_COMMAND}\n\n{recovery}")


def open_link(url):
    """Respect the selected browser even if IGA cannot accept the address or start."""
    import sys
    from pathlib import Path
    from PyQt6.QtCore import QProcess
    from PyQt6.QtGui import QDesktopServices
    from . import data

    if wanted() and browser.settings_from(data.load_settings())["iga_open_links"]:
        # QUrl's display form decodes spaces, which the address validator rejects.
        address = browser.external_address(bytes(url.toEncoded()).decode("ascii"))
        if not address:
            return False
        # Avoid starting Python and Qt just to forward a link to an open window.
        # Keep the local wait short on the Ops event thread.
        from . import iga_window, single_instance
        name, message = iga_window.launcher_request(address)
        if single_instance.signal_existing(name, timeout_ms=25, message=message, require_write=True):
            return True
        started, _pid = QProcess.startDetached(sys.executable, ["-m", "ops_gui", "--iga", address],
                                               str(Path(__file__).resolve().parent.parent))
        return started
    return QDesktopServices.openUrl(url)


def pending_folder(home=None):
    """Where a download is written while you choose where it goes: in IGA's own private folder."""
    return os.path.join(user_folder(home), "pending")


def pad_action(page, action, back, fullscreen):
    """Handle joystick events only inside the active browser, including Chromium's focus proxy."""
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtGui import QKeyEvent
    from PyQt6.QtWidgets import QApplication, QAbstractButton, QTabBar

    window = page.window()
    focus = QApplication.focusWidget()
    if (QApplication.activeWindow() is not window or window.isMinimized() or not page.isVisible()
            or QApplication.activeModalWidget() or QApplication.activePopupWidget()
            or focus is None or not page.isAncestorOf(focus)):
        return False

    if action == "b":
        back()
    elif action == "x":
        page.key_act("reload")
    elif action == "y":
        fullscreen()
    elif action == "down" and isinstance(focus, QTabBar):
        page.arrive()
    elif action == "a" and isinstance(focus, QAbstractButton):
        focus.click()
    else:
        keys = {"up": Qt.Key.Key_Up, "down": Qt.Key.Key_Down, "left": Qt.Key.Key_Left,
                "right": Qt.Key.Key_Right, "a": Qt.Key.Key_Return}
        key = keys.get(action)
        if key is None:
            return False
        mods = Qt.KeyboardModifier.NoModifier
        # The web view has many links but is a single widget to Ops.
        widget = focus
        while widget is not page and widget is not None:
            if widget.property("typing_zone") and action in ("left", "right"):
                key = Qt.Key.Key_Tab
                if action == "left":
                    mods = Qt.KeyboardModifier.ShiftModifier
                break
            widget = widget.parentWidget()
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QApplication.sendEvent(focus, QKeyEvent(kind, key, mods))
    return True


def build(win, standalone=False, initial_url=None):
    from . import data, pixelicon, style
    from .foldertabs import FolderTabBar

    feature_folder = user_folder()
    folder = os.path.join(feature_folder, "standalone") if standalone else feature_folder

    def lock_profile(application):
        if not hasattr(application, "_iga_profile_lock"):
            application._iga_profile_lock = profile_lock(feature_folder, fcntl.LOCK_SH)

    host = SimpleNamespace(
        folder=folder,
        tokens=lambda: style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"],
        load_settings=data.load_settings,
        bitmap_icon=pixelicon.bitmap_icon,
        pixel_font=style.pixel_font,
        tab_bar=FolderTabBar,
        window_shortcuts=False,
        engine_missing_text=lambda error: engine_missing_text(error, standalone=standalone),
        lock_profile=lock_profile,
    )
    return browser.build(win, host, initial_url)
