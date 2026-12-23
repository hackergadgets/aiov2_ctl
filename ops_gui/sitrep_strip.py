"""The SITREP strip along the top of Home: five lights with a few words each (ops_agent/sitrep.py decides them).

It only reads what the window already holds. It starts no radio, scan, connection or timer: Home calls refresh()
once a second while it is showing, and gives up the strip's height at the top of its own layout.

Weather has nothing of its own to read. Whatever watches for alerts can set, on the window,

    win.weather_watch = {"alert": "Yellow wind warning" or None, "severity": "severe", "checked_at": time.time()}

and the Weather line follows it. Left unset, or None, the line says nothing is watching.
"""
import importlib.util
import os
import shutil

from ops_agent import bleadv, sitrep

from . import data as appdata, gps_track, lora_panel, radio_snapshot, runtime as battery_time, survey

SETTING = "home_sitrep"
HEIGHT = 46                                 # what Home gives up at the top
TOP, FACE, MARGIN = 8, 42, 12               # the strip inside it, on Home's own side margin
LIGHT_LEVEL = {"ok": "good", "look": "warn", "now": "hot"}


def wanted(win):
    """Off until it is chosen in Settings."""
    return (getattr(win, "settings", None) or {}).get(SETTING) is True


def installed_programs():
    """Whether anything here can run the mesh or the GPS. Looked up once: it reads the program folders."""
    path = os.environ.get("PATH", os.defpath) + os.pathsep + "/usr/sbin" + os.pathsep + "/usr/local/sbin"
    try:
        meshcore = importlib.util.find_spec("meshcore_console") is not None
    except (ImportError, ValueError):
        meshcore = False
    return {"mesh": bool(meshcore or shutil.which("meshtasticd", path=path)),
            "gps": bool(shutil.which("gpsd", path=path))}


def unread_messages(engine, page):
    """Unread mesh messages, or None when this engine does not hold a list that can be counted here.

    The Messages tab's own label only moves while the LoRa tab is showing, so the count is taken from the engine,
    against the tab's read mark."""
    chat, lock = getattr(engine, "chat", None), getattr(engine, "lock", None)
    if not isinstance(chat, list) or lock is None:
        return None
    with lock:
        held = list(chat)
    mark = getattr(getattr(page, "messages", None), "read_mark", None)
    return lora_panel.unread_count(lora_panel.message_rows(held), mark)


def power_facts(win, now):
    snap = getattr(win, "snap", None) or {}
    power = snap.get("power") or {}
    estimator = getattr(win, "runtime", None)
    estimate = estimator.estimate(now) if estimator is not None else {}
    direction = "charging" if appdata.is_charging(power) else estimate.get("state")
    hours = estimate.get("hours") if estimate.get("state") == direction else None
    return {"pct": power.get("capacity"), "estimated": appdata.battery_estimated(snap), "state": direction,
            "source": "mains" if power.get("source") == "AC" else "battery" if appdata.on_battery(snap) else None,
            "hours": hours, "time": battery_time.duration_words(hours) if hours is not None else ""}


def rail_facts(win, name):
    """A rail's state, and whether the board answered at all: no answer is not the same as no radio."""
    rails = (getattr(win, "snap", None) or {}).get("rails") or {}
    return {"board": bool(rails), "rail": rails.get(name)}


def comms_facts(win, mesh_running, programs):
    hub = getattr(win, "mesh_hub", None)
    engine = getattr(hub, "engine", None)
    name = None if engine is None else (
        "MeshCore" if getattr(engine, "mesh", "") == "meshcore" else "Meshtastic")
    connected = bool(getattr(engine, "active", False))
    page = (getattr(win, "pages", None) or {}).get("LoRa")
    return {**rail_facts(win, "LORA"),
            "silent": radio_snapshot.radio_silent(), "installed": programs["mesh"], "mesh": name,
            "connected": connected, "running": bool(mesh_running),
            "unread": unread_messages(engine, page) if connected else None}


def position_facts(win, gps, programs):
    fix = (gps.get("data") or {}).get("fix") or {}
    return {**rail_facts(win, "GPS"),
            "installed": programs["gps"], "fix": fix.get("mode"),
            "grid": gps_track.maidenhead(fix.get("lat"), fix.get("lon")) if fix else ""}


def weather_facts(win, now):
    held = getattr(win, "weather_watch", None)
    if not isinstance(held, dict) or "alert" not in held:
        return None
    at = held.get("checked_at")
    return {"alert": held["alert"], "severity": held.get("severity"),
            "age": now - at if type(at) in (int, float) else None}


