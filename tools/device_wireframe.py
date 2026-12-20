#!/usr/bin/env python3
"""
A line drawing of the uConsole with the AIO v2 board, with real screen output set into its screen.

Only the device, its antennas and whatever is plugged in are drawn. The screen is never drawn: it is the
picture, frames or clip you give, placed pixel for pixel at full size and scaled evenly otherwise.

    python3 tools/device_wireframe.py SCREEN.png OUT.png
    python3 tools/device_wireframe.py FRAMES_DIR OUT.gif --timeline FRAMES_DIR/timeline.json
    python3 tools/device_wireframe.py CLIP.gif OUT.gif --plug charge=charger:18.4 --plug usb-a=flipper
    python3 tools/device_wireframe.py SCREEN.png OUT.gif --demo        every kind of plug, one after another

SCREEN is one PNG, a folder of numbered PNG frames, a GIF, or a WebM or MP4 when ffmpeg is installed.
A timeline is a list of events: {"frame": 12, "socket": "usb-a", "device": "flipper"}, with "device": null
to unplug and an optional "watts" for the charger's read-out. A folder's own timeline.json is used if no
other is given.

Drawing needs PyQt6. Writing a GIF also needs Pillow. Socket and antenna positions are the tables below.
"""
import argparse
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import tempfile

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QImage, QImageReader, QPainter, QPainterPath, QPen

# ---------------------------------------------------------------------------------------------------------
# Positions. Change these to move things.
#
# SOCKETS: name -> (edge of the screen, centre along that edge, plug shape, label, how the place is known).
# The centre is in the app's own glow units, taken from ops_gui/edge_glow.py (offset + length / 2): 480ths
# of the screen height down a side, 1280ths of the screen width along the top or bottom. Each socket is
# drawn on the case directly in line with its glow.
SOCKETS = {
    "audio": ("right", 116, "jack", "AUX", "edge_glow STOCK_PORT_MAP"),
    "hdmi": ("right", 197, "hdmi", "HDMI", "edge_glow STOCK_PORT_MAP"),
    "charge": ("right", 287, "usb-c", "PWR", "edge_glow STOCK_PORT_MAP"),
    "usb-a": ("right", 412, "usb-a", "USB-A", "edge_glow STOCK_PORT_MAP"),
    "usb-c": ("left", 309, "usb-c", "USB-C", "edge_glow UCONSOLE_PORT_MAP"),
    "ethernet": ("left", 414, "rj45", "RJ45", "edge_glow UCONSOLE_PORT_MAP"),
    "internal-usb-c": ("bottom", 154, "internal", "INT USB-C", "edge_glow; drawn inside the case, a guess"),
    "m2": ("bottom", 1126, "internal", "M.2", "edge_glow; drawn inside the case, a guess"),
}
ALIASES = {"power": "charge", "charger": "charge", "usb-c-power": "charge", "pwr": "charge", "jack": "audio",
           "headphone": "audio", "headphones": "audio", "aux": "audio", "micro-hdmi": "hdmi", "rj45": "ethernet",
           "eth": "ethernet", "lan": "ethernet", "left-usb-c": "usb-c", "usb_a": "usb-a", "usb_c": "usb-c",
           "internal": "internal-usb-c"}
# ANTENNAS: (role, centre in 1280ths from the left of the screen), as ops_gui/top_ports.py DEFAULT.
ANTENNAS = [("wifi", 160), ("gps", 480), ("lora", 800), ("sdr", 1120)]
ANTENNA_CENTRES = {4: (160, 480, 800, 1120), 7: (32, 208, 384, 560, 736, 992, 1248)}
ANTENNA_LABELS = {"": "", "wifi": "Wi-Fi", "gps": "GPS", "lora": "LoRa", "sdr": "SDR", "bt": "BT"}

# The drawing, in screen pixels at full size. The screen opening is SCREEN_W x SCREEN_H at (SX, SY).
SCREEN_W, SCREEN_H = 1280, 720
SX, SY = 330, 236
BEZEL_SIDE, BEZEL_TOP, CHIN, KEYS_H = 90, 64, 58, 376
BODY_L, BODY_T = SX - BEZEL_SIDE, SY - BEZEL_TOP
BODY_R, BODY_B = SX + SCREEN_W + BEZEL_SIDE, SY + SCREEN_H + CHIN + KEYS_H
CANVAS_W, CANVAS_H = BODY_R + 262, BODY_B + 30
# ---------------------------------------------------------------------------------------------------------

