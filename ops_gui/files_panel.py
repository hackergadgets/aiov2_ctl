"""The Files and notes tab: browse the operator's own captures and notes, open, rename, delete and jot.

This is the friendly front end over ops_agent.files_store.FilesStore, the one shared guard over the SDR
recordings, satellite passes, rtl_433 sensor logs, Flock sightings, sub-GHz captures and a notes folder.
It lists a chosen folder newest first, opens a text file to read it, renames or deletes (shreds) a file,
and writes a quick note into the notes folder. Every path goes through the store's safe_path guard, so a
name with .. in it, an absolute path or a link pointing out is refused before anything is touched.

Deleting shreds: the store overwrites the file and then unlinks it. On flash that is hygiene, not a
forensic wipe; the wording the store returns says so and the tab shows it.

The pure helpers below (fmt_bytes, fmt_when, entry_label, folder_rows, file_rows, openable, save_note,
rename_file, delete_file) carry no Qt, so they load and test without a screen. All the colours and fonts
are read live from ops_gui.style.TOKENS for the current theme and style.good_colour(theme()), so the list
repaints in the Spectral palette the moment the skin switches, with no change here. The tab is gated
behind the win.flag("files_notes_on") Settings toggle and defaults off, so leaving it off changes nothing.

See build_panel's docstring and the module-level WIRING note for exactly how the app registers this.
"""
import os
import threading
import time

from ops_agent import wardrive16
from ops_agent.files_store import VAULT_KEY, Denied, FilesStore, FLASH_WARNING, NOTE_SUFFIX, clean_note_name, default_roots
from ops_agent.vault import AGE_HINT, Vault, VaultError

TAB = "Files"
TICK_MS = 2000             # how often the list re-reads the folder and repaints in the live palette
SAT_KEY = "satpass"        # where SatDump writes a pass: one folder per pass, its pictures inside
SURVEY_KEY = "survey"      # the wardrive / survey logs, the same folder ops_agent.wardrive16 writes to
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
RECORDING_FRESH_S = 90.0   # a pass folder written to this recently is still being recorded or decoded
PICTURE_DEPTH = 3          # how deep inside a pass folder to look for pictures (SatDump nests per channel)
LOOSE = "Loose pictures"   # the group for pictures saved straight into the satellite folder


# ---- pure helpers (no Qt): what the tests cover ---------------------------------------------------

def store_roots(roots=None):
    """The folders this tab browses: the shared store's own, plus the survey logs folder, so the Survey log
    screen can send you straight to its files through this one browser rather than a second one."""
    out = dict(roots or default_roots())
    out.setdefault(SURVEY_KEY, (wardrive16.captures_dir(), "Survey and wardrive logs", False))
    return out


def fmt_bytes(n):
    """A short, friendly size: '0 bytes', '820 bytes', '12 KB', '3.4 MB'."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "0 bytes"
    if n < 1024:
        return "%d bytes" % n
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024.0
        if n < 1024 or unit == "TB":
            return ("%.0f %s" if n >= 10 else "%.1f %s") % (n, unit)
    return "%.1f TB" % n


def fmt_when(mtime, now=None):
    """How long ago a file was last touched, as a plain phrase: 'just now', '5 min ago', '2 h ago',
    '3 days ago', else a date. Pure, so the list and the tests format a time the same way."""
    now = time.time() if now is None else now
    try:
        delta = float(now) - float(mtime)
    except (TypeError, ValueError):
        return ""
    if delta < 60:
        return "just now"
    if delta < 3600:
        return "%d min ago" % int(delta // 60)
    if delta < 86400:
        return "%d h ago" % int(delta // 3600)
    if delta < 7 * 86400:
        return "%d days ago" % int(delta // 86400)
    return time.strftime("%Y-%m-%d", time.localtime(mtime))


def entry_label(entry, now=None):
    """One friendly line for a listing entry: its name, then size or 'folder', then how long ago."""
    entry = entry or {}
    name = str(entry.get("name") or "")
    if entry.get("dir"):
        size = "folder"
    else:
        size = fmt_bytes(entry.get("bytes"))
    bits = [name, size, fmt_when(entry.get("mtime"), now)]
    if entry.get("note"):
        bits.append("has a note")
    return "  -  ".join(b for b in bits if b)


def folder_rows(store):
    """The folders to choose from, as rows: {key, what, files, bytes, writable, there, label}.

    Reads store.summary(), so it shows every root the store knows and whether it exists on disk yet.
    """
    rows = []
    for s in store.summary():
        count = "%d file%s" % (s["files"], "" if s["files"] == 1 else "s")
        label = "%s  -  %s, %s" % (s["what"], count, fmt_bytes(s["bytes"]))
        if not s["there"]:
            label = "%s  -  nothing saved here yet" % s["what"]
        rows.append({**s, "label": label})
    return rows


def file_rows(store, key, now=None):
    """A folder's files as display rows, newest first: {name, dir, bytes, mtime, text, note, label}."""
    rows = []
    try:
        entries = store.listing(key)
    except Denied:
        return rows
    for e in entries:
        rows.append({**e, "label": entry_label(e, now)})
    return rows


