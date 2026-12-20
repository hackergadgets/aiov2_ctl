"""The Favourites tab: a grouped view of saved items, with open, add, remove and rename.

This is the friendly front end over ops_agent.favourites, the shared store of saved frequencies,
channels and places (receive only: a frequency here is something to listen to, nothing keys a
transmitter). It shows saved items by group and, on "Open", hands the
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
from copy import deepcopy

from ops_agent import favourites

TAB = "Favourites"
TICK_MS = 1000              # how often the list refreshes in the live palette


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
    from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHeaderView, QHBoxLayout,
                                 QInputDialog, QLabel, QTableWidget, QTableWidgetItem,
                                 QVBoxLayout, QWidget)

    from . import style
    from . import sdr_stations
    from .ace_controls import DepthButton

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    class Favourites(QWidget):
        def __init__(self):
            super().__init__()
            from . import place_fingerprint
            self.rf = place_fingerprint.install(win, win.notifier) if hasattr(win, "notifier") else None
            self._doc = None
            self._rows = []
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self._build()

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(12, 8, 12, 8)
            root.setSpacing(6)

            self.heading = QLabel("Saved frequencies, channels and places")
            root.addWidget(self.heading)

            keys = QHBoxLayout()
            keys.addWidget(QLabel("Group"))
            self.groups = QComboBox()
            self.groups.addItem("All groups")
            self.groups.setMinimumWidth(200)
            self.groups.currentIndexChanged.connect(self.refresh)
            keys.addWidget(self.groups, 1)
            keys.addStretch(1)
            for text, slot in (("Open", self._go), ("Add frequency", self._add),
                               ("Import", self._import), ("Scan range", self._scan_range),
                               ("Rename", self._rename), ("Remove", self._remove)):
                b = DepthButton(text)
                b.setProperty("aceCompact", True)
                b.setMinimumWidth(120 if text == "Add frequency" else 84)
                b.clicked.connect(slot)
                keys.addWidget(b)
                if text == "Scan range":
                    self.scan_button = b
                    b.setEnabled(False)
                    b.setToolTip("Scan the selected saved range in SDR")
            self.rf_button = DepthButton("Learn RF")
            self.rf_button.setProperty("aceCompact", True)
            self.rf_button.clicked.connect(self._toggle_rf)
            self.rf_button.setEnabled(False)
            keys.addWidget(self.rf_button)
            root.addLayout(keys)

            self.list = QTableWidget(0, 4)
            self.list.setHorizontalHeaderLabels(("Name", "Frequency / location", "Group", "Open in"))
            self.list.verticalHeader().hide()
            self.list.verticalHeader().setDefaultSectionSize(32)
            self.list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.list.setAlternatingRowColors(True)
            self.list.setShowGrid(False)
            header = self.list.horizontalHeader()
            header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
            self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.list.itemActivated.connect(lambda _=None: self._go())
            self.list.itemSelectionChanged.connect(self._update_scan_button)
            root.addWidget(self.list, 1)

            self.note = QLabel("")
            self.note.setWordWrap(True)
            root.addWidget(self.note)

        # ---- store
        def _load(self):
            self._doc = favourites.load()
            return self._doc

        def _save(self, edited):
            try:
                favourites.save(edited)
            except OSError as exc:
                # A failed directory sync can leave the new file visible.
                # Show what is actually there without retrying the edit.
                try:
                    self._load()
                except OSError:
                    pass
                self.refresh()
                self._say(f"Could not confirm save. {exc}")
                return False
            self._doc = edited
            return True

        def _current_row(self):
            i = self.list.currentRow()
            return self._rows[i] if 0 <= i < len(self._rows) else None

        def _range_group(self):
            row = self._current_row()
            gid = self.groups.currentData() or (row.get("gid") if row else None)
            group = favourites.group(self._doc, gid) if self._doc else None
            return group if group and group["kind"] == "range" else None

        def _rf_place(self, item):
            return next((p for p in self.rf.store.places if
                         (p["lat"], p["lon"]) == (item["lat"], item["lon"])), None)

        def _toggle_rf(self):
            from PyQt6.QtWidgets import QMessageBox
            row = self._current_row()
            if not self.rf or not row or row["kind"] != "place":
                return
            item = row["item"]
            place = self._rf_place(item)
            prompt = ("Forget this place's local radio summary?" if place else
                      "Save local Wi-Fi and Bluetooth identifiers, names and SDR levels here? "
                      "Only existing readings are used. No radios will be started.")
            choice = QMessageBox.StandardButton
            if QMessageBox.question(self, "RF summary", prompt, choice.Yes | choice.No, choice.No) != choice.Yes:
                return
            try:
                if place:
                    self.rf.store.forget(place)
                elif self.rf.store.near(item["lat"], item["lon"]):
                    self._say("Another RF summary already covers this place.")
                    return
                else:
                    self.rf.store.save_place(item["lat"], item["lon"], row["label"])
            except (OSError, ValueError) as err:
                self._say(str(err))
                return
            self._say("RF summary removed." if place else "Learning on arrival. Keep GPS on.")
            self._update_scan_button()

        def _update_scan_button(self):
            row = self._current_row()
            visible = bool(self.rf and row and row["kind"] == "place")
            self.rf_button.setEnabled(visible)
            if visible:
                self.rf_button.setText("Forget RF" if self._rf_place(row["item"]) else "Learn RF")
            self.scan_button.setEnabled(self._range_group() is not None)

        def _say(self, text):
            self.note.setText(text or "")
            self.note.setStyleSheet("color: %s;" % tok()["muted"])

        # ---- paint / list
        def refresh(self):
            if self._doc is None:
                self._load()
            rows = display_rows(self._doc)
            groups = {row.get("gid"): row["group"] for row in rows}
            selected_group = self.groups.currentData()
            options = [("All groups", None)] + [(name, gid) for gid, name in groups.items()]
            if options != [(self.groups.itemText(i), self.groups.itemData(i))
                           for i in range(self.groups.count())]:
                self.groups.blockSignals(True)
                self.groups.clear()
                for name, gid in options:
                    self.groups.addItem(name, gid)
                self.groups.setCurrentIndex(max(0, self.groups.findData(selected_group)))
                self.groups.blockSignals(False)

            selected_group = self.groups.currentData()
            visible = [row for row in rows if selected_group is None or row.get("gid") == selected_group]
            if visible != self._rows:
                keep = self.list.currentRow()
                self._rows = visible
                self.list.setRowCount(len(visible))
                for i, row in enumerate(visible):
                    it = row.get("item", {})
                    if row.get("kind") == "place":
                        detail = "%.5f, %.5f" % (it["lat"], it["lon"])
                    elif "f" in it:
                        detail = "%s  %s" % (favourites.fmt_mhz(it["f"]), it.get("m", "").upper())
                    else:
                        detail = ""
                    for col, value in enumerate((row["label"], detail, row["group"], row.get("target", ""))):
                        cell = QTableWidgetItem(value)
                        cell.setToolTip(value)
                        self.list.setItem(i, col, cell)
                if visible:
                    self.list.selectRow(min(max(keep, 0), len(visible) - 1))
            self._update_scan_button()

            t = tok()
            sheet = (
                "QTableWidget { background: %(field)s; alternate-background-color: %(row)s;"
                " color: %(text)s; border: 1px solid %(border)s; border-image: none; }"
                "QTableWidget::item { padding: 2px 6px; border: none; }"
                "QTableWidget::item:selected { background: %(accent)s; color: %(ink)s; }"
                "QHeaderView::section { background: %(card)s; color: %(muted)s;"
                " border: none; padding: 4px 6px; }"
                % dict(t, ink=style.readable_text(t["accent"])))
            if self.list.styleSheet() != sheet:
                self.list.setStyleSheet(sheet)
            self.heading.setStyleSheet("color: %s;" % t["muted"])
            self.note.setStyleSheet("color: %s;" % t["muted"])
            if not rows and not self.note.text():
                self._say("Nothing saved yet. Add a frequency, or save one from the SDR or Radio tab.")

        # ---- actions
        def _import(self):
            path, _ = QFileDialog.getOpenFileName(
                self, "Import bookmarks or favourites", "",
                "Bookmarks (*.json *.csv);;All files (*)")
            if not path:
                return
            try:
                doc = favourites.load()
                count, names = favourites.merge_import(doc, path)
                if count:
                    favourites.save(doc)
            except (OSError, ValueError, TypeError, AttributeError, OverflowError):
                self._say("Could not import that bookmark file.")
                return
            self._doc = doc
            self.refresh()
            if count:
                self.groups.setCurrentIndex(max(0, self.groups.findData(doc["groups"][-count]["id"])))
                self._say("Imported %d group(s): %s" % (count, ", ".join(names)))
            else:
                self._say("No new groups imported. Check the file or available group space.")

        def _scan_range(self):
            group = self._range_group()
            if group is None:
                return
            page = (getattr(win, "pages", {}) or {}).get("SDR")
            if page is None or "SDR" not in getattr(win, "names", ("SDR",)):
                # Hidden because the SDR rail is off: ask the usual question, then scan once the tab is up.
                opener = getattr(win, "open_tab", None)
                if page is None or not callable(opener) or not opener("SDR", self._scan_range):
                    self._say("The SDR tab is not available, so the range cannot be scanned.")
                return
            # Use the normal tab navigation so the receiver is acquired through app arbitration.
            if hasattr(win, "goto"):
                win.goto(win.names.index("SDR"))
            elif hasattr(win, "show_page"):
                win.show_page("SDR")
            elif hasattr(win, "select_tab"):
                win.select_tab("SDR")

            def start():
                if hasattr(win, "current_name") and win.current_name() != "SDR":
                    return
                if getattr(win, "_handoff_pending", False):
                    return
                _, message = sdr_stations.start_range_scan(page, group)
                self._say(message)
                page.say(message)

            if page.starting and page.sdr is None:
                activation = page._activation

                def ready():
                    if (page._activation != activation or
                            (hasattr(win, "current_name") and win.current_name() != "SDR")):
                        return
                    if page.starting:
                        QTimer.singleShot(100, ready)
                    else:
                        start()

                QTimer.singleShot(100, ready)
                self._say("Waiting for the SDR receiver to start.")
            else:
                start()

        def _open_tab(self, target, then):
            """Show `target` and run `then` once it is showing. True when it opened, or will after a confirmed
            rail-on (win.open_tab asks the usual question for a tab hidden by its rail)."""
            opener = getattr(win, "open_tab", None)
            if callable(opener):
                return bool(opener(target, then))
            names = getattr(win, "names", None)
            if callable(getattr(win, "goto", None)) and names is not None:
                if target not in names:
                    return False
                win.goto(names.index(target))
            elif hasattr(win, "show_page"):
                win.show_page(target)
            elif hasattr(win, "select_tab"):
                win.select_tab(target)
            else:
                return False
            then()
            return True

        def _when_ready(self, page, target, tune, tries=50):
            """Run `tune` once the tab's receiver exists: the shared engine starts as its tab opens."""
            if hasattr(win, "current_name") and win.current_name() != target:
                return
            if target == "SDR":
                ready = bool(getattr(page, "sdr", True))
            else:
                radio = getattr(page, "radio", None)
                ready = not callable(radio) or radio() is not None
            if ready:
                tune()
                self._say("Opened in %s" % target)
            elif tries > 0:
                self._say("Waiting for the receiver to start.")
                QTimer.singleShot(200, lambda: self._when_ready(page, target, tune, tries - 1))
            else:
                self._say("The receiver did not start, so nothing was tuned.")

        def _go(self):
            row = self._current_row()
            if row is None:
                return
            target = row["target"]
            it = row["item"]
            try:
                if target == "Map":
                    where = (float(it.get("lat")), float(it.get("lon")))
                else:
                    mhz = float(it.get("f") or 0) / 1e6
            except (TypeError, ValueError, AttributeError):
                self._say("That item could not be opened")
                return

            def arrive():
                page = (getattr(win, "pages", {}) or {}).get(target)    # Map is only built once it is opened
                if target == "Radio" and hasattr(page, "tune_ghost_fm"):
                    page.tune_ghost_fm(mhz)
                elif target in ("SDR", "Radio") and hasattr(page, "jump_to"):
                    self._when_ready(page, target, lambda: page.jump_to(mhz))
                    return
                elif target == "Map" and hasattr(page, "go_to"):
                    page.go_to(*where)
                else:
                    self._say("Opened %s, but it cannot be set from here" % target)
                    return
                self._say("Opened in %s" % target)

            if not self._open_tab(target, arrive):
                self._say("The %s tab is not available just now" % target)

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
            edited = deepcopy(self._doc)
            good, msg, _ = add_favourite(edited, name, hz, favourites.guess_mode(hz / 1e6))
            if good:
                if not self._save(edited):
                    return
                if self.groups.currentData() not in (None, "fav"):
                    self.groups.setCurrentIndex(0)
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
            edited = deepcopy(self._doc)
            good, msg, _ = rename_favourite(edited, row["gid"], row["index"], text.strip())
            if good and not self._save(edited):
                return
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
            if self.rf and row["kind"] == "place" and self._rf_place(row["item"]):
                self._say("Choose Forget RF before removing this place.")
                return
            edited = deepcopy(self._doc)
            good, msg, _ = remove_favourite(edited, row["gid"], row["index"])
            if good and not self._save(edited):
                return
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
