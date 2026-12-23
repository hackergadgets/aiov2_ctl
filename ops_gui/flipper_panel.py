"""
The Flipper tab: status, the live screen, the SD card, and the apps it can launch.

Everything goes through `aiov2_ctl --flipper`, so the command line and this tab share one
backend and the same serial lock. The Flipper only answers these in its normal CLI mode; while
the USB-UART Bridge app is running (for Marauder) the controls are switched off and the tab says
how to get the CLI back. Files are only read from the SD card and copied to the private captures
folder, never overwritten. Launching an app asks first.
The tools row at the top has the everyday jobs as plain buttons: send a file (or drop files on the page),
browse the SD card, a device report, a check for a Wi-Fi dev board, and listening on a sub-GHz frequency.
Listening is receive only, and a tool this Flipper cannot use is left out.
The helpers at the top are pure so they can be tested without a Flipper.
"""
import posixpath
import re
import subprocess
import threading

from . import flipper_session as fs

SD_ROOT = "/ext"
ROW_RE = re.compile(r"^([d-])\s{2}(.+?)(?:\s{2}(\d+\s*\w*))?$")
SAFE_RE = re.compile(r"^[A-Za-z0-9_./ +()\-]{1,200}$")


def usable(status):
    """True when the Flipper answers the CLI (not in bridge mode, and it described itself)."""
    s = status or {}
    return s.get("mode") != "bridge" and bool(s.get("device"))


def mode_note(status):
    s = status or {}
    if usable(status):
        return ""
    if s.get("mode") == "bridge":
        return ("The Flipper is in USB-UART Bridge mode (for the Marauder tab). Press Back on it "
                "to get the CLI back, then press Refresh here for the screen, files and apps.")
    return "No answer from the Flipper CLI yet. Press Refresh once it is awake."


def is_sd_path(path):
    return bool(SAFE_RE.match(path or "")) and ".." not in (path or "").split("/") and \
        (path == SD_ROOT or (path or "").startswith(SD_ROOT + "/"))


def join_path(path, name):
    return posixpath.join(path, name)


def parent_path(path):
    """One level up, never above the SD card."""
    if not is_sd_path(path) or path == SD_ROOT:
        return SD_ROOT
    return posixpath.dirname(path.rstrip("/")) or SD_ROOT


def parse_ls(text):
    """(kind, name, size) from the CLI's 'd  name' and '-  name  size' lines."""
    entries = []
    for line in (text or "").splitlines():
        m = ROW_RE.match(line.rstrip())
        if m:
            entries.append(("dir" if m.group(1) == "d" else "file", m.group(2), (m.group(3) or "").strip()))
    return sorted(entries, key=lambda e: (e[0] != "dir", e[1].lower()))


def parse_apps(text):
    """App names from `loader list`: one per line, headings and blanks dropped."""
    names = []
    for line in (text or "").splitlines():
        name = line.strip()
        if not name or name.endswith(":") or name.lower().startswith(("error", "usage")):
            continue
        if SAFE_RE.match(name) and name not in names:
            names.append(name)
    return sorted(names, key=str.lower)


def error_text(text):
    for line in (text or "").splitlines():
        if line.startswith("Error:"):
            return line[6:].strip()
    return ""


def ls_args(path):
    return ["aiov2_ctl", "--flipper", "ls", path if is_sd_path(path) else SD_ROOT]


def get_args(path):
    return ["aiov2_ctl", "--flipper", "get", path]


def open_args(app):
    return ["aiov2_ctl", "--flipper", "open", app]


def open_warning(app):
    return (f"Launch {app} on the Flipper? Some apps transmit as soon as they open, "
            "so only do this if you know what it does.")


def saved_line(text):
    for line in (text or "").splitlines():
        if line.startswith("Saved "):
            return line
    return ""


CATEGORIES = ("Tools", "GPIO", "Bluetooth", "Games", "Infrared", "Media", "NFC", "RFID", "Sub-GHz", "USB",
              "iButton", "Misc")
GPIO_PINS = (("PA7", 2), ("PA6", 3), ("PA4", 4), ("PB3", 5), ("PB2", 6), ("PC3", 7), ("PC1", 15), ("PC0", 16))
NAME_RE = re.compile(r"^[A-Za-z0-9_+() \-][A-Za-z0-9_.+() \-]{0,60}$")
CATALOG = (
    ("ESP32 Wi-Fi Marauder", "The Flipper side of the Marauder board: scans from the Flipper's own menu.",
     "Needs the Wi-Fi dev board on the GPIO header."),
    ("Air Mouse", "Turns the Flipper into a motion mouse.",
     "Needs a BMI160 IMU module on the GPIO header."),
    ("GPS NMEA viewer", "Shows satellites and position from a GPS module on the header.",
     "Needs a UART GPS module. The uConsole already has its own GPS."),
    ("UART Terminal", "Talks to a serial device on the header from the Flipper's own screen.",
     "Needs something with a UART on the GPIO header."),
    ("USB-UART Bridge", "Already in the firmware (GPIO > USB-UART Bridge). The Marauder tab uses it.",
     "Nothing to install."),
)
CATALOG_APPS = {"ESP32 Wi-Fi Marauder": "esp32_wifi_marauder", "Air Mouse": "air_mouse",      # names aiov2_ctl takes
                "GPS NMEA viewer": "gps_nmea", "UART Terminal": "uart_terminal"}
