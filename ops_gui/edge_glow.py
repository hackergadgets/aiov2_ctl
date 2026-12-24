"""Port-aligned, click-through edge lighting for the Ops window."""

import math

from PyQt6.QtCore import QEvent, QRect, Qt, QTimer
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPixmap
from PyQt6.QtWidgets import QWidget

from . import bt_indicator, port_activity, port_tab, style, top_activity, top_ports, usb_kind

# Approximate centres projected onto the visible LCD, in 480ths of its height.
# ClockworkPi side view (GIGAZINE 2022/10/26, image 04) and HackerGadgets
# AIO v2 assembled side/front views. See docs/wiki/Spectral-Skin.md for sources.
STOCK_PORT_MAP = [
    {"id": "audio", "edge": "right", "offset": 100, "length": 32, "role": "data-out", "colour": "#c995ef"},
    {"id": "hdmi", "edge": "right", "offset": 174, "length": 46, "role": "data-out", "colour": "#ffbc4c"},
    {"id": "charge", "edge": "right", "offset": 255, "length": 64, "role": "power-in", "colour": "#62e06b"},
    {"id": "usb-a", "edge": "right", "offset": 369, "length": 86, "role": "data-out", "colour": "#e95420"},
]
UCONSOLE_PORT_MAP = STOCK_PORT_MAP + [
    {"id": "usb-c", "edge": "left", "offset": 282, "length": 54, "role": "data-in", "colour": "#3fe0d0"},
    {"id": "ethernet", "edge": "left", "offset": 377, "length": 74, "role": "data-in", "colour": "#6ab5ff"},
    # Internal connectors projected onto the lower edge in 1280ths of screen width.
    {"id": "internal-usb-c", "edge": "bottom", "offset": 122, "length": 64, "role": "data-in", "colour": "#3fe0d0"},
    {"id": "m2", "edge": "bottom", "offset": 1094, "length": 64, "role": "data-out", "colour": "#ffbc4c"},
]

_ROLE_TOKENS = {"power-in": "toast_good", "data-out": "accent2", "data-in": "toast_info"}
_DEPTH = 36
_ICON_UNIT = 2                          # screen pixels per icon pixel
_PLATE = usb_kind.SIZE * _ICON_UNIT + 4
_INSET = 9                              # clear of the edge line and the direction stripes


def left_mount(value):
    """The optional side antenna, measured from the top in 480ths of screen height."""
    if (isinstance(value, list) and len(value) == 2
            and isinstance(value[0], str) and value[0] in top_ports.LABELS
            and type(value[1]) is int and 80 <= value[1] <= 136):
        return value[0], value[1]
    return "", 100


def left_ports(value):
    role, centre = left_mount(value)
    if not role:
        return ()
    return ({"id": role, "edge": "left", "offset": centre - 26, "length": 52,
             "role": "data-out" if role in ("wifi", "lora") else "data-in", "colour": top_ports.COLOURS[role]},)


def _orient(painter, edge):
    if edge in ("left", "right"):
        painter.translate(_DEPTH if edge == "right" else 0, 0)
        painter.rotate(90)
        if edge == "left":
            painter.scale(1, -1)
    elif edge == "bottom":
        painter.translate(0, _DEPTH)
        painter.scale(1, -1)


def _halo(edge, length, colour):
    """Paint a soft falloff once in local coordinates (x along the edge, y inwards)."""
    vertical = edge in ("left", "right")
    tile = QPixmap(_DEPTH, length) if vertical else QPixmap(length, _DEPTH)
    tile.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tile)
    _orient(painter, edge)
    glow = QLinearGradient(0, 0, 0, _DEPTH)
    ink = QColor(colour)
    for position, alpha in ((0, 255), (.09, 211), (.24, 145), (.48, 69), (.75, 16), (1, 0)):
        ink.setAlpha(alpha)
        glow.setColorAt(position, ink)
    painter.fillRect(0, 1, length, _DEPTH - 1, glow)
    fade = QLinearGradient(0, 0, length, 0)
    taper = min(.45, 14 / length)
    for position, alpha in ((0, 0), (taper, 255), (1 - taper, 255), (1, 0)):
        fade.setColorAt(position, QColor(0, 0, 0, alpha))
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    painter.fillRect(0, 0, length, _DEPTH, fade)
    painter.end()
    return tile