def openable(entry):
    """Whether an entry can be opened to read here: a text file, not a folder."""
    entry = entry or {}
    return bool(entry.get("text")) and not entry.get("dir")


def save_note(store, name, text):
    """Write a quick note into the notes folder. Returns (ok, message, saved_name)."""
    try:
        saved = store.write_note(name, text)
    except Denied as exc:
        return (False, str(exc), None)
    except OSError as exc:
        return (False, "it could not be saved: %s" % str(exc)[:60], None)
    return (True, "Saved as %s" % saved, saved)


def rename_file(store, key, old_name, new_name):
    """Rename one file within a folder, through the store's path guard. Returns (ok, message, new_name).

    Both the old and the new name are resolved with the store's safe_path, so a name that reaches
    outside the folder is refused and nothing is touched. Folders are not renamed here.
    """
    new = str(new_name or "").strip()
    if not new:
        return (False, "Type a new name.", None)
    try:
        src = store.safe_path(key, old_name)
        dst = store.safe_path(key, new)
    except Denied as exc:
        return (False, str(exc), None)
    if os.path.isdir(src):
        return (False, "Folders cannot be renamed here.", None)
    if not os.path.exists(src):
        return (False, "That file is already gone.", None)
    if os.path.lexists(dst) or os.path.lexists(dst + NOTE_SUFFIX):
        return (False, "A file with that name is already there.", None)
    try:
        attached = os.path.lexists(src + NOTE_SUFFIX)
        if attached:
            old_note = store.safe_path(key, old_name + NOTE_SUFFIX)
            new_note = store.safe_path(key, new + NOTE_SUFFIX)
            if not os.path.isfile(old_note):
                raise Denied("The field note is not a file.")
            os.rename(old_note, new_note)
        try:
            os.rename(src, dst)
        except OSError:
            if attached:
                os.rename(new_note, old_note)
            raise
    except (Denied, OSError) as exc:
        return (False, "it could not be renamed: %s" % str(exc)[:60], None)
    return (True, "Renamed to %s" % os.path.basename(dst), os.path.basename(dst))


def delete_file(store, key, name):
    """Shred (overwrite and delete) one file through the store. Returns (ok, message, result)."""
    try:
        result = store.shred(key, name)
    except (Denied, OSError) as exc:
        return (False, str(exc), None)
    return (True, result.get("note") or "Deleted.", result)


def vault_state(vault):
    """The vault's one line state for the label: (text, unlocked)."""
    s = vault.status()
    if not s["age"]:
        return ("Vault unavailable: install age", False)
    count = "%d file%s" % (s["files"], "" if s["files"] == 1 else "s")
    return (("Vault unlocked, %s" if s["unlocked"] else "Vault locked, %s") % count, s["unlocked"])


def unlock_vault(vault, store, passphrase):
    """Unlock and show the vault as a folder. Returns (ok, message)."""
    try:
        vault.unlock(passphrase)
    except VaultError as exc:
        return (False, str(exc))
    except OSError as exc:
        return (False, "the vault could not be opened: %s" % str(exc)[:60])
    store.register_vault(vault.work_dir)
    return (True, "Vault unlocked. It locks again when you lock it or close the app.")


def lock_vault(vault, store):
    """Encrypt changes and shred the plaintext, then hide the Vault folder. Returns (ok, message)."""
    try:
        done = vault.lock()
    except VaultError as exc:
        return (False, "The vault is still unlocked: %s" % exc)
    except OSError as exc:
        return (False, "The vault is still unlocked: %s" % str(exc)[:60])
    store.unregister_vault()
    return (True, "Vault locked: %d saved, %d removed, plaintext shredded." % (done["saved"], done["removed"]))


