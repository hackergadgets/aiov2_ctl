"""
The uConsole's own buttons: the D-pad, A B X Y, and the trackball's left, middle and right buttons.

The stock keyboard firmware sends the D-pad as the arrow keys in keyboard mode, and as a joystick
(/dev/input/js0) in gamepad mode. A, B, X and Y are the letters j, k, u and i in keyboard mode, which
clash with the shortcuts for the USB rail and the Flipper display, so they are only used in
gamepad mode. The helpers at the top are pure so they can be tested without a device.

    D-pad                move the highlight: up to the row of tabs, left and right along it, down into the
                         page, and between the controls of a page (the rules are in focusnav.py)
    A                    press what is highlighted  B                 back one level
    X                    refresh                    Y                 full screen on or off
    Right button         context menu               Press trackball   left click
"""
import os
import struct

JS_DEVICE = "/dev/input/js0"
JS_EVENT = struct.Struct("<IhBB")          # time ms, value, type, number
JS_BUTTON, JS_AXIS, JS_INIT = 0x01, 0x02, 0x80
AXIS_THRESHOLD = 16000
REPEAT_FIRST_MS, REPEAT_MS = 400, 140

# Button numbers as the firmware reports them (button(1) is X, 2 is A, 3 is B, 4 is Y; zero based here).
DEFAULT_BUTTONS = {0: "x", 1: "a", 2: "b", 3: "y"}
AXES = {0: ("left", "right"), 1: ("up", "down")}

ACTIONS = {
    "left": "highlight left", "right": "highlight right", "up": "highlight up", "down": "highlight down",
    "a": "press what is highlighted", "b": "back one level", "x": "refresh", "y": "full screen",
}


def shortcuts_live(active_is_self, minimised, typing, saver, nav_sending):
    """True when the app should act on its own shortcuts and the uConsole buttons: only while it is the
    active window, not minimised or hidden, no text box has the keyboard, the screensaver is away, and the
    app is not in the middle of sending its own key events. A launched app in front makes this false, so the
    buttons and letters go to that app and not here."""
    return bool(active_is_self) and not minimised and not typing and not saver and not nav_sending


def launched_exited(poll_result):
    """True once a watched launched process has ended (its poll() stops returning None), so the app can
    come back to the front."""
    return poll_result is not None


def parse_events(buffer):
    """(events, leftover bytes) from raw joystick data. Initial state events are skipped."""
    events = []
    usable = len(buffer) - len(buffer) % JS_EVENT.size
    for off in range(0, usable, JS_EVENT.size):
        _t, value, kind, number = JS_EVENT.unpack_from(buffer, off)
        if kind & JS_INIT:
            continue
        if kind == JS_BUTTON:
            events.append({"kind": "button", "number": number, "value": value})
        elif kind == JS_AXIS:
            events.append({"kind": "axis", "number": number, "value": value})
    return events, buffer[usable:]


def axis_direction(number, value):
    """'left', 'right', 'up', 'down' while an axis is pushed past the threshold, else None."""
    pair = AXES.get(number)
    if not pair or abs(value) < AXIS_THRESHOLD:
        return None
    return pair[0] if value < 0 else pair[1]


def button_name(number, mapping=None):
    return (mapping or DEFAULT_BUTTONS).get(number)


def action_for(event, mapping=None):
    """The action a joystick event means, as (action, pressed). Releases and unknowns give (None, False)."""
    if event["kind"] == "button":
        name = button_name(event["number"], mapping)
        return (name, True) if name and event["value"] else (None, False)
    d = axis_direction(event["number"], event["value"])
    return (d, True) if d else (None, False)


def describe(event, mapping=None):
    """Plain words for the Help page, so a button can be checked against the guess above."""
    if event["kind"] == "button":
        name = button_name(event["number"], mapping)
        label = f"button {event['number']}" + (f" ({name.upper()})" if name else " (not mapped)")
        return f"{label} {'pressed' if event['value'] else 'released'}"
    d = axis_direction(event["number"], event["value"])
    return f"D-pad {d}" if d else f"axis {event['number']} centred"


def help_lines():
    return [
        "uConsole buttons:",
        "D-pad  move the highlight: up to the tabs, left and right along them, down into the page",
        "A  press what is highlighted (with nothing highlighted, the tab's main action)",
        "B  back one level: out of the page to the tabs, then out of full screen    X  refresh    Y  full screen",
        "Press the trackball  left click    Right button  context menu where available",
        "Right-clicking a blank area keeps you here. Press Esc or B to go back.",
        "Right-click a tab to open or move it, or the Now playing tab for playback controls.",
        "f or F11  full screen on or off (Esc leaves it)",
        "Y (keyboard)  stop radio on any tab",
        "A B X Y need gamepad mode on the back switch: in keyboard mode they are the letters j k u i.",
    ]


