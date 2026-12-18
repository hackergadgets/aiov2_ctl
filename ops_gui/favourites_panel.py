"""The Favourites tab: one plain list of everything saved, with go, add, remove and rename.

This is the friendly front end over ops_agent.favourites, the shared store of saved frequencies,
channels and places (receive only: a frequency here is something to listen to, nothing keys a
transmitter). It shows every saved item across the groups as one flat list and, on "Go", hands the
item to the tool that suits it: a broadcast FM frequency to the Radio tab, any other frequency to the
SDR tab, and a place to the Map tab. When the matching tab is switched off it says so and does nothing
else, so the tab is safe whatever else is turned on.

The pure helpers below (item_kind, item_label, route_target, display_rows and the change wrappers)
carry no Qt, so they load and test without a screen. All the colours are read live from
ops_gui.style.TOKENS for the current theme, so the list repaints in the Spectral palette the moment the
skin switches, with no change here. The tab is gated behind the "favourites_on" Settings toggle and
defaults off, so leaving it off changes nothing.

See build_panel's docstring and the module-level WIRING note for exactly how the app registers this.
"""
from ops_agent import favourites

TAB = "Favourites"
TICK_MS = 1000              # how often the list re-reads the store and repaints in the live palette


def item_kind(it):
    """Whether a saved item is a 'place' (it carries a latitude and longitude) or a 'frequency'."""
    it = it or {}
    return "place" if ("lat" in it and "lon" in it) else "frequency"


def item_label(it):
    """A friendly one-line label for a saved item: its name, else its frequency or its coordinates."""
    it = it or {}
    name = favourites.clean_name(it.get("n"))
    if item_kind(it) == "place":
        if name:
            return name
        try:
            return "%.5f, %.5f" % (float(it.get("lat")), float(it.get("lon")))
        except (TypeError, ValueError):
            return "place"
    return name or favourites.fmt_mhz(it.get("f"))


def route_target(it):
    """Which tab a saved item should open in: 'Map' for a place, 'Radio' for broadcast FM, else 'SDR'."""
    it = it or {}
    if item_kind(it) == "place":
        return "Map"
    try:
        mhz = float(it.get("f") or 0) / 1e6
    except (TypeError, ValueError):
        mhz = 0.0
    if (it.get("m") or "") == "wfm" and 87.5 <= mhz <= 108.0:
        return "Radio"
    return "SDR"


def display_rows(doc):
    """Flatten the store into rows for the list: one dict per saved item, in group order.

    Each row is {gid, group, index, label, kind, target, item}. `index` is the item's place within its
    group as ops_agent.favourites.change expects it (so a row can be renamed or removed straight away).
    Range groups expand to their channels; those are read only here, as the engine only lets a band's
    channels be renamed, never removed in place.
    """
    rows = []
    for g in (doc or {}).get("groups") or []:
        kind = g.get("kind")
        for i, it in enumerate(favourites.expand(g)):
            rows.append({"gid": g.get("id"), "group": g.get("name") or g.get("id"),
                         "index": i, "label": item_label(it), "kind": item_kind(it),
                         "target": route_target(it), "range": kind == "range",
                         # Remembered stations are a read-only view here; they are edited on the SDR tab.
                         "stations": kind == "stations", "item": it})
    return rows


# ---- thin wrappers over favourites.change, so the panel and the tests share one add/remove/rename path.
# Each returns (ok, message, extra) exactly as favourites.change does; the caller saves when ok is True.
def add_favourite(doc, name, hz, mode="nfm", gid="fav"):
    """Add a frequency (in Hz) to a list group, defaulting to Favourites."""
    return favourites.change(doc, "add", {"g": gid, "n": name, "f": hz, "m": mode})


def remove_favourite(doc, gid, index):
    """Remove the item at `index` from a list group."""
    return favourites.change(doc, "delete", {"g": gid, "i": index})


