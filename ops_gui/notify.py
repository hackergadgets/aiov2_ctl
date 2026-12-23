"""
Notifications: pixel toasts inside the app, and optional system notifications.

Things worth knowing about (a mesh message arriving, a GPS fix gained or lost, a low battery, a hot CPU) go to one
place, the notification centre. It decides whether to show them (per source switches in Settings), drops
repeats, rate limits bursts, keeps a short history, and hands each one to a toast and, if you turned them on,
to the desktop's own notification daemon. An explicit session opt-in can also alert an attached companion.
The helpers at the top are pure so they can be tested without a screen.
"""
from pathlib import Path
import os
import subprocess
import threading
import time

SOURCES = (("mesh", "Mesh messages and check-ins"), ("nodes", "New mesh nodes heard"), ("gps", "GPS fix gained or lost"),
           ("rails", "Rails switched on or off"), ("warnings", "Warnings: battery, heat, power, Ethernet"),
           ("sense", "Wi-Fi sensing: activity nearby"), ("survey", "Wi-Fi survey: deauthentication bursts"),
           ("netsec", "Networks: security that changes, or a known name with none"),
           ("netnew", "Networks: ones never heard before"),
           ("btplaces", "Bluetooth: an address heard at several places along your way"),
           ("bttrackers", "Bluetooth: a tracker's address heard at several places over 30 minutes"),
           ("updates", "Updates waiting to be installed"),
           ("crashes", "A crash report was saved"),
           ("watch", "Watch list: a callsign, aircraft, ship, pager or node you are watching"),
           ("gnss", "GPS: possible jamming or spoofing"),
           ("flock", "Flock camera watch: a probable or high match"),
           ("same", "SAME weather and emergency alerts"),
           ("alerts", "Alert watch: an alert, or when it stops listening"),
           ("capture", "Scheduled captures: finished, failed or missed"),
           ("steamlink", "Steam Link streaming suggestions"),
           ("devices", "Offer a test the first time a device is plugged in"))
DEFAULTS = {"toasts": True, "system": False, "mesh": True, "nodes": False, "gps": True, "rails": False, "warnings": True, "sense": False, "survey": False,
            "netsec": True, "netnew": False, "btplaces": True, "bttrackers": False, "updates": True,
            "crashes": True, "watch": True, "gnss": True, "flock": True, "same": True, "steamlink": True, "capture": True,
            "alerts": True, "devices": True}
LEVELS = ("info", "good", "warn", "hot")
HISTORY = 60
DEDUPE_SECONDS = 5.0
BURST = (4, 10.0)                       # at most this many toasts per this many seconds, then they are folded together


def config(settings):
    """The notification settings with defaults filled in and anything unexpected ignored."""
    saved = (settings or {}).get("notifications")
    saved = saved if isinstance(saved, dict) else {}
    return {k: (bool(saved[k]) if k in saved and isinstance(saved[k], (bool, int)) else v) for k, v in DEFAULTS.items()}


def offer_allowed(cfg, source):
    """True when a notice with buttons may be shown: pop-ups are on, and so is this kind of notice."""
    return bool(cfg.get("toasts") and (source not in DEFAULTS or cfg.get(source)))


# Sources whose body is an instruction that must be read in full (a distress beacon's "call the Coastguard").
FULL_BODY_SOURCES = ("epirb", "alerts")
# Sources shown on the desktop even with "Desktop notifications too" off: switching the alert watch on is asking
# to be told over whatever app is open.
DESKTOP_SOURCES = ("alerts",)


def shorten(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:max(1, limit - 1)] + "~"


def source_label(source):
    """The human label for a source key, or the key itself when it has none."""
    return dict(SOURCES).get(source, source)


def format_time(t):
    """A notice's time as HH:MM:SS in local time."""
    return time.strftime("%H:%M:%S", time.localtime(t))


