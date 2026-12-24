from collections.abc import Callable, Iterable
from typing import Protocol, TypeAlias
from .status import RADIO_SILENCE_PATH, _ops_gui_module, rail_missing_note, tray_radio_silence
import os
import subprocess
import sys
import threading
import time
import typing
from pathlib import Path
from . import CONTROLLER_PATH
from .common import UTF8_LOCALE_WARNING, call_command, ensure_utf8_locale, has_desktop_session, is_ssh_session
from .config import GPIO_MAP, INSTALLED_PATH, read_boot_rail_config, load_install_meta
from .desktop import (
    STATUS_SHARE_SECONDS, menu_counts_as_open, ops_gui_running, ops_open, ops_shortcuts,
    shared_status
)
from .devices import companions_summary_line
from .gpio import GpioController, usb_rail_on_guarded
from .handover import CARRY_ON_NOTICE, carry_on_argv, handover_waiting, other_trays
from .install import (
    FINISH_ASKED_PATH, FINISH_PROMPT, NVME_FIRST_BOOT_ORDER, PENDING_NOTICE, SD_FIRST_BOOT_ORDER, UNFINISHED_NOTICE,
    check_update_available, close_processes, file_stamp, finish_prompt_due, get_boot_order, installer_window_open,
    pending_update, update_is_unfinished
)
from .power import SourceWatch, power_auto_apply, read_power_auto, read_power_source
from .service import service_check_due
from .telemetry import (
    BatteryGuard, battery_guard_command, blackbox_clear, blackbox_entry, blackbox_note,
    blackbox_record, blackbox_unclean, read_load_shed, read_safe_shutdown, read_undervoltage,
    set_backlight_percent, set_cpu_governor, shed_load, tray_guard_action, uptime_seconds
)


# ==============================
# GUI (Tray + Left-click window)
# ==============================
class BootMenu(typing.Protocol):
    def setTitle(self, title: str, /) -> None: ...


class BootAction(typing.Protocol):
    def setEnabled(self, enabled: bool, /) -> None: ...
    def setCheckable(self, checkable: bool, /) -> None: ...
    def setChecked(self, checked: bool, /) -> None: ...


def refresh_boot_menu(menu: BootMenu, actions: typing.Mapping[str, BootAction]) -> None:
    """Update Qt actions without triggering the user-only write handler."""
    try:
        rails = read_boot_rail_config()
    except (ValueError, OSError, RecursionError):
        rails = None
    menu.setTitle("Rails on boot" if rails is not None else "Rails on boot (unknown)")
    for feature, action in actions.items():
        action.setEnabled(rails is not None)
        action.setCheckable(rails is not None)
        if rails is not None:
            action.setChecked(rails[feature])


TrayShortcut: TypeAlias = tuple[str, str, str]  # kind, desktop file, label
TrayAction: TypeAlias = tuple[str, Callable[[], object]]


class FallbackApplication(Protocol):
    """Only the event-loop operations the fallback needs. CLI imports stay independent of Qt."""

    def setQuitOnLastWindowClosed(self, enabled: bool, /) -> None: ...
    def quit(self) -> None: ...
    def exec(self) -> int: ...


def fallback_window_actions(shortcuts: Iterable[TrayShortcut], open_ops: Callable[[str, str], object],
                            quit_fn: Callable[[], None]) -> list[TrayAction]:
    """(label, action) for every button in the no-tray fallback window: each installed ops shortcut (the
    control app and its diagnostics console), opened through the usual ops_open, then Quit. Each action takes
    no arguments, so the window just connects them. Nothing here touches hardware."""
    actions: list[TrayAction] = [(label, (lambda k=kind, p=path: open_ops(k, p))) for kind, path, label in shortcuts]
    actions.append(("Quit", quit_fn))
    return actions


def run_tray_fallback_window(app: FallbackApplication, instance_lock: object,
                             shortcuts: Iterable[TrayShortcut] | None = None,
                             open_ops: Callable[[str, str], str | None] = ops_open) -> int:
    """Shown when the session has no system tray: a small window that still offers the ops app, its
    diagnostics console and Quit, reusing the same launch handling the tray uses. The single-instance lock the
    caller already holds is kept alive on the window, so a second GUI still cannot start while it is open.
    Changes no hardware state."""
    window = _show_tray_fallback(app, shortcuts, open_ops)
    window._instance_lock = instance_lock
    return app.exec()


