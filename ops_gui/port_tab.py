"""A read-only edge tab. The transparent parent keeps clicks with the page below."""
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPolygon
from PyQt6.QtWidgets import QWidget

from . import style, top_ports, usb_kind

_NAMES = {"charge": "USB-C power", "usb-a": "USB-A", "usb-c": "AIO USB-C",
          "internal-usb-c": "Internal USB-C", "m2": "M.2 NVMe", "audio": "Audio",
          "ethernet": "Ethernet", "hdmi": "HDMI", **top_ports.LABELS}


_USB = ("usb-a", "usb-c", "internal-usb-c")


def spoken(kinds):
    """Each USB socket and the kind of device on it, in words, for assistive technology."""
    kinds = kinds or {}
    return ". ".join(f"{_NAMES[key]}: {usb_kind.label(kinds[key], sentence=True)}"
                     for key in _USB if usb_kind.label(kinds.get(key)))


def describe(port, states, settings, kinds=None):
    key = port.get("id")
    name = _NAMES.get(key, "Port")
    custom = top_ports.label(settings, port)
    if key == "unassigned":
        return custom or name, "No source assigned"
    if states is None:
        detail = "Waiting for status"
    elif key not in states:
        routes = settings.get("edge_glow_usb")
        if key in ("usb-a", "usb-c", "internal-usb-c") and not (isinstance(routes, dict) and routes.get(key)):
            detail = "Map socket in Settings"
        else:
            detail = "No signal detected"
    elif key == "charge":
        detail = "External power"
    else:
        flags = states[key]
        incoming, outgoing = ("Read", "Write") if key == "m2" else ("Receiving", "Sending")
        detail = " + ".join(label for flag, label in (("in", incoming), ("out", outgoing)) if flag in flags)
        if key == "audio" and "out" in flags:
            detail = "Analogue playback · Jack unknown" if "analogue" in flags else "Headphones playing"
        elif key == "hdmi" and "out" in flags:
            detail = "Display active"
        if not detail:
            detail = ("USB request" if "request" in flags else
                      "Powered" if key in ("sdr", "gps", "lora", "bt") else "Connected")
        # Only the kind of device, never its name or serial number.
        words = usb_kind.label((kinds or {}).get(key)) if key in _USB else ""
        if words:
            detail = f"{words} · {detail}"
    return custom or name, f"{name} · {detail}" if custom and custom != name else detail


class PortTab(QWidget):
    def __init__(self, overlay):
        super().__init__(overlay)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()
        self.content = None

    def display(self, port, rect, accent, states, settings, kinds=None):
        title, detail = describe(port, states, settings, kinds)
        edge = port["edge"]
        content = title, detail, accent, edge
        font = self.font()
        font.setBold(True)
        font.setPixelSize(16)
        metrics = QFontMetrics(font)
        parent = self.parentWidget()
        w = min(parent.width(), 360, max(182, 36 + max(metrics.horizontalAdvance(line) for line in (title, detail))))
        h = min(parent.height(), max(62, 14 + 2 * metrics.height()))
        x = {"left": 0, "right": parent.width() - w}.get(edge, rect.center().x() - w // 2)
        y = {"top": 0, "bottom": parent.height() - h}.get(edge, rect.center().y() - h // 2)
        self.setGeometry(max(0, min(x, parent.width()-w)), max(0, min(y, parent.height()-h)), w, h)
        if self.content != content:
            self.content = content
            self.setAccessibleName(f"{title}, {detail}")
            self.update()
        self.show()

    def paintEvent(self, event):
        title, detail, accent, edge = self.content
        tokens = style.TOKENS[style.theme()]
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.setPen(QColor(tokens["border"]))
        p.setBrush(QColor(tokens["panel"]))
        box = self.rect().adjusted(0, 0, -1, -1)
        box.adjust(*{"left": (-10, 0, 0, 0), "right": (0, 0, 10, 0),
                     "top": (0, -10, 0, 0), "bottom": (0, 0, 0, 10)}[edge])
        left, top, right, bottom = box.getCoords()
        cut = min(8, box.width() // 2, box.height() // 2)
        p.drawPolygon(QPolygon([
            QPoint(left + cut, top), QPoint(right - cut, top),
            QPoint(right, top + cut), QPoint(right, bottom - cut),
            QPoint(right - cut, bottom), QPoint(left + cut, bottom),
            QPoint(left, bottom - cut), QPoint(left, top + cut),
        ]))
        stripe = {"left": (0, 0, 4, h), "right": (w-4, 0, 4, h),
                  "top": (0, 0, w, 4), "bottom": (0, h-4, w, 4)}[edge]
        p.fillRect(*stripe, QColor(accent))
        for i, line in enumerate((title, detail)):
            font = self.font()
            font.setPixelSize(16 if not i else 14)
            font.setBold(not i)
            p.setFont(font)
            p.setPen(QColor(tokens["text" if not i else "muted"]))
            text = p.fontMetrics().elidedText(line, Qt.TextElideMode.ElideRight, max(0, w-32))
            p.drawText(QRect(16, 6 + i*(h-12)//2, w-32, (h-12)//2), Qt.AlignmentFlag.AlignVCenter, text)
        p.end()