def history_sources(history):
    """The source keys present in a history, most recent first, each once."""
    seen, out = set(), []
    for e in reversed(history or []):
        s = e.get("source")
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def filter_history(history, source=None, level=None):
    """The entries matching an optional source and level, newest first.

    `source` and `level` are each a key to keep, or None/"" for all. The Center keeps the history oldest
    last; the result is reversed so the most recent notice reads at the top."""
    out = []
    for e in reversed(history or []):
        if source and e.get("source") != source:
            continue
        if level and e.get("level") != level:
            continue
        out.append(e)
    return out


class Center:
    """Decides what is shown. `clock` is injectable so tests do not need to wait."""

    def __init__(self, cfg=None, clock=time.time):
        self.cfg, self.clock = dict(cfg or DEFAULTS), clock
        self.history, self.recent, self.shown_at, self.folded = [], {}, [], 0
        self.unread = 0
        self.listeners = []

    def add(self, source, title, body="", level="info"):
        """Record a notification and tell the listeners. Returns the entry, or None when it was held back."""
        if source in DEFAULTS and not self.cfg.get(source):
            return None
        title, body = shorten(title, 40), shorten(body, 384 if source in FULL_BODY_SOURCES else 160)
        if not title:
            return None
        now = self.clock()
        key = (source, title, body)
        if now - self.recent.get(key, -1e9) < DEDUPE_SECONDS:
            return None
        self.recent[key] = now
        self.recent = {k: t for k, t in self.recent.items() if now - t < 60}
        level = level if level in LEVELS else "info"
        entry = {"time": now, "source": source, "title": title, "body": body, "level": level}
        self.history = (self.history + [entry])[-HISTORY:]
        self.unread += 1                          # counts folded ones too: they are notices you may have missed
        limit, window = BURST
        self.shown_at = [t for t in self.shown_at if now - t < window]
        if len(self.shown_at) >= limit:
            self.folded += 1                      # kept in the history, but not another toast right now
            return entry
        self.shown_at.append(now)
        for fn in list(self.listeners):
            try:
                fn(dict(entry, folded=self.folded))
            except Exception:
                pass
        self.folded = 0
        return entry

    def mark_read(self):
        """Forget the unread count, as when the history has been looked at."""
        self.unread = 0


# ---- what each source watches for

class GpsWatcher:
    """Turns gpsd's mode (0 to 3) into 'fix gained' and 'fix lost' events, once each."""

    def __init__(self):
        self.had = None

    def update(self, mode):
        if mode is None:
            return None
        has = mode >= 2
        event = None
        if self.had is not None and has != self.had:
            event = ("GPS fix gained", f"{'3D' if mode >= 3 else '2D'} fix", "good") if has else \
                ("GPS fix lost", "searching again", "warn")
        elif self.had is None and has:
            event = ("GPS fix", f"{'3D' if mode >= 3 else '2D'} fix", "good")
        self.had = has
        return event


def ethernet_carriers(base="/sys/class/net"):
    """Known carrier states of physical wired interfaces; unreadable states are unknown."""
    try:
        interfaces = list(Path(base).iterdir())
    except OSError:
        return {}
    states = {}
    for path in interfaces:
        try:
            if (path / "type").read_text().strip() != "1" or (path / "wireless").is_dir() or \
                    "/devices/virtual/" in str(path.resolve()):
                continue
            carrier = (path / "carrier").read_text().strip()
            if carrier in ("0", "1"):
                states[path.name] = carrier == "1"
        except OSError:
            continue
    return states


