"""Wayland idle integration and discoverable desktop screensaver launchers."""
import configparser
import fcntl
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time


WHICH_TTL = 30.0
_which_cache = {}


def lock_available(environ=None, which=None):
    """(ready, why not) for the desktop lock timeout: it needs a Wayland session with swayidle and swaylock."""
    environ = os.environ if environ is None else environ
    which = shutil.which if which is None else which
    if not environ.get("WAYLAND_DISPLAY"):
        return False, "it needs a Wayland desktop session."
    missing = [tool for tool in ("swayidle", "swaylock") if not which(tool)]
    if missing:
        return False, "%s not installed (sudo apt install %s)." % (" and ".join(missing), " ".join(missing))
    return True, ""


def which(program):
    """shutil.which, remembered per PATH for a short while: the idle tick asks every few seconds."""
    key = (program, os.environ.get("PATH"))
    now = time.monotonic()
    hit = _which_cache.get(key)
    if hit is not None and now - hit[0] < WHICH_TTL:
        return hit[1]
    found = shutil.which(program)
    _which_cache[key] = (now, found)
    return found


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
                if argv and which(argv[0]) and not any("%" in arg for arg in argv):
                    entries["desktop:" + path.name] = (row["Name"], argv)
            except (OSError, KeyError, ValueError, configparser.Error):
                continue
    return entries


LOCK_MINUTES = (0, 1, 2, 5, 10, 15, 30, 60)
ROOT = Path(__file__).resolve().parent.parent


def launcher_command(argument):
    words = [sys.executable, "-m", "ops_gui.desktop_saver", argument]
    return "cd " + shlex.quote(str(ROOT)) + " && exec " + shlex.join(words)


def idle_command(kind, minutes, lock_minutes=0):
    from . import screensaver

    if not os.getenv("WAYLAND_DISPLAY"):
        return None
    swayidle = which("swayidle")
    if not swayidle:
        return None
    saver_seconds = screensaver.minutes_of(minutes) * 60
    locker = which("swaylock") if lock_minutes in LOCK_MINUTES[1:] else None
    lock_seconds = lock_minutes * 60 if locker else 0
    supported = ((kind in dict(screensaver.KINDS) and kind != "signals")
                 or (bool(kind) and kind.startswith("desktop:") and kind in installed()))
    show_saver = supported and (not lock_seconds or saver_seconds < lock_seconds)
    args = [swayidle]
    if show_saver:
        args += ["timeout", str(saver_seconds), launcher_command(kind), "resume", launcher_command("--wake")]
    if locker:
        # A lock earlier than, or simultaneous with, the saver takes priority.
        args += ["timeout", str(lock_seconds), shlex.join([locker, "-f"])]
    return args if len(args) > 1 else None


def session_paths():
    runtime, display = os.getenv("XDG_RUNTIME_DIR"), os.getenv("WAYLAND_DISPLAY")
    if not runtime or not display:
        return None
    socket = Path(runtime) / display
    try:
        info = socket.stat()
    except OSError:
        return None
    if not stat.S_ISSOCK(info.st_mode):
        return None
    key = hashlib.sha256(os.fsencode(socket)).hexdigest()[:16]
    return socket, (info.st_dev, info.st_ino), Path(runtime) / f"aiov2-idle-{key}.lock"


def install_session_launcher():
    config = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = config / "autostart" / "aiov2-desktop-idle.desktop"
    path.parent.mkdir(parents=True, exist_ok=True)
    def desktop_value(value):
        return str(value).replace("\\", "\\\\").replace("\n", "\\n")
    executable = desktop_value(sys.executable).replace('"', '\\"').replace("%", "%%")
    text = ("[Desktop Entry]\nType=Application\nName=AIO desktop idle\n"
            f'Path={desktop_value(ROOT)}\nExec="{executable}" -m ops_gui.desktop_saver --watch\n')
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
            try:
                out.write(text)
                out.flush()
                os.replace(out.name, path)
            finally:
                Path(out.name).unlink(missing_ok=True)


def policy(settings):
    kind = (settings.get("saver_kind") or "mandelbrot") if settings.get("saver_on") else None
    return idle_command(kind,
                        settings.get("saver_minutes"), settings.get("saver_lock_minutes", 0))


def stop_idle(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def watch():
    """Run one watcher per compositor. Preference edits replace its idle registration in place."""
    from . import data

    paths = session_paths()
    if paths is None:
        return 1
    socket, identity, state = paths
    process = previous = None
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with state.open("a+", encoding="ascii") as owner:
        try:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        def publish(active):
            owner.seek(0)
            owner.truncate()
            owner.write("active" if active else "")
            owner.flush()
        try:
            while not stopping:
                try:
                    info = socket.stat()
                except OSError:
                    break
                if (info.st_dev, info.st_ino) != identity:
                    break
                command = policy(data.load_settings())
                if command != previous:
                    stop_idle(process)
                    previous, process = command, None
                    publish(False)
                    if command:
                        process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        # Compositors that lack idle notification make swayidle exit during startup.
                        time.sleep(0.25)
                        publish(process.poll() is None)
                elif process is not None and process.poll() is not None:
                    publish(False)
                    process = None
                time.sleep(1)
        finally:
            publish(False)
            stop_idle(process)
    return 0


def active(paths):
    if paths is None:
        return False
    try:
        with paths[2].open(encoding="ascii") as state:
            try:
                fcntl.flock(state, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return state.read() == "active"
    except OSError:
        pass
    return False


def build(win):
    def sync():
        if not session_paths() or not policy(win.settings):
            return
        try:
            install_session_launcher()
            if not active(session_paths()):
                subprocess.Popen([sys.executable, "-m", "ops_gui.desktop_saver", "--watch"],
                                 cwd=ROOT, start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            win.say("Desktop idle service could not start. Using the in-app timer.")

    def available():
        if win.settings.get("saver_kind") == "signals":
            return False
        return policy(win.settings) is not None and active(session_paths())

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
    key = hashlib.sha256(os.fsencode(os.getenv("WAYLAND_DISPLAY", ""))).hexdigest()[:12]
    socket_name = str(runtime / f"aiov2-desktop-saver-{key}.sock")
    if kind == "--wake":
        socket = QLocalSocket()
        socket.connectToServer(socket_name)
        if socket.waitForConnected(500):
            socket.disconnectFromServer()
        return 0
    lock = QLockFile(str(runtime / f"aiov2-desktop-saver-{key}.lock"))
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
    sys.exit(watch() if sys.argv[1:] == ["--watch"] else main(sys.argv[1]))