SLIDE_FRAMES = 4      # a plug slides in or out over this many frames
SLIDE_PX = 110
THEMES = {
    "dark": {"bg": "#1b1d21", "line": "#dfe5ec", "dim": "#76808c", "accent": "#3fe0d0"},
    "light": {"bg": "#f6f7f9", "line": "#20242a", "dim": "#8a929c", "accent": "#0b877c"},
}
DEVICES = ("charger", "flipper", "iphone", "android", "microphone", "storage", "camera", "headphones", "hdmi",
           "ethernet")
DEMO = [
    {"frame": 2, "socket": "charge", "device": "charger", "watts": 18.4},
    {"frame": 10, "socket": "usb-a", "device": "flipper"},
    {"frame": 18, "socket": "audio", "device": "headphones"},
    {"frame": 26, "socket": "hdmi", "device": "hdmi"},
    {"frame": 34, "socket": "usb-c", "device": "iphone"},
    {"frame": 42, "socket": "ethernet", "device": "ethernet"},
    {"frame": 50, "socket": "charge", "device": "charger", "watts": 27.1},
    {"frame": 54, "socket": "usb-a", "device": None},
    {"frame": 60, "socket": "usb-a", "device": "storage"},
    {"frame": 68, "socket": "usb-c", "device": None},
    {"frame": 74, "socket": "usb-c", "device": "android"},
    {"frame": 82, "socket": "usb-a", "device": None},
    {"frame": 88, "socket": "usb-a", "device": "microphone"},
    {"frame": 96, "socket": "usb-a", "device": None},
    {"frame": 102, "socket": "usb-a", "device": "camera"},
    {"frame": 110, "socket": "usb-c", "device": None},
    {"frame": 116, "socket": "usb-c", "device": "something"},
    {"frame": 124, "socket": "charge", "device": None},
]


def socket_name(name):
    name = str(name).strip().lower()
    return ALIASES.get(name, name)


def socket_point(name):
    """Where a socket sits in the drawing, in full-size pixels: on the case edge, in line with its glow."""
    edge, along = SOCKETS[name][:2]
    if edge == "right":
        return BODY_R, SY + along * SCREEN_H / 480
    if edge == "left":
        return BODY_L, SY + along * SCREEN_H / 480
    if edge == "top":
        return SX + along, BODY_T
    return SX + along, SY + SCREEN_H + CHIN / 2


def antenna_list(antennas):
    """[(role, centre)] from None (the default four), role names, 'role@x' strings or [role, x] pairs."""
    if antennas is None:
        return list(ANTENNAS)
    rows = []
    for item in antennas:
        if isinstance(item, str):
            role, _, x = item.partition("@")
            rows.append([role.strip().lower(), int(x) if x else None])
        else:
            rows.append([str(item[0]).lower(), int(item[1])])
    count = len(rows)
    spread = ANTENNA_CENTRES.get(count) or tuple(round((i + 0.5) * SCREEN_W / count) for i in range(count))
    return [(role, spread[i] if x is None else x) for i, (role, x) in enumerate(rows)]


def read_timeline(path):
    """(events, frame_ms or None) from a JSON file holding a list, or {'events': [...], 'fps' or 'frame_ms'}."""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    frame_ms = None
    if isinstance(data, dict):
        if data.get("frame_ms") or data.get("duration_ms"):
            frame_ms = int(data.get("frame_ms") or data.get("duration_ms"))
        elif data.get("fps"):
            frame_ms = round(1000 / float(data["fps"]))
        data = data.get("events") or data.get("timeline") or []
    return [e for e in data if isinstance(e, dict) and "socket" in e], frame_ms