class EthernetWatcher:
    """Warn once when a previously linked wired interface loses carrier for two seconds."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.up = set()
        self.lost_at = {}

    def update(self, carriers):
        events = []
        now = self.clock()
        self.lost_at = {name: at for name, at in self.lost_at.items() if carriers.get(name) is False}
        for name, linked in carriers.items():
            if linked:
                self.up.add(name)
            elif name in self.up:
                at = self.lost_at.setdefault(name, now)
                if now - at >= 2:
                    self.up.remove(name)
                    self.lost_at.pop(name)
                    events.append(("Ethernet link lost",
                                   f"{name}: a cable or antenna may have come loose. Try switching to Wi-Fi.",
                                   "warn"))
        return events


class GnssAlerter:
    """Turns GnssWatch verdicts into notification events, once per kind until that kind has cleared."""

    def __init__(self):
        self.active = set()

    def update(self, verdicts):
        events, now = [], set()
        for v in verdicts or []:
            if v.level != "warning":
                continue
            now.add(v.kind)
            if v.kind not in self.active:
                title = "GPS jamming likely" if v.kind == "jamming" else "GPS spoofing possible"
                events.append((title, v.reason, "hot"))
        self.active = now
        return events


def same_event(alerts):
    """One notice for a batch of new SAME alerts, already ordered by the decoder's severity ranking."""
    if not alerts:
        return None
    alert = alerts[0]
    level = {"warning": "hot", "watch": "warn"}.get(alert["kind"], "info")
    body = alert["org_name"] + ": " + ", ".join(alert["states"])
    suffix = f" (+{len(alerts) - 1} more)" if len(alerts) > 1 else ""
    return alert["event_name"], shorten(body, 160 - len(suffix)) + suffix, level


class WarningWatcher:
    """Battery, heat and power warnings, each raised when it starts and again only after it has cleared."""

    def __init__(self):
        self.active = set()

    def update(self, pct=None, charging=False, temp=None, throttled=""):
        events, now = [], set()
        if pct is not None and pct < 15 and not charging:
            now.add("battery")
            if "battery" not in self.active:
                events.append((f"Battery {pct}%", "Plug in soon", "hot" if pct < 8 else "warn"))
        if temp is not None and temp >= 80:
            now.add("heat")
            if "heat" not in self.active:
                events.append((f"CPU is hot: {temp:.0f}C", "It may slow down", "hot"))
        if throttled:
            now.add("power")
            if "power" not in self.active:
                events.append(("Power warning", throttled, "hot"))
        self.active = now
        return events


def activity_key(a):
    return (a.get("time"), a.get("from_id"), a.get("summary"), a.get("sent"))


def mesh_events(activities, seen, known_nodes=None):
    """New incoming things from the mesh, as [(source, title, body, level)], and the updated `seen` set.

    The first call (seen is None) only records what is already there, so opening the app does not announce
    the last forty packets. Our own sent messages are never announced."""
    first = seen is None
    seen = set() if first else set(seen)
    events = []
    for a in activities or []:
        key = activity_key(a)
        if key in seen:
            continue
        seen.add(key)
        if first or a.get("sent"):
            continue
        kind, who = a.get("kind"), a.get("from") or "Unknown"
        if kind == "text":
            events.append(("mesh", who, a.get("summary", ""), "info"))
        elif kind == "checkin":
            events.append(("mesh", f"{who} checked in", a.get("summary", ""), "good"))
        elif kind == "user" and known_nodes is not None and a.get("from_id") not in known_nodes:
            known_nodes.add(a.get("from_id"))
            events.append(("nodes", "New node heard", who, "info"))
    return events, set(list(seen)[-400:])


def system_args(title, body, level, source=""):
    """Arguments for the desktop notification call: (summary, body, urgency 0 to 2, timeout ms)."""
    urgency = {"hot": 2, "warn": 1}.get(level, 0)
    return shorten(title, 60), shorten(body, 384 if source in FULL_BODY_SOURCES else 200), urgency, 8000 if urgency < 2 else 0


