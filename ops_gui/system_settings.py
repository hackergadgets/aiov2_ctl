"""Desktop-only controls for Debian's SSH listener and clock settings."""
import json
from pathlib import Path
import subprocess
import sys

SYSTEMCTL = "/usr/bin/systemctl"
TIMEDATECTL = "/usr/bin/timedatectl"
PKEXEC = "/usr/bin/pkexec"


def read(*args: str) -> str:
    result = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=6)
    return result.stdout.strip()


def properties(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def snapshot():
    result = {"units": {}, "clock": {}, "zones": [], "errors": []}
    for unit in ("ssh.service", "ssh.socket"):
        try:
            result["units"][unit] = properties(read(SYSTEMCTL, "show", unit, "-p", "LoadState",
                                                     "-p", "UnitFileState", "-p", "ActiveState"))
        except (OSError, subprocess.SubprocessError):
            result["errors"].append(f"Could not read {unit}.")
    try:
        result["clock"] = properties(read(TIMEDATECTL, "show", "-p", "NTP", "-p", "CanNTP",
                                          "-p", "NTPSynchronized", "-p", "Timezone"))
        result["zones"] = read(TIMEDATECTL, "list-timezones").splitlines()
    except (OSError, subprocess.SubprocessError):
        result["errors"].append("Could not read all clock settings.")
    return result


def ssh_plan(units):
    """Return the observed listener state and one supported transition."""
    if set(units) != {"ssh.service", "ssh.socket"}:
        return "SSH state unavailable", []
    live = []
    for name, unit in units.items():
        if unit.get("LoadState") == "not-found":
            continue
        active, boot = unit.get("ActiveState"), unit.get("UnitFileState")
        if active not in ("active", "inactive", "failed") or boot not in ("enabled", "disabled", "static", "masked"):
            return "SSH state unavailable or changing", []
        if active == "active" or boot == "enabled":
            live.append(name)
    if live:
        running = any(units[n]["ActiveState"] == "active" for n in live)
        boot = any(units[n]["UnitFileState"] == "enabled" for n in live)
        return f"{'Running' if running else 'Stopped'} · {'enabled at boot' if boot else 'off at boot'}", [
            SYSTEMCTL, "disable", "--now", *live]
    for name in ("ssh.service", "ssh.socket"):
        if units[name].get("LoadState") == "loaded" and units[name].get("UnitFileState") == "disabled":
            return "Off", [SYSTEMCTL, "enable", "--now", name]
    return "Unavailable (OpenSSH server missing or masked)", []


def build(win):
    from PyQt6.QtCore import QProcess, QTimer
    from PyQt6.QtWidgets import QComboBox, QFormLayout, QLabel, QPushButton, QVBoxLayout, QWidget

    class Panel(QWidget):
        def __init__(self):
            super().__init__()
            self.state = {}
            self.mode = ""
            self.action_result = ""
            self.expected = None
            self.process = QProcess(self)
            self.process.finished.connect(self.finished)
            self.process.errorOccurred.connect(self.failed)
            self.timer = QTimer(self)
            self.timer.setSingleShot(True)
            self.timer.timeout.connect(self.process.kill)
            outer = QVBoxLayout(self)
            form = QFormLayout()
            outer.addLayout(form)
            self.ssh = QPushButton("Checking…")
            self.ntp = QPushButton("Checking…")
            self.zone = QComboBox()
            self.apply_zone = QPushButton("Apply time zone")
            self.refresh = QPushButton("Refresh system settings")
            self.note = QLabel()
            self.note.setWordWrap(True)
            self.ssh_state = QLabel()
            self.clock_state = QLabel()
            form.addRow("Remote login (SSH)", self.ssh_state)
            form.addRow("", self.ssh)
            form.addRow("Network time", self.clock_state)
            form.addRow("", self.ntp)
            form.addRow("Time zone", self.zone)
            form.addRow("", self.apply_zone)
            outer.addWidget(self.refresh)
            outer.addWidget(self.note)
            outer.addStretch(1)
            self.ssh.clicked.connect(self.change_ssh)
            self.ntp.clicked.connect(self.change_ntp)
            self.apply_zone.clicked.connect(self.change_zone)
            self.refresh.clicked.connect(self.reload)
            self.zone.currentTextChanged.connect(self.enable_controls)
            self.enable_controls()

        def showEvent(self, event):
            super().showEvent(event)
            self.reload()

        def reload(self):
            if not self.mode:
                self.start("read", [sys.executable, str(Path(__file__).resolve())])

        def enable_controls(self):
            idle = not self.mode and Path(PKEXEC).is_file()
            clock = self.state.get("clock", {})
            _, cmd = ssh_plan(self.state.get("units", {}))
            self.ssh.setEnabled(bool(idle and cmd))
            self.ntp.setEnabled(idle and clock.get("CanNTP") == "yes" and clock.get("NTP") in ("yes", "no"))
            self.zone.setEnabled(bool(idle and self.zone.count()))
            self.apply_zone.setEnabled(self.zone.isEnabled() and self.zone.currentText() != clock.get("Timezone"))
            self.refresh.setEnabled(not self.mode)

        def start(self, mode, argv):
            self.mode = mode
            self.enable_controls()
            self.timer.start(25000 if mode == "read" else 120000)
            self.process.start(argv[0], argv[1:])

        def change_ssh(self):
            _, cmd = ssh_plan(self.state.get("units", {}))
            if not cmd:
                return
            enable = cmd[1] == "enable"
            prompt = ("Enable remote login now and at boot?" if enable else
                      "Disable remote login now and at boot? Remote SSH access may be interrupted.")
            if win.ask(prompt):
                self.apply(cmd, ("ssh", enable))

        def change_ntp(self):
            enabled = self.state["clock"]["NTP"] != "yes"
            self.apply([TIMEDATECTL, "set-ntp", "true" if enabled else "false"], ("ntp", enabled))

        def change_zone(self):
            zone = self.zone.currentText()
            if zone in self.state.get("zones", []):
                self.apply([TIMEDATECTL, "set-timezone", zone], ("zone", zone))

        def apply(self, cmd, expected):
            self.expected = expected
            self.action_result = ""
            self.note.setText("Waiting for operating-system authorisation…")
            self.start("apply", [PKEXEC, *cmd])

        def failed(self, error):
            if error == QProcess.ProcessError.FailedToStart:
                self.completed(False, "Could not start the system utility.")

        def finished(self, code, status):
            detail = bytes(self.process.readAllStandardError()).decode(errors="replace").strip()[-350:]
            self.completed(code == 0 and status == QProcess.ExitStatus.NormalExit, detail)

        def completed(self, ok, detail):
            self.timer.stop()
            mode, self.mode = self.mode, ""
            if mode == "apply":
                self.action_result = "" if ok else (detail or "Change cancelled or refused.")
                self.reload()
                return
            try:
                self.state = json.loads(bytes(self.process.readAllStandardOutput())) if ok else {}
            except ValueError:
                self.state = {}
            units, clock = self.state.get("units", {}), self.state.get("clock", {})
            ssh, cmd = ssh_plan(units)
            self.ssh_state.setText(ssh)
            self.ssh.setText("Disable SSH" if cmd and cmd[1] == "disable" else "Enable SSH")
            ntp = clock.get("NTP")
            self.clock_state.setText({"yes": "On", "no": "Off"}.get(ntp, "Unavailable") +
                                     (" · synchronised" if clock.get("NTPSynchronized") == "yes" else ""))
            self.ntp.setText("Turn network time off" if ntp == "yes" else "Turn network time on")
            self.zone.clear()
            self.zone.addItems(self.state.get("zones", []))
            current = clock.get("Timezone", "")
            if current and self.zone.findText(current) < 0:
                self.zone.addItem(current)
            self.zone.setCurrentText(current)
            message = self.action_result
            if self.expected and not message:
                key, wanted = self.expected
                actual = {"zone": current, "ntp": ntp == "yes" if ntp in ("yes", "no") else None,
                          "ssh": {"Off": False, "Running · enabled at boot": True}.get(ssh)}[key]
                message = "Change verified." if actual == wanted else "Requested state could not be verified."
            self.expected, self.action_result = None, ""
            notes = [message, *self.state.get("errors", [])]
            if not self.state:
                notes.append(detail or "System state unavailable.")
            if not Path(PKEXEC).is_file():
                notes.append("Desktop authorisation (pkexec) is unavailable.")
            self.note.setText(" ".join(filter(None, notes)))
            self.enable_controls()

    return Panel()


if __name__ == "__main__":
    print(json.dumps(snapshot()))
