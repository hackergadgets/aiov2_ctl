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
# ANTENNAS: (role, centre in 1280ths from the left of the screen), the app's seven-socket top rail
# (ops_gui/top_ports.py SEVEN and CENTRES[7]). Each antenna stands directly above its glow on the screen.
ANTENNAS = [("bt", 32), ("bt", 208), ("wifi", 384), ("wifi", 560), ("wifi", 736), ("lora", 992), ("gps", 1248)]
ANTENNA_CENTRES = {4: (160, 480, 800, 1120), 7: (32, 208, 384, 560, 736, 992, 1248)}
ANTENNA_LABELS = {"": "", "wifi": "Wi-Fi", "gps": "GPS", "lora": "LoRa", "sdr": "SDR", "bt": "BT"}
# SIDE_ANTENNA: the long whip on the left edge, (role, centre in 480ths down the screen), as the app's
# edge_glow_left mount. None leaves it off.
SIDE_ANTENNA = ("sdr", 100)

# The device is traced from a front photograph of the unit, measured in that photograph's pixels: PHOTO
# drawing pixels to each one, with the screen opening's top left corner at (PX, PY) in the photograph.
# The case is about 170 mm wide, so a millimetre is about 4.4 photograph pixels (MM drawing pixels).
PHOTO, PX, PY = 2.0, 735, 965
MM = 8.8
P_BODY = (672, 868, 1430, 1905)          # left, top, right, bottom of the case
P_RAIL = (686, 838, 1420, 882)           # the antenna rail along the top
P_SCREWS = ((712, 905), (1392, 910), (712, 1388), (1392, 1392), (712, 1860), (1392, 1862))

# The drawing, in screen pixels at full size. The screen opening is SCREEN_W x SCREEN_H at (SX, SY).
SCREEN_W, SCREEN_H = 1280, 720
MARGIN = 420                             # room each side for plugs and the whip
SX, SY = MARGIN + round((PX - P_BODY[0]) * PHOTO), 994
CHIN = 80                                # internal sockets are marked half this far under the screen
BODY_L, BODY_T = MARGIN, SY - round((PY - P_BODY[1]) * PHOTO)
BODY_R, BODY_B = SX + round((P_BODY[2] - PX) * PHOTO), SY + round((P_BODY[3] - PY) * PHOTO)
CANVAS_W, CANVAS_H = BODY_R + MARGIN, BODY_B + 30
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
    """The metal end of a plug seen from the side, at the connector's real size against the case."""
    if shape == "usb-a":                         # 4.5 mm thick shell with its two square holes
        c.box(0, -20, 32, 40, 2)
        c.box(11, -13, 9, 9, 0, "dim")
        c.box(11, 4, 9, 9, 0, "dim")
        return 32
    if shape == "jack":                          # 3.5 mm barrel with tip, ring and sleeve bands
        c.box(0, -7, 36, 14, 5)
        c.line(12, -7, 12, 7)
        c.line(22, -7, 22, 7)
        return 36
    if shape == "rj45":                          # clear plug body with contacts and the sprung latch
        c.line(8, -40, 52, -58)
        c.box(0, -48, 40, 96, 3)
        for i in range(8):
            c.line(4, -35 + i * 10, 16, -35 + i * 10, "dim")
        return 40
    if shape == "hdmi":                          # micro-HDMI, 2.8 mm thick, chamfered
        path = QPainterPath(QPointF(0, -9))
        for px, py in ((22, -12), (22, 12), (0, 9)):
            path.lineTo(px, py)
        path.closeSubpath()
        c.pen()
        c.p.setBrush(QColor(c.t["bg"]))
        c.p.drawPath(path)
        return 22
    c.box(0, -11, 22, 22, 10)                    # USB-C, 2.6 mm thick with the centre tongue
    c.line(5, 0, 18, 0, "dim")
    return 22


def _face(c, shape, x, y):
    """A small end-on view of the socket, at half the real size, so the kind is plain. Returns its height."""
    if shape == "usb-a":
        c.box(x - 26, y, 52, 20, 2)
        c.box(x - 21, y + 9, 42, 7, 0, "dim")
        return 20
    if shape == "jack":
        c.ring(x, y + 10, 10)
        c.ring(x, y + 10, 4, "dim")
        return 20
    if shape == "rj45":
        c.box(x - 35, y, 70, 58, 3)
        c.box(x - 14, y + 44, 28, 14, 0, "dim")
        for i in range(8):
            c.line(x - 21 + i * 6, y + 5, x - 21 + i * 6, y + 17, "dim")
        return 58
    if shape == "hdmi":
        path = QPainterPath(QPointF(x - 14, y))
        for px, py in ((x + 14, y), (x + 14, y + 7), (x + 9, y + 13), (x - 9, y + 13), (x - 14, y + 7)):
            path.lineTo(px, py)
        path.closeSubpath()
        c.pen()
        c.p.setBrush(QColor(c.t["bg"]))
        c.p.drawPath(path)
        return 13
    c.box(x - 18, y, 36, 12, 6)
    c.line(x - 11, y + 6, x + 11, y + 6, "dim")
    return 12


