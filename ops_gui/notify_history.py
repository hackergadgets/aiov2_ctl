"""
A place to read past notifications.

Toasts come and go; a notice you missed used to be gone for good. The notification Center keeps a short,
bounded history in memory (see notify.py). This is the small pixel-styled viewer for it: a frameless card,
reached from the activity drawer, listing each notice with its time, source and severity, with filters for
source and severity and the unread count. Opening it marks the history read.

The filtering and formatting are pure helpers in notify.py, tested without a screen. Qt is only touched inside
view(), so this module imports cleanly headless.
"""

LEVEL_COLOURS = {"info": "#3fe0d0", "good": "#62e06b", "warn": "#ffd23f", "hot": "#ff3b3b"}
LEVEL_LABELS = (("", "All"), ("info", "Info"), ("good", "Good"), ("warn", "Warn"), ("hot", "Hot"))


def row_text(entry):
    """One history row as plain text: time, source and title, with the body when there is one."""
    from . import notify
    head = f"{notify.format_time(entry.get('time'))}  {notify.source_label(entry.get('source'))}"
    head += f"  [{dict(LEVEL_LABELS).get(entry.get('level'), 'Info')}]"
    title = entry.get("title", "")
    body = entry.get("body", "")
    line = f"{head}  -  {title}" if title else head
    return f"{line}\n{body}" if body else line


def view(parent, centre):
    """Show the notification history over `parent`, reading `centre.history`. Marks the history read."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import (QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                                 QVBoxLayout, QWidget)
    from . import notify, style

    dlg = QDialog(parent)
    dlg.setModal(True)
    dlg.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
    dlg.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    outer = QVBoxLayout(dlg)
    outer.setContentsMargins(0, 0, 0, 0)
    card = QFrame(dlg)
    card.setObjectName("card")
    outer.addWidget(card)

    lay = QVBoxLayout(card)
    lay.setContentsMargins(18, 16, 18, 14)
    lay.setSpacing(10)

    unread = int(getattr(centre, "unread", 0) or 0)
    head = QLabel("NOTIFICATIONS" + (f"   ({unread} unread)" if unread else ""), card)
    head.setObjectName("title")
    lay.addWidget(head)

    bar = QHBoxLayout()
    bar.setSpacing(8)
    source_box = QComboBox(card)
    source_box.setAccessibleName("Filter by source")
    source_box.addItem("All sources", "")
    for key in notify.history_sources(centre.history):
        source_box.addItem(notify.source_label(key), key)
    level_box = QComboBox(card)
    level_box.setAccessibleName("Filter by severity")
    for key, label in LEVEL_LABELS:
        level_box.addItem(label, key)
    bar.addWidget(source_box)
    bar.addWidget(level_box)
    bar.addStretch(1)
    lay.addLayout(bar)

    scroll = QScrollArea(card)
    scroll.setWidgetResizable(True)
    scroll.setMinimumSize(460, 300)
    inner = QWidget()
    rows = QVBoxLayout(inner)
    rows.setContentsMargins(0, 0, 0, 0)
    rows.setSpacing(6)
    scroll.setWidget(inner)
    lay.addWidget(scroll, 1)

    def clear_rows():
        while rows.count():
            item = rows.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def refresh():
        clear_rows()
        matched = notify.filter_history(centre.history, source_box.currentData(), level_box.currentData())
        if not matched:
            empty = QLabel("Nothing to show.", inner)
            empty.setStyleSheet('font-family: "Spleen 8x16"; font-size: 16px; color: #8b93a1;')
            rows.addWidget(empty)
        for entry in matched:
            colour = LEVEL_COLOURS.get(entry.get("level"), LEVEL_COLOURS["info"])
            label = QLabel(row_text(entry), inner)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setStyleSheet(f'font-family: "Spleen 8x16"; font-size: 16px; color: #e8e2ee;'
                                f' border-left: 6px solid {colour}; padding: 2px 0 2px 10px;')
            rows.addWidget(label)
        rows.addStretch(1)
        style.crisp_fonts(scroll)

    source_box.currentIndexChanged.connect(lambda _i: refresh())
    level_box.currentIndexChanged.connect(lambda _i: refresh())

    close = QPushButton("CLOSE", card)
    close.clicked.connect(dlg.accept)
    foot = QHBoxLayout()
    foot.addStretch(1)
    foot.addWidget(close)
    lay.addLayout(foot)

    refresh()
    try:
        style.crisp_fonts(dlg)
    except Exception:
        pass
    if hasattr(centre, "mark_read"):
        centre.mark_read()
    close.setFocus()
    dlg.exec()