CATALOG_HINT = ("Pick an app and look it up in Flipper's own catalogue (lab.flipper.net/apps). I show its version and "
                "checksum before anything is installed, and only take a build that fits this Flipper's firmware. "
                "For any other app, use Install a .fap under Apps.")


def valid_name(text):
    """A plain file or folder name for the SD card: no slashes, dots first, or odd characters."""
    name = (text or "").strip()
    return bool(NAME_RE.match(name)) and ".." not in name


def put_args(local, remote_dir, name=None):
    import os
    name = name or os.path.basename(local)
    return ["aiov2_ctl", "--flipper", "put", local, join_path(remote_dir, name)]


def mkdir_args(path):
    return ["aiov2_ctl", "--flipper", "mkdir", path]


def install_args(local, category):
    return ["aiov2_ctl", "--flipper", "install", local,
            "--category", category if category in CATEGORIES else "Tools"]


def gpio_read_args(pin):
    return ["aiov2_ctl", "--flipper", "gpio", "read", pin]


def gpio_set_args(pin, value):
    return ["aiov2_ctl", "--flipper", "gpio", "set", pin, "1" if value else "0", "--yes"]


def parse_gpio_reply(text):
    """(value or None, problem or '') from the CLI's answer to a pin read."""
    problem = error_text(text)
    m = re.search(r"reads ([01])", text or "")
    return (int(m.group(1)) if m else None), problem


def gpio_warning(pin, value):
    return (f"Drive {pin} {'high' if value else 'low'}? This puts a voltage on whatever is connected to "
            "that pin, including the Wi-Fi board if it is fitted.")


def sd_send_warning(name, folder):
    """The question asked before sending: `name` is one file name, or a list of them."""
    names = [name] if isinstance(name, str) else list(name)
    if len(names) == 1:
        return (f"Send {names[0]} to {folder} on the Flipper's SD card? "
                "An existing file with that name is not replaced.")
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return (f"Send {len(names)} files ({shown}) to {folder} on the Flipper's SD card? "
            "Existing files with those names are not replaced.")


MAX_SEND_FILES = 20
SEND_TOOL, BROWSE_TOOL, INFO_TOOL, WIFI_TOOL = ("Send a file to the Flipper", "Browse its files",
                                                "Device report", "Wi-Fi board check")
DROP_HINT = "Or drop files anywhere on this page to send them to the folder open under Files."


def pick_sendable(paths):
    """(files to send, names left out) from a picked or dropped list of local paths.

    Only real files whose names the Flipper can take are kept, once each by name, at most MAX_SEND_FILES."""
    import os
    good, left_out, seen = [], [], set()
    for path in paths or []:
        name = os.path.basename(path or "")
        if not name:
            continue
        if os.path.isfile(path) and valid_name(name) and name not in seen and len(good) < MAX_SEND_FILES:
            good.append(path)
            seen.add(name)
        else:
            left_out.append(name)
    return good, left_out


def left_out_text(left_out):
    if not left_out:
        return ""
    shown = ", ".join(left_out[:3]) + (f" and {len(left_out) - 3} more" if len(left_out) > 3 else "")
    return (f"Left out: {shown}. Only files can be sent, up to {MAX_SEND_FILES} at once, with plain names "
            "(letters, numbers, spaces, dots, dashes and brackets).")


def tools_shown(ok, caps):
    """Which tools-row buttons are shown. A tool this Flipper cannot use now is left out, not greyed.
    The Wi-Fi board check always shows: when it cannot tell yet, pressing it says what to do first."""
    return {"send": bool(ok and fs.available(caps, "send")),
            "browse": bool(ok and fs.available(caps, "files")),
            "report": bool(ok),
            "wifi": True,
            "listen": bool(ok and fs.available(caps, "listen"))}