def plug_states(plugged, timeline, frame):
    """{socket: (device, watts, shown)} at a frame. `shown` runs 0 to 1 while a plug slides in or out."""
    now = {}
    for socket, value in (plugged or {}).items():
        if isinstance(value, dict):
            value, watts = value.get("device"), value.get("watts")
        else:
            watts = None
        if value:
            now[socket_name(socket)] = [value, watts, None]
    gone = {}
    for event in sorted(timeline or (), key=lambda e: e.get("frame", 0)):
        at = int(event.get("frame", 0))
        if at > frame:
            break
        socket, device = socket_name(event["socket"]), event.get("device")
        held = now.get(socket)
        if device:
            if held and held[0] == device:
                if event.get("watts") is not None:
                    held[1] = event["watts"]
            else:
                now[socket] = [device, event.get("watts"), at]
            gone.pop(socket, None)
        elif held:
            gone[socket] = (held[0], held[1], at)
            del now[socket]
    out = {}
    for socket, (device, watts, at) in gone.items():
        shown = 1 - (frame - at + 1) / SLIDE_FRAMES
        if shown > 0:
            out[socket] = (device, watts, shown)
    for socket, (device, watts, since) in now.items():
        out[socket] = (device, watts, 1.0 if since is None else min(1.0, (frame - since + 1) / SLIDE_FRAMES))
    return {s: v for s, v in out.items() if s in SOCKETS}


def _app():
    if QGuiApplication.instance() is None:
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app.keep = QGuiApplication(sys.argv[:1])
    return QGuiApplication.instance()


class _Ink:
    """A few drawing helpers. x runs outward from the socket; text stays readable when x is mirrored."""

    def __init__(self, painter, theme, width, mirrored=False):
        self.p, self.t, self.w, self.mirrored = painter, theme, width, mirrored

    def pen(self, colour="line", width=None, dash=False):
        pen = QPen(QColor(self.t.get(colour, colour)), width or self.w)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        if dash:
            pen.setDashPattern([3, 3])
        self.p.setPen(pen)

    def box(self, x, y, w, h, r=0, colour="line", fill=True, dash=False):
        self.pen(colour, dash=dash)
        self.p.setBrush(QColor(self.t["bg"]) if fill else Qt.BrushStyle.NoBrush)
        self.p.drawRoundedRect(QRectF(x, y, w, h), r, r)

    def ring(self, x, y, r, colour="line", fill=True):
        self.pen(colour)
        self.p.setBrush(QColor(self.t["bg"]) if fill else Qt.BrushStyle.NoBrush)
        self.p.drawEllipse(QPointF(x, y), r, r)

    def line(self, x1, y1, x2, y2, colour="line", dash=False, width=None):
        self.pen(colour, width, dash)
        self.p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def cable(self, x0, y0, x1, y1, thick=False):
        path = QPainterPath(QPointF(x0, y0))
        mid = (x0 + x1) / 2
        path.cubicTo(QPointF(mid, y0), QPointF(mid, y1), QPointF(x1, y1))
        self.p.setBrush(Qt.BrushStyle.NoBrush)
        if thick:
            self.pen("line", self.w * 3.2)
            self.p.drawPath(path)
            self.pen("bg", self.w * 1.2)
        else:
            self.pen()
        self.p.drawPath(path)

    def text(self, x, y, words, px, colour="line", bold=False):
        font = QFont("DejaVu Sans")
        font.setPixelSize(px)
        font.setBold(bold)
        self.p.save()
        self.p.setFont(font)
        self.p.translate(x, y)
        if self.mirrored:
            self.p.scale(-1, 1)
        self.pen(colour)
        self.p.drawText(QRectF(-300, -px, 600, px * 2), Qt.AlignmentFlag.AlignCenter, words)
        self.p.restore()


# Plug tips, by the shape of the socket. Each returns where the tip ends and the plug body starts.
def _tip(c, shape):
    if shape == "usb-a":
        c.box(0, -13, 22, 26, 1)
        c.line(7, -6, 15, -6, "dim")
        c.line(7, 6, 15, 6, "dim")
        return 22
    if shape == "jack":
        c.box(0, -3.5, 18, 7, 3)
        c.line(7, -3.5, 7, 3.5)
        c.line(12, -3.5, 12, 3.5)
        return 18
    if shape == "rj45":
        c.box(0, -14, 16, 28, 1)
        return 16
    if shape == "hdmi":
        c.box(0, -9, 14, 18, 3)
        return 14
    c.box(0, -7, 14, 14, 6)
    return 14