def _generic(c, x, watts):
    c.cable(x + 50, 0, 330, 70)
    c.box(x, -22, 52, 44, 7)


def _charger(c, x, watts):
    path = QPainterPath(QPointF(x + 124, 0))
    path.cubicTo(QPointF(250, 0), QPointF(318, 10), QPointF(318, 74))
    c.pen()
    c.p.setBrush(Qt.BrushStyle.NoBrush)
    c.p.drawPath(path)
    c.box(374, 96, 22, 9, 2)
    c.box(374, 140, 22, 9, 2)
    c.box(262, 72, 112, 100, 14)
    c.box(x, -29, 128, 58, 11)
    c.box(x + 10, -20, 108, 40, 5, "accent")
    words = f"{watts:.1f}W" if isinstance(watts, (int, float)) and not isinstance(watts, bool) else "--.-W"
    c.text(x + 64, 0, words, 25, "accent", True)


def _flipper(c, x, watts):
    c.box(x, -24, 38, 48, 7)
    c.cable(x + 38, 0, 90, 0)
    c.box(88, -43, 160, 86, 15)
    c.box(102, -28, 72, 50, 4)
    c.ring(209, -5, 22)
    c.ring(209, -5, 7)
    for dx, dy in ((0, -15), (0, 15), (-15, 0), (15, 0)):
        c.line(209 + dx * 0.75, -5 + dy * 0.75, 209 + dx, -5 + dy, "dim")
    c.ring(233, 26, 6)


def _phone(c, x, corner, inner):
    c.box(x, -16, 32, 32, 7)
    c.cable(x + 32, 0, 66, 0)
    c.box(64, -43, 172, 86, corner)
    c.box(72, -35, 156, 70, inner, "dim")


def _iphone(c, x, watts):
    _phone(c, x, 20, 13)
    c.box(208, -15, 9, 30, 4.5)


def _android(c, x, watts):
    _phone(c, x, 8, 3)
    c.ring(215, 0, 5)


def _microphone(c, x, watts):
    c.box(x, -24, 46, 48, 7)
    c.line(x + 46, -6, x + 58, -6)
    c.line(x + 46, 6, x + 58, 6)
    c.box(x + 58, -24, 70, 48, 24)
    for dx in (80, 93, 106):
        c.line(x + dx, -14, x + dx, 14, "dim")


def _storage(c, x, watts):
    c.box(x, -26, 104, 52, 8)
    c.line(x + 18, -26, x + 18, 26)
    c.ring(x + 86, 0, 7)


def _camera(c, x, watts):
    c.box(x, -24, 38, 48, 7)
    c.cable(x + 38, 0, 100, 0)
    c.box(98, -40, 112, 80, 24)
    c.ring(154, 0, 26)
    c.ring(154, 0, 11)
    c.ring(194, -24, 3)


def _headphones(c, x, watts):
    c.box(x, -13, 38, 26, 7)
    c.cable(x + 38, 0, 126, 34)
    c.pen()
    c.p.setBrush(Qt.BrushStyle.NoBrush)
    c.p.drawArc(QRectF(120, -56, 104, 104), 0, 180 * 16)
    c.box(109, -10, 24, 50, 10)
    c.box(211, -10, 24, 50, 10)


def _hdmi(c, x, watts):
    c.cable(x + 70, 0, 440, 50, thick=True)
    c.box(x, -27, 74, 54, 8)
    c.line(x + 58, -27, x + 58, 27, "dim")


def _ethernet(c, x, watts):
    c.cable(x + 44, 0, 172, 70)
    c.box(170, 44, 110, 52, 7)
    for i in range(4):
        c.box(182 + i * 23, 66, 15, 14, 2, "dim")
    c.ring(266, 55, 3)
    c.box(x, -34, 46, 68, 12)


PLUGS = {"charger": _charger, "flipper": _flipper, "iphone": _iphone, "android": _android,
         "microphone": _microphone, "storage": _storage, "camera": _camera, "headphones": _headphones,
         "hdmi": _hdmi, "ethernet": _ethernet}