class LiveStream:
    """The live display's feed: one `aiov2_ctl --flipper screen --stream` run at a time.

    The old way asked for one PNG a second, and every one of those started a new process, opened the port,
    started an RPC session and ended it again. A run keeps one session open and hands over each changed frame
    as the Flipper sends it. Watch only: it never sends a button press."""

    def __init__(self, popen=None):
        self.popen = popen              # None: subprocess.Popen, looked up when a run starts
        self.proc = None
        self.unsupported = False        # set when aiov2_ctl answers --stream with its usage text
        self.stopped = False            # the last run was ended from here, not by the Flipper

    def run(self, on_frame):
        """One run, in the caller's thread: on_frame(bits) for each frame. Returns how many came."""
        self.stopped = False
        try:
            proc = (self.popen or subprocess.Popen)(fs.stream_args(), stdout=subprocess.PIPE,
                                                    stderr=subprocess.DEVNULL)
        except OSError:
            return 0
        self.proc = proc
        count = 0
        try:
            while True:
                bits, stray = fs.next_stream_frame(proc.stdout.read)
                if bits is None:
                    if not count and fs.stream_unsupported(stray):
                        self.unsupported = True
                    break
                count += 1
                on_frame(bits)
        finally:
            self.proc = None
            try:
                proc.stdout.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        return count

    def stop(self):
        """End the run now. aiov2_ctl stops the stream and the session on SIGTERM, so the port comes back."""
        proc = self.proc
        if proc is not None and proc.poll() is None:
            self.stopped = True
            try:
                proc.terminate()
            except OSError:
                pass


STATUS_EVERY_S = 60


def probe_now(streaming, last_probe, now):
    """Whether the window's regular refresh should ask the Flipper for its status this time. Always, unless
    the live display is streaming: then only every STATUS_EVERY_S seconds, because asking means pausing it."""
    return not streaming or now - last_probe >= STATUS_EVERY_S