def _generic(c, x, watts):
    c.cable(x + 44, 0, 330, 70)
    c.box(x, -14, 46, 28, 5)


def _charger(c, x, watts):
    c.cable(x + 124, 0, 330, 170)
    c.box(x, -29, 128, 58, 11)
    c.box(x + 10, -20, 108, 40, 5, "accent")
    words = f"{watts:.1f}W" if isinstance(watts, (int, float)) and not isinstance(watts, bool) else "--.-W"
    c.text(x + 64, 0, words, 25, "accent", True)


def _flipper(c, x, watts):
    c.box(x, -11, 26, 22, 4)
    c.cable(x + 26, 0, 74, 0)
    c.box(72, -43, 160, 86, 15)
    c.box(86, -28, 72, 50, 4)
    c.ring(193, -5, 22)
    c.ring(193, -5, 7)
    for dx, dy in ((0, -15), (0, 15), (-15, 0), (15, 0)):
        c.line(193 + dx * 0.75, -5 + dy * 0.75, 193 + dx, -5 + dy, "dim")
    c.ring(217, 26, 6)


def _phone(c, x, corner, inner):
    c.box(x, -10, 24, 20, 4)
    c.cable(x + 24, 0, 64, 0)
    c.box(62, -43, 172, 86, corner)
    c.box(70, -35, 156, 70, inner, "dim")


def _iphone(c, x, watts):
    _phone(c, x, 20, 13)
    c.box(206, -15, 9, 30, 4.5)


def _android(c, x, watts):
    _phone(c, x, 8, 3)
    c.ring(213, 0, 5)


def _microphone(c, x, watts):
    c.box(x, -13, 40, 26, 5)
    c.line(x + 40, -5, x + 52, -5)
    c.line(x + 40, 5, x + 52, 5)
    c.box(x + 52, -21, 62, 42, 21)
    for dx in (72, 83, 94):
        c.line(x + dx, -12, x + dx, 12, "dim")


def _storage(c, x, watts):
    c.box(x, -18, 92, 36, 7)
    c.line(x + 16, -18, x + 16, 18)
    c.ring(x + 76, 0, 6)


def _camera(c, x, watts):
    c.box(x, -10, 24, 20, 4)
    c.cable(x + 24, 0, 98, 0)
    c.box(96, -38, 108, 76, 22)
    c.ring(150, 0, 25)
    c.ring(150, 0, 11)
    c.ring(189, -22, 3)


def _headphones(c, x, watts):
    c.box(x, -7, 30, 14, 4)
    c.cable(x + 30, 0, 110, 30)
    c.pen()
    c.p.setBrush(Qt.BrushStyle.NoBrush)
    c.p.drawArc(QRectF(104, -52, 96, 96), 0, 180 * 16)
    c.box(94, -8, 22, 46, 9)
    c.box(188, -8, 22, 46, 9)


def _hdmi(c, x, watts):
    c.cable(x + 60, 0, 330, 40, thick=True)
    c.box(x, -18, 64, 36, 5)
    c.line(x + 50, -18, x + 50, 18, "dim")


def _ethernet(c, x, watts):
    c.cable(x + 54, 0, 330, 60, thick=True)
    c.box(x + 6, -21, 22, 8, 2)
    c.box(x, -15, 58, 30, 4)


PLUGS = {"charger": _charger, "flipper": _flipper, "iphone": _iphone, "android": _android,
         "microphone": _microphone, "storage": _storage, "camera": _camera, "headphones": _headphones,
         "hdmi": _hdmi, "ethernet": _ethernet}
_OPENINGS = {"jack": 16, "hdmi": 24, "usb-c": 20, "usb-a": 38, "rj45": 42}