class Around:
    """Trackers in the last Bluetooth look. Decoding every advertisement is only worth doing once per look."""

    def __init__(self):
        self.seen, self.heard, self.separated = None, (), ()

    def facts(self, win, now):
        page = (getattr(win, "pages", None) or {}).get("Bluetooth")
        out = {"available": "Bluetooth" in (getattr(win, "names", None) or ()) and page is not None,
               "scanning": bool(getattr(page, "feed", None)), "away": 0, "following": 0, "age": None}
        snap = getattr(page, "last_snap", None)
        if not out["available"] or not isinstance(snap, dict):
            return out
        at = snap.get("t")
        if type(at) not in (int, float):
            return out
        if snap is not self.seen:
            rows = [row for row in snap.get("devices") or ()
                    if isinstance(row, dict) and isinstance(row.get("addr"), str) and survey.heard_now(row, at)]
            self.seen, self.heard = snap, tuple({row["addr"] for row in rows})
            self.separated = frozenset(row["addr"] for row in rows if bleadv.device_hint(row) == "SEPARATED")
        travel, memory = getattr(page, "travel", None), getattr(page, "memory", None)
        others = [addr for addr in self.heard if memory is None or not memory.is_mine(addr)]
        out.update(age=max(0, now - at), away=sum(addr in self.separated for addr in others),
                   following=sum(bool(travel.tracker_facts(addr)) for addr in others) if travel is not None else 0)
        return out


def build_strip(home, win):
    """The strip as a child of Home, drawn with Home's own palette, font and panel so it follows every skin."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import QWidget

    class Strip(QWidget):
        def __init__(self):
            super().__init__(home)
            self.setObjectName("sitrep")
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setAccessibleName("SITREP")
            self.rows, self.painted = sitrep.report({}), None
            self.around, self.programs = Around(), None
            self.hide()

        def place(self):
            self.setGeometry(MARGIN, TOP, max(1, home.width() - 2 * MARGIN), FACE)

        def refresh(self, radio, mesh_running, now):
            """Read what the window holds; repaint only when a line or the theme changed."""
            on = wanted(win)
            if on == self.isHidden():               # switched on or off in Settings
                home.top = HEIGHT if on else 0
                self.setVisible(on)
                home.relayout()
                home.update()
            if not on:
                return
            if self.programs is None:
                self.programs = installed_programs()
            rows = sitrep.report({
                "power": power_facts(win, now), "comms": comms_facts(win, mesh_running, self.programs),
                "weather": weather_facts(win, now), "around": self.around.facts(win, now),
                "position": position_facts(win, radio["gps"], self.programs)})
            if rows != self.rows or not self.accessibleDescription():
                self.rows = rows
                self.setAccessibleDescription(sitrep.spoken(rows))
            painted = (rows, home.paint_theme())
            if painted != self.painted:
                self.painted = painted
                self.update()

        def cells(self):
            """(x, width) of each line's cell."""
            n = len(self.rows)
            edges = [self.width() * i // n for i in range(n + 1)]
            return [(left, right - left) for left, right in zip(edges, edges[1:])]

        def paintEvent(self, _event):
            from .skin import GLASS_ALPHA
            pal = home.pal
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            whole = (0, 0, self.width(), self.height())
            p.setOpacity(GLASS_ALPHA / 255)
            home.panel(p, whole, part="shape")
            p.setOpacity(1.0)
            for i, ((x, width), (name, light, text)) in enumerate(zip(self.cells(), self.rows)):
                if i:
                    p.fillRect(x, 6, 2, self.height() - 12, QColor(pal["line"]))
                self.light(p, x + 10, 6, light)
                home.text(p, x + 30, 4, name.upper(), 16, pal["label"])
                p.setFont(home.font(16))
                text = p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, width - 14)
                home.text(p, x + 10, 21, text, 16, pal["dim"] if light == "off" else
                          pal["hot"] if light == "now" else pal["text"])
            p.end()

        def light(self, p, x, y, light):
            """A 12 pixel lamp, told apart by shape as well as colour: hollow for off, a bar in amber, a cross
            in red."""
            level = LIGHT_LEVEL.get(light)
            col = QColor(home.pal[level] if level else home.pal["dim"])
            p.fillRect(x, y, 12, 12, col)
            hole = QColor(home.pal["panel"])
            if level is None:
                p.fillRect(x + 2, y + 2, 8, 8, hole)
            elif light == "look":
                p.fillRect(x + 2, y + 5, 8, 2, hole)
            elif light == "now":
                for step in range(4):
                    p.fillRect(x + 2 + 2 * step, y + 2 + 2 * step, 2, 2, hole)
                    p.fillRect(x + 8 - 2 * step, y + 2 + 2 * step, 2, 2, hole)

    return Strip()