def frame_image(bits):
    """A stream frame as a 128 x 64 image, black on white like the PNG it replaces. The window scales it."""
    from PyQt6.QtGui import QImage
    image = QImage(bits, fs.STREAM_W, fs.STREAM_H, fs.STREAM_W // 8, QImage.Format.Format_Mono)
    image.setColorTable([0xFFFFFFFF, 0xFF000000])
    return image.copy()                     # its own pixels, so it outlives the bytes it was made from


def build_panel(win, Switch):
    from .panel_widgets import no_focus_button as button
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
                                 QInputDialog, QLabel, QListWidget, QTabWidget, QTableWidget,
                                 QTableWidgetItem, QVBoxLayout, QWidget)
    from .foldertabs import FolderTabWidget

    class Signals(QObject):
        result = pyqtSignal(str, str)

    def card(title):
        box = QFrame()
        box.setObjectName("card")
        lay = QVBoxLayout(box)
        head = QLabel(title.upper())
        head.setObjectName("tag")
        lay.addWidget(head, 0, Qt.AlignmentFlag.AlignLeft)
        return box, lay

    class Panel(QWidget):
        def __init__(self):
            super().__init__()
            self.path = SD_ROOT
            self.entries = []
            self.busy = False
            self.ok = False
            self.record = {}
            self.caps = {}
            self.want_clock = False
            self.clock_seen = False
            self.signals = Signals()
            self.signals.result.connect(self.on_result)
            root = QHBoxLayout(self)

            left = QVBoxLayout()
            screen, sl = card("Screen")
            self.img = QLabel("Switch the live display on to watch the Flipper.")
            self.img.setStyleSheet("font-size: 12pt; background: #212121; color: #9e9e9e;")
            self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.img.setFixedSize(384, 192)
            sl.addWidget(self.img, 0, Qt.AlignmentFlag.AlignHCenter)
            row = QHBoxLayout()
            self.live_switch = Switch()
            self.live_switch.setAccessibleName("Live Flipper display")
            self.live_switch.clicked.connect(self.toggle_live)
            row.addWidget(QLabel("Live display"))
            row.addWidget(self.live_switch)
            row.addStretch(1)
            sl.addLayout(row)
            left.addWidget(screen)
            info, il = card("Status")
            self.text = QLabel("")
            self.text.setTextFormat(Qt.TextFormat.RichText)
            self.text.setWordWrap(True)
            self.text.setStyleSheet("font-size: 11pt;")
            self.text.setAlignment(Qt.AlignmentFlag.AlignTop)
            il.addWidget(self.text)
            left.addWidget(info, 1)
            about, abl = card("About this Flipper")
            self.about = QLabel("")
            self.about.setTextFormat(Qt.TextFormat.RichText)
            self.about.setWordWrap(True)
            self.about.setStyleSheet("font-size: 11pt;")
            abl.addWidget(self.about)
            self.clock_l = QLabel("")
            self.clock_l.setWordWrap(True)
            self.clock_l.setStyleSheet("font-size: 11pt;")
            abl.addWidget(self.clock_l)
            self.clock_b = button("Set Flipper clock from this computer", self.set_clock)
            abl.addWidget(self.clock_b)
            left.addWidget(about)
            root.addLayout(left, 0)

            side = QVBoxLayout()
            tools, tl = card("Tools")
            trow = QHBoxLayout()
            self.send_tool_b = button(SEND_TOOL, self.send_file)
            self.browse_tool_b = button(BROWSE_TOOL, self.browse_files)
            self.report_tool_b = button(INFO_TOOL, self.device_report)
            self.wifi_tool_b = button(WIFI_TOOL, self.wifi_check)
            for b in (self.send_tool_b, self.browse_tool_b, self.report_tool_b, self.wifi_tool_b):
                trow.addWidget(b)
            trow.addStretch(1)
            tl.addLayout(trow)
            lrow = QHBoxLayout()
            self.listen_l = QLabel("Sub-GHz antenna, receive only")
            self.freq = QComboBox()
            self.freq.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.freq.setAccessibleName("Frequency to listen on")
            for label, hz in fs.LISTEN_FREQUENCIES:
                self.freq.addItem(label, hz)
            self.listen_b = button(f"Listen for {fs.LISTEN_SECONDS} s", self.listen)
            for w in (self.listen_l, self.freq, self.listen_b):
                lrow.addWidget(w)
            lrow.addStretch(1)
            tl.addLayout(lrow)
            srow = QHBoxLayout()
            self.saved_b = button("What is saved on it", self.show_saved)
            self.logs_b = button("Copy Marauder logs", self.copy_logs)
            self.bridge_b = button("Start the bridge", self.start_bridge)
            for w in (self.saved_b, self.logs_b, self.bridge_b):
                srow.addWidget(w)
            srow.addStretch(1)
            tl.addLayout(srow)
            self.drop_l = QLabel(DROP_HINT)
            self.drop_l.setWordWrap(True)
            self.drop_l.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            tl.addWidget(self.drop_l)
            self.tool_out = QLabel("")
            self.tool_out.setTextFormat(Qt.TextFormat.RichText)
            self.tool_out.setWordWrap(True)
            self.tool_out.setStyleSheet("font-size: 11pt;")
            self.tool_out.linkActivated.connect(lambda kind: self.run("saved", fs.saved_args(kind)))
            self.tool_out.hide()
            tl.addWidget(self.tool_out)
            side.addWidget(tools)
            self.send_queue = []
            self.sent = 0
            self.setAcceptDrops(True)

            right, rl = card("On the Flipper")
            self.note = QLabel("")
            self.note.setWordWrap(True)
            self.note.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            rl.addWidget(self.note)
            self.subs = FolderTabWidget()
            self.subs.setObjectName("subtabs")
            self.subs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            files = QWidget()
            fl = QVBoxLayout(files)
            bar = QHBoxLayout()
            self.where = QLabel(SD_ROOT)
            self.where.setStyleSheet("font-size: 12pt; font-weight: bold;")
            self.up_b = button("Up", self.go_up)
            self.copy_b = button("Copy to uConsole", self.copy_file)
            self.send_b = button("Send a file here", self.send_file)
            self.folder_b = button("New folder", self.new_folder)
            bar.addWidget(self.where, 1)
            bar.addWidget(self.up_b)
            bar.addWidget(self.copy_b)
            bar.addWidget(self.send_b)
            bar.addWidget(self.folder_b)
            fl.addLayout(bar)
            self.table = QTableWidget(0, 2)
            self.table.setHorizontalHeaderLabels(["Name", "Size"])
            self.table.verticalHeader().setVisible(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
            self.table.cellDoubleClicked.connect(self.open_row)
            self.table.itemSelectionChanged.connect(self.sync)
            vp = self.table.viewport()
            vp.menu_target_at = self._file_menu_target_at
            vp.menu_do = self._file_menu_do
            fl.addWidget(self.table, 1)
            self.subs.addTab(files, "Files")
            apps = QWidget()
            al = QVBoxLayout(apps)
            self.apps = QListWidget()
            self.apps.itemSelectionChanged.connect(self.sync)
            avp = self.apps.viewport()
            avp.menu_target_at = self._app_menu_target_at
            avp.menu_do = self._app_menu_do
            self.open_b = button("Open on the Flipper", self.open_app)
            al.addWidget(self.apps, 1)
            al.addWidget(self.open_b)
            inst = QHBoxLayout()
            self.category = QComboBox()
            self.category.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            for c in CATEGORIES:
                self.category.addItem(c, c)
            self.install_b = button("Install a .fap", self.install_app)
            inst.addWidget(QLabel("Category"))
            inst.addWidget(self.category, 1)
            inst.addWidget(self.install_b, 1)
            al.addLayout(inst)
            self.subs.addTab(apps, "Apps")
            cat = QWidget()
            cl = QVBoxLayout(cat)
            hint = QLabel(CATALOG_HINT)
            hint.setWordWrap(True)
            hint.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            cl.addWidget(hint)
            self.catalog = QListWidget()
            self.catalog.itemSelectionChanged.connect(self.sync)
            for name, what, needs in CATALOG:
                self.catalog.addItem(f"{name}\n    {what}\n    {needs}")
            cl.addWidget(self.catalog, 1)
            self.look_b = button("Look it up", self.look_up)
            cl.addWidget(self.look_b)
            self.subs.addTab(cat, "Get apps")
            pins = QWidget()
            pl = QVBoxLayout(pins)
            pn = QLabel("The Flipper's header pins. Reading is safe. Driving a pin needs the switch below. "
                        "The Flipper must be on its home screen with no app open.")
            pn.setWordWrap(True)
            pn.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            pl.addWidget(pn)
            self.pin_table = QTableWidget(len(GPIO_PINS), 3)
            self.pin_table.setHorizontalHeaderLabels(["Pin", "Header", "Reads"])
            self.pin_table.verticalHeader().setVisible(False)
            self.pin_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.pin_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.pin_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.pin_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for r, (pin, header) in enumerate(GPIO_PINS):
                for c, text in enumerate((pin, str(header), "-")):
                    self.pin_table.setItem(r, c, QTableWidgetItem(text))
            self.pin_table.itemSelectionChanged.connect(self.sync)
            pvp = self.pin_table.viewport()
            pvp.menu_target_at = self._pin_menu_target_at
            pvp.menu_do = self._pin_menu_do
            pl.addWidget(self.pin_table, 1)
            prow = QHBoxLayout()
            self.read_b = button("Read this pin", self.read_pin)
            self.read_all_b = button("Read all", self.read_all)
            self.allow_out = Switch()
            self.allow_out.setAccessibleName("Allow Flipper output")
            self.allow_out.clicked.connect(self.toggle_outputs)
            self.outputs_on = False
            self.high_b = button("Drive high", lambda: self.drive(1))
            self.low_b = button("Drive low", lambda: self.drive(0))
            prow.addWidget(self.read_b)
            prow.addWidget(self.read_all_b)
            prow.addStretch(1)
            prow.addWidget(QLabel("Allow outputs"))
            prow.addWidget(self.allow_out)
            prow.addWidget(self.high_b)
            prow.addWidget(self.low_b)
            pl.addLayout(prow)
            self.subs.addTab(pins, "GPIO")
            rl.addWidget(self.subs, 1)
            self.refresh_b = button("Refresh", self.refresh)
            rl.addWidget(self.refresh_b)
            side.addWidget(right, 1)
            root.addLayout(side, 1)
            self.sync()

        # ---- called by the window
        def update_status(self, status, lines):
            was = self.ok
            self.ok = usable(status)
            from . import data
            self.text.setText(data.facts_html(data.flipper_facts(status, with_apps=True),
                                              data.flipper_tips(status)))
            self.record = fs.parse_device_info((status or {}).get("device"))
            self.caps = fs.capabilities(self.record, status)
            off = [(f"Not offered: {n}", why) for n, why in fs.unavailable_rows(self.caps)]
            self.about.setText(data.facts_html(fs.about_rows(self.record) + off))
            note = mode_note(status)
            if note or was != self.ok:          # do not wipe a result message on every poll
                self.note.setText(note)
            self.sync()
            if self.ok and not was:
                self.refresh()

        def sync_live(self, live):
            self.live_switch.show_state(bool(live))

        def toggle_live(self):
            win.toggle_live()
            self.sync_live(win.live)

        # ---- controls
        def sync(self):
            idle = self.ok and not self.busy
            can = lambda feature: fs.available(self.caps, feature)    # noqa: E731
            self.refresh_b.setEnabled(not self.busy)
            self.up_b.setEnabled(idle and can("files") and self.path != SD_ROOT)
            row = self.table.currentRow()
            self.copy_b.setEnabled(idle and can("copy") and 0 <= row < len(self.entries) and self.entries[row][0] == "file")
            self.open_b.setEnabled(idle and self.apps.currentRow() >= 0)
            self.send_b.setEnabled(idle and can("send"))
            self.folder_b.setEnabled(idle and can("send"))
            self.install_b.setEnabled(idle and can("send"))
            self.look_b.setEnabled(idle and can("send") and bool(self.catalog_app()))
            pin_row = self.pin_table.currentRow() >= 0
            self.read_b.setEnabled(idle and can("pins") and pin_row)
            self.read_all_b.setEnabled(idle and can("pins"))
            for b in (self.high_b, self.low_b):
                b.setEnabled(idle and pin_row and self.outputs_on)
            self.table.setEnabled(idle and can("files"))
            self.apps.setEnabled(idle and can("apps"))
            self.clock_b.setEnabled(idle and can("clock") and self.clock_seen)
            # Switching the live display off always stays possible.
            self.live_switch.setEnabled(can("live_screen") or bool(getattr(win, "live", False)))
            for widget, feature in ((self.live_switch, "live_screen"), (self.table, "files"),
                                    (self.copy_b, "copy"), (self.send_b, "send"), (self.folder_b, "send"),
                                    (self.install_b, "send"), (self.apps, "apps"), (self.read_b, "pins"),
                                    (self.read_all_b, "pins"), (self.clock_b, "clock")):
                widget.setToolTip(self.caps.get(feature, (True, ""))[1])
            shown = tools_shown(self.ok, self.caps)
            for key, widgets in (("send", (self.send_tool_b, self.drop_l, self.logs_b)),
                                 ("browse", (self.browse_tool_b, self.saved_b)),
                                 ("report", (self.report_tool_b, self.bridge_b)), ("wifi", (self.wifi_tool_b,)),
                                 ("listen", (self.listen_l, self.freq, self.listen_b))):
                for widget in widgets:
                    widget.setVisible(shown[key])
                    widget.setEnabled(not self.busy)

        def say(self, text, rich=False):
            """Show a tool's answer under the tools row."""
            import html
            self.tool_out.setText(text if rich else html.escape(text))
            self.tool_out.setVisible(bool(text))

        def run(self, tag, args, timeout=60):
            if self.busy:
                return
            self.busy = True
            self.sync()
            free_port = getattr(win, "pause_stream", None)      # the live display gives the port up at once
            if free_port:
                free_port()

            def work():
                try:
                    out = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
                    text = (out.stdout or "") + (out.stderr or "")
                except Exception as e:
                    text = f"Error: {e}"
                self.signals.result.emit(tag, text)

            threading.Thread(target=work, daemon=True).start()

        def refresh(self):
            self.note.setText(mode_note(win.flip_status) or "Reading the Flipper...")
            self.want_clock = True                       # read once the listing is done; never set here
            win.refresh()
            if self.ok and fs.available(self.caps, "files"):
                self.list_dir(self.path)                  # the app list follows the folder listing
            elif self.ok and fs.available(self.caps, "apps"):
                self.run("apps", ["aiov2_ctl", "--flipper", "apps"])

        def list_dir(self, path):
            self.path = path
            self.where.setText(path)
            self.run("ls", ls_args(path))

        def go_up(self):
            self.list_dir(parent_path(self.path))

        def open_row(self, row, _col=0):
            if 0 <= row < len(self.entries) and self.entries[row][0] == "dir":
                self.list_dir(join_path(self.path, self.entries[row][1]))

        def copy_file(self):
            row = self.table.currentRow()
            if 0 <= row < len(self.entries) and self.entries[row][0] == "file":
                self.note.setText("Copying...")
                self.run("get", get_args(join_path(self.path, self.entries[row][1])))

        def open_app(self):
            item = self.apps.currentItem()
            if item and win.ask(open_warning(item.text())):
                self.run("open", open_args(item.text()))

        def send_file(self):
            local, _ = QFileDialog.getOpenFileName(self, "Send a file to the Flipper's SD card")
            if local:
                self.send_paths([local])

        def send_paths(self, paths):
            """Send picked or dropped files to the open folder, one after another, after one question."""
            import os
            if self.busy or not tools_shown(self.ok, self.caps)["send"]:
                return
            good, left_out = pick_sendable(paths)
            if not good:
                self.note.setText(left_out_text(left_out) or "Nothing to send.")
                return
            if win.ask(sd_send_warning([os.path.basename(p) for p in good], self.path)):
                self.send_queue, self.sent, self.left_out = good, 0, left_out
                self.send_next()

        def send_next(self):
            import os
            local = self.send_queue.pop(0)
            self.note.setText(f"Sending {os.path.basename(local)}...")
            self.run("put", put_args(local, self.path), timeout=300)

        def dragEnterEvent(self, event):
            urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
            if not self.busy and tools_shown(self.ok, self.caps)["send"] and any(u.isLocalFile() for u in urls):
                event.acceptProposedAction()
            else:
                event.ignore()

        def dropEvent(self, event):
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            event.acceptProposedAction()
            QTimer.singleShot(0, lambda: self.send_paths(paths))     # ask once the drop itself has finished

        def browse_files(self):
            self.subs.setCurrentIndex(0)
            self.list_dir(self.path)

        def device_report(self):
            self.say("Asking the Flipper...")
            self.run("report", fs.status_args())

        def wifi_check(self):
            self.say("Checking for a Wi-Fi dev board...")
            self.run("wifi", fs.status_args())

        def listen(self):
            label, hz = self.freq.currentText(), self.freq.currentData()
            self.say(f"Listening on {label} for {fs.LISTEN_SECONDS} s. Receive only: nothing is sent.")
            self.run("listen", fs.listen_args(hz), timeout=fs.LISTEN_SECONDS + 30)

        def show_saved(self):
            self.say("Counting what is saved...")
            self.run("saved", fs.saved_args())

        def copy_logs(self):
            self.say("Copying Marauder logs from the Flipper...")
            self.run("logs", fs.logs_args(), timeout=900)

        def start_bridge(self):
            if win.ask(fs.BRIDGE_QUESTION):
                self.say("Starting the USB-UART Bridge...")
                self.run("bridge", fs.bridge_args(), timeout=90)

        def catalog_app(self):
            row = self.catalog.currentRow()
            return CATALOG_APPS.get(CATALOG[row][0], "") if 0 <= row < len(CATALOG) else ""

        def look_up(self):
            if self.catalog_app():
                self.note.setText("Asking Flipper's app catalogue...")
                self.run("look", fs.catalogue_args(self.catalog_app()), timeout=90)

        def new_folder(self):
            name, ok = QInputDialog.getText(self, "New folder", f"Folder name inside {self.path}:")
            if ok and valid_name(name):
                self.run("mkdir", mkdir_args(join_path(self.path, name.strip())))
            elif ok:
                self.note.setText("Use letters, numbers, spaces, dashes and brackets for the folder name.")

        def install_app(self):
            local, _ = QFileDialog.getOpenFileName(self, "Choose a Flipper app", "", "Flipper apps (*.fap)")
            if local and win.ask(f"Install {local.rsplit('/', 1)[-1]} in Apps > {self.category.currentData()} "
                                 "on the Flipper? It will run on the Flipper, so only install apps you trust."):
                self.note.setText("Installing...")
                self.run("install", install_args(local, self.category.currentData()), timeout=300)

        def set_clock(self):
            if self.clock_seen and win.ask(fs.CLOCK_SET_QUESTION):
                self.clock_l.setText("Setting the Flipper's clock...")
                self.run("clockset", fs.clock_set_args())

        def toggle_outputs(self):
            self.outputs_on = not self.outputs_on
            self.allow_out.show_state(self.outputs_on)
            self.sync()

        def read_pin(self):
            row = self.pin_table.currentRow()
            if row >= 0:
                self.pin_reading = [row]
                self.run("gpio", gpio_read_args(GPIO_PINS[row][0]))

        def read_all(self):
            self.pin_reading = list(range(len(GPIO_PINS)))
            self.next_pin()

        def next_pin(self):
            if getattr(self, "pin_reading", None):
                self.run("gpio", gpio_read_args(GPIO_PINS[self.pin_reading[0]][0]))

        def drive(self, value):
            row = self.pin_table.currentRow()
            if row >= 0 and self.outputs_on and win.ask(gpio_warning(GPIO_PINS[row][0], value)):
                self.pin_reading = [row]
                self.run("gpioset", gpio_set_args(GPIO_PINS[row][0], value))

        # ---- right-click context menus (see clicks.context_menu_items)
        def _file_menu_target_at(self, pos):
            """A file row copies to the uConsole and/or copies its path; a folder opens. The SD path is
            captured now and the row found again by it in menu_do, as the table refills."""
            if not (self.ok and not self.busy and fs.available(self.caps, "files")):
                return None
            r = self.table.rowAt(pos.y())
            if not (0 <= r < len(self.entries)):
                return None
            kind, name, _size = self.entries[r]
            self._file_pick = join_path(self.path, name)
            is_dir = kind == "dir"
            return ("flipper_file", {"is_dir": is_dir, "path": bool(self._file_pick),
                                     "can_copy": not is_dir and fs.available(self.caps, "copy")})

        def _file_menu_do(self, item_id):
            path = getattr(self, "_file_pick", "")
            if item_id == "copy_path":
                win.copy_text(path, "Path copied.")
                return
            r = next((i for i, (_k, n, _s) in enumerate(self.entries)
                      if join_path(self.path, n) == path), -1)
            if r < 0:
                return
            if item_id == "open":
                self.open_row(r)
            elif item_id == "copy":
                self.table.selectRow(r)
                self.copy_file()

        def _app_menu_target_at(self, pos):
            """A Flipper app row: open it (keeps its launch confirm) or copy its name. The name is captured
            now and the row found again by it in menu_do."""
            if not (self.ok and not self.busy and fs.available(self.caps, "apps")):
                return None
            r = self.apps.indexAt(pos).row()
            if not (0 <= r < self.apps.count()):
                return None
            self._app_pick = self.apps.item(r).text()
            return ("flipper_app", {"name": bool(self._app_pick)})

        def _app_menu_do(self, item_id):
            name = getattr(self, "_app_pick", "")
            if item_id == "copy_name":
                win.copy_text(name, "Name copied.")
                return
            if item_id == "open":
                r = next((i for i in range(self.apps.count())
                          if self.apps.item(i).text() == name), -1)
                if r >= 0:
                    self.apps.setCurrentRow(r)
                    self.open_app()

        def _pin_menu_target_at(self, pos):
            """A GPIO header row: read that pin. Drive high/low stay on their guarded buttons."""
            if not (self.ok and not self.busy and fs.available(self.caps, "pins")):
                return None
            r = self.pin_table.rowAt(pos.y())
            if not (0 <= r < len(GPIO_PINS)):
                return None
            self._pin_pick = GPIO_PINS[r][0]
            return ("flipper_pin", {})

        def _pin_menu_do(self, item_id):
            if item_id != "read":
                return
            pin = getattr(self, "_pin_pick", None)
            r = next((i for i, (p, _h) in enumerate(GPIO_PINS) if p == pin), -1)
            if r >= 0:
                self.pin_table.selectRow(r)
                self.read_pin()

        def on_result(self, tag, text):
            self.busy = False
            why = error_text(text)
            if tag == "ls":
                self.entries = [] if why else parse_ls(text)
                self.table.setRowCount(len(self.entries))
                for r, (kind, name, size) in enumerate(self.entries):
                    self.table.setItem(r, 0, QTableWidgetItem(("[folder] " if kind == "dir" else "") + name))
                    self.table.setItem(r, 1, QTableWidgetItem(size))
                self.note.setText(why or ("Empty folder." if not self.entries else
                                          "Double click a folder to open it."))
                if not why and not self.apps.count():
                    self.run("apps", ["aiov2_ctl", "--flipper", "apps"])
                    return
            elif tag == "apps":
                self.apps.clear()
                self.apps.addItems([] if why else parse_apps(text))
            elif tag in ("gpio", "gpioset"):
                value, problem = parse_gpio_reply(text)
                if tag == "gpioset":
                    self.note.setText(problem or "Done. Read the pin to set it back to an input.")
                elif problem:
                    self.pin_reading = []
                    self.note.setText(problem)
                else:
                    row = self.pin_reading.pop(0)
                    self.pin_table.item(row, 2).setText("-" if value is None else str(value))
                    if self.pin_reading:
                        self.busy = False
                        self.next_pin()
                        return
                    self.note.setText("Pins read.")
            elif tag in ("report", "wifi"):
                status = fs.parse_status(text)
                if not status:
                    self.say(why or "No answer from the Flipper.")
                else:
                    win.show_flipper(status)             # the rest of the tab follows what was just read
                    from . import data
                    if tag == "wifi":
                        self.say(fs.wifi_board_text(status))
                    else:
                        rows = fs.info_rows(fs.parse_device_info(status.get("device")), status)
                        self.say(data.facts_html(rows), rich=True)
            elif tag == "saved":
                self.say(why or fs.saved_html(fs.parse_status(text)) or "No answer from the Flipper.", rich=not why)
            elif tag == "logs":
                self.say(why or fs.logs_text(fs.parse_status(text)))
            elif tag == "bridge":
                self.say(why or " ".join(text.split()) or "No answer from the Flipper.")
                win.refresh()                             # the tab follows the mode it is in now
            elif tag == "look":
                entry = fs.parse_status(text)
                if why or not entry.get("sha256"):
                    self.note.setText(why or "No answer from the app catalogue.")
                elif win.ask(fs.catalogue_question(entry)):
                    self.note.setText("Installing...")
                    self.run("install", fs.catalogue_args(entry["app"], entry["sha256"]), timeout=300)
                    return
                else:
                    self.note.setText("Nothing was installed.")
            elif tag == "listen":
                self.say(why or fs.listen_summary(text))
            elif tag == "put":
                if why:
                    done = f" {self.sent} sent before that." if self.sent else ""
                    self.send_queue = []
                    self.note.setText(why + done)
                else:
                    self.sent += 1
                    if self.send_queue:
                        self.send_next()
                        return
                    said = "Sent. Checksum verified." if self.sent == 1 else \
                        f"Sent {self.sent} files. Checksums verified."
                    self.note.setText(" ".join(x for x in (said, left_out_text(getattr(self, "left_out", []))) if x))
                    self.list_dir(self.path)
                    return
            elif tag in ("mkdir", "install"):
                self.note.setText(why or {"mkdir": "Folder made.",
                                          "install": "Installed. Open it on the Flipper under Apps."}[tag])
                if not why and tag == "mkdir":
                    self.busy = False
                    self.list_dir(self.path)
                    return
            elif tag == "get":
                line = saved_line(text)
                preview = "" if why else fs.preview_file(fs.saved_path(line))   # reads the local copy only
                self.note.setText(why or " ".join(x for x in (line or "Copied.", preview) if x))
            elif tag == "open":
                self.note.setText(why or "Asked the Flipper to open it.")
            elif tag in ("clock", "clockset"):
                flipper, computer = fs.clock_reading(text)
                offset = fs.clock_offset(flipper, computer)
                self.clock_seen = offset is not None
                self.clock_l.setText(why or fs.clock_text(offset))
                if tag == "clockset":
                    self.note.setText(why or "Clock set and read back.")
            if self.want_clock and self.ok and fs.available(self.caps, "clock"):
                self.want_clock = False
                self.run("clock", fs.clock_args())
                return
            self.sync()

    panel = Panel()
    return panel
