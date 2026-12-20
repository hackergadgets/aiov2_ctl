"""Local status of a unique onboard Bluetooth UART. No discovery or remote queries."""
from pathlib import Path
import re
import subprocess
import threading
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from . import port_activity


def _serial(root):
    found = []
    for path in port_activity._children(root / "class/bluetooth"):
        if not re.fullmatch(r"hci[0-9]+", path.name):
            continue
        target = port_activity._target(path)
        if (target is None or port_activity.usb_device(target) or target.name != path.name
                or target.parent.name != "bluetooth"
                or not re.fullmatch(r"serial[0-9]+-[0-9]+", target.parent.parent.name)):
            continue
        found.append((path.name, target.stat().st_ino))
    return found[0] if len(found) == 1 else None


def read(root=Path("/sys")):
    """Retain only packet counts, excluding commands, events and adapter addresses."""
    try:
        device = _serial(root)
        if not device:
            return {}
        name, generation = device
        result = subprocess.run(["hciconfig", name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, check=False, timeout=0.8)
        if result.returncode or len(result.stdout) > 8192 or _serial(root) != device:
            return {}
    except (OSError, subprocess.SubprocessError):
        return {}
    lines = result.stdout.decode("ascii", "replace").splitlines()
    if (not lines or not re.fullmatch(rf"{name}:\s+Type:.*\bBus:\s+UART\s*", lines[0])
            or not any(line.split()[:2] == ["UP", "RUNNING"] for line in lines)):
        return {}
    counts = {}
    for line in lines:
        match = re.fullmatch(r"\s*(RX|TX) bytes:.*\bacl:(\d{1,10})\s+sco:(\d{1,10})(?:\s+[a-z]+:[0-9]+)*\s*", line)
        if match:
            direction, acl, sco = match.groups()
            if direction in counts:
                return {"bt": {}}
            counts[direction] = int(acl), int(sco)
    if len(counts) != 2:
        return {"bt": {}}
    return {"bt": {(generation, kind, name): (counts["RX"][i], counts["TX"][i])
                   for i, kind in enumerate(("acl", "sco"))}}


def _worker(monitor, started):
    result = read()
    try:
        monitor.ready.emit(started, result)
    except RuntimeError:
        pass  # The overlay was deleted while the command was running.


class Monitor(QObject):
    """One outstanding read. Only the GUI thread touches display state."""
    ready = pyqtSignal(float, object)
    changed = pyqtSignal()
    lifetime = 4.5  # just over two normal stats intervals

    def __init__(self, parent):
        super().__init__(parent)
        self.ready.connect(self._complete)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._clear)
        self.previous = {}
        self.flags = None
        self.pending = False
        self.accept = False
        self.last = -float("inf")

    def _clear(self):
        self.timer.stop()
        self.previous = {}
        if self.flags is not None:
            self.flags = None
            self.changed.emit()

    def request(self, enabled):
        if not enabled:
            self.accept = False
            self._clear()
            return
        now = time.monotonic()
        if now - self.last >= self.lifetime:
            self._clear()
        if self.pending or now - self.last < 1:
            return
        self.pending = self.accept = True
        try:
            threading.Thread(target=_worker, args=(self, now), daemon=True).start()
        except RuntimeError:
            self.pending = False
            self._clear()

    def _complete(self, started, result):
        self.pending = False
        remaining = self.lifetime - (time.monotonic() - started)
        if not self.accept or remaining <= 0:
            self._clear()
            return
        self.last = started
        flags = port_activity.activity(self.previous, result).get("bt")
        self.previous = result
        if flags is not None:
            self.timer.start(max(1, int(remaining * 1000)))
        if flags != self.flags:
            self.flags = flags
            self.changed.emit()