def _show_tray_fallback(app: FallbackApplication,
                        shortcuts: Iterable[TrayShortcut] | None = None,
                        open_ops: Callable[[str, str], str | None] = ops_open) -> typing.Any:
    from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QPushButton
    shortcuts = ops_shortcuts() if shortcuts is None else shortcuts
    app.setQuitOnLastWindowClosed(True)         # with no tray, closing the window is how you quit
    window = QWidget()
    window.setWindowTitle("AIOv2 Tools")
    layout = QVBoxLayout(window)
    message = "No system tray is available, so this window stands in for it."
    desktops = (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("XDG_SESSION_DESKTOP")
                or os.environ.get("DESKTOP_SESSION", ""))
    if any(name.startswith(("gnome", "ubuntu")) for name in desktops.lower().split(":")):
        message += (
            "\n\nEnable AppIndicator in GNOME Extensions and sign out and back in. "
            "On Ubuntu, install gnome-shell-extension-appindicator if it is missing."
        )
    guidance = QLabel(message)
    guidance.setWordWrap(True)
    layout.addWidget(guidance)

    def fit_guidance() -> None:
        # The GNOME instructions wrap to several lines with larger desktop fonts.
        width = max(360, window.minimumSizeHint().width(), guidance.fontMetrics().averageCharWidth() * 50)
        window.resize(width, max(200, layout.totalHeightForWidth(width)))

    def launch(kind: str, path: str) -> None:
        result = open_ops(kind, path)
        if result == "failed":
            note = "Could not open the shortcut. Check that it is still installed."
        elif result == "already":
            note = "uConsole Ops is already open."
        else:
            note = ""
        guidance.setText(message + ("\n\n" + note if note else ""))
        fit_guidance()

    for label, action in fallback_window_actions(shortcuts, launch, app.quit):
        button = QPushButton(label)
        button.clicked.connect(lambda _checked=False, run=action: run())
        layout.addWidget(button)
    window.ensurePolished()
    fit_guidance()
    window.show()
    return window


def _tray_watch(app: FallbackApplication, instance_lock: object,
                available: Callable[[], bool]) -> Callable[[], None]:
    """Allow short panel restarts, then expose the controls in the existing event loop."""
    missing = 0
    fallback = None

    def tick() -> None:
        nonlocal missing, fallback
        if available():
            missing = 0
            if fallback is not None:
                app.setQuitOnLastWindowClosed(False)
                fallback.hide()
                fallback.deleteLater()
                fallback = None
        elif fallback is None:
            missing += 1
            if missing >= 3:
                fallback = _show_tray_fallback(app)
                fallback._instance_lock = instance_lock

    return tick


TRAY_RAIL_LOOK_MS = 5000
FINISH_WATCH_MS = 4000


def finish_prompt_stale(unfinished: bool) -> bool:
    """True when the offer to finish an update should close by itself: there is nothing left to finish."""
    return not unfinished


def themed_panel(panel: object, module: Callable[[str], object] | None = None, app: object = None) -> bool:
    """Give one of the tray's panels the theme, colour and skin chosen in the Ops app, so it looks like the
    app's own panels. False, with the panel left as the desktop draws it, when the app is not installed beside
    the controller or its look cannot be built: a panel that shows plainly beats one that does not show."""
    look = (module or _ops_gui_module)("look")
    if look is None:
        return False
    try:
        if app is None:
            from PyQt6.QtWidgets import QApplication
            app = QApplication.instance()
        look.style_panel(panel, app)
    except Exception:
        return False
    return True


def tray_set_rail(feature: str, checked: bool, notify: Callable[[str], object]) -> int:
    """Switch one rail as the command line does: USB goes on through its brown-out guard, which can take seconds."""
    if feature == "USB" and checked:
        return usb_rail_on_guarded(notify)
    return GpioController.set_feature(feature, checked)


def tray_work(work: Callable[[], object], finish: Callable[[typing.Any], object],
              post: Callable[[Callable[[], object]], object]) -> threading.Thread:
    """Do slow work on its own thread, then hand `finish` its result through `post`, which runs it on the tray's own.
    Work that raised gives None."""
    def run() -> None:
        try:
            result = work()
        except Exception as exc:
            print(f"Tray: {exc}", file=sys.stderr)
            result = None
        post(lambda: finish(result))
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def tray_switch_rail(feature: str, checked: bool, notify: Callable[[str], object],
                     later: Callable[[int, Callable[[], None]], object],
                     switch: Callable[[str, bool], int] | None = None,
                     missing: Callable[[str], str | None] | None = None) -> int:
    """Switch a rail from the tray. After switching one on, look once for its device a few seconds later and
    tell the user if it has not turned up: the pin being on is not the device being there."""
    status = switch(feature, checked) if switch else tray_set_rail(feature, checked, notify)
    if checked and status == 0:
        def look() -> None:
            note = (missing or rail_missing_note)(feature)
            if note:
                notify(note)
        later(TRAY_RAIL_LOOK_MS, look)
    return status


