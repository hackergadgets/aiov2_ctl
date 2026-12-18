"""The Decoders area (#455, #456, #458, #459, #460, #464, #466, #468, #502): one tab that gathers every
receive-only decoder this kit can run, over the already-built ops_agent backends, and says honestly which
are ready and which need a tool installed first.

This front end is deliberately thin. The heavy lifting - tuning the dongle, running rtl_433, dumphfdl,
welle-cli, OP25 and the rest, and turning their output into readings - lives in ops_agent (sensors433,
ais, aprs, aircraft, satlib, decoders, hfdl, navtex, dab, epirb, police, dmrgate, tetra). Here we only
list each decoder, name the external tool it needs, and show a live "ready" or "not installed" state from
whether that tool is on the PATH. When a decoder is started for real it reuses the one shared SDR dongle
through the app's existing resource arbitration (resources.py), exactly as the SDR and Radio tabs do.

Every colour and font is read live from ops_gui.style.TOKENS for the current theme, which already carries
the Spectral palette when the Spectral skin is on, so the cards look right in both skins and repaint when
the look is switched. British English throughout; receive only, nothing here transmits.
"""
import shutil
from collections import namedtuple

TAB = "Decoders"

# key:    unique id.
# title:  what it is called on the card.
# purpose: one plain line about what it hears.
# tools:  external binaries it needs; the decoder is "ready" only when every one is on the PATH. An empty
#         tuple means the readiness is decided by `check` instead (a backend that finds its own helper).
# check:  optional name of an ops_agent predicate ("module.function") that returns a truthy path/flag when
#         the decoder's own tool is present; used where the tool is not a plain PATH binary.
# note:   an honesty line shown under the card, or None.
Spec = namedtuple("Spec", "key title purpose tools check note")

DECODERS = (
    Spec("sensors", "433 and 868 MHz sensors",
         "Weather stations, tyre-pressure sensors, doorbells and energy meters.",
         ("rtl_433",), None, None),
    Spec("ais", "AIS ships",
         "Ships and navigation buoys on the marine AIS channels.",
         ("AIS-catcher",), None, None),
    Spec("aprs", "APRS",
         "Amateur-radio position reports, decoded through Direwolf.",
         ("rtl_fm", "direwolf"), None, None),
    Spec("adsb", "ADS-B aircraft",
         "Aircraft positions from Mode S and ADS-B.",
         ("readsb",), None, "Shown on the Map tab, drawn over the offline cached tiles."),
    Spec("wxsat", "Weather satellites",
         "Meteor-M LRPT weather-satellite passes.",
         ("satdump",), None,
         "NOAA APT is no longer sent; Meteor-M LRPT is what works. Pass prediction needs python3-ephem."),
    Spec("acars", "ACARS",
         "Aircraft ACARS messages on the VHF band.",
         ("acarsdec",), None, None),
    Spec("vdl2", "VDL Mode 2",
         "VHF Data Link mode 2 aircraft messages.",
         ("dumpvdl2",), None, None),
    Spec("sonde", "Radiosondes",
         "Weather-balloon radiosondes between 400 and 406 MHz.",
         ("rtl_fm",), None, None),
    Spec("pager", "Pagers",
         "POCSAG and FLEX pager messages.",
         ("rtl_fm", "multimon-ng"), None,
         "Pagers can carry personal data, so message text is not kept by default."),
    Spec("hfdl", "HFDL",
         "HF Data Link aircraft messages on the shortwave bands.",
         ("dumphfdl",), None, None),
    Spec("navtex", "NAVTEX",
         "Maritime safety broadcasts on 490 and 518 kHz.",
         ("rtl_fm",), None, None),
    Spec("dab", "DAB radio",
         "DAB and DAB+ ensembles and their service lists.",
         ("welle-cli",), None, None),
    Spec("epirb", "EPIRB beacons",
         "406 MHz distress-beacon bursts, decoded to a beacon identity.",
         ("rtl_fm",), None, None),
    Spec("tetra", "TETRA",
         "TETRA network and control metadata from a downlink carrier.",
         (), "tetra.default_decoder",
         "Voice is out of scope: this reads the network side only, receive only."),
    Spec("p25dmr", "P25 and DMR",
         "P25 and DMR voice calls, each shown as clear or encrypted.",
         (), "_p25dmr_tool",
         "Encrypted calls are skipped and labelled, never decoded. This kit cannot break, key or "
         "descramble anything."),
)


def _p25dmr_tool(which=shutil.which):
    """OP25's trunking receiver is not a single packaged binary, so accept any of the names it ships under."""
    for name in ("op25", "rx.py", "multi_rx.py"):
        found = which(name)
        if found:
            return found
    return None


