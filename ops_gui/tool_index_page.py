# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""The tool index page of the Tools tab (#482): a searchable, scrollable index of every tool and tab in the app with its
details, so a person can find any feature by name or by the names other gadgets use for it.

The data and the matching live in ops_gui.tool_index (pure, no Qt): this file is only the front end over
tool_index.rows(). Type in the box and the list narrows, best matches first, bucketed into the groups
Tabs, Inside a tab, Not here and PortaPack only. Every colour and font is read live from
ops_gui.style.TOKENS for the current theme, which already carries the Spectral palette when the Spectral
skin is on, so the list looks right in both skins and repaints when the look is switched.

Gated behind the win.flag("tool_index_on") Settings toggle and default off, so the page is not there until a
person turns it on. British English throughout; receive only, nothing here transmits.
"""
from ops_agent import proven

from . import data, tool_index


def grouped_rows(query="", report=None, tabs=()):
    """The pure helper the GUI paints and the tests check: the index rows for `query`, bucketed into the
    display groups in tool_index.GROUPS order, with empty groups dropped.

    Returns [(group_key, group_title, [row dict, ...])]. Each row is a tool_index.rows() dict (the entry
    fields plus 'status' and 'status_text'). The order inside a group follows tool_index.rows(), so an
    empty query keeps the table order and a query puts the best matches first. `report` is an optional
    features report so the status reads 'Installed'/'Available' rather than 'Part of the app'.
    """
    titles = {k: t for k, t, _ in tool_index.GROUPS}
    buckets = {k: [] for k in tool_index.GROUP_KEYS}
    for row in tool_index.rows(query, report=report, tabs=tabs):
        if row["tab"] in ("Flipper", "Marauder") and row["tab"] not in (tabs or ()):
            continue
        buckets[row["group"]].append(row)
    return [(k, titles[k], buckets[k]) for k in tool_index.GROUP_KEYS if buckets[k]]


def selected_row(groups, previous_key=None):
    """Keep the selected tool by key if it still matches, otherwise select the first visible tool."""
    rows = [row for _key, _title, rows in groups for row in rows]
    return next((row for row in rows if row["key"] == previous_key), rows[0] if rows else None)


def tab_index(row, names):
    """Resolve the tool's tab against the current tab order, or return None if unavailable."""
    tab = row["tab"] if row else ""
    return names.index(tab) if tab and names and tab in names else None