def say_unfinished() -> None:
    """With no screen to ask on, say that an update still has to be finished and how."""
    if handover_waiting():
        if not sys.stderr.isatty():                             # on a terminal it has been said already
            print("\n" + CARRY_ON_NOTICE)
    elif state := pending_update():
        print("\n" + (PENDING_NOTICE if state == "program" else UNFINISHED_NOTICE))


def run_gui() -> None:
    if os.geteuid() == 0:
        print("Do not run GUI as root.")
        sys.exit(1)

    if is_ssh_session() and not has_desktop_session():
        print("GUI cannot be launched over SSH.")
        print("Run this on the device desktop or enable autostart.")
        say_unfinished()
        sys.exit(1)

    if not has_desktop_session():
        print("No graphical session detected.")
        print("Run the GUI from the device desktop or enable autostart.")
        say_unfinished()
        sys.exit(1)

    if not ensure_utf8_locale():
        print(UTF8_LOCALE_WARNING)

    try:
        from PyQt6.QtWidgets import (
            QApplication, QSystemTrayIcon, QMenu,
            QWidget, QVBoxLayout, QLabel, QCheckBox
        )
        from PyQt6.QtGui import QAction, QActionGroup, QIcon, QCursor
        from PyQt6.QtCore import Qt, QTimer, QLockFile, QObject, pyqtSignal
    except ImportError:
        # PyQt6 from apt lives in the system Python's dist-packages. If a venv
        # python (e.g. ~/.pygpsclient/bin) is first on PATH it can't see it,
        # so retry once with the system interpreter before giving up.
        system_python = "/usr/bin/python3"
        if (
            Path(system_python).exists()
            and Path(sys.executable).absolute() != Path(system_python)
            and not os.environ.get("AIOV2_CTL_REEXEC")
        ):
            os.environ["AIOV2_CTL_REEXEC"] = "1"
            os.execv(system_python, [system_python, CONTROLLER_PATH, *sys.argv[1:]])

        print("PyQt6 could not be imported.")
        print(f"Python in use: {sys.executable}")
        print("Install it with:")
        print("  sudo apt install python3-pyqt6")
        print("If it is already installed, a virtualenv python may be first on your PATH.")
        print("Check with: which python3  (expected: /usr/bin/python3)")
        sys.exit(1)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setDesktopFileName("aiov2_ctl")

    # QLockFile detects stale locks left by a crashed process, unlike
    # QSharedMemory which can stay claimed on Linux after a crash.
    lock_dir = Path.home() / ".cache" / "aiov2_ctl"
    lock_dir.mkdir(parents=True, exist_ok=True)
    instance_lock = QLockFile(str(lock_dir / "gui.lock"))
    instance_lock.setStaleLockTime(0)
    if not instance_lock.tryLock(100):
        print("AIOv2 GUI already running.")
        return
    # The original's tray holds a different lock, so one that is still up after an update has to be closed.
    if old_trays := other_trays():
        close_processes(old_trays)

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("No system tray available in this session. Showing the fallback window instead.")
        print("For the tray itself on GNOME (e.g. Ubuntu) install the AppIndicator extension:")
        print("  sudo apt install gnome-shell-extension-appindicator")
        print("Enable the extension in GNOME Extensions and sign out and back in if needed.")
        sys.exit(run_tray_fallback_window(app, instance_lock))

    tray = QSystemTrayIcon()

    # 1) Prefer installed PCB icon (system-wide asset path)
    icon = QIcon("/usr/local/share/aiov2_ctl/img/pcb-board.png")

    # 2) Fallback to desktop theme icon (same as autostart)
    if icon.isNull():
        icon = QIcon.fromTheme("utilities-system-monitor")

    # 3) Absolute last-resort Qt fallback
    if icon.isNull():
        icon = app.style().standardIcon(
            app.style().StandardPixmap.SP_ComputerIcon
        )

    tray.setIcon(icon)
    tray.setToolTip("AIOv2 Tools")



    # -------- Init Right-click menu --------
    menu = QMenu()
    actions = {}

    def open_ops(kind: str, path: str) -> None:
        result = ops_open(kind, path)
        if result == "already":
            tray.showMessage("uConsole Ops", "It is already open.", QSystemTrayIcon.MessageIcon.Information, 2500)
        elif result == "failed":
            tray.showMessage("uConsole Ops", "Could not open it.", QSystemTrayIcon.MessageIcon.Warning, 4000)

    ops_actions = []
    for kind, path, label in ops_shortcuts():
        a = QAction(label)
        a.triggered.connect(lambda _checked=False, kind=kind, path=path: open_ops(kind, path))
        menu.addAction(a)
        ops_actions.append(a)
    modes = _ops_gui_module("kit_modes")
    if modes is not None:
        modes.tray_menu(menu, lambda message: tray.showMessage("Kit modes", message))
    if ops_actions or modes is not None:
        menu.addSeparator()


    meta = load_install_meta()
    repo = None

    if isinstance(meta, dict) and isinstance(meta.get("repo_path"), str) and meta["repo_path"]:
        candidate = Path(meta["repo_path"])
        try:
            if candidate.is_dir():
                repo = str(candidate.resolve())
        except (OSError, RuntimeError):
            pass

    update_action = QAction("Checking for updates…")
    update_action.setEnabled(False)


    class TrayReply(QObject):
        ready = pyqtSignal(object)

    # Slow commands run on a thread of their own. What they have to show comes back here, to the tray's thread.
    tray_reply = TrayReply()
    tray_reply.ready.connect(lambda call: call(), Qt.ConnectionType.QueuedConnection)
    post = tray_reply.ready.emit

    def rail_notice(note: str) -> None:
        tray.showMessage("AIOv2 rail", note, QSystemTrayIcon.MessageIcon.Warning, 15000)

    def switch_rail(f: str, checked: bool) -> None:
        controls = (actions[f], checkboxes[f])
        for control in controls:
            control.setEnabled(False)

        def finish(_status: object) -> None:
            for control in controls:
                control.setEnabled(True)
            refresh(force=True)

        tray_work(lambda: tray_switch_rail(f, checked, lambda note: post(lambda: rail_notice(note)),
                                           lambda ms, look: post(lambda: QTimer.singleShot(ms, look))), finish, post)

    for f in GPIO_MAP:
        a = QAction(f)
        a.setCheckable(True)
        a.triggered.connect(
            lambda checked, f=f: switch_rail(f, checked)
        )
        menu.addAction(a)
        actions[f] = a

    menu.addSeparator()
    boot_menu = QMenu("Rails on boot")
    boot_actions = {}

    for f in GPIO_MAP:
        a = QAction(f)
        a.setCheckable(True)
        def on_boot_toggled(checked: bool, f: str = f) -> None:
            state = "on" if checked else "off"
            boot_menu.menuAction().setEnabled(False)

            def finish(rc: int | None) -> None:
                boot_menu.menuAction().setEnabled(True)
                if rc != 0:
                    tray.showMessage(
                        "AIOv2 Boot Rails",
                        "Boot rail changes need permission. Run once: sudo aiov2_ctl --setup-sudoers",
                        QSystemTrayIcon.MessageIcon.Warning,
                        5000,
                    )
                refresh()

            tray_work(lambda: call_command(
                ["sudo", "-n", "/usr/local/bin/aiov2_ctl", "--boot-rail", f, state],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ), finish, post)

        a.triggered.connect(on_boot_toggled)
        boot_menu.addAction(a)
        boot_actions[f] = a

    menu.addMenu(boot_menu)

    # Boot device (EEPROM boot order). Reads spawn a subprocess, so this
    # submenu is refreshed only at startup and after a change, not per tick.
    boot_device_menu = QMenu("Boot device")
    boot_device_actions = {}
    boot_device_group = QActionGroup(boot_device_menu)
    boot_device_group.setExclusive(True)

    def refresh_boot_device() -> None:
        order = get_boot_order()
        boot_device_actions["sd"].blockSignals(True)
        boot_device_actions["nvme"].blockSignals(True)
        boot_device_actions["sd"].setChecked(order == SD_FIRST_BOOT_ORDER)
        boot_device_actions["nvme"].setChecked(order == NVME_FIRST_BOOT_ORDER)
        boot_device_actions["sd"].blockSignals(False)
        boot_device_actions["nvme"].blockSignals(False)

    for mode, text in (("sd", "SD/eMMC first"), ("nvme", "NVMe first")):
        a = QAction(text)
        a.setCheckable(True)
        def on_boot_device_selected(checked: bool, mode: str = mode) -> None:
            boot_device_menu.menuAction().setEnabled(False)

            def finish(rc: int | None) -> None:
                boot_device_menu.menuAction().setEnabled(True)
                if rc != 0:
                    tray.showMessage(
                        "AIOv2 Boot Device",
                        "Boot device changes need permission. Run once: sudo aiov2_ctl --setup-sudoers",
                        QSystemTrayIcon.MessageIcon.Warning,
                        5000,
                    )
                else:
                    tray.showMessage(
                        "AIOv2 Boot Device",
                        "Boot order updated. Reboot for it to take effect.",
                        QSystemTrayIcon.MessageIcon.Information,
                        5000,
                    )
                refresh_boot_device()

            tray_work(lambda: call_command(
                ["sudo", "-n", "/usr/local/bin/aiov2_ctl", "--boot-device", mode],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ), finish, post)

        a.triggered.connect(on_boot_device_selected)
        boot_device_group.addAction(a)
        boot_device_menu.addAction(a)
        boot_device_actions[mode] = a

    menu.addMenu(boot_device_menu)
    refresh_boot_device()

    class SilenceReply(QObject):
        ready = pyqtSignal(bool, str)

    silence_reply = SilenceReply()
    silence_action = QAction("Radio silence")
    silence_action.setCheckable(True)

    def refresh_silence() -> None:
        try:
            engaged = Path(RADIO_SILENCE_PATH).exists()
        except OSError:
            engaged = False
        silence_action.setChecked(engaged)
        silence_action.setText("Restore Wi-Fi, Bluetooth and LoRa" if engaged else "Radio silence")

    def finish_silence(ok: bool, message: str) -> None:
        silence_action.setEnabled(True)
        refresh_silence()
        icon = QSystemTrayIcon.MessageIcon.Information if ok else QSystemTrayIcon.MessageIcon.Warning
        tray.showMessage("Radio silence", message, icon, 5000)
        refresh(force=True)

    def switch_silence(on: bool) -> None:
        silence_action.setEnabled(False)
        refresh_silence()

        def work() -> None:
            ok, message = tray_radio_silence(on)
            silence_reply.ready.emit(ok, message)

        threading.Thread(target=work, daemon=True).start()

    silence_reply.ready.connect(finish_silence, Qt.ConnectionType.QueuedConnection)
    silence_action.triggered.connect(switch_silence)
    menu.aboutToShow.connect(refresh_silence)
    menu.addAction(silence_action)

    app_services_menu = QMenu("App Services")

    mesh_title_action = QAction("meshtasticd.service")
    mesh_title_action.setEnabled(False)
    mesh_status_action = QAction("    Status: Stopped")
    mesh_status_action.setEnabled(False)
    mesh_start_action = QAction("    ▶ Start")
    mesh_stop_action = QAction("    ■ Stop")
    mesh_restart_action = QAction("    ↻ Restart")
    mesh_start_action.triggered.connect(lambda _=False: change_service("start", "meshtasticd.service"))
    mesh_stop_action.triggered.connect(lambda _=False: change_service("stop", "meshtasticd.service"))
    mesh_restart_action.triggered.connect(lambda _=False: change_service("restart", "meshtasticd.service"))

    app_services_menu.addAction(mesh_title_action)
    app_services_menu.addAction(mesh_status_action)
    app_services_menu.addAction(mesh_start_action)
    app_services_menu.addAction(mesh_stop_action)
    app_services_menu.addAction(mesh_restart_action)

    app_services_menu.addSeparator()

    readsb_title_action = QAction("readsb.service")
    readsb_title_action.setEnabled(False)
    readsb_status_action = QAction("    Status: Stopped")
    readsb_status_action.setEnabled(False)
    readsb_start_action = QAction("    ▶ Start")
    readsb_stop_action = QAction("    ■ Stop")
    readsb_restart_action = QAction("    ↻ Restart")
    readsb_start_action.triggered.connect(lambda _=False: change_service("start", "readsb.service"))
    readsb_stop_action.triggered.connect(lambda _=False: change_service("stop", "readsb.service"))
    readsb_restart_action.triggered.connect(lambda _=False: change_service("restart", "readsb.service"))

    app_services_menu.addAction(readsb_title_action)
    app_services_menu.addAction(readsb_status_action)
    app_services_menu.addAction(readsb_start_action)
    app_services_menu.addAction(readsb_stop_action)
    app_services_menu.addAction(readsb_restart_action)

    menu.addMenu(app_services_menu)

    menu.addSeparator()
    power_action = QAction("Power: -- W")
    power_action.setEnabled(False)
    menu.addAction(power_action)

    companion_action = QAction("Companions: --")
    companion_action.setEnabled(False)
    companion_action.setVisible(False)
    menu.addAction(companion_action)

    menu.addSeparator()
    menu.addAction("Add or remove features…", lambda: subprocess.Popen(
        [INSTALLED_PATH, "--installer"], start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    menu.addAction(update_action)

    menu.addSeparator()
    menu.addAction("Quit", app.quit)
    menu_active = [False]
    menu_opened_at: list[float | None] = [None]
    def on_menu_show() -> None:
        menu_active[0] = True
        menu_opened_at[0] = time.monotonic()
        refresh(force=True)
    def on_menu_hide() -> None:
        menu_active[0] = False

    menu.aboutToShow.connect(on_menu_show)
    menu.aboutToHide.connect(on_menu_hide)
    tray.setContextMenu(menu)

    # -------- Left-click window --------
    window = QWidget()
    window.setWindowTitle("AIO v2 Status")
    window.setWindowFlags(Qt.WindowType.Tool)
    layout = QVBoxLayout(window)

    power_label = QLabel("Power: -- W")
    layout.addWidget(power_label)

    checkboxes = {}
    for f in GPIO_MAP:
        cb = QCheckBox(f)
        cb.toggled.connect(
            lambda checked, f=f: switch_rail(f, checked)
        )
        layout.addWidget(cb)
        checkboxes[f] = cb

    # What systemd last said about each service: name -> (when, installed,
    # active). refresh() runs every second while the menu or window is
    # open; the answers are reused until service_check_due says ask again.
    service_seen: dict[str, tuple[float, bool | None, bool | None]] = {}

    def service_state(name: str, rail_on: bool, visible: bool, forced: bool) -> tuple[bool | None, bool | None]:
        seen = service_seen.get(name)
        last_asked = seen[0] if seen else None
        if seen is None or service_check_due(rail_on, visible, last_asked,
                                             time.monotonic(), forced):
            installed = GpioController._service_installed(name)
            active = GpioController._service_active(name) if installed else None
            seen = (time.monotonic(), installed, active)
            service_seen[name] = seen
        return seen[1], seen[2]

    def change_service(action: str, name: str) -> None:
        app_services_menu.menuAction().setEnabled(False)

        def finish(rc: int | None) -> None:
            app_services_menu.menuAction().setEnabled(True)
            if rc != 0:
                tray.showMessage("AIOv2 App Services",
                                 f"Could not {action} {name}. Check service status and sudoers permissions.",
                                 QSystemTrayIcon.MessageIcon.Warning, 5000)
            service_changed(name)

        tray_work(lambda: GpioController._run_service(action, name), finish, post)

    def service_changed(name: str) -> None:
        # The user just started or stopped it: forget the old answer.
        service_seen.pop(name, None)
        refresh()

    def refresh(force: bool = False) -> None:
        visible = window.isVisible() or menu_counts_as_open(menu_active[0], menu_opened_at[0], time.monotonic())
        if not force and not visible:
            return
        # one reading of the board, shared with the command line and the ops app
        status = shared_status(0 if force else STATUS_SHARE_SECONDS)
        summary = status.get("power")
        refresh_boot_menu(boot_menu, boot_actions)
        if summary:
            power_label.setText(
                f"{summary['mode']} | {summary['power']} W | {summary['capacity']}%"
            )
            power_action.setText(f"Power: {summary['power']} W")
        else:
            power_label.setText("Power: n/a")
            power_action.setText("Power: n/a")

        devices = status.get("companions") or []
        companion_action.setText(companions_summary_line(devices))
        companion_action.setVisible(bool(devices))

        rail_on = {}
        for f, p in GPIO_MAP.items():
            level = (status.get("rails") or {}).get(f)
            state = rail_on[f] = level == "on"
            label = f if level in ("on", "off") else f"{f} (unknown)"
            checkboxes[f].setText(label)
            actions[f].setText(label)

            checkboxes[f].blockSignals(True)
            checkboxes[f].setChecked(state)
            checkboxes[f].blockSignals(False)

            actions[f].blockSignals(True)
            actions[f].setChecked(state)
            actions[f].blockSignals(False)

        mesh_installed, mesh_active = service_state(
            "meshtasticd.service", rail_on.get("LORA", False), visible, force)
        if mesh_active is None:
            mesh_state = "Not installed" if mesh_installed is False else "Unknown"
            mesh_start_action.setVisible(False)
            mesh_stop_action.setVisible(False)
            mesh_restart_action.setVisible(False)
        else:
            mesh_state = "Running" if mesh_active else "Stopped"
            mesh_start_action.setVisible(True)
            mesh_stop_action.setVisible(True)
            mesh_restart_action.setVisible(True)
            mesh_start_action.setEnabled(not mesh_active)
            mesh_stop_action.setEnabled(mesh_active)

        mesh_status_action.setText(f"    Status: {mesh_state}")

        readsb_installed, readsb_active = service_state(
            "readsb.service", rail_on.get("SDR", False), visible, force)
        if readsb_active is None:
            readsb_state = "Not installed" if readsb_installed is False else "Unknown"
            readsb_start_action.setVisible(False)
            readsb_stop_action.setVisible(False)
            readsb_restart_action.setVisible(False)
        else:
            readsb_state = "Running" if readsb_active else "Stopped"
            readsb_start_action.setVisible(True)
            readsb_stop_action.setVisible(True)
            readsb_restart_action.setVisible(True)
            readsb_start_action.setEnabled(not readsb_active)
            readsb_stop_action.setEnabled(readsb_active)

        readsb_status_action.setText(f"    Status: {readsb_state}")

    def on_activate(reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            refresh(force=True)
            window.move(QCursor.pos())
            window.show()
            window.raise_()
            window.activateWindow()

    tray.activated.connect(on_activate)

    timer = QTimer()
    timer.timeout.connect(refresh)
    timer.timeout.connect(_tray_watch(app, instance_lock, QSystemTrayIcon.isSystemTrayAvailable))
    timer.start(1000)

    # The automatic power profile: applied here while the tray runs (and by the ops app's Power tab), never by
    # a service. Only a power source that has held for a few seconds counts, so a wobbly cable does nothing.
    power_watch = SourceWatch()

    def power_auto_tick() -> None:
        try:
            changed = power_watch.feed(read_power_source(), time.monotonic())
            if changed is not None and read_power_auto()["enabled"]:
                threading.Thread(target=power_auto_apply, daemon=True).start()
        except Exception:
            pass

    power_timer = QTimer()
    power_timer.timeout.connect(power_auto_tick)
    power_timer.start(2000)


    class UpdateSignal(QObject):
        result = pyqtSignal(bool)

    update_signal = UpdateSignal()

    def run_update() -> None:
        subprocess.Popen([
            "x-terminal-emulator",
            "-e",
            "aiov2_ctl --update"
        ])
        update_action.setText("Updating...")
        update_action.setEnabled(False)
        # Recheck after 30 seconds (time for update to complete)
        QTimer.singleShot(30000, update_check)

    # Connected once. Connecting inside update_check stacked handlers.
    update_action.triggered.connect(run_update)

    def on_update_result(available: bool) -> None:
        if available:
            update_action.setText("Update available → Install")
            update_action.setEnabled(True)
            tray.showMessage(
                "AIOv2 Update",
                "A new version is available. Right-click to install.",
                QSystemTrayIcon.MessageIcon.Information,
                30000  # Show for 30 seconds
            )
        elif update_is_unfinished():
            # An older updater put this version in place without running its installer.
            update_action.setText("Finish the update → Install")
            update_action.setEnabled(True)
        else:
            update_action.setText("Up to date")
            update_action.setEnabled(False)

    update_signal.result.connect(on_update_result)

    def update_check() -> None:
        if not repo:
            update_action.setText("Not installed from git")
            return

        # git fetch can take seconds, so keep it off the Qt main thread.
        threading.Thread(
            target=lambda: update_signal.result.emit(check_update_available(repo)),
            daemon=True,
        ).start()

    # Initial check after 10 seconds
    QTimer.singleShot(10000, update_check)

    def finish_prompt() -> None:
        # An older updater put this version in place without running its installer: offer to finish, once.
        stamp = file_stamp(INSTALLED_PATH)
        try:
            asked = Path(FINISH_ASKED_PATH).read_text()
        except OSError:
            asked = ""
        if not finish_prompt_due(update_is_unfinished(), stamp, asked):
            return
        if installer_window_open():
            return                      # the installer is already on the screen: a second way in only confuses
        try:
            marker = Path(FINISH_ASKED_PATH)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(stamp)
        except OSError:
            pass
        from PyQt6.QtWidgets import QMessageBox
        box = QMessageBox()
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("AIO v2: finish the update")
        box.setText(FINISH_PROMPT)
        now = box.addButton("Finish now", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        themed_panel(box)
        # Finished some other way while this is up (a terminal, a script): take the question away.
        watch = QTimer(box)
        watch.timeout.connect(lambda: finish_prompt_stale(update_is_unfinished()) and box.reject())
        watch.start(FINISH_WATCH_MS)
        box.exec()
        watch.stop()
        if box.clickedButton() is now and handover_waiting():
            subprocess.Popen([*carry_on_argv(), "--again"], start_new_session=True,      # the original's update
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif box.clickedButton() is now and update_is_unfinished() and not installer_window_open():
            subprocess.Popen([INSTALLED_PATH, "--installer"], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    QTimer.singleShot(5000, finish_prompt)

    # Periodic recheck every 3 hours
    update_timer = QTimer()
    update_timer.timeout.connect(update_check)
    update_timer.start(10800000)  # 3 hours in milliseconds


    # Battery guard: warnings and the optional safe shutdown while the ops app is closed (it takes over when open)
    guard, guard_box = BatteryGuard(), [None]
    guard_icons = {"warn": QSystemTrayIcon.MessageIcon.Warning, "hot": QSystemTrayIcon.MessageIcon.Critical}

    def guard_close_box() -> None:
        if guard_box[0] is not None:
            guard_box[0].close()
            guard_box[0] = None

    def guard_cancel() -> None:
        guard_close_box()
        ev = guard.cancel(time.monotonic())
        tray.showMessage(ev["title"], ev["body"], QSystemTrayIcon.MessageIcon.Warning, 8000)

    def guard_shed() -> None:
        # Only things the app already drives: the SDR rail off, the screen to minimum, the governor eased.
        def sdr_off() -> None:
            pin = GPIO_MAP.get("SDR")
            if pin is not None:
                GpioController.set_gpio(pin, False)
        shed_load(sdr_off=sdr_off, dim=lambda: set_backlight_percent(1), governor=lambda: set_cpu_governor("powersave"))

    def guard_tick() -> None:
        if ops_gui_running():
            guard.countdown_ends = None                    # the app has the board; it runs the guard
            guard_close_box()
            return
        status = shared_status(STATUS_SHARE_SECONDS)
        uv = read_undervoltage()
        events = guard.step(status.get("power"), time.monotonic(), uptime_seconds(), read_safe_shutdown(),
                            uv, read_load_shed())
        t = guard.last
        if t and guard.active() != "ok" and t.get("discharging"):
            blackbox_record(blackbox_entry(t, guard.active(), uv))
        elif guard.active() == "ok":
            blackbox_clear()
        for ev in events:
            kind = tray_guard_action(ev)
            if kind == "sync":
                threading.Thread(target=os.sync, daemon=True).start()
            elif kind == "shed":
                guard_shed()
                tray.showMessage(ev["title"], ev["body"], QSystemTrayIcon.MessageIcon.Critical, 20000)
            elif kind == "message":
                body = ev["body"] + (" To shut down safely when it is about to cut out: aiov2_ctl --battery-guard on"
                                     if ev.get("offer") else "")
                tray.showMessage(ev["title"], body, guard_icons.get(ev["level"], QSystemTrayIcon.MessageIcon.Information),
                                 20000)
            elif kind == "countdown":
                from PyQt6.QtWidgets import QMessageBox
                guard_close_box()
                box = QMessageBox()
                box.setIcon(QMessageBox.Icon.Warning)
                box.setWindowTitle("AIO v2: battery")
                box.setText(f"{ev['title']}. {ev['body']}")
                box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole).clicked.connect(guard_cancel)
                themed_panel(box)
                box.setModal(False)
                box.show()
                guard_box[0] = box
            elif kind == "close":
                guard_close_box()
                tray.showMessage(ev["title"], ev["body"], QSystemTrayIcon.MessageIcon.Information, 8000)
            elif kind == "shutdown":
                guard_close_box()
                out = []
                if battery_guard_command(["check", "--shutdown-now", "--latched"],
                                         power_fn=lambda: status.get("power"), shed_fn=guard_shed,
                                         out=out.append) != 0:
                    tray.showMessage("Shutdown did not happen", " ".join(out), QSystemTrayIcon.MessageIcon.Warning, 20000)

    _survivor = blackbox_unclean()
    if _survivor:
        tray.showMessage("Battery: the last shutdown was unclean", blackbox_note(_survivor),
                         QSystemTrayIcon.MessageIcon.Warning, 20000)
        blackbox_clear()

    guard_timer = QTimer()
    guard_timer.timeout.connect(guard_tick)
    guard_timer.start(5000)

    tray.show()
    sys.exit(app.exec())