def move_to_vault(vault, store, key, name):
    """Encrypt one file from folder `key` into the vault and shred the original. Returns (ok, message)."""
    if key == VAULT_KEY:
        return (False, "That file is already in the vault.")
    try:
        p = store.safe_path(key, name)
        result = vault.add(p)
    except (Denied, VaultError) as exc:
        return (False, str(exc))
    except OSError as exc:
        return (False, "it could not be moved: %s" % str(exc)[:60])
    tail = "" if result["overwritten"] else " The original could not be overwritten first."
    return (True, "Moved %s into the vault.%s" % (result["name"], tail))


def is_survey_log(key, row):
    """Whether a listed file is a saved wardrive or Bluetooth log, which has positions in it."""
    return key == SURVEY_KEY and not row.get("dir") and row["name"].endswith(".wigle.csv")


def is_picture(name):
    return os.path.splitext(str(name or ""))[1].lower() in IMAGE_EXT


def _pictures_under(base, depth=PICTURE_DEPTH):
    """(pictures, newest mtime) under a pass folder, pictures sorted by path so the order is stable."""
    pics, newest = [], 0.0
    base_depth = base.rstrip(os.sep).count(os.sep)
    for here, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        if here.count(os.sep) - base_depth >= depth:
            dirs[:] = []
        for f in files:
            p = os.path.join(here, f)
            if os.path.islink(p):
                continue
            try:
                newest = max(newest, os.stat(p).st_mtime)
            except OSError:
                continue
            if is_picture(f) and not f.startswith("."):
                pics.append(p)
    return sorted(pics), newest


def picture_groups(store, key=SAT_KEY, now=None, fresh_s=RECORDING_FRESH_S):
    """The satellite pictures, grouped by pass, newest pass first.

    Each pass is one folder in the store's satellite root (SatDump's output folder for that pass); pictures
    saved loose in the root form one more group. Every path is resolved through the store's safe_path guard.
    Each group is {name, pictures (absolute paths), mtime, recording}; recording is True while the folder is
    still being written to (the pass is being recorded or SatDump is still making its pictures). A pass folder
    with no pictures yet is kept, so a recording pass shows up before its first picture."""
    now = time.time() if now is None else now
    groups, loose = [], []
    try:
        entries = store.listing(key)
    except Denied:
        return []
    for e in entries:
        try:
            p = store.safe_path(key, e["name"])
        except Denied:
            continue
        if e.get("dir"):
            pics, newest = _pictures_under(p)
            newest = max(newest, e.get("mtime") or 0.0)
            groups.append({"name": e["name"], "pictures": pics, "mtime": newest,
                           "recording": (now - newest) < fresh_s})
        elif is_picture(e["name"]):
            loose.append((e.get("mtime") or 0.0, p))
    if loose:
        loose.sort()
        groups.append({"name": LOOSE, "pictures": [p for _m, p in loose], "mtime": loose[-1][0],
                       "recording": False})
    groups.sort(key=lambda g: (-g["mtime"], g["name"]))
    return groups


def step_index(index, count, delta):
    """The next index on from `index` by `delta`, wrapping round; 0 when there is nothing to step through."""
    if count <= 0:
        return 0
    return (int(index) + int(delta)) % count