def _tetra_tool(which=shutil.which):
    try:
        from ops_agent import tetra
    except Exception:
        return None
    return tetra.default_decoder()


_CHECKS = {"tetra.default_decoder": _tetra_tool, "_p25dmr_tool": _p25dmr_tool}


def decoder_status(spec, which=shutil.which):
    """(ready, missing) for one decoder. `ready` is True when every tool it needs is present; `missing`
    is the list of tool names that are not, for the card to name. Pure: `which` is injected for tests."""
    if spec.check:
        found = _CHECKS[spec.check](which)
        return (bool(found), [] if found else [spec.check.split(".")[-1].replace("_", " ").strip()])
    missing = [name for name in spec.tools if not which(name)]
    return (not missing, missing)


def status_text(ready, missing):
    """The short state words shown on a card, from decoder_status()."""
    if ready:
        return "Ready"
    if len(missing) == 1:
        return f"Not installed: {missing[0]}"
    return "Not installed: " + ", ".join(missing)


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    The widget is a scrolling column of decoder cards. activate() re-reads which tools are present (a
    person can install one from Settings > Features while the app runs) and repaints; deactivate() is a
    no-op - this is an index, so it holds no radio of its own. Each decoder's real run reuses the one
    shared SDR dongle through resources.py when it is started, like the SDR and Radio tabs. Qt is imported
    here so the pure helpers above load on a dev box with no screen.
    """
    from PyQt6.QtCore import QPointF, QRectF, Qt
    from PyQt6.QtGui import QColor, QFont, QPainter, QPolygonF
    from PyQt6.QtWidgets import QScrollArea, QVBoxLayout, QWidget

    from . import style
    from .sdr_panel import chamfer_points

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    class Card(QWidget):
        def __init__(self, spec):
            super().__init__()
            self.spec = spec
            self.ready = False
            self.missing = []
            self.setMinimumHeight(96)

        def refresh(self):
            self.ready, self.missing = decoder_status(self.spec)
            self.update()

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(t["border"]))
            p.setBrush(QColor(t["card"]))
            frame = chamfer_points(1, 1, self.width() - 2, self.height() - 2)   # the app's cut-corner card, not a radius
            p.drawPolygon(QPolygonF([QPointF(px, py) for px, py in frame]))
            fam = self.font().family()
            x, right = 14, self.width() - 14
            p.setFont(QFont(fam, 13, QFont.Weight.Bold))
            p.setPen(QColor(t["text"]))
            p.drawText(QRectF(x, 10, right - x - 150, 22), Qt.AlignmentFlag.AlignVCenter, self.spec.title)
            # The ready / not-installed chip, right aligned on the title row.
            chip = status_text(self.ready, self.missing)
            p.setFont(QFont(fam, 10, QFont.Weight.Bold))
            p.setPen(QColor(style.good_colour(theme()) if self.ready else t["accent2"]))
            p.drawText(QRectF(right - 150, 10, 150, 22),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, chip)
            # Purpose and any honesty note, in the theme's helper grey.
            p.setFont(QFont(fam, 10))
            p.setPen(QColor(style.MUTED[theme()]))
            p.drawText(QRectF(x, 36, right - x, 20), Qt.AlignmentFlag.AlignVCenter, self.spec.purpose)
            if self.spec.note:
                note = QRectF(x, 56, right - x, self.height() - 60)
                p.drawText(note, int(Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), self.spec.note)
            p.end()

    body = QWidget()
    col = QVBoxLayout(body)
    col.setContentsMargins(12, 12, 12, 12)
    col.setSpacing(10)

    class Intro(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumHeight(40)

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setFont(QFont(self.font().family(), 10))
            p.setPen(QColor(style.MUTED[theme()]))
            p.drawText(QRectF(2, 0, self.width() - 4, self.height()),
                       int(Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
                       "Receive only. Each decoder reuses the one SDR dongle when it runs, so only one "
                       "listens at a time. A decoder shown as not installed needs its tool adding first.")
            p.end()

    intro = Intro()
    col.addWidget(intro)
    cards = [Card(spec) for spec in DECODERS]
    for card in cards:
        col.addWidget(card)
    col.addStretch(1)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidget(body)

    def refresh():
        for card in cards:
            card.refresh()

    def recolour():
        intro.update()
        for card in cards:
            card.update()

    def activate():
        refresh()
        recolour()

    def deactivate():
        pass

    scroll.recolour = recolour
    refresh()
    return scroll, activate, deactivate
