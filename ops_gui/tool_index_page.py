# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""The tool index tab (#482): a searchable, scrollable index of every tool and tab in the app with its
one-line purpose, so a person can find any feature by name or by the names other gadgets use for it.

The data and the matching live in ops_gui.tool_index (pure, no Qt): this file is only the front end over
tool_index.rows(). Type in the box and the list narrows, best matches first, bucketed into the groups
Tabs, Inside a tab, Not built yet, Not here and PortaPack only. Every colour and font is read live from
ops_gui.style.TOKENS for the current theme, which already carries the Spectral palette when the Spectral
skin is on, so the list looks right in both skins and repaints when the look is switched.

Gated behind the win.flag("tool_index_on") Settings toggle and default off, so it changes nothing until a
person turns it on. British English throughout; receive only, nothing here transmits.
"""
from . import tool_index


def grouped_rows(query="", report=None):
    """The pure helper the GUI paints and the tests check: the index rows for `query`, bucketed into the
    display groups in tool_index.GROUPS order, with empty groups dropped.

    Returns [(group_key, group_title, [row dict, ...])]. Each row is a tool_index.rows() dict (the entry
    fields plus 'status' and 'status_text'). The order inside a group follows tool_index.rows(), so an
    empty query keeps the table order and a query puts the best matches first. `report` is an optional
    features report so the status reads 'Installed'/'Available' rather than 'Part of the app'.
    """
    titles = {k: t for k, t, _ in tool_index.GROUPS}
    buckets = {k: [] for k in tool_index.GROUP_KEYS}
    for row in tool_index.rows(query, report=report):
        buckets[row["group"]].append(row)
    return [(k, titles[k], buckets[k]) for k in tool_index.GROUP_KEYS if buckets[k]]


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    The widget is a search box over a scrolling list of index rows. activate() re-reads which features are
    installed (a person can add one from Settings > Features while the app runs) and repaints; deactivate()
    is a no-op and is safe to call more than once: this is an index, so it holds no radio of its own and
    starts nothing. Qt is imported here so the pure helper above loads on a dev box with no screen.
    """
    from PyQt6.QtCore import QPointF, QRectF, Qt
    from PyQt6.QtGui import QColor, QFont, QPainter, QPolygonF
    from PyQt6.QtWidgets import QLineEdit, QScrollArea, QVBoxLayout, QWidget

    from . import style
    from .sdr_panel import chamfer_points

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def features_report():
        """The installer features report if the app offers one, else None (status falls back to builtin)."""
        getter = getattr(win, "features_report", None)
        try:
            return getter() if callable(getter) else getter
        except Exception:
            return None

    class Heading(QWidget):
        """A small group title such as 'Tabs' above its rows."""

        def __init__(self, text):
            super().__init__()
            self.text = text
            self.setMinimumHeight(26)

        def paintEvent(self, _):
            p = QPainter(self)
            p.setFont(QFont(self.font().family(), 11, QFont.Weight.Bold))
            p.setPen(QColor(style.MUTED[theme()]))
            p.drawText(QRectF(2, 0, self.width() - 4, self.height()),
                       int(Qt.AlignmentFlag.AlignVCenter), self.text)
            p.end()

    class Row(QWidget):
        """One tool: its name, a status chip, the tab it lives on and its one-line purpose."""

        def __init__(self, row):
            super().__init__()
            self.row = row
            self.setMinimumHeight(72)

        def paintEvent(self, _):
            t = tok()
            r = self.row
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(t["border"]))
            p.setBrush(QColor(t["card"]))
            frame = chamfer_points(1, 1, self.width() - 2, self.height() - 2)
            p.drawPolygon(QPolygonF([QPointF(px, py) for px, py in frame]))
            fam = self.font().family()
            x, right = 14, self.width() - 14
            p.setFont(QFont(fam, 13, QFont.Weight.Bold))
            p.setPen(QColor(t["text"]))
            p.drawText(QRectF(x, 8, right - x - 160, 22), Qt.AlignmentFlag.AlignVCenter, r["name"])
            # The status chip, right aligned on the name row. Installed or part of the app reads as "good".
            good = r["status"] in ("installed", "builtin")
            p.setFont(QFont(fam, 10, QFont.Weight.Bold))
            p.setPen(QColor(style.good_colour(theme()) if good else t["accent2"]))
            p.drawText(QRectF(right - 160, 8, 160, 22),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, r["status_text"])
            # The tab it lives on, then the purpose, in the theme's helper grey.
            p.setFont(QFont(fam, 10))
            p.setPen(QColor(style.MUTED[theme()]))
            if r["tab"]:
                p.drawText(QRectF(x, 30, right - x, 18), Qt.AlignmentFlag.AlignVCenter, f"Tab: {r['tab']}")
            p.drawText(QRectF(x, 48, right - x, self.height() - 52),
                       int(Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), r["text"])
            p.end()

    body = QWidget()
    col = QVBoxLayout(body)
    col.setContentsMargins(12, 12, 12, 12)
    col.setSpacing(8)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidget(body)

    search = QLineEdit()
    search.setClearButtonEnabled(True)
    search.setPlaceholderText("Search every tool by name, or by a name another gadget uses")

    root_widget = QWidget()
    root = QVBoxLayout(root_widget)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)
    root.addWidget(search)
    root.addWidget(scroll, 1)

    live_widgets = []       # the Heading and Row widgets on show now, for recolour()

    def rebuild():
        while col.count():
            item = col.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        live_widgets.clear()
        groups = grouped_rows(search.text(), report=features_report())
        for _key, title, rows in groups:
            heading = Heading(title)
            col.addWidget(heading)
            live_widgets.append(heading)
            for row in rows:
                widget = Row(row)
                col.addWidget(widget)
                live_widgets.append(widget)
        col.addStretch(1)

    def recolour():
        for w in live_widgets:
            w.update()

    def activate():
        rebuild()
        recolour()

    def deactivate():
        pass

    search.textChanged.connect(lambda _text: rebuild())
    scroll.recolour = recolour
    root_widget.recolour = recolour
    rebuild()
    return root_widget, activate, deactivate
