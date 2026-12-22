"""
The Library tab (#537): the books on this device, and a reader for them that needs no network.

The shelf lists what ops_agent.library finds. Opening a book shows it in one text view: text, Markdown, EPUB pages
and Kiwix articles as flowing words, and a PDF page as a picture in the same view, so up and down scroll every kind
of book the same way. A book opens where it was left.

Files are read, searched and drawn on a worker thread, one job at a time, so a slow card never freezes the app. The
view refuses to load anything a page asks for, so opening a book cannot reach the network or another file.
"""
import os
import threading

from ops_agent import library, library_pdf, library_zim

TAB = "Library"
SETTING = "library_on"
SAVE_MS = 1200                          # after the last scroll, so a long read is not a write for every line
DARK, LIGHT = ("#101216", "#cfd3d8", "#7fb4ff"), ("#ffffff", "#1b1f24", "#0b57a4")      # paper, ink, link
EMPTY = ("No books found yet. Put PDF, EPUB, text, Markdown or Kiwix (.zim) files in Books, Documents, Downloads or "
         "Kiwix in your home folder, or add a folder in Settings > Platform.")


def wanted(settings):
    return bool((settings or {}).get(SETTING))


def row_text(book, place=None):
    """The two lines a book has on the shelf."""
    facts = [library.KIND_NAMES[book.kind], library.size_text(book.size), library.left_at(book.kind, place)]
    return f"{book.title}\n{'  ·  '.join(f for f in facts if f)}"


def missing_notes(books, pdf_ready, zim_ready):
    """What the shelf says about books it can list but not open: one plain line for each package that is absent."""
    kinds = {b.kind for b in books}
    return ([library_pdf.MISSING] if "pdf" in kinds and not pdf_ready else []) + \
        ([library_zim.MISSING] if "zim" in kinds and not zim_ready else [])


def shelf_note(books, shown, stopped, notes):
    if not books:
        return EMPTY
    count = f"{len(books)} book{'' if len(books) == 1 else 's'}"
    if shown != len(books):
        count = f"{shown} of {count}"
    if stopped:
        count += ". There are more: a limit stopped the search, so add a folder with only books in it"
    return " ".join([count + ".", *notes])


def open_reader(book):
    """The reader for a book of any kind. Raises library.BookError with words for the screen."""
    if book.kind == "pdf":
        return library_pdf.PdfBook(book.path)
    if book.kind == "zim":
        return library_zim.ZimBook(book.path)
    return library.open_flowing(book)