def open_folder(win, key):
    """Jump to this Files tab showing folder `key`. Returns (ok, message): not ok when the Files tab is not
    switched on, so the caller can say where the files are instead."""
    names = list(getattr(win, "names", None) or ())
    page = (getattr(win, "pages", None) or {}).get(TAB)
    if page is None or TAB not in names or not hasattr(page, "show_folder"):
        return (False, "Switch the Files tab on in Settings to browse these files.")
    if not page.show_folder(key):
        return (False, "The Files tab has no such folder.")
    win.goto(names.index(TAB))
    return (True, "")


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    `win` is the main window. The tab owns the shared FilesStore and a slow refresh timer; activate()
    reads the folder and starts the timer, deactivate() stops it (idempotent). Qt is imported here so the
    pure helpers above load without a screen.
    """
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QComboBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
                                 QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

    from . import coverage, style

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    class Files(QWidget):
        started = pyqtSignal(object, object)       # a survey log's identity, and the position it starts at or None

        def __init__(self):
            super().__init__()
            self._start = (None, None)             # the last log read for its first position, and that position
            self._reading = None
            self.started.connect(self._got_start)
            self.store = FilesStore(store_roots())
            self.vault = Vault()
            self._folders = []
            self._rows = []
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self._build()

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(14, 14, 14, 14)
            root.setSpacing(10)

            top = QHBoxLayout()
            self.heading = QLabel("Your captures and notes")
            top.addWidget(self.heading)
            top.addStretch(1)
            self.folder = QComboBox()
            self.folder.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.folder.currentIndexChanged.connect(lambda _=0: self._folder_changed())
            top.addWidget(self.folder)
            root.addLayout(top)

            self.list = QListWidget()
            self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.list.itemActivated.connect(lambda _=None: self._open())
            self.list.currentRowChanged.connect(lambda _=0: self._preview())
            root.addWidget(self.list, 2)

            self.view = QPlainTextEdit()
            self.view.setReadOnly(True)
            self.view.setPlaceholderText("Open a text file to read it here.")
            root.addWidget(self.view, 1)

            self.near = QLabel("")                  # where the chosen survey log starts, while Together is on (#557)
            self.near.setWordWrap(True)
            self.near.hide()
            root.addWidget(self.near)

            self.note = QLabel("")
            self.note.setWordWrap(True)
            root.addWidget(self.note)

            keys = QHBoxLayout()
            for text, slot in (("Open", self._open), ("Rename", self._rename),
                               ("Delete", self._delete), ("Field note", self._field_note), ("New note", self._new_note)):
                b = QPushButton(text)
                b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                b.clicked.connect(slot)
                keys.addWidget(b)
            keys.addStretch(1)
            root.addLayout(keys)

            # The vault row: reachable with the arrow keys and pressed with Enter, so no tapping is needed.
            vault_keys = QHBoxLayout()
            self.vault_label = QLabel("")
            vault_keys.addWidget(self.vault_label)
            vault_keys.addStretch(1)
            self.vault_buttons = {}
            for text, slot in (("Unlock vault", self._unlock), ("Lock vault", self._lock),
                               ("Move to vault", self._move_to_vault)):
                b = QPushButton(text)
                b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                b.setAutoDefault(True)
                b.clicked.connect(slot)
                vault_keys.addWidget(b)
                self.vault_buttons[text] = b
            root.addLayout(vault_keys)
            self._vault_paint()

        # ---- helpers
        def _current_key(self):
            i = self.folder.currentIndex()
            return self._folders[i]["key"] if 0 <= i < len(self._folders) else None

        def _current_row(self):
            i = self.list.currentRow()
            return self._rows[i] if 0 <= i < len(self._rows) else None

        def _say(self, text):
            self.note.setText(text or "")
            self.note.setStyleSheet("color: %s;" % tok()["muted"])

        def _folder_changed(self):
            self.view.clear()
            self.refresh()

        # ---- paint / list
        def _load_folders(self):
            self._folders = folder_rows(self.store)
            keep = self.folder.currentIndex()
            self.folder.blockSignals(True)
            self.folder.clear()
            for f in self._folders:
                self.folder.addItem(f["what"], f["key"])
            if 0 <= keep < self.folder.count():
                self.folder.setCurrentIndex(keep)
            self.folder.blockSignals(False)

        def refresh(self):
            if not self._folders:
                self._load_folders()
            key = self._current_key()
            selected = self._current_row()
            self._rows = file_rows(self.store, key) if key else []
            keep = next((i for i, row in enumerate(self._rows) if selected and row["name"] == selected["name"]), 0)
            self.list.clear()
            for row in self._rows:
                self.list.addItem(QListWidgetItem(row["label"]))
            if self._rows:
                self.list.setCurrentRow(min(max(keep, 0), len(self._rows) - 1))
            self._paint()
            if key and not self._rows:
                self._say("Nothing saved in this folder yet.")

        def _paint(self):
            t = tok()
            self.setStyleSheet(
                "QListWidget, QPlainTextEdit { background: %s; color: %s; border: 1px solid %s; }"
                "QListWidget::item:selected { background: %s; color: %s; }"
                % (t["field"], t["text"], t["border"], t["accent"], t["bg"]))
            self.heading.setStyleSheet("color: %s;" % t["muted"])
            self.note.setStyleSheet("color: %s;" % t["muted"])   # keep the notification in step with the skin
            self._vault_paint()

        def _name_start(self):
            """The nearest place to the start of the chosen wardrive log, from the lists on the uConsole."""
            from .together_views import beside
            row, key, near = self._current_row(), self._current_key(), ""
            if row is not None and is_survey_log(key, row) and getattr(win, "together_on", False):
                which = row["name"], row["bytes"], row["mtime"]
                if self._start[0] == which:
                    near = beside(win, *self._start[1], self._name_start) if self._start[1] else ""
                elif self._reading is None:
                    self._read_start(which)
            self.near.setText(f"Started near {near}." if near else "")
            self.near.setVisible(bool(near))

        def _read_start(self, which):
            try:
                path = self.store.safe_path(SURVEY_KEY, which[0])
            except Denied:
                return
            self._reading = which

            def work():
                start = coverage.log_start(path)
                try:
                    self.started.emit(which, start)
                except RuntimeError:               # the app has closed since
                    pass

            threading.Thread(target=work, daemon=True).start()

        def _got_start(self, which, start):
            self._reading, self._start = None, (which, start)
            self._name_start()

        def _preview(self):
            self._name_start()
            row = self._current_row()
            if row is None or not openable(row):
                self.view.clear()
                return
            key = self._current_key()
            try:
                self.view.setPlainText(self.store.read_text(key, row["name"]))
            except Denied as exc:
                self.view.clear()
                self._say(str(exc))

        # ---- actions
        def _open(self):
            row = self._current_row()
            if row is None:
                return
            if not openable(row):
                self._say("That is not a text file, so it cannot be read here.")
                return
            self._preview()

        def _rename(self):
            row = self._current_row()
            key = self._current_key()
            if row is None or key is None:
                return
            text, ok = QInputDialog.getText(self, "Rename", "New name:", text=row["name"])
            if not ok:
                return
            good, msg, _ = rename_file(self.store, key, row["name"], text)
            self._say(msg)
            self.refresh()

        def _delete(self):
            row = self._current_row()
            key = self._current_key()
            if row is None or key is None:
                return
            if row.get("dir"):
                self._say("This removes files, not folders.")
                return
            def identity():
                path = self.store.safe_path(key, row["name"])
                note_path = path + NOTE_SUFFIX
                def stamp(name):
                    st = os.stat(name, follow_symlinks=False)
                    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns
                return stamp(path), stamp(note_path) if os.path.lexists(note_path) else None

            try:
                before = identity()
            except (Denied, OSError) as exc:
                self._say(str(exc))
                return
            target = row["name"] + (" and its field note" if before[1] else "")
            choice = QMessageBox.StandardButton
            if QMessageBox.question(self, "Delete file", f"Delete {target}?\n\n{FLASH_WARNING}",
                                    choice.Yes | choice.No, choice.No) != choice.Yes:
                return
            try:
                if identity() != before:
                    self._say("The selection changed. Review it before deleting.")
                    return
            except (Denied, OSError) as exc:
                self._say(str(exc))
                return
            good, msg, _ = delete_file(self.store, key, row["name"])
            self.view.clear()
            self.refresh()
            self._say(msg)

        def _field_note(self):
            key, row = self._current_key(), self._current_row()
            if not row or row["dir"] or key == "notes" or row["name"].endswith(NOTE_SUFFIX):
                self._say("Select a capture for a field note.")
                return
            name = row["name"]
            try:
                previous = self.store.read_field_note(key, name)
                text, ok = QInputDialog.getMultiLineText(self, "Field note", name, previous)
                if not ok or not text.strip():
                    return
                self.store.write_field_note(key, name, text)
            except (Denied, OSError) as exc:
                self._say("Could not save field note: %s" % exc)
                return
            self.refresh()
            self._say("Field note saved beside %s" % name)

        def _new_note(self):
            name, ok = QInputDialog.getText(self, "New note", "A name for the note:")
            if not ok:
                return
            text, ok = QInputDialog.getMultiLineText(self, "New note", "What would you like to jot?")
            if not ok or not text.strip():
                self._say("Nothing was written, so no note was saved.")
                return
            good, msg, saved = save_note(self.store, name or clean_note_name(""), text)
            self._say(msg)
            if good:
                for i, f in enumerate(self._folders):
                    if f["key"] == "notes":
                        self.folder.setCurrentIndex(i)
                        break
            self.refresh()

        # ---- vault
        def _vault_paint(self):
            text, unlocked = vault_state(self.vault)
            self.vault_label.setText(text)
            self.vault_label.setStyleSheet("color: %s;" % (style.good_colour(theme()) if unlocked
                                                           else tok()["muted"]))
            self.vault_buttons["Unlock vault"].setEnabled(not unlocked)
            self.vault_buttons["Lock vault"].setEnabled(unlocked)
            self.vault_buttons["Move to vault"].setEnabled(unlocked)

        def _vault_changed(self, show_vault):
            self._folders = []
            self._load_folders()
            if show_vault:
                self.show_folder(VAULT_KEY)
            else:
                self.refresh()
            self._vault_paint()

        def _unlock(self):
            if not self.vault.age_ready():
                self._say(AGE_HINT)
                self._vault_paint()
                return
            text, ok = QInputDialog.getText(self, "Unlock vault", "Passphrase (a new vault uses this one):",
                                            QLineEdit.EchoMode.Password)
            if not ok:
                return
            if not os.path.exists(self.vault.vault_dir) and text:
                repeat, ok = QInputDialog.getText(self, "New vault", "Confirm passphrase:",
                                                 QLineEdit.EchoMode.Password)
                if not ok or repeat != text:
                    self._say("Passphrases did not match.")
                    return
            good, msg = unlock_vault(self.vault, self.store, text)
            text = None
            self._say(msg)
            if good:
                self._vault_changed(True)

        def lock_for_exit(self):
            if not self.vault.unlocked:
                return True
            good = self._lock()
            if not good:
                QMessageBox.warning(self, "Vault still open",
                                    "Could not save and lock the vault. Check Files before closing.")
            return good

        def _lock(self):
            self.view.clear()
            good, msg = lock_vault(self.vault, self.store)
            self._say(msg)
            if good:
                self._vault_changed(False)
            return good

        def _move_to_vault(self):
            row = self._current_row()
            key = self._current_key()
            if row is None or key is None:
                return
            if row.get("dir"):
                self._say("Only single files can be moved into the vault.")
                return
            choice = QMessageBox.StandardButton
            if QMessageBox.question(self, "Move to vault",
                                    f"Encrypt {row['name']} and remove the original? Stop recording first.\n\n{FLASH_WARNING}",
                                    choice.Yes | choice.No, choice.No) != choice.Yes:
                return
            good, msg = move_to_vault(self.vault, self.store, key, row["name"])
            self.view.clear()
            self._say(msg)
            self.refresh()
            self._vault_paint()

        def show_folder(self, key):
            """Choose folder `key` in the folder list (for another screen's "open logs"). False if unknown."""
            self._load_folders()
            for i, f in enumerate(self._folders):
                if f["key"] == key:
                    self.folder.setCurrentIndex(i)
                    self.refresh()
                    return True
            return False

        # ---- tab lifecycle
        def activate(self):
            self._load_folders()
            self.refresh()
            self.timer.start(TICK_MS)

        def deactivate(self):
            self.timer.stop()

    panel = Files()
    return panel, panel.activate, panel.deactivate


# =================================================================================================
# WIRING (for the shared-file registration pass, not done here so no existing file is edited)
# -------------------------------------------------------------------------------------------------
# 1. Register beside the Decoders tab in ops_gui/app.py, the eager way (this panel has a lifecycle, so it
#    belongs in self.pages like SDR, Radio and Favourites, not in page_factories):
#        from . import files_panel
#        files_widget, self.files_on, self.files_off = files_panel.build_panel(self, Switch)
#        self.pages[files_panel.TAB] = files_widget
#    Gate the tab behind win.flag("files_notes_on") (default off) and drive files_on()/files_off() from
#    the currentChanged handler exactly like radio_on()/radio_off(), so the slow refresh timer only runs
#    while the tab is showing.
# 2. Add the Platform Settings toggle "files_notes_on" (default off) in the relevant settings_*.py, and
#    the tab to ops_gui/resources.CONSUMERS as "Files": Need() (it needs no hardware and no engine).
# 3. Icon and help: data.TAB_ICONS["Files"] = "notes" (reusing the existing notes bitmap) and
#    helpview.TAB_PURPOSE["Files"] = "Browse your saved captures and notes, and jot a quick note."
# 4. Both skins, for free: every colour is read live from style.TOKENS[theme()] in _paint(), which the
#    Spectral switch rewrites in place, so the list repaints in the Spectral palette with no code here.