class FlipperAlerts:
    """Best-effort alerts, with at most one serial command in flight."""

    def __init__(self):
        self.busy = threading.Lock()

    def __call__(self, entry):
        if os.environ.get("AIO_FLIPPER_ALERTS") != "1":
            return
        if entry.get("source") not in ("mesh", "rails", "warnings"):
            return
        from . import data
        if not data.flipper_plugged() or not self.busy.acquire(blocking=False):
            return
        try:
            threading.Thread(target=self.send, daemon=True).start()
        except RuntimeError:
            self.busy.release()

    def send(self):
        try:
            subprocess.run(["aiov2_ctl", "--flipper", "alert", "--yes"], timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            self.busy.release()


def build(win, settings):
    """The notification centre wired to a toast stack and the desktop, for window `win`."""
    from PyQt6.QtCore import QEvent, QObject, QEasingCurve, QPropertyAnimation, QRect, QTimer, Qt
    from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

    class Toast(QFrame):
        def __init__(self, entry, actions=()):
            super().__init__(win)
            self.key = None                         # set by offer() so withdraw() can take this one back
            self.sticky = bool(actions)             # one with buttons stays until a button is pressed
            level = entry["level"] if entry["level"] in ("info", "good", "warn", "hot") else "info"
            self.setObjectName(f"toast_{level}")
            lay = QVBoxLayout(self)
            lay.setContentsMargins(14, 8, 14, 8)
            lay.setSpacing(2)
            title = QLabel(entry["title"] + (f"   (+{entry['folded']} more)" if entry.get("folded") else ""))
            title.setObjectName("toastTitle")
            if entry.get("source") in ("same", "alerts"):
                title.setWordWrap(True)
            body = QLabel(entry["body"])
            body.setWordWrap(True)
            body.setObjectName("toastBody")
            lay.addWidget(title)
            if entry["body"]:
                lay.addWidget(body)
            if actions:
                lay.addSpacing(6)
                row = QHBoxLayout()
                row.setSpacing(8)
                for text, fn in actions:
                    b = QPushButton(text)
                    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    b.clicked.connect(lambda _=False, fn=fn: (self.dismiss(), fn()))
                    row.addWidget(b)
                row.addStretch(1)
                lay.addLayout(row)
            from . import style
            style.crisp_fonts(self)
            self.setFixedWidth(440)
            self.adjustSize()
            if lay.hasHeightForWidth():               # a title on two lines must not cut the body short
                self.resize(440, max(self.height(), lay.totalHeightForWidth(440)))
            self.anim = None
            if not self.sticky:
                QTimer.singleShot(win.settings.get("notice_seconds", 7) * 1000, self.dismiss)

        def mousePressEvent(self, event):
            # The right button is the context menu (shown by the window on release); it must not dismiss on
            # press, or the toast would be gone before the menu could be built.
            if event.button() == Qt.MouseButton.RightButton:
                return
            if not self.sticky:
                self.dismiss()

        def menu_target(self):
            """The right-click menu for a toast: dismiss it (a passing toast only; one with buttons stays until
            a button is pressed) and open Notification settings."""
            return ("toast", {"sticky": self.sticky})

        def menu_do(self, item_id):
            if item_id == "dismiss":
                self.dismiss()
            elif item_id == "settings":
                win.goto_settings("Notifications")

        def dismiss(self):
            if self in stack:
                stack.remove(self)
                self.hide()
                self.deleteLater()
                place()

    stack = []

    def place():
        if not stack:
            return

        def extent(items):
            return sum(t.height() + 8 for t in items) - 8

        # Keep one column unless actions would fall below the panel.
        split = len(stack)
        width = stack[0].width()
        if split > 1 and extent(stack) + 68 > win.height() and win.width() >= 2 * width + 36:
            split = min(range(1, split), key=lambda i: max(extent(stack[:i]), extent(stack[i:])))
        top = max(0, min(60, win.height() - 8 - max(extent(stack[:split]), extent(stack[split:]))))
        x, y = win.width() - width - 14, top
        for index, t in enumerate(stack):
            if index == split:
                x, y = x - width - 8, top
            target = QRect(x, y, t.width(), t.height())
            if t.isHidden():
                animate = index < split and not win.settings.get("reduce_motion")
                t.setGeometry(QRect(win.width(), y, width, t.height()) if animate else target)
                t.show()
                t.raise_()
                if not animate:
                    y += t.height() + 8
                    continue
                t.anim = QPropertyAnimation(t, b"geometry", t)
                t.anim.setDuration(140)
                t.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                t.anim.setStartValue(t.geometry())
                t.anim.setEndValue(target)
                t.anim.start()
            else:
                if t.anim is not None:
                    t.anim.stop()
                t.setGeometry(target)
            y += t.height() + 8

    class ResizeWatcher(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.Resize:
                place()
            return False

    centre = Center(config(settings))
    # Sound-only consumers do not need a Qt window.
    if isinstance(win, QObject):
        centre._watcher = ResizeWatcher(win)
        win.installEventFilter(centre._watcher)

    def trim():
        while len(stack) > 3:
            passing = [t for t in stack if not t.sticky]
            (passing or stack)[0].dismiss()

    def offer(source, title, body, actions, level="info", key=None):
        """A notice that stays until one of its buttons is pressed. `actions` is ((label, what to do), ...).
        `key` tags the offer so withdraw() can take it back later. False when pop-ups, or notices of this kind,
        are switched off."""
        if not offer_allowed(centre.cfg, source):
            return False
        toast = Toast({"title": shorten(title, 40), "body": shorten(body, 160), "level": level}, actions)
        toast.key = key
        stack.append(toast)
        trim()
        place()
        win.activity.add(f"{title}: {body}".strip(": "))
        return True

    def withdraw(key):
        """Dismiss any still-showing offer tagged with this key, as when the condition that raised it has
        cleared. Idempotent and safe when none is showing."""
        if key is None:
            return
        for toast in [t for t in stack if getattr(t, "key", None) == key]:
            toast.dismiss()

    def show_toast(entry):
        if centre.cfg.get("toasts"):
            stack.append(Toast(entry))
            trim()
            place()
        if centre.cfg.get("system") or entry.get("source") in DESKTOP_SOURCES:
            send_system(entry)

    def send_system(entry):
        try:
            from PyQt6.QtDBus import QDBusConnection, QDBusInterface
            bus = QDBusConnection.sessionBus()
            iface = QDBusInterface("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                                   "org.freedesktop.Notifications", bus)
            if not iface.isValid():
                return False
            summary, body, urgency, timeout = system_args(entry["title"], entry["body"], entry["level"],
                                                          entry.get("source", ""))
            iface.call("Notify", "uConsole AIO", 0, "", summary, body, [], {"urgency": urgency}, timeout)
            return True
        except Exception:
            return False

    def daemon_available():
        try:
            from PyQt6.QtDBus import QDBusConnection
            return bool(QDBusConnection.sessionBus().interface().isServiceRegistered("org.freedesktop.Notifications").value())
        except Exception:
            return False

    def play_alert_tone(entry):
        """A watch-list or Flock hit plays an alert tone (#509), gated by the alert tones and quiet mode Settings switches.
        Off (the default) stays silent. The tone is rendered and played off the Qt thread so it never blocks
        the UI, and a missing sound device costs only the tone."""
        flag = getattr(win, "flag", None)
        if not (callable(flag) and flag("alert_tones") is True) or flag("quiet_mode") is True:
            return
        from ops_agent import alert_tones
        name = alert_tones.tone_for(entry.get("source"), entry.get("level"))
        if not name:
            return
        volume = alert_tones.volume_percent(flag("alert_volume"))
        if volume == 0:
            return
        threading.Thread(target=lambda: alert_tones.play(name, volume=volume), daemon=True).start()

    centre.listeners.append(show_toast)
    centre.listeners.append(lambda e: win.activity.add(f"{e['title']}: {e['body']}".strip(": ")))
    centre.listeners.append(play_alert_tone)
    centre.listeners.append(FlipperAlerts())
    centre.stack, centre.reposition, centre.daemon_available = stack, place, daemon_available
    centre.offer = offer
    centre.withdraw = withdraw
    return centre
