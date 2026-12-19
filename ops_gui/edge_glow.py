"""Port-aligned, click-through edge lighting for the Ops window."""

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QWidget

from . import style

# Approximate positions for a 1280x480 uConsole with the AIO v2 expansion.
# Right: mainboard USB-A and USB-C charging. Left: expansion USB-C.
# Offsets and lengths are logical pixels, measured from the top or left
# of the visible screen. Supply a measured map for a particular enclosure.
UCONSOLE_PORT_MAP = [
    {"edge": "right", "offset": 224, "length": 60, "role": "power-in", "colour": "#62e06b"},
    {"edge": "right", "offset": 24, "length": 88, "role": "data-out", "colour": "#e95420"},
    {"edge": "left", "offset": 80, "length": 60, "role": "data-in", "colour": "#3fe0d0"},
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

    def paintEvent(self, event):
        painter = QPainter(self)
        tokens = style.TOKENS[style.theme()]
        for port in getattr(self, "_ports", ()):
            colour = port["colour"]
            if getattr(self, "_use_theme", True):
                colour = tokens[_ROLE_TOKENS.get(port["role"], "accent")]
            ink = QColor(colour)
            edge = port["edge"]
            vertical = edge in ("left", "right")
            span = self.height() if vertical else self.width()
            depth = self.width() if vertical else self.height()
            start = max(0, port["offset"])
            end = min(span, port["offset"] + port["length"])
            if end <= start:
                continue
            # Taper both ends towards the interior with integer, 45 degree cuts.
            for inset, alpha in enumerate(_ALPHA[:depth]):
                cut = min(inset, (end - start - 1) // 2)
                length = end - start - 2 * cut
                across = depth - 1 - inset if edge in ("right", "bottom") else inset
                ink.setAlpha(alpha)
                if vertical:
                    painter.fillRect(across, start + cut, 1, length, ink)
                else:
                    painter.fillRect(start + cut, across, length, 1, ink)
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