def _antenna(c, role):
    """Drawn standing on the top edge: the socket is at the origin and up is negative y."""
    c.box(-11, -12, 22, 12, 2)
    if not role:
        return
    if role == "gps":
        c.box(-5, -34, 10, 22, 2)
        c.box(-25, -84, 50, 50, 6)
        c.box(-13, -72, 26, 26, 2, "dim")
    elif role == "sdr":
        c.box(-6, -66, 12, 54, 2)
        c.box(-4, -116, 8, 50, 1)
        c.box(-2, -156, 4, 40, 1)
        c.ring(0, -160, 5)
    elif role == "lora":
        c.box(-8, -40, 16, 28, 3)
        c.box(-6, -164, 12, 124, 6)
    elif role == "bt":
        c.box(-8, -72, 16, 60, 8)
    else:
        c.box(-9, -34, 18, 22, 3)
        c.line(-9, -30, 9, -30, "dim")
        c.box(-10, -132, 20, 98, 10)


class Wireframe:
    """The drawing at one scale. `frame(screen, states)` gives the finished picture for one screen image."""

    def __init__(self, antennas=None, theme="dark", scale=1.0):
        _app()
        self.theme = THEMES[theme] if isinstance(theme, str) else theme
        self.scale = float(scale)
        self.antennas = antenna_list(antennas)
        self.width, self.height = round(CANVAS_W * self.scale), round(CANVAS_H * self.scale)
        self.stroke = max(3.0, 1.7 / self.scale)
        self.base = self._base()

    def screen_rect(self):
        """(x, y, width, height) of the screen opening in the finished picture."""
        s = self.scale
        return round(SX * s), round(SY * s), round(SCREEN_W * s), round(SCREEN_H * s)

    def _painter(self, image):
        p = QPainter(image)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.scale(self.scale, self.scale)
        return p

    def _base(self):
        image = QImage(self.width, self.height, QImage.Format.Format_RGB32)
        image.fill(QColor(self.theme["bg"]))
        p = self._painter(image)
        c = _Ink(p, self.theme, self.stroke)
        for role, centre in self.antennas:
            p.save()
            p.translate(SX + centre, BODY_T)
            _antenna(c, role)
            p.restore()
        c.box(BODY_L, BODY_T, BODY_R - BODY_L, BODY_B - BODY_T, 34)
        c.box(SX - 4, SY - 4, SCREEN_W + 8, SCREEN_H + 8, 3, "dim")
        p.fillRect(QRectF(SX, SY, SCREEN_W, SCREEN_H), QColor("#000000"))
        thin = max(2.0, 1.2 / self.scale)
        for role, centre in self.antennas:
            x = SX + centre
            c.line(x, SY - 8, x, BODY_T + 4, "accent", True, thin)
            if ANTENNA_LABELS.get(role):
                c.text(x + 44, SY - BEZEL_TOP / 2 - 4, ANTENNA_LABELS[role], 18, "dim")
        for name, (edge, _along, shape, label, _source) in SOCKETS.items():
            x, y = socket_point(name)
            if edge == "bottom":
                c.box(x - 62, y - 16, 124, 32, 5, "dim", dash=True)
                c.text(x, y, label, 15, "dim")
                continue
            inward = -1 if edge == "right" else 1
            tall = _OPENINGS[shape]
            c.line(x + inward * 24, y, (SX + SCREEN_W + 8) if edge == "right" else SX - 8, y, "accent", True, thin)
            c.box(x - (22 if edge == "right" else 0), y - tall / 2, 22, tall,
                  2 if shape in ("usb-a", "rj45") else min(8, tall / 2))
            c.text(x + inward * 58, y - tall / 2 - 13, label, 17, "dim")
        self._keys(c)
        p.end()
        return image

    def _keys(self, c):
        left, right, top = BODY_L + 42, BODY_R - 42, SY + SCREEN_H + CHIN
        c.line(BODY_L + 20, top - 2, BODY_R - 20, top - 2, "dim")
        mid, row = (left + right) / 2, top + 62
        c.box(left + 62, row - 17, 108, 34, 8, "dim")           # d-pad
        c.box(left + 99, row - 54, 34, 108, 8, "dim")
        c.box(left + 101, row - 15, 30, 30, 0, "bg")
        c.box(mid - 38, row - 38, 76, 76, 16, "dim")            # trackball
        c.ring(mid, row, 25)
        for dx, dy in ((0, -36), (0, 36), (-36, 0), (36, 0)):   # four buttons
            c.ring(right - 116 + dx, row + dy, 18, "dim")
        for side in (-1, 1):
            for i in range(3):
                c.box(mid + side * (150 + i * 96) - 40, row - 14, 80, 28, 8, "dim")
        gap, high, count = 8, 38, 14
        wide = (right - left - gap * (count - 1)) / count
        for r in range(5):
            y = top + 128 + r * (high + gap)
            if r == 4:
                for i in list(range(4)) + list(range(10, 14)):
                    c.box(left + i * (wide + gap), y, wide, high, 7, "dim")
                c.box(left + 4 * (wide + gap), y, wide * 6 + gap * 5, high, 7, "dim")
                continue
            for i in range(count):
                c.box(left + i * (wide + gap), y, wide, high, 7, "dim")

    def _plug(self, p, socket, device, watts, shown):
        edge, _along, shape = SOCKETS[socket][:3]
        x, y = socket_point(socket)
        p.save()
        p.setOpacity(max(0.0, min(1.0, shown)))
        c = _Ink(p, self.theme, self.stroke, mirrored=edge == "left")
        if edge == "bottom":
            c.box(x - 62, y - 16 + (1 - shown) * 20, 124, 32, 5, "accent")
            c.text(x, y + (1 - shown) * 20, str(device)[:12], 15, "accent")
        else:
            p.translate(x, y)
            if edge == "left":
                p.scale(-1, 1)
            p.translate((1 - shown) * SLIDE_PX, 0)
            draw = PLUGS.get(device, _generic)
            draw(c, _tip(c, shape), watts)
        p.restore()

    def frame(self, screen, states=None):
        """One finished picture. `screen` is a QImage; at scale 1 and 1280x720 its pixels are kept exactly."""
        image = self.base.copy()
        p = self._painter(image)
        for socket, (device, watts, shown) in (states or {}).items():
            if socket in SOCKETS:
                self._plug(p, socket, device, watts, shown)
        p.resetTransform()
        p.setOpacity(1.0)
        x, y, w, h = self.screen_rect()
        if screen.hasAlphaChannel():
            screen = screen.convertToFormat(QImage.Format.Format_RGB32)
        if (screen.width(), screen.height()) != (w, h):
            screen = screen.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.drawImage(x + (w - screen.width()) // 2, y + (h - screen.height()) // 2, screen)
        p.end()
        return image


class Source:
    """Screen pictures from a PNG, a folder of PNG frames or a GIF. `get(i)` holds the last frame past the end."""

    def __init__(self, path):
        self.path, self.frame_ms, self.timeline = path, None, None
        self._frames = None
        if os.path.isdir(path):
            self.names = sorted(os.path.join(path, n) for n in os.listdir(path) if n.lower().endswith(".png"))
            if not self.names:
                raise SystemExit(f"No PNG frames in {path}.")
            if os.path.isfile(os.path.join(path, "timeline.json")):
                self.timeline = os.path.join(path, "timeline.json")
            self.count = len(self.names)
        elif path.lower().endswith(".gif"):
            _app()
            reader, self._frames, delays = QImageReader(path), [], []
            while reader.canRead():
                image = reader.read()
                if image.isNull():
                    break
                self._frames.append(image.convertToFormat(QImage.Format.Format_RGB32))
                delays.append(reader.nextImageDelay())
            if not self._frames:
                raise SystemExit(f"Could not read {path}.")
            self.count = len(self._frames)
            self.frame_ms = max(20, round(sum(delays) / len(delays))) if any(delays) else None
        elif path.lower().endswith((".webm", ".mp4", ".mkv", ".mov")):
            raise SystemExit("A video has to be unpacked first: use open_source(), which needs ffmpeg.")
        else:
            self.names, self.count = [path], 1

    def get(self, index):
        index = max(0, min(self.count - 1, index))
        if self._frames is not None:
            return self._frames[index]
        image = QImage(self.names[index])
        if image.isNull():
            raise SystemExit(f"Could not read {self.names[index]}.")
        return image


def open_source(path):
    """(Source, folder to delete afterwards or None). A video is unpacked to PNG frames with ffmpeg."""
    if os.path.isfile(path) and path.lower().endswith((".webm", ".mp4", ".mkv", ".mov")):
        if not shutil.which("ffmpeg"):
            raise SystemExit("Reading a video needs ffmpeg, which is not installed. Give a GIF or PNG frames.")
        folder = tempfile.mkdtemp(prefix="wireframe-")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, "-vf", "fps=10",
                        os.path.join(folder, "frame-%05d.png")], check=True)
        source = Source(folder)
        source.frame_ms = 100
        return source, folder
    return Source(path), None


