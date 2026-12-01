"""Wayland idle integration and discoverable desktop screensaver launchers."""
import configparser
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile


def applications_home():
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "applications"


def register():
    """Install app-independent launchers for this user. Never start a saver or edit desktop lock settings."""
    from . import screensaver

    target = applications_home()
    target.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).resolve().parent.parent
    for kind, name in screensaver.KINDS:
        if kind == "signals":
            continue
        fields = [sys.executable, "-m", "ops_gui.desktop_saver", kind]
        def quote(word):
            return '"' + word.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
        path = target / f"aiov2-screensaver-{kind}.desktop"
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target, delete=False) as output:
            try:
                output.write("[Desktop Entry]\nType=Application\nName=AIO " + name
                             + "\nCategories=Screensaver;\nPath=" + str(script).replace("\\", "\\\\").replace("\n", "\\n")
                             + "\nExec=" + " ".join(map(quote, fields)) + "\n")
                output.flush()
                os.replace(output.name, path)
            finally:
                Path(output.name).unlink(missing_ok=True)


def installed():
    """Read screensaver desktop entries in XDG search order. Simple standalone Exec only."""
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    roots = [data_home, *(part for part in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":") if part)]
    entries, seen = {}, set()
    for root in roots:
        for path in sorted((Path(root) / "applications").glob("*.desktop")):
            if path.name.startswith("aiov2-screensaver-") or path.name in seen:
                continue
            seen.add(path.name)
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(path, encoding="utf-8")
                row = parser["Desktop Entry"]
                categories = row.get("Categories", "").split(";")
                if ("Screensaver" not in categories or row.get("Type") != "Application"
                        or row.getboolean("Hidden", False) or row.getboolean("Terminal", False)):
                    continue
                argv = shlex.split(row["Exec"])
                if argv and shutil.which(argv[0]) and not any("%" in arg for arg in argv):
                    entries["desktop:" + path.name] = (row["Name"], argv)
            except (OSError, KeyError, ValueError, configparser.Error):
                continue
    return entries


def idle_command(kind, minutes):
    if not os.getenv("WAYLAND_DISPLAY") or not shutil.which("swayidle") or kind == "signals":
        return None
    from . import screensaver
    root = Path(__file__).resolve().parent.parent
    child = shlex.join([sys.executable, "-m", "ops_gui.desktop_saver", kind])
    command = "cd " + shlex.quote(str(root)) + " && exec " + child
    wake = "cd " + shlex.quote(str(root)) + " && exec " + shlex.join(
        [sys.executable, "-m", "ops_gui.desktop_saver", "--wake"])
    return ["swayidle", "timeout", str(screensaver.minutes_of(minutes) * 60), command, "resume", wake]


def build(win):
    from PyQt6.QtCore import QProcess

    # One watchdog. A failed or unsupported compositor connection leaves the window timer available.
    process = QProcess(win)
    process.setStandardOutputFile(QProcess.nullDevice())
    process.setStandardErrorFile(QProcess.nullDevice())

    def sync():
        command = idle_command(win.settings.get("saver_kind") or "mandelbrot",
                               win.settings.get("saver_minutes")) if win.settings.get("saver_on") else None
        if process.state() != QProcess.ProcessState.NotRunning:
            process.terminate()
            if not process.waitForFinished(300):
                process.kill()
                process.waitForFinished(300)
        if command:
            process.start(command[0], command[1:])

    def available():
        return process.state() == QProcess.ProcessState.Running

    return sync, available


def preview(kind):
    item = installed().get(kind)
    if item:
        return subprocess.Popen(item[1], start_new_session=True)
    return None


def main(kind):
    from PyQt6.QtCore import QEvent, QTimer, QLockFile, QStandardPaths
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket
    from PyQt6.QtWidgets import QApplication, QWidget
    from . import data, pixel, screensaver, style

    class Window(QWidget):
        def sync_presentation(self):
            pass

        def saver_stop(self):
            self.close()

        def eventFilter(self, obj, event):
            if event.type() in (QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress,
                                QEvent.Type.TouchBegin, QEvent.Type.Wheel):
                self.close()
                return True
            return False

        def resizeEvent(self, event):
            self.saver.setGeometry(self.rect())
            super().resizeEvent(event)

    app = QApplication([sys.argv[0]])
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation)
    if not location:
        return 1
    runtime = Path(location)
    socket_name = str(runtime / "aiov2-desktop-saver.sock")
    if kind == "--wake":
        socket = QLocalSocket()
        socket.connectToServer(socket_name)
        if socket.waitForConnected(500):
            socket.disconnectFromServer()
        return 0
    lock = QLockFile(str(runtime / "aiov2-desktop-saver.lock"))
    if not lock.tryLock(0):
        return 0
    listener = QLocalServer()
    listener.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(socket_name)
    if not listener.listen(socket_name):
        return 1
    listener.newConnection.connect(app.quit)
    if kind.startswith("desktop:"):
        child = preview(kind)
        if child is None:
            return 1
        timer = QTimer()
        timer.timeout.connect(lambda: app.quit() if child.poll() is not None else None)
        timer.start(250)
        try:
            return app.exec()
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
    settings = data.load_settings()
    style.set_feature(settings.get("accent"))
    pixel.set_contrast(settings.get("high_contrast"))
    window = Window()
    window.saver = screensaver.build(window)
    app.installEventFilter(window)
    window.showFullScreen()
    window.activateWindow()
    QTimer.singleShot(0, lambda: window.saver.start(kind))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