def stop_radio(win):
    """Release the app's SDR owners through their existing lifecycle handlers."""
    from .decoders_panel import RECORDING, holds_receiver

    pages = win.pages
    win.pending_ghost_station = None
    ghost = pages.get("Ghost hunt")
    if ghost is not None and ghost.ghost_sweeping():
        ghost.ghost_release_sweep()

    # The map owns its own AIS/APRS runners and may share the HFDL card.
    map_page = pages.get("Map")
    if map_page is not None:
        map_page.stop_all()

    releasing = False
    non_receivers = RECORDING | {"adsb", "p25dmr", "remotes"}
    for card in getattr(pages.get("Decoders"), "cards", ()):
        if not (holds_receiver(card) if card.spec.key in non_receivers else card.running()):
            continue
        card.stop()
        if card.running():
            releasing = True

    panel = pages.get("SDR")
    if panel is not None and (panel.sdr is not None or panel.starting or panel.bias_busy):
        if getattr(win, "_radio_active", False):
            win.radio_off()
            win._radio_active = False
        releasing = releasing or panel.starting or panel.bias_busy
        win.sdr_off()
        if win.current_name() == "SDR":
            panel.show_no_radio("Radio stopped. Select Retry to start again.")
    win.res_held.pop("sdr", None)
    win.notify_user("radio", "Stopping radio" if releasing else "Radio stopped",
                    "Waiting for the receiver to release." if releasing else "",
                    "info")


def cancellable_survey_adapter():
    """Use the existing survey's injected runner so the shared dongle lock is released on cancellation."""
    import subprocess
    import threading
    import time
    from .decoders_panel import SubghzAdapter
    from ops_agent import subghz_survey

    class SurveyAdapter(SubghzAdapter):
        def __init__(self):
            self.cancelled = threading.Event()
            super().__init__(survey=self.run_survey)

        def start(self, arg=None):
            if self.running():
                return False, "Survey is still stopping"
            self.cancelled.clear()
            return super().start(arg)

        def stop(self):
            # The worker owns the child and the lock. Keep the card busy until it has reaped
            # the child and returned through run_survey_locked's finally block.
            self.cancelled.set()

        def run_survey(self):
            result = subghz_survey.run_survey_locked(mhz=self.mhz, runner=self.run_analyser)
            return (True, "Stopped", []) if self.cancelled.is_set() else result

        def run_analyser(self, argv, timeout):
            # SDR's helper imports numpy via bootstrap, just as the receiver panel does.
            from ops_agent import bootstrap
            if bootstrap.np is None:
                try:
                    import numpy
                    bootstrap.np = numpy
                except ImportError:
                    pass
            from ops_agent import dongles
            from ops_agent.sdr import terminate_process

            if self.cancelled.is_set():
                return ""
            proc = subprocess.Popen(dongles.with_device(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True)
            deadline = time.monotonic() + timeout
            try:
                while not self.cancelled.is_set() and time.monotonic() < deadline:
                    try:
                        stdout, stderr = proc.communicate(timeout=0.1)
                        if proc.returncode and not self.cancelled.is_set():
                            why = (stderr or "").strip().splitlines()[-1:]
                            raise RuntimeError("rtl_433 stopped early. " + "".join(why))
                        return (stdout or "") + "\n" + (stderr or "")
                    except subprocess.TimeoutExpired:
                        continue
                return ""
            finally:
                terminate_process(proc)

    return SurveyAdapter()


def install_radio_key(app):
    """Register the window-wide key using the same shortcut guard as the other app keys."""
    from PyQt6.QtGui import QKeySequence, QShortcut
    from PyQt6.QtWidgets import QApplication
    from . import focusnav

    def stop_active_radio():
        win = QApplication.activeWindow()
        if win is not None and hasattr(win, "sdr_off") and win.shortcuts_live():
            stop_radio(win)

    for win in app.topLevelWidgets():
        if not hasattr(win, "sdr_off") or getattr(win, "_radio_shortcuts", None):
            continue
        for card in getattr(win.pages.get("Decoders"), "cards", ()):
            if card.spec.key == "subghz" and card.adapter is None:
                card.adapter = cancellable_survey_adapter()

        for key in focusnav.STOP_RADIO_KEYS:
            shortcut = QShortcut(QKeySequence(key), win)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(stop_active_radio)
        win._radio_shortcuts = True


def initialise_radio_key():
    """Only the Ops window needs radio shortcuts, even without a joystick."""
    try:
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication
    except ImportError:
        return
    app = QApplication.instance()
    if isinstance(app, QApplication):
        QTimer.singleShot(0, lambda: install_radio_key(app))


def open_device(path=JS_DEVICE):
    """A non blocking file descriptor for the joystick, or None when there is none or no access."""
    try:
        return os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None


def read_events(fd, leftover=b""):
    """Read what is waiting. Returns (events, leftover), or (None, b"") if the device went away."""
    try:
        chunk = os.read(fd, 8 * 64)
    except BlockingIOError:
        return [], leftover
    except OSError:
        return None, b""
    if not chunk:
        return None, b""
    return parse_events(leftover + chunk)