def build(win, store=None, folders=None, opener=open_reader):
    """The Library page. `store`, `folders` and `opener` are handed in by tests. Qt is imported here."""
    from PyQt6.QtCore import QObject, QSize, Qt, QTimer, QUrl, pyqtSignal
    from PyQt6.QtGui import QColor, QImage, QTextCursor, QTextDocument
    from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSizePolicy,
                                 QSpinBox, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget)
    from . import style

    store = store or library.Store()
    role = Qt.ItemDataRole.UserRole

    class Jobs(QObject):
        """Work off the screen's thread, in turn: neither a zip nor libzim may be used by two threads at once."""
        done = pyqtSignal(object, object, object)

        def __init__(self, parent):
            super().__init__(parent)
            self.lock = threading.Lock()
            self.done.connect(self.finish)

        def start(self, work, then=None):
            def run():
                try:
                    with self.lock:
                        result, error = work(), None
                except library.BookError as exc:
                    result, error = None, str(exc)
                except Exception as exc:                    # a strange book must not take the tab down
                    result, error = None, f"This book could not be read: {exc}"
                try:
                    self.done.emit(then, result, error)
                except RuntimeError:                        # the app has closed since
                    pass
            threading.Thread(target=run, daemon=True).start()

        def finish(self, then, result, error):
            if then is not None:
                then(result, error)

    class View(QTextBrowser):
        """Shows only what it is given. Its own picture is the one thing it will load, never a file or address."""
        picture = None

        def loadResource(self, kind, url):
            return self.picture if url.scheme() == "aio-page" else None

    def note_label():
        lab = QLabel("")
        lab.setTextFormat(Qt.TextFormat.PlainText)
        lab.setWordWrap(True)
        lab.setStyleSheet("font-size: 12pt;")
        return lab

    def keys(row, *names):
        """A joined row of buttons, like the ones on the other pages."""
        group = QHBoxLayout()
        group.setProperty("aceCassette", True)
        made = []
        for name in names:
            b = QPushButton(name)
            b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            b.setProperty("aceCompact", True)
            group.addWidget(b)
            made.append(b)
        row.addLayout(group)
        return made

    class Library(QStackedWidget):
        def __init__(self):
            super().__init__()
            self.jobs = Jobs(self)
            self.books, self.stopped, self.scanned, self.missing = [], False, None, []
            self.reader = self.book = None
            self.turn = 0                                   # counts page turns, so a late answer is dropped
            self.ready = False                              # a page is showing, so its position means something
            self.section, self.where, self.zoom, self.trail = 0, "", 1.0, []
            self.png = b""
            self.dark = getattr(win, "theme", "dark") != "light"
            self.size_pt = store.text_size()
            self.addWidget(self.build_shelf())
            self.addWidget(self.build_reader())
            self.saver = QTimer(self)
            self.saver.setSingleShot(True)
            self.saver.setInterval(SAVE_MS)
            self.saver.timeout.connect(self.remember)
            self.view.verticalScrollBar().valueChanged.connect(self.scrolled)
            self.ink()

        # ---- the shelf
        def build_shelf(self):
            page = QWidget()
            lay = QVBoxLayout(page)
            top = QHBoxLayout()
            self.filter = QLineEdit()
            self.filter.setPlaceholderText("Find a book by its title")
            self.filter.setClearButtonEnabled(True)
            self.filter.textChanged.connect(self.fill)
            top.addWidget(self.filter, 1)
            self.open_b, self.again_b = keys(top, "Open", "Look again")
            self.open_b.clicked.connect(lambda: self.open_row(self.list.currentItem()))
            self.again_b.clicked.connect(self.rescan)
            lay.addLayout(top)
            self.list = QListWidget()
            self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.list.itemActivated.connect(self.open_row)
            lay.addWidget(self.list, 1)
            self.note = note_label()
            lay.addWidget(self.note)
            return page

        def places(self):
            return library.known_folders() + store.folders() if folders is None else list(folders)

        def rescan(self):
            looking = self.places()
            self.scanned = looking
            self.again_b.setEnabled(False)
            self.note.setText("Looking for books...")

            def look():
                return (*library.scan(looking), library_pdf.available(), library_zim.available())

            def found(result, error):
                self.again_b.setEnabled(True)
                if error:
                    self.note.setText(error)
                    return
                self.books, self.stopped, pdf_ready, zim_ready = result
                self.missing = missing_notes(self.books, pdf_ready, zim_ready)
                self.fill()
            self.jobs.start(look, found)

        def fill(self, *_):
            """The shelf's rows for what is typed, with the highlight kept on the same book."""
            current = self.list.currentItem()
            keep = current.data(role).path if current is not None else None
            shown = library.matching(self.books, self.filter.text())
            kept = store.read()["positions"]
            self.list.clear()
            for book in shown:
                item = QListWidgetItem(row_text(book, kept.get(os.path.realpath(book.path))))
                item.setData(role, book)
                item.setSizeHint(QSize(0, 52))
                self.list.addItem(item)
                if book.path == keep:
                    self.list.setCurrentItem(item)
            if self.list.currentRow() < 0 and shown:
                self.list.setCurrentRow(0)
            self.open_b.setEnabled(bool(shown))
            self.note.setText(shelf_note(self.books, len(shown), self.stopped, self.missing))

        def open_row(self, item):
            if item is not None:
                self.open_book(item.data(role))

        # ---- the reader
        def build_reader(self):
            page = QWidget()
            lay = QVBoxLayout(page)
            top = QHBoxLayout()
            self.shelf_b, self.contents_b, self.back_b, self.next_b = keys(top, "Books", "Contents", "Previous", "Next")
            self.smaller_b, self.larger_b, self.dark_b = keys(top, "Smaller", "Larger", "Dark page")
            self.page_no = QSpinBox()
            self.page_no.setPrefix("Page ")
            self.page_no.setKeyboardTracking(False)
            self.page_no.setAccessibleName("Go to page")
            self.page_no.valueChanged.connect(lambda n: self.show_section(n - 1))
            top.addWidget(self.page_no)
            self.place = note_label()
            self.place.setWordWrap(False)
            self.place.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)   # a long title is cut
            top.addWidget(self.place, 1)
            lay.addLayout(top)
            self.search_row = QWidget()
            search = QHBoxLayout(self.search_row)
            search.setContentsMargins(0, 0, 0, 0)
            self.words = QLineEdit()
            self.words.setPlaceholderText("Search this book")
            self.words.returnPressed.connect(lambda: self.search(False))
            search.addWidget(self.words, 1)
            self.titles_b, self.text_b = keys(search, "Search titles", "Search full text")
            lay.addWidget(self.search_row)
            body = QHBoxLayout()
            self.side = QListWidget()
            self.side.setFixedWidth(330)
            self.side.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.side.itemActivated.connect(self.side_chosen)
            body.addWidget(self.side)
            self.view = View()
            self.view.setOpenLinks(False)
            self.view.setOpenExternalLinks(False)
            self.view.setUndoRedoEnabled(False)
            self.view.anchorClicked.connect(self.follow)
            body.addWidget(self.view, 1)
            lay.addLayout(body, 1)
            self.reader_note = note_label()
            self.reader_note.hide()
            lay.addWidget(self.reader_note)
            for b, go in ((self.shelf_b, self.to_shelf), (self.contents_b, self.toggle_side),
                          (self.back_b, lambda: self.step(-1)), (self.next_b, lambda: self.step(1)),
                          (self.smaller_b, lambda: self.resize_page(False)),
                          (self.larger_b, lambda: self.resize_page(True)),
                          (self.dark_b, self.toggle_dark), (self.titles_b, lambda: self.search(False)),
                          (self.text_b, lambda: self.search(True))):
                b.clicked.connect(lambda _=False, go=go: go())
            return page

        def say(self, text=""):
            self.reader_note.setText(text)
            self.reader_note.setVisible(bool(text))

        def close_reader(self):
            """Leave the open book: keep its place, then let its file go once the worker has finished with it."""
            self.remember()
            self.ready = False
            self.turn += 1
            old, self.reader = self.reader, None
            if old is not None:
                self.jobs.start(old.close)

        def open_book(self, book):
            self.close_reader()
            self.open_b.setEnabled(False)
            self.note.setText(f"Opening {book.title}...")
            turn = self.turn

            def opened(reader, error):
                self.open_b.setEnabled(True)
                if error:
                    self.note.setText(error)
                    return
                if turn != self.turn:                       # another book was chosen while this one was opening
                    self.jobs.start(reader.close)
                    return
                self.begin(book, reader)
            self.jobs.start(lambda: opener(book), opened)

        def begin(self, book, reader):
            self.book, self.reader, self.trail = book, reader, []
            left = store.position(book.path)
            articles, pages = reader.form == "articles", reader.form == "pages"
            self.zoom = left["zoom"] if pages else 1.0
            self.contents_b.setText("Results" if articles else "Contents")
            self.contents_b.setVisible(articles or bool(reader.contents))
            self.next_b.setVisible(not articles)
            self.page_no.setVisible(pages)
            self.search_row.setVisible(articles)
            self.text_b.setVisible(articles and reader.full_text)
            self.words.clear()
            self.side.clear()
            for entry in reader.contents:
                item = QListWidgetItem("  " * (min(entry.level, 5) - 1) + entry.title)
                item.setData(role, (entry.section, entry.anchor))
                item.setSizeHint(QSize(0, 34))
                self.side.addItem(item)
            self.side.setVisible(False)
            self.view.clear()
            self.say()
            inside = self.focus_inside()                    # asked before the shelf, which may have it, is hidden
            self.setCurrentIndex(1)
            if inside:
                (self.words if articles else self.view).setFocus()
            if articles:
                self.show_article(left["where"], left["fraction"])
                return
            if pages:
                self.page_no.blockSignals(True)
                self.page_no.setRange(1, len(reader))
                self.page_no.setSuffix(f" of {len(reader)}")
                self.page_no.blockSignals(False)
            self.show_section(min(left["section"], len(reader) - 1), left["fraction"])

        def focus_inside(self):
            from PyQt6.QtWidgets import QApplication
            focus = QApplication.focusWidget()
            return focus is not None and self.isAncestorOf(focus)

        def show_section(self, n, fraction=0.0, anchor=""):
            """Part `n` of a flowing book, or page `n` of a PDF, counted from 0."""
            reader = self.reader
            if reader is None or not 0 <= n < len(reader):
                return
            self.remember()
            self.turn += 1
            turn, pages = self.turn, reader.form == "pages"
            width, zoom = max(300, self.view.viewport().width() - 4), self.zoom

            def shown(result, error):
                if turn != self.turn:
                    return
                if error:
                    self.ready = False                      # the page still showing is not the one asked for
                    self.say(error)
                    self.sync(n)
                    return
                self.say()
                self.section = n
                self.sync(n)
                if pages:
                    self.png = result
                    self.show_picture(fraction)
                else:
                    self.show_words(reader.form, result, fraction, anchor)
            self.jobs.start((lambda: reader.draw(n, width, zoom)) if pages else (lambda: reader.section(n)), shown)

        def sync(self, n):
            """The buttons and the place line for part `n`, whether or not it could be drawn."""
            count, pages = len(self.reader), self.reader.form == "pages"
            self.section = n
            self.back_b.setEnabled(n > 0)
            self.next_b.setEnabled(n + 1 < count)
            if pages:
                self.page_no.blockSignals(True)
                self.page_no.setValue(n + 1)
                self.page_no.blockSignals(False)
                self.place.setText(f"{self.zoom:.0%}  {self.reader.title}")
            else:
                self.place.setText((f"Part {n + 1} of {count}  " if count > 1 else "") + self.reader.title)

        def show_words(self, form, text, fraction=0.0, anchor=""):
            self.ready = False
            doc = self.view.document()
            doc.setDocumentMargin(14)
            doc.setDefaultStyleSheet(f"a {{ color: {self.colours()[2]}; text-decoration: none; }}")
            if form == "html":
                self.view.setHtml(text)
            elif form == "markdown":
                doc.setMarkdown(text, QTextDocument.MarkdownFeature.MarkdownDialectGitHub |
                                QTextDocument.MarkdownFeature.MarkdownNoHTML)
                self.plain_links()
            else:
                self.view.setPlainText(text)
            self.settle(fraction, anchor)

        def plain_links(self):
            """Links in a Markdown file are words here: the reader goes nowhere but the book."""
            doc, found = self.view.document(), []
            block = doc.begin()
            while block.isValid():
                it = block.begin()
                while not it.atEnd():
                    piece = it.fragment()
                    if piece.charFormat().isAnchor():
                        found.append((piece.position(), piece.length(), piece.charFormat()))
                    it += 1
                block = block.next()
            for at, length, fmt in found:
                fmt.setAnchor(False)
                fmt.setAnchorHref("")
                fmt.setFontUnderline(False)
                fmt.setForeground(QColor(self.colours()[1]))
                cur = QTextCursor(doc)
                cur.setPosition(at)
                cur.setPosition(at + length, QTextCursor.MoveMode.KeepAnchor)
                cur.setCharFormat(fmt)

        def show_picture(self, fraction=0.0):
            image = QImage.fromData(self.png, "PNG")
            if image.isNull():
                self.say("This PDF page could not be drawn.")
                return
            if self.dark:
                image = image.convertToFormat(QImage.Format.Format_RGB32)
                image.invertPixels()
            self.ready = False
            self.view.picture = image
            self.view.document().setDocumentMargin(0)
            self.view.setHtml(f'<div align="center"><img src="aio-page:{self.turn}"></div>')
            self.settle(fraction)

        def settle(self, fraction, anchor=""):
            """Scroll to where the page should open. A long page is laid out a bit at a time, so it is asked to
            finish first, and the same is done again once the view has its real size."""
            turn = self.turn

            def place():
                if turn != self.turn or self.reader is None:
                    return
                self.view.document().pageCount()            # finishes the layout, so the scroll bar knows its length
                bar = self.view.verticalScrollBar()
                if anchor.startswith("heading:"):
                    self.to_heading(int(anchor[8:]))
                elif anchor:
                    self.view.scrollToAnchor(anchor[1:])
                else:
                    bar.setValue(round(fraction * bar.maximum()))

            def last():
                if turn == self.turn:
                    place()
                    self.ready = True
                    self.saver.start()
            place()
            QTimer.singleShot(0, last)

        def to_heading(self, number):
            doc, seen = self.view.document(), 0
            block = doc.begin()
            while block.isValid():
                if block.blockFormat().headingLevel():
                    if seen == number:
                        top = doc.documentLayout().blockBoundingRect(block).top()
                        self.view.verticalScrollBar().setValue(int(top))
                        return
                    seen += 1
                block = block.next()

        def step(self, by):
            if self.reader is None:
                return
            if self.reader.form == "articles":
                if self.trail:
                    where, fraction = self.trail.pop()
                    self.show_article(where, fraction, record=False)
                return
            self.show_section(self.section + by)

        # ---- Kiwix articles
        def show_article(self, where, fraction=0.0, anchor="", record=True):
            reader = self.reader
            self.remember()
            before = (self.where, self.fraction()) if self.ready and record else None
            self.turn += 1
            turn = self.turn

            def read():
                address = where or reader.main()
                return reader.article(address) if address else None

            def shown(result, error):
                if turn != self.turn:
                    return
                if error or result is None:
                    self.say(error or "Type a word above to search this book.")
                    self.back_b.setEnabled(bool(self.trail))
                    self.place.setText(reader.title)
                    return
                self.say()
                if before:
                    self.trail = (self.trail + [before])[-100:]
                self.where, title, text = result
                self.section = 0
                self.back_b.setEnabled(bool(self.trail))
                self.place.setText(f"{title}  ·  {reader.title}")
                self.show_words("html", text, fraction, anchor)
            self.jobs.start(read, shown)

        def search(self, full_text):
            reader, words = self.reader, self.words.text().strip()
            if reader is None or not words:
                return
            self.say("Searching...")

            def found(rows, error):
                if reader is not self.reader:
                    return
                self.say(error or ("" if rows else f"Nothing found for \"{words}\"."))
                self.side.clear()
                for where, title in rows or []:
                    item = QListWidgetItem(title)
                    item.setData(role, where)
                    item.setSizeHint(QSize(0, 34))
                    self.side.addItem(item)
                self.side.setVisible(bool(rows))
                if rows:
                    self.side.setCurrentRow(0)
                    if self.focus_inside():
                        self.side.setFocus()
            self.jobs.start(lambda: reader.search(words, full_text), found)

        def side_chosen(self, item):
            target = item.data(role)
            if self.reader is None:
                return
            if isinstance(target, str):
                self.show_article(target)
            else:
                self.show_section(target[0], anchor=target[1])
                self.side.hide()
            self.view.setFocus()

        def toggle_side(self):
            self.side.setVisible(self.side.isHidden())
            if not self.side.isHidden() and self.side.count():
                if self.side.currentRow() < 0:
                    self.side.setCurrentRow(0)
                self.side.setFocus()

        def follow(self, url):
            """A link inside the book. Anything else is not a link by the time it reaches the view."""
            address = url.toString(QUrl.ComponentFormattingOption.FullyDecoded)
            if self.reader is None:
                return
            if self.reader.form == "articles":
                target = library_zim.article_link(address)
                if target and target[0] == self.where and target[1]:
                    self.view.scrollToAnchor(target[1][1:])
                elif target:
                    self.show_article(target[0], anchor=target[1])
                return
            target = library.book_link(address)
            if target and target[0] == self.section and target[1]:
                self.view.scrollToAnchor(target[1][1:])
            elif target:
                self.show_section(target[0], anchor=target[1])

        # ---- the look of the page
        def colours(self):
            return DARK if self.dark else LIGHT

        def ink(self):
            paper, ink, _ = self.colours()
            family = style.FONT_OVERRIDE or "DejaVu Sans"
            self.view.setStyleSheet(f'QTextBrowser {{ background: {paper}; color: {ink}; font-family: "{family}"; '
                                    f"font-size: {self.size_pt}pt; }}")
            self.dark_b.setText("Light page" if self.dark else "Dark page")

        def resize_page(self, up):
            if self.reader is None:
                return
            at = self.fraction()
            if self.reader.form == "pages":
                zoom = library_pdf.step_zoom(self.zoom, up)
                if zoom != self.zoom:
                    self.remember()
                    self.zoom = zoom
                    self.show_section(self.section, at)
                return
            size = library.step_size(self.size_pt, up)
            if size != self.size_pt:
                self.size_pt = size
                self.ready = False
                self.ink()
                self.settle(at)
                if not store.set_text_size(size):
                    self.say("The text size could not be saved, so it is only for now.")

        def toggle_dark(self):
            self.dark = not self.dark
            self.ink()
            if self.reader is None:
                return
            at = self.fraction()
            if self.reader.form == "pages":
                if self.png:
                    self.show_picture(at)
            elif self.reader.form == "articles":
                if self.where:
                    self.show_article(self.where, at, record=False)      # links carry their colour in the page
            else:
                self.show_section(self.section, at)

        # ---- where it was left
        def fraction(self):
            bar = self.view.verticalScrollBar()
            return bar.value() / bar.maximum() if bar.maximum() > 0 else 0.0

        def scrolled(self, _value):
            if self.ready:
                self.saver.start()

        def remember(self):
            """Keep the place in the open book. Nothing is written until a page has really been shown."""
            self.saver.stop()
            if not self.ready or self.reader is None:
                return
            saved = store.set_position(self.book.path, section=self.section, fraction=self.fraction(), zoom=self.zoom,
                                       where=self.where if self.reader.form == "articles" else "")
            if not saved:
                self.say("Your place in this book could not be saved.")

        def to_shelf(self):
            inside = self.focus_inside()
            self.close_reader()
            self.setCurrentIndex(0)
            self.fill()
            if inside:
                self.list.setFocus()

        def showEvent(self, event):
            super().showEvent(event)
            if self.scanned != self.places():
                self.rescan()

        def hideEvent(self, event):
            self.remember()
            super().hideEvent(event)

    return Library()


