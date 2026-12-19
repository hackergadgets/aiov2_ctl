"""Port-aligned, click-through edge lighting for the Ops window."""

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QWidget

from . import port_activity, style

# Approximate centres projected onto the visible LCD, in 480ths of its height.
# ClockworkPi side view (GIGAZINE 2022/10/26, image 04) and HackerGadgets
# AIO v2 assembled side/front views. See docs/wiki/Spectral-Skin.md for sources.
STOCK_PORT_MAP = [
    {"id": "audio", "edge": "right", "offset": 100, "length": 32, "role": "data-in", "colour": "#c995ef"},
    {"id": "hdmi", "edge": "right", "offset": 174, "length": 46, "role": "data-out", "colour": "#ffbc4c"},
    {"id": "charge", "edge": "right", "offset": 265, "length": 54, "role": "power-in", "colour": "#62e06b"},
    {"id": "usb-a", "edge": "right", "offset": 369, "length": 86, "role": "data-out", "colour": "#e95420"},
]
UCONSOLE_PORT_MAP = STOCK_PORT_MAP + [
    {"id": "usb-c", "edge": "left", "offset": 282, "length": 54, "role": "data-in", "colour": "#3fe0d0"},
    {"id": "ethernet", "edge": "left", "offset": 404, "length": 74, "role": "data-in", "colour": "#6ab5ff"},
]

_ROLE_TOKENS = {"power-in": "toast_good", "data-out": "accent2", "data-in": "toast_info"}
# One solid edge pixel, followed by progressively fainter inset pixels.
_ALPHA = (255, 192, 144, 104, 72, 45, 24, 10)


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
        self.previous = {}
        self.expansion = True
        self._use_theme = bool(use_theme)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.parentWidget():
            if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                self.setGeometry(obj.rect())
                self.raise_()
            elif event.type() == QEvent.Type.StyleChange:
                self.update()
        return super().eventFilter(obj, event)

    def refresh_ports(self, settings, power):
        expansion = settings.get("edge_glow_v2", True)
        routes = settings.get("edge_glow_usb")
        current = port_activity.sample(routes if isinstance(routes, dict) else {}, expansion)
        states = port_activity.activity(self.previous, current)
        self.previous = current
        if isinstance(power, dict) and power.get("source") == "AC":
            states["charge"] = {"in"}
        if states != self.activity or expansion != self.expansion:
            self.activity = states
            self.expansion = expansion
            self.update(0, 0, len(_ALPHA), self.height())
            self.update(self.width() - len(_ALPHA), 0, len(_ALPHA), self.height())

    def paintEvent(self, event):
        painter = QPainter(self)
        tokens = style.TOKENS[style.theme()]
        for port in getattr(self, "_ports", ()):
            name = port.get("id")
            if not self.expansion and port["edge"] == "left":
                continue
            colour = port["colour"]
            if getattr(self, "_use_theme", True):
                colour = tokens[_ROLE_TOKENS.get(port["role"], "accent")]
            ink = QColor(colour)
            edge = port["edge"]
            vertical = edge in ("left", "right")
            span = self.height() if vertical else self.width()
            depth = self.width() if vertical else self.height()
            scale = span / 480 if self._scaled else 1
            start = max(0, round(port["offset"] * scale))
            end = min(span, round((port["offset"] + port["length"]) * scale))
            linked = self.activity is None or name in self.activity
            directions = (self.activity or {}).get(name, ())
            if end <= start:
                continue
            # Taper both ends towards the interior with integer, 45 degree cuts.
            for inset, alpha in enumerate(_ALPHA[:depth]):
                cut = min(inset, (end - start - 1) // 2)
                length = end - start - 2 * cut
                across = depth - 1 - inset if edge in ("right", "bottom") else inset
                ink.setAlpha(alpha if linked else alpha // 4)
                if vertical:
                    painter.fillRect(across, start + cut, 1, length, ink)
                else:
                    painter.fillRect(start + cut, across, length, 1, ink)
            # The top half marks input, the lower half output. Both can be active.
            if directions:
                mid = (start + end) // 2
                if directions == {"request"}:
                    # A short centre dash is deliberately distinct from both directional stripes.
                    x = 3 if edge == "left" else depth - 7
                    painter.fillRect(x, max(start, mid - 3), 4, min(6, end - start), QColor(colour))
                for direction, y, height in (("in", start, mid - start), ("out", mid, end - mid)):
                    if direction in directions:
                        x = 3 if edge == "left" else depth - 7
                        painter.fillRect(x, y, 4, height, QColor(tokens[_ROLE_TOKENS["data-" + direction]]))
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