class EdgeGlow(QWidget):
    """A transparent child covering its parent, with no layout or input cost."""

    def __init__(self, parent, ports=None, *, use_theme=True):
        super().__init__(parent)
        self._ports = tuple(dict(port) for port in (UCONSOLE_PORT_MAP if ports is None else ports))
        for port in getattr(self, "_ports", ()):
            if port["edge"] not in ("left", "right", "top", "bottom"):
                raise ValueError(f"Unknown port edge: {port['edge']}")
            if not isinstance(port["offset"], int) or not isinstance(port["length"], int):
                raise ValueError("Port offset and length must be integer pixels")
            if port["length"] <= 0:
                raise ValueError("Port length must be positive")
            if not QColor(port["colour"]).isValid():
                raise ValueError(f"Invalid port colour: {port['colour']}")
        self._scaled = ports is None
        self.activity = None
        self.kinds = {}
        self.previous = {}
        self.strength = {}                                  # how busy each port is, 0 to 1
        self.signal = 0.0                                   # how loud a station the SDR is really hearing
        self._tiles = {}
        self._phase = 0
        self._reduced = False
        self._pulse = QTimer(self)
        self._pulse.setInterval(80)
        self._pulse.timeout.connect(self._tick)
        self.expansion = True
        self._use_theme = bool(use_theme)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(parent.rect())
        self._tab = port_tab.PortTab(self)
        self._bt = bt_indicator.Monitor(self)
        self._bt.changed.connect(self._bt_changed)
        self._cursor = None
        self._settings = getattr(parent, "settings", {})
        parent.setAttribute(Qt.WidgetAttribute.WA_Hover)
        parent.installEventFilter(self)

    def _inspect(self, point):
        self._cursor = point
        if point is not None and self.isVisible():
            for port in self._ports:
                edge = port["edge"]
                if not self.expansion and edge in ("left", "bottom", "top"):
                    continue
                rect = self._geometry(port)
                if not rect.contains(point):
                    continue
                distance = {"left": point.x(), "top": point.y(), "bottom": self.height()-1-point.y(),
                            "right": self.width()-1-point.x()}[edge]
                if distance < 12:
                    tokens = style.TOKENS[style.theme()]
                    colour = tokens[_ROLE_TOKENS.get(port["role"], "accent")] if self._use_theme else port["colour"]
                    self._tab.display(port, rect, colour, self.activity, self._settings, self.kinds)
                    return
        self._tab.hide()

    def eventFilter(self, obj, event):
        if obj is self.parentWidget():
            if event.type() in (QEvent.Type.HoverMove, QEvent.Type.HoverEnter):
                self._inspect(event.position().toPoint())
            elif event.type() in (QEvent.Type.HoverLeave, QEvent.Type.WindowDeactivate):
                self._inspect(None)
            elif event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                self._inspect(None)
                self.setGeometry(obj.rect())
                self.raise_()
            elif event.type() == QEvent.Type.StyleChange:
                self.update()
        return super().eventFilter(obj, event)

    def _bt_changed(self):
        if self.activity is None:
            return
        if self._bt.flags is None:
            self.activity.pop("bt", None)
        else:
            self.activity["bt"] = self._bt.flags
        self._invalidate()
        self._sync_motion()
        self._inspect(self._cursor)

    def refresh_ports(self, settings, power):
        expansion = settings.get("edge_glow_v2", True)
        routes = settings.get("edge_glow_usb")
        current = port_activity.sample(routes if isinstance(routes, dict) else {}, expansion)
        # Include the automatically identified stock socket in hover hints only.
        self._settings = dict(settings, edge_glow_usb=getattr(current, "routes", routes))
        if self._scaled:
            top = top_ports.ports(settings.get("edge_glow_top", top_ports.DEFAULT)) if expansion else ()
            left = left_ports(settings.get("edge_glow_left")) if expansion else ()
            extra = top_ports.unassigned(settings) if expansion else ()
            layout = tuple(UCONSOLE_PORT_MAP) + top + left + extra
            if self._ports != layout:
                self._invalidate()
                self._ports = layout
                self._tiles.clear()
                self._invalidate()
            if top or left:
                win = self.parentWidget()
                rails = (getattr(win, "snap", None) or {}).get("rails", {}) if power is not None else {}
                current.update(top_activity.sample(win, rails or {}))
        self._bt.request(self._scaled and expansion and any(p.get("id") == "bt" for p in self._ports))
        states = port_activity.activity(self.previous, current)
        if self._bt.flags is not None:
            states["bt"] = self._bt.flags
        self.strength = port_activity.strength(self.previous, current)
        self.previous = current
        if not self._pulse.isActive():
            heard = self._heard()
            if bool(heard) != bool(self.signal):
                self._invalidate()
            self.signal = heard
        if isinstance(power, dict) and power.get("source") == "AC":
            states["charge"] = {"in"}
        reduced = bool(settings.get("reduce_motion"))
        kinds = {key: kind for key, kind in getattr(current, "kinds", {}).items()
                 if key in port_activity.USB and key in states and kind in usb_kind.ICONS}
        if kinds != self.kinds:
            self._invalidate()
            self.kinds = kinds
            self.setAccessibleDescription(port_tab.spoken(kinds))
            self._invalidate()
        if states != self.activity or expansion != self.expansion or reduced != self._reduced:
            self.activity = states
            self.expansion = expansion
            self._reduced = reduced
            self._invalidate()
        self._sync_motion()
        self._inspect(self._cursor)

    def _geometry(self, port):
        edge = port["edge"]
        vertical = edge in ("left", "right")
        span = self.height() if vertical else self.width()
        scale = span / (480 if vertical else 1280) if self._scaled else 1
        start = max(0, round(port["offset"] * scale))
        end = min(span, round((port["offset"] + port["length"]) * scale))
        if vertical:
            return QRect(0 if edge == "left" else self.width() - _DEPTH, start, _DEPTH, end - start)
        return QRect(start, 0 if edge == "top" else self.height() - _DEPTH, end - start, _DEPTH)

    def marks(self):
        """[(edge, rectangle)] of every mark that is drawn, for what must keep clear of them."""
        if self.isHidden():
            return []
        return [(port["edge"], self._geometry(port)) for port in self._ports
                if self.expansion or port["edge"] not in ("left", "bottom")]

    def _plate(self, port, rect):
        """Where the device icon sits: upright, centred on the socket, just inside its stripes."""
        edge = port["edge"]
        if min(rect.width(), rect.height()) < _PLATE + _INSET or max(rect.width(), rect.height()) < _PLATE:
            return QRect()
        x, y = rect.center().x() - _PLATE // 2, rect.center().y() - _PLATE // 2
        if edge == "left":
            x = rect.left() + _INSET
        elif edge == "right":
            x = rect.right() + 1 - _INSET - _PLATE
        elif edge == "top":
            y = rect.top() + _INSET
        else:
            y = rect.bottom() + 1 - _INSET - _PLATE
        return QRect(x, y, _PLATE, _PLATE)

    def _icon(self, painter, port, rect, colour, tokens):
        """A small plate in the theme's panel and text colours, so the shape reads over any page."""
        kind = self.kinds.get(port.get("id"))
        plate = self._plate(port, rect)
        if kind not in usb_kind.ICONS or plate.isEmpty():
            return
        painter.fillRect(plate, QColor(colour))
        painter.fillRect(plate.adjusted(1, 1, -1, -1), QColor(tokens["panel"]))
        ink = QColor(tokens["text"])
        for row, line in enumerate(usb_kind.ICONS[kind]):
            for column, mark in enumerate(line):
                if mark == "#":
                    painter.fillRect(plate.x() + 2 + column * _ICON_UNIT, plate.y() + 2 + row * _ICON_UNIT,
                                     _ICON_UNIT, _ICON_UNIT, ink)

    def _traffic(self, name):
        # AC is a steady power source. USB requests alone may be polling.
        flags = (self.activity or {}).get(name, ())
        return name != "charge" and ("in" in flags or "out" in flags)

    def _heard(self):
        """The level of a real station or voice on the SDR now, or 0 for silence and hiss."""
        engine = getattr((getattr(self.parentWidget(), "pages", None) or {}).get("SDR"), "sdr", None)
        try:
            return float(engine.heard_level())
        except (AttributeError, TypeError, ValueError):
            return 0.0

    def _shine(self, name):
        """How strongly the data colour lies over a port's glow. A confirmed signal follows the sound itself."""
        if name == "sdr" and self.signal:
            return .5 if self._reduced else .3 + .7 * self.signal
        if not self._traffic(name):
            return 0.0
        return self.strength.get(name, 0) * .6 * (.5 + .5 * math.cos(self._phase * math.pi / 10))

    def _invalidate(self, active_only=False):
        for port in self._ports:
            if not active_only or self._traffic(port.get("id")):
                self.update(self._geometry(port))

    def _sync_motion(self):
        parent = self.parentWidget()
        animate = (not self._reduced and self.isVisible()
                   and not getattr(parent, "presentation_suspended", False)
                   and getattr(parent, "tour_overlay", None) is None        # it lies dimmed behind a guide or results card
                   and not getattr(parent, "settings", {}).get("reduce_motion")
                   and any(self._traffic(p.get("id")) for p in self._ports
                           if self.expansion or p["edge"] not in ("left", "bottom")))
        if animate and not self._pulse.isActive():
            self._pulse.start()
        elif not animate:
            self._pulse.stop()
            self._phase = 0

    def _tick(self):
        self._sync_motion()
        if self._pulse.isActive():
            self._phase = (self._phase + 1) % 20
            heard = self._heard()                           # up at once, down gently
            self.signal = heard if heard > self.signal else max(heard, self.signal - .12)
        self._invalidate(active_only=True)

    def hideEvent(self, event):
        self._pulse.stop()
        self._inspect(None)
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_motion()

    def paintEvent(self, event):
        painter = QPainter(self)
        tokens = style.TOKENS[style.theme()]
        for i, port in enumerate(self._ports):
            name = port.get("id")
            edge = port["edge"]
            if not self.expansion and edge in ("left", "bottom"):
                continue
            rect = self._geometry(port)
            if rect.isEmpty() or not event.region().intersects(rect):
                continue
            colour = tokens[_ROLE_TOKENS.get(port["role"], "accent")] if self._use_theme else port["colour"]
            vertical = edge in ("left", "right")
            length = rect.height() if vertical else rect.width()
            linked = self.activity is None or name in self.activity
            directions = (self.activity or {}).get(name, ())
            # The UART adapter reports its own power state independently of the rails.
            powered = self.activity is not None and linked and name in ("charge", "gps", "lora", "sdr", "bt")
            traffic = self._traffic(name)
            if powered or traffic:
                key = (edge, length, colour)
                if i not in self._tiles or self._tiles[i][0] != key:
                    self._tiles[i] = key, _halo(*key)
                opacity = .82 + .18 * math.cos(self._phase * math.pi / 10) if traffic else .82
                painter.setOpacity(opacity)
                painter.drawPixmap(rect.topLeft(), self._tiles[i][1])
                shine = self._shine(name)
                if shine:
                    inbound = "in" in directions or name == "sdr"
                    bright = tokens[_ROLE_TOKENS["data-in" if inbound else "data-out"]]
                    key = (edge, length, bright)
                    if (i, "data") not in self._tiles or self._tiles[i, "data"][0] != key:
                        self._tiles[i, "data"] = key, _halo(*key)
                    painter.setOpacity(shine)
                    painter.drawPixmap(rect.topLeft(), self._tiles[i, "data"][1])
                painter.setOpacity(1)
            painter.save()
            # Local x runs from top to bottom on the sides, left to right on the caps.
            painter.translate(rect.topLeft())
            _orient(painter, edge)
            ink = QColor(colour)
            ink.setAlpha(255 if linked else 84)
            painter.fillRect(0, 0, length, 1, ink)
            mid = length // 2
            if name == "charge" and powered:
                painter.fillRect(0, 3, length, 4, QColor(colour))
            if directions == {"request"}:
                painter.fillRect(max(0, mid - 3), 3, min(6, length), 4, QColor(colour))
            for direction, x, width in (("in", 0, mid), ("out", mid, length - mid)):
                if name != "charge" and direction in directions:
                    painter.fillRect(x, 3, width, 4, QColor(tokens[_ROLE_TOKENS["data-" + direction]]))
            painter.restore()
            if linked and self.activity is not None:
                self._icon(painter, port, rect, colour, tokens)
        painter.end()


def build(parent, ports=None, *, use_theme=True):
    """Show an overlay over parent and return it.

    Each port mapping supplies edge, offset, length, role and colour. Set
    use_theme=False to use the individual port colours. An empty map draws
    nothing. Call update() to refresh after a token-only theme change.
    """
    overlay = EdgeGlow(parent, ports, use_theme=use_theme)
    overlay.show()
    overlay.raise_()
    return overlay