def wireframe(screen_source, antennas=None, plugged=None, timeline=None, *, theme="dark", scale=1.0,
              frames=None, step=1):
    """
    Yield one finished QImage per frame of `screen_source` (a path, or a Source).

    `plugged` is {socket: device} or {socket: {"device": kind, "watts": n}} from the start; `timeline` is a
    list of events that change it. `frames` sets how many to make from a single picture.
    """
    source = screen_source if isinstance(screen_source, Source) else Source(screen_source)
    drawing = Wireframe(antennas, theme, scale)
    for index in range(0, frames or source.count, step):
        yield drawing.frame(source.get(index), plug_states(plugged, timeline, index))


# ------------------------------------------------------------------------------------------------- GIF
_job = {}


def _rgb(image):
    from PIL import Image
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    return Image.frombuffer("RGB", (image.width(), image.height()), bytes(bits), "raw", "RGB",
                            image.bytesPerLine(), 1)


def _start(path, antennas, theme, scale, plugged, timeline, palette):
    from PIL import Image
    _job.update(source=Source(path), drawing=Wireframe(antennas, theme, scale), plugged=plugged,
                timeline=timeline)
    if palette:
        _job["palette"] = Image.new("P", (1, 1))
        _job["palette"].putpalette(palette)


def _picture(index):
    return _rgb(_job["drawing"].frame(_job["source"].get(index),
                                      plug_states(_job["plugged"], _job["timeline"], index)))