def build_folder_rows(v, setting, label, button, store=None):
    """Settings: the folders the Library looks in besides the usual ones. Fills the card layout `v`."""
    from PyQt6.QtWidgets import QComboBox, QFileDialog
    store = store or library.Store()
    chosen = QComboBox()
    note = label("", True)
    add_b, remove_b = button("Add folder..."), button("Remove")

    def refill(text=""):
        chosen.clear()
        chosen.addItems(store.folders())
        chosen.setVisible(chosen.count() > 0)
        remove_b.setEnabled(chosen.count() > 0)
        note.setText(text)

    def add():
        folder = QFileDialog.getExistingDirectory(v.parentWidget(), "Folder of books")
        if folder:
            refill("" if store.add_folder(folder) else "That folder could not be saved.")

    def remove():
        if chosen.currentText():
            refill("" if store.remove_folder(chosen.currentText()) else "That change could not be saved.")

    add_b.clicked.connect(add)
    remove_b.clicked.connect(remove)
    setting(v, "Folders of books", "The Library looks in Books, Documents, Downloads and Kiwix in your home folder, "
                                   "and in any folder added here.", add_b)
    setting(v, "Added folders", "Removing one here leaves its files as they are.", remove_b)
    v.addWidget(chosen)
    v.addWidget(note)
    refill()
    return chosen, add_b, remove_b