def rename_favourite(doc, gid, index, name):
    """Rename the item at `index` (works on a list item or a band channel)."""
    return favourites.change(doc, "rename", {"g": gid, "i": index, "n": name})


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    `win` is the main window. The tab owns nothing but the saved-store document and a slow refresh timer;
    activate() loads the store and starts the timer, deactivate() stops it (idempotent). Qt is imported
    here so the pure helpers above load without a screen.
    """
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import (QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
                                 QPushButton, QVBoxLayout, QWidget)

    from . import style

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    class Favourites(QWidget):
        def __init__(self):
            super().__init__()
            self._doc = None
            self._rows = []
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self._build()

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(14, 14, 14, 14)
            root.setSpacing(10)

            self.heading = QLabel("Saved frequencies, channels and places")
            root.addWidget(self.heading)

            self.list = QListWidget()
            self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.list.itemActivated.connect(lambda _=None: self._go())
            root.addWidget(self.list, 1)

            self.note = QLabel("")
            root.addWidget(self.note)

            keys = QHBoxLayout()
            for text, slot in (("Go", self._go), ("Add", self._add),
                               ("Rename", self._rename), ("Remove", self._remove)):
                b = QPushButton(text)
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.clicked.connect(slot)
                keys.addWidget(b)
            keys.addStretch(1)
            root.addLayout(keys)

        # ---- store
        def _load(self):
            self._doc = favourites.load()
            return self._doc

        def _save(self):
            if self._doc is not None:
                favourites.save(self._doc)

        def _current_row(self):
            i = self.list.currentRow()
            return self._rows[i] if 0 <= i < len(self._rows) else None

        def _say(self, text):
            self.note.setText(text or "")
            self.note.setStyleSheet("color: %s;" % tok()["muted"])

        # ---- paint / list
        def refresh(self):
            if self._doc is None:
                self._load()
            self._rows = display_rows(self._doc)
            keep = self.list.currentRow()
            self.list.clear()
            for row in self._rows:
                label = "%s  -  %s" % (row["label"], row["group"])
                self.list.addItem(QListWidgetItem(label))
            if self._rows:
                self.list.setCurrentRow(min(max(keep, 0), len(self._rows) - 1))
            t = tok()
            self.setStyleSheet(
                "QListWidget { background: %s; color: %s; border: 1px solid %s; }"
                "QListWidget::item:selected { background: %s; color: %s; }"
                % (t["field"], t["text"], t["border"], t["accent"], t["bg"]))
            self.heading.setStyleSheet("color: %s;" % t["muted"])
            self.note.setStyleSheet("color: %s;" % t["muted"])   # keep the notification in step with the skin
            if not self._rows:
                self._say("Nothing saved yet. Add a frequency, or save one from the SDR or Radio tab.")

        # ---- actions
        def _go(self):
            row = self._current_row()
            if row is None:
                return
            target = row["target"]
            page = (getattr(win, "pages", {}) or {}).get(target)
            if page is None:
                self._say("The %s tab is switched off, so that cannot be opened" % target)
                return
            it = row["item"]
            try:
                if target in ("SDR", "Radio"):
                    mhz = float(it.get("f") or 0) / 1e6
                    if target == "Radio" and hasattr(page, "tune_ghost_fm"):
                        page.tune_ghost_fm(mhz)
                    elif hasattr(page, "jump_to"):
                        page.jump_to(mhz)
                    else:
                        self._say("The %s tab cannot tune from here" % target)
                        return
                elif target == "Map":
                    if hasattr(page, "go_to"):
                        page.go_to(float(it.get("lat")), float(it.get("lon")))
                    else:
                        self._say("The Map tab cannot centre from here")
                        return
            except (TypeError, ValueError, AttributeError):
                self._say("That item could not be opened")
                return
            if hasattr(win, "show_page"):
                win.show_page(target)
            elif hasattr(win, "select_tab"):
                win.select_tab(target)
            self._say("Opened in %s" % target)

        def _add(self):
            text, ok = QInputDialog.getText(self, "Add favourite", "Frequency in MHz (and a name):")
            if not ok or not text.strip():
                return
            parts = text.strip().split(None, 1)
            try:
                hz = int(round(float(parts[0]) * 1e6))
            except ValueError:
                self._say("Type a frequency in MHz, such as 145.5")
                return
            name = parts[1] if len(parts) > 1 else ""
            good, msg, _ = add_favourite(self._doc, name, hz, favourites.guess_mode(hz / 1e6))
            if good:
                self._save()
            self._say(msg)
            self.refresh()

        def _rename(self):
            row = self._current_row()
            if row is None:
                return
            if row["stations"]:
                self._say("Remembered stations are renamed on the SDR tab")
                return
            text, ok = QInputDialog.getText(self, "Rename", "New name:", text=row["label"])
            if not ok:
                return
            good, msg, _ = rename_favourite(self._doc, row["gid"], row["index"], text.strip())
            if good:
                self._save()
            self._say(msg)
            self.refresh()

        def _remove(self):
            row = self._current_row()
            if row is None:
                return
            if row["stations"]:
                self._say("Remembered stations are managed on the SDR tab")
                return
            if row["range"]:
                self._say("A band's channels cannot be removed one by one; delete the group in the SDR tab")
                return
            good, msg, _ = remove_favourite(self._doc, row["gid"], row["index"])
            if good:
                self._save()
            self._say(msg)
            self.refresh()

        # ---- tab lifecycle
        def activate(self):
            self._load()
            self.refresh()
            self.timer.start(TICK_MS)

        def deactivate(self):
            self.timer.stop()

    panel = Favourites()
    return panel, panel.activate, panel.deactivate


# =================================================================================================
# WIRING (for the shared-file registration pass, not done here so no existing file is edited)
# -------------------------------------------------------------------------------------------------
# 1. Register beside the Radio tab in ops_gui/app.py, the eager way (this panel has a lifecycle, so it
#    belongs in self.pages like SDR and Radio, not in page_factories):
#        from . import favourites_panel
#        fav_widget, self.favourites_on, self.favourites_off = favourites_panel.build_panel(self, Switch)
#        self.pages[favourites_panel.TAB] = fav_widget
#    Gate the tab behind win.flag("favourites_on") (default off) and drive favourites_on()/favourites_off()
#    from the currentChanged handler exactly like radio_on()/radio_off(), so the slow refresh timer only
#    runs while the tab is showing.
# 2. Add the Platform Settings toggle "favourites_on" (default off) in the relevant settings_*.py, and the
#    tab to ops_gui/resources.CONSUMERS as Favourites: Need() (it needs no hardware and no engine).
# 3. Icon and help: data.TAB_ICONS["Favourites"] = "notes" (reusing the existing notes bitmap) and
#    helpview.TAB_PURPOSE["Favourites"] = "Open your saved frequencies, channels and places."
# 4. Both skins, for free: every colour is read live from style.TOKENS[theme()] in refresh(), which the
#    Spectral switch rewrites in place, so the list repaints in the Spectral palette with no code here.