def _sample(index):
    picture = _picture(index)
    return picture.size, picture.tobytes()


def _indexed(index):
    from PIL import Image
    return _picture(index).quantize(palette=_job["palette"], dither=Image.Dither.NONE).tobytes()


def write_gif(source_path, out, indices, frame_ms, antennas=None, plugged=None, timeline=None, theme="dark",
              scale=0.625, jobs=None):
    """Compose the frames on several cores and write one GIF with a shared palette. Returns its size."""
    try:
        from PIL import Image
    except ImportError:
        raise SystemExit("Writing a GIF needs Pillow (python3-pil). A PNG needs only PyQt6.") from None
    indices = list(indices)
    setup = (source_path, antennas, theme, scale, plugged, timeline)
    jobs = max(1, min(jobs or os.cpu_count() or 1, len(indices)))
    spawn = multiprocessing.get_context("spawn")
    picks = sorted({indices[round(i * (len(indices) - 1) / 11)] for i in range(12)})
    with spawn.Pool(min(jobs, len(picks)), _start, setup + (None,)) as pool:
        samples = pool.map(_sample, picks)
    size = samples[0][0]
    sheet = Image.new("RGB", (size[0], size[1] * len(samples)))
    for i, (_size, data) in enumerate(samples):
        sheet.paste(Image.frombytes("RGB", size, data), (0, i * size[1]))
    palette = sheet.quantize(colors=255, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).getpalette()
    palette = (palette + [0] * 768)[:768]
    with spawn.Pool(jobs, _start, setup + (palette,)) as pool:
        raw = pool.map(_indexed, indices, chunksize=max(1, len(indices) // (jobs * 4)))
    pictures = []
    for data in raw:
        picture = Image.frombytes("P", size, data)
        picture.putpalette(palette)
        pictures.append(picture)
    pictures[0].save(out, save_all=True, append_images=pictures[1:], duration=frame_ms, loop=0, disposal=1,
                     optimize=False)
    return os.path.getsize(out)


def render(screen, out, antennas=None, plugged=None, timeline=None, *, theme="dark", scale=None, step=1,
           frame_ms=None, frames=None, max_mb=8.0, jobs=None):
    """Write OUT (.png or .gif) and return (path, frames written, bytes, scale used)."""
    source, temp = open_source(screen)
    try:
        if timeline is None and source.timeline:
            timeline, found = read_timeline(source.timeline)
            frame_ms = frame_ms or found
        if out.lower().endswith(".png"):
            scale = scale or 1.0
            index = frames - 1 if frames else 0
            image = Wireframe(antennas, theme, scale).frame(source.get(index),
                                                            plug_states(plugged, timeline, index))
            if not image.save(out, "PNG"):
                raise SystemExit(f"Could not write {out}.")
            return out, 1, os.path.getsize(out), scale
        if not out.lower().endswith(".gif"):
            raise SystemExit("The output must end in .png or .gif.")
        total = frames or source.count
        if total == 1 and timeline:
            total = max(int(e.get("frame", 0)) for e in timeline) + 3 * SLIDE_FRAMES
        frame_ms = frame_ms or source.frame_ms or 100
        scale = scale or 0.625
        path = source.path
        for _attempt in range(8):
            indices = range(0, total, step)
            size = write_gif(path, out, indices, frame_ms * step, antennas, plugged, timeline, theme, scale, jobs)
            if not max_mb or size <= max_mb * 1024 * 1024:
                break
            scale = round(scale * max(0.7, min(0.94, (max_mb * 1024 * 1024 / size) ** 0.5)), 3)
        return out, len(indices), size, scale
    finally:
        if temp:
            shutil.rmtree(temp, ignore_errors=True)


def _plug_arg(text):
    socket, _, rest = text.partition("=")
    device, _, watts = rest.partition(":")
    if not socket or not device:
        raise argparse.ArgumentTypeError("use SOCKET=DEVICE or SOCKET=charger:18.4")
    return socket_name(socket), {"device": device, "watts": float(watts) if watts else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Set real screen output into a line drawing of the uConsole.")
    parser.add_argument("screen", help="a PNG, a folder of PNG frames, a GIF, or a video if ffmpeg is installed")
    parser.add_argument("out", help="OUT.png for one picture, OUT.gif for a clip")
    parser.add_argument("--antennas", help="for example wifi,gps,lora,sdr or wifi@160,sdr@1120; 'none' for none")
    parser.add_argument("--plug", action="append", type=_plug_arg, default=[], metavar="SOCKET=DEVICE[:WATTS]",
                        help="sockets: " + ", ".join(SOCKETS) + "; devices: " + ", ".join(DEVICES))
    parser.add_argument("--timeline", help="JSON list of {frame, socket, device, watts} events")
    parser.add_argument("--demo", action="store_true", help="plug in every kind of device in turn")
    parser.add_argument("--theme", choices=sorted(THEMES), default="dark")
    parser.add_argument("--scale", type=float, help="1 keeps the screen pixel for pixel (default for a PNG)")
    parser.add_argument("--step", type=int, default=1, help="use every Nth frame")
    parser.add_argument("--frame-ms", type=int, help="time per source frame")
    parser.add_argument("--frames", type=int, help="how many frames to make from one picture")
    parser.add_argument("--max-mb", type=float, default=8.0, help="shrink a GIF until it is under this; 0 for off")
    parser.add_argument("--jobs", type=int)
    args = parser.parse_args(argv)
    antennas = None
    if args.antennas:
        antennas = [] if args.antennas == "none" else [a for a in args.antennas.split(",") if a.strip()]
    timeline, frame_ms = (list(DEMO), None) if args.demo else (None, None)
    if args.timeline:
        timeline, frame_ms = read_timeline(args.timeline)
    out, count, size, scale = render(args.screen, args.out, antennas, dict(args.plug), timeline, theme=args.theme,
                                     scale=args.scale, step=max(1, args.step), frame_ms=args.frame_ms or frame_ms,
                                     frames=args.frames, max_mb=args.max_mb, jobs=args.jobs)
    print(f"{out}: {count} frame{'s' if count != 1 else ''}, {size / 1048576:.2f} MB, scale {scale}")


if __name__ == "__main__":
    main()