_OPENINGS = {"jack": 30, "hdmi": 28, "usb-c": 26, "usb-a": 44, "rj45": 104}


def _antenna(c, role):
    """In photograph pixels, standing on the rail: the socket is at the origin and up is negative y."""
    if role == "gps":                                    # the fat can
        c.box(-9, -40, 18, 40, 1)
        c.box(-72, -102, 144, 64, 8)
        c.box(-75, -348, 150, 250, 16)
        return
    c.box(-8, -68, 16, 68, 1)                            # threaded base with its nut
    c.box(-13, -52, 26, 16, 2)
    c.line(-8, -22, 8, -22, "dim")
    c.line(-8, -12, 8, -12, "dim")
    if not role:
        return
    if role in ("lora", "sdr"):                          # thin and straight
        c.box(-12, -298, 24, 232, 11)
        c.line(-12, -272, 12, -272, "dim")
        return
    path = QPainterPath(QPointF(-12, -66))               # stubby tapered bullet
    path.lineTo(-13, -104)
    path.lineTo(-27, -118)
    path.cubicTo(QPointF(-26, -220), QPointF(-15, -312), QPointF(0, -316))
    path.cubicTo(QPointF(15, -312), QPointF(26, -220), QPointF(27, -118))
    path.lineTo(13, -104)
    path.lineTo(12, -66)
    path.closeSubpath()
    c.pen()
    c.p.setBrush(QColor(c.t["bg"]))
    c.p.drawPath(path)


def _whip(c, y):
    """The side antenna: a knurled right-angle connector on the left edge and a long whip, shown broken."""
    left = P_BODY[0]
    c.box(left - 22, y - 9, 24, 18, 2)
    c.box(left - 112, y - 16, 90, 32, 5)
    for x in range(left - 102, left - 28, 8):
        c.line(x, y - 11, x, y + 11, "dim")
    c.box(left - 144, y - 11, 32, 22, 3)
    c.box(left - 175, y - 14, 31, 28, 7)
    c.box(left - 173, 548, 22, y - 14 - 548, 3)
    c.box(left - 173, 478, 22, 48, 10)
    for dy in (0, 12):
        for i in range(3):
            c.line(left - 180 + i * 12, 546 - dy - (i % 2) * 8, left - 168 + i * 12, 538 - dy + (i % 2) * 8)


def _key(c, x0, x1, y, words=""):
    c.box(x0, y - 20, x1 - x0, 40, 6, "dim")
    if words:
        c.text((x0 + x1) / 2, y, words, 16 if len(words) == 1 else 11, "dim")