def decoder_target(win, row):
    """Resolve a decoder result against cards actually present in this build."""
    if not row or row["tab"] != "Decoders" or row["group"] != "inside":
        return None
    panel = getattr(win, "pages", {}).get("Decoders")
    if not callable(getattr(panel, "focus_decoder", None)):
        return None
    key = row["key"].removeprefix("decoder:")
    key = {"sat": "wxsat", "pagers": "pager"}.get(key, key)
    if any(card.spec.key == key for card in getattr(panel, "cards", ())):
        return key
    return None


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    Activation refreshes the feature statuses and selection. The index holds no radio of its own.
    Qt is imported here so the pure helpers load on a dev box with no screen.
    """
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QColor
    from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                                 QPushButton, QScrollArea, QVBoxLayout, QWidget)

    from . import resources, style

    def tokens():
        return style.TOKENS["light" if getattr(win, "theme", "dark") == "light" else "dark"]

    def features_report():
        getter = getattr(win, "features_report", None)
        try:
            return getter() if callable(getter) else getter
        except Exception:
            return None

    search = QLineEdit()
    search.setClearButtonEnabled(True)
    search.setPlaceholderText("Search every tool by name, or by a name another gadget uses")

    tools = QListWidget()
    tools.setAccessibleName("Tools by category")
    tools.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    tools.setWordWrap(True)
    tools.setTextElideMode(Qt.TextElideMode.ElideNone)

    detail = QWidget()
    detail.setObjectName("toolIndexDetail")
    detail_layout = QVBoxLayout(detail)
    detail_layout.setContentsMargins(14, 14, 14, 14)
    detail_layout.setSpacing(10)

    def detail_label():
        label = QLabel()
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        detail_layout.addWidget(label)
        return label

    name = detail_label()
    description = detail_label()
    aliases = detail_label()
    location = detail_label()
    status = detail_label()
    tested = detail_label()
    go = QPushButton("Go")
    detail_layout.addWidget(go)
    add = QPushButton("Add in Settings > Features")
    detail_layout.addWidget(add)
    detail_layout.addStretch(1)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidget(detail)

    root_widget = QWidget()
    root = QVBoxLayout(root_widget)
    root.setContentsMargins(12, 12, 12, 12)
    root.setSpacing(8)
    root.addWidget(search)
    panes = QHBoxLayout()
    panes.addWidget(tools, 1)
    panes.addWidget(scroll, 1)
    root.addLayout(panes, 1)

    headings = []

    def current_row():
        item = tools.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def destination(row):
        if callable(getattr(win, "goto", None)):
            return tab_index(row, getattr(win, "names", None))
        return None

    def rail_off(row):
        """The rail label when the row's tab is hidden only because its rail is off, else ''."""
        if not row or not row["tab"] or not callable(getattr(win, "open_tab", None)):
            return ""
        offer = resources.tab_offer(row["tab"], getattr(win, "names", ()),
                                    (getattr(win, "snap", None) or {}).get("rails"))
        return offer["label"] if offer["kind"] == "rail_on" else ""

    def addable(row):
        """A feature the installer can add or finish, with Settings > Features there to do it."""
        return bool(row and row["feature"] and row["status"] in ("available", "incomplete")
                    and callable(getattr(win, "show_decoder_feature", None)))

    def show_detail():
        row = current_row()
        name.setText(row["name"] if row else "No matching tools")
        for label in (description, aliases, location, status):
            label.setVisible(row is not None)
        if row:
            description.setText(row["text"])
            aliases.setText("Also known as: " + (row["aliases"] or "None listed"))
            location.setText("Where: " + (row["tab"] + " tab" if row["tab"] else
                                         next(title for key, title, _ in tool_index.GROUPS
                                              if key == row["group"])))
            rail = rail_off(row)
            status.setText("Status: " + row["status_text"]
                           + (f"\nThe {row['tab']} tab is hidden while the {rail} rail is off." if rail else ""))
            tested.setText(f"{row['mark']}. {proven.entry(row['key']).note}\n{proven.MEANING}" if row["mark"] else "")
            good = row["status"] in ("installed", "builtin")
            status.setStyleSheet("color: %s;" % tokens()["toast_good" if good else "accent2"])
        tested.setVisible(bool(row and row["mark"]))
        reachable = destination(row) is not None or decoder_target(win, row) is not None
        rail = "" if reachable else rail_off(row)
        go.setVisible(bool(row and row["tab"]))
        go.setText(f"Turn on {rail} rail" if rail else "Go")
        go.setEnabled(reachable or bool(rail))
        go.setToolTip("" if reachable else f"Asks first, then opens the {row['tab']} tab." if rail
                      else "This tab is currently unavailable")
        add.setVisible(addable(row))
        scroll.verticalScrollBar().setValue(0)

    def open_tab():
        row = current_row()
        if row and row["key"] == "kit-works":
            from . import kit_works_page
            kit_works_page.open(win)
            return
        if row and row["name"] in data.MERGED_TABS and callable(getattr(win, "open_tab", None)):
            win.open_tab(row["name"])               # a part of a tab that opens by its own name
            return
        key = decoder_target(win, row)
        if key is not None:
            from .sdr_panel import open_decoder
            if not open_decoder(win, key):
                show_detail()
            return
        index = destination(row)
        if index is not None:
            win.goto(index)
        elif rail_off(row):
            win.open_tab(row["tab"])                # asks the usual rail question; opens once the rail is up
        else:
            show_detail()

    def add_feature():
        row = current_row()
        if addable(row):
            win.show_decoder_feature(row["feature"])    # reveals its row; only Add there starts an install

    def recolour():
        t = tokens()
        tools.setStyleSheet(
            f"QListWidget {{ background: {t['field']}; color: {t['text']}; "
            f"border-image: none; border: 1px solid {t['border']}; }}"
            f"QListWidget::item {{ padding: 7px 8px; }}"
            f"QListWidget::item:selected {{ background: {t['accent']}; "
            f"color: {style.readable_text(t['accent'])}; }}"
            f"QListWidget:focus {{ border-color: {t['accent']}; }}"
        )
        detail.setStyleSheet(f"#toolIndexDetail {{ background: {t['card']}; }}")
        name.setStyleSheet(f"color: {t['text']}; font-weight: bold;")
        for label in (description, aliases, location, tested):
            label.setStyleSheet(f"color: {t['text']};")
        for item in headings:
            font = tools.font()
            font.setBold(True)
            item.setFont(font)
            item.setForeground(QColor(t["muted"]))
            item.setBackground(QColor(t["panel"]))
        show_detail()

    def rebuild():
        previous = current_row()
        groups = grouped_rows(search.text(), report=features_report(), tabs=getattr(win, "names", ()))
        selected = selected_row(groups, previous["key"] if previous else None)
        tools.blockSignals(True)
        try:
            tools.clear()
            headings.clear()
            for _key, title, rows in groups:
                heading = QListWidgetItem(f"{title} ({len(rows)})")
                heading.setFlags(Qt.ItemFlag.NoItemFlags)
                tools.addItem(heading)
                headings.append(heading)
                for row in rows:
                    item = QListWidgetItem(row["name"] + (f"  [{row['mark']}]" if row["mark"] else ""))
                    item.setData(Qt.ItemDataRole.UserRole, row)
                    tools.addItem(item)
                    if row == selected:
                        tools.setCurrentItem(item)
        finally:
            tools.blockSignals(False)
        recolour()

    def activate():
        rebuild()
        refresh = getattr(win, "refresh_tool_index", None)
        if callable(refresh):
            refresh()

    def deactivate():
        pass

    search.textChanged.connect(rebuild)
    tools.currentItemChanged.connect(show_detail)
    go.clicked.connect(open_tab)
    add.clicked.connect(add_feature)
    def find_tool(query):
        search.setText(query)
        search.setFocus()

    root_widget.find_tool = find_tool
    root_widget.search, root_widget.tools, root_widget.go, root_widget.add_feature = search, tools, go, add
    root_widget.refresh_index = rebuild
    root_widget.recolour = recolour
    rebuild()
    return root_widget, activate, deactivate