def _device(c, antennas, side, thin):
    """The case, rail, antennas, controls and keyboard, all in photograph pixels."""
    p = c.p
    for role, centre in antennas:
        p.save()
        p.translate(PX + centre / PHOTO, P_RAIL[1])
        _antenna(c, role)
        p.restore()
    c.box(P_RAIL[0], P_RAIL[1], P_RAIL[2] - P_RAIL[0], P_RAIL[3] - P_RAIL[1], 5)
    side_y = PY + side[1] * SCREEN_H / 480 / PHOTO if side else 0
    if side:
        _whip(c, side_y)
    c.box(P_BODY[0] - 12, 957, 14, 22, 3)
    c.box(P_BODY[2] - 2, 957, 14, 22, 3)
    c.box(P_BODY[0], P_BODY[1], P_BODY[2] - P_BODY[0], P_BODY[3] - P_BODY[1], 42)
    for x, y in P_SCREWS:
        c.ring(x, y, 15, "dim")
        c.ring(x, y, 6, "dim")
    c.box(772, 889, 128, 32, 16, "dim")
    c.text(1190, 886, "TF", 11, "dim")
    c.text(1300, 886, "ON/OFF", 11, "dim")
    for role, centre in antennas:
        x = PX + centre / PHOTO
        c.line(x, P_RAIL[1] + 4, x, PY - 5, "accent", True, thin)
        words = ANTENNA_LABELS.get(role)
        if words:
            c.text(x + 9 + 4 * len(words), 946, words, 12, "dim")
    if side:
        c.line(P_BODY[0] + 4, side_y, PX - 5, side_y, "accent", True, thin)
        c.text(P_BODY[0] + 32, side_y - 13, ANTENNA_LABELS.get(side[0], ""), 12, "dim")
    # Controls.
    c.box(770, 1370, 100, 100, 24)
    c.line(786, 1386, 854, 1454, "dim")
    c.line(854, 1386, 786, 1454, "dim")
    for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
        tri = QPainterPath(QPointF(820 + dx * 38, 1420 + dy * 38))
        tri.lineTo(820 + dx * 29 + dy * 6, 1420 + dy * 29 + dx * 6)
        tri.lineTo(820 + dx * 29 - dy * 6, 1420 + dy * 29 - dx * 6)
        tri.closeSubpath()
        c.pen("dim")
        p.drawPath(tri)
    for x, y, words in ((925, 1400, "L"), (955, 1448, "R"), (1242, 1402, "Y"), (1300, 1402, "X"),
                        (1271, 1449, "B"), (1329, 1449, "A")):
        c.ring(x, y, 26)
        c.text(x, y, words, 20, "dim")
    c.box(1122, 1391, 62, 62, 12, "dim")
    c.ring(1153, 1422, 15)
    # Keyboard: six rows.
    _key(c, 712, 795, 1525, "Esc")
    _key(c, 810, 882, 1525)
    _key(c, 888, 960, 1525)
    for i in range(6):
        _key(c, 1020 + i * 62.6, 1072 + i * 62.6, 1525)
    _key(c, 730, 776, 1580)
    for i, words in enumerate("1234567890"):
        _key(c, 782 + i * 53.5, 828 + i * 53.5, 1580, words)
    _key(c, 1318, 1390, 1580)
    _key(c, 712, 782, 1628, "Tab")
    for i, words in enumerate("QWERTYUIOP"):
        _key(c, 789 + i * 53.5, 835 + i * 53.5, 1628, words)
    _key(c, 722, 768, 1677)
    for i, words in enumerate("ASDFGHJKL "):
        _key(c, 775 + i * 53.5, 821 + i * 53.5, 1677, words.strip())
    _key(c, 1318, 1390, 1677, "Enter")
    _key(c, 712, 782, 1727, "Shift")
    for i, words in enumerate("ZXCVBNM  "):
        _key(c, 789 + i * 53.5, 835 + i * 53.5, 1727, words.strip())
    _key(c, 1278, 1358, 1727, "Shift")
    for x0, x1, words in ((742, 794, "Fn"), (816, 870, "Ctrl"), (882, 940, "Alt"), (952, 1150, ""),
                          (1156, 1206, "Alt"), (1224, 1278, "Ctrl"), (1288, 1340, "Fn")):
        _key(c, x0, x1, 1778, words)


class Wireframe:
    """The drawing at one scale. `frame(screen, states)` gives the finished picture for one screen image."""

    def __init__(self, antennas=None, theme="dark", scale=1.0, side=SIDE_ANTENNA):
        _app()
        self.side = side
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
        thin = max(2.0, 1.2 / self.scale)
        p.save()
        p.translate(SX, SY)
        p.scale(PHOTO, PHOTO)
        p.translate(-PX, -PY)
        _device(_Ink(p, self.theme, self.stroke / PHOTO), self.antennas, self.side, thin / PHOTO)
        p.restore()
        c = _Ink(p, self.theme, self.stroke)
        c.box(SX - 4, SY - 4, SCREEN_W + 8, SCREEN_H + 8, 3, "dim")
        p.fillRect(QRectF(SX, SY, SCREEN_W, SCREEN_H), QColor("#000000"))
        for name, (edge, _along, shape, label, _source) in SOCKETS.items():
            x, y = socket_point(name)
            if edge == "bottom":
                c.box(x - 66, y - 17, 132, 34, 5, "dim", dash=True)
                c.text(x, y, label, 17, "dim")
                continue
            inward = -1 if edge == "right" else 1
            tall = _OPENINGS[shape]
            c.line(x + inward * 24, y, (SX + SCREEN_W + 8) if edge == "right" else SX - 8, y, "accent", True, thin)
            c.box(x - (22 if edge == "right" else 0), y - tall / 2, 22, tall,
                  2 if shape in ("usb-a", "rj45") else min(10, tall / 2))
            c.text(x + inward * 74, y - tall / 2 - 15, label, 20, "dim")
            _face(c, shape, x + inward * 74, y + 14)
        p.end()
        return image

    def _plug(self, p, socket, device, watts, shown):
        edge, _along, shape = SOCKETS[socket][:3]
        x, y = socket_point(socket)
        p.save()
        p.setOpacity(max(0.0, min(1.0, shown)))
        c = _Ink(p, self.theme, self.stroke, mirrored=edge == "left")
        if edge == "bottom":
            c.box(x - 66, y - 17 + (1 - shown) * 20, 132, 34, 5, "accent")
            c.text(x, y + (1 - shown) * 20, str(device)[:12], 17, "accent")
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
