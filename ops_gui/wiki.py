"""
The Wiki tab: the project's wiki, read offline from the checkout.

The pages are the same Markdown files the website's wiki is published from (docs/wiki beside this app), so the
two cannot drift apart. The tab is there when the installer's 'Local wiki' feature is on. The pictures are a
second feature: lossless WebP files downloaded once into the user's own folder. Without them a page shows a
line of words where each picture would be. Nothing is fetched while reading; a link to another site is handed
to the system's web browser, and only when it is clicked.

Made for the uConsole's trackball and D-pad. The list of pages on the left has tall rows, so each is an easy
target, and it is an ordinary list, so D-pad up and down move through it and the page follows. A (or Enter)
moves to the page, where up and down then scroll. Esc or B returns to the list.

Everything above build() is pure, so it can be tested without a screen.
"""
import os
import re

SIDEBAR = "_Sidebar.md"
HOME = "Home"
ROW_HEIGHT, HEADING_HEIGHT = 44, 38            # a row is a touch-sized target; a heading is not a target at all
INDENT = 22                                    # how far a page sits in from the heading it belongs to
HINT_LIST = "Up and down: choose a page.  A or Enter: read it.  Left and right: other tabs."
HINT_PAGE = "Up and down: scroll.  Esc or B: back to the list of pages."
_PICTURE_LINK = re.compile(r"\[!\[([^\]]*)\]\(([^)\s]+)\)\]\(([^)\s]+)\)")      # a picture that links to itself
_PICTURE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_HTML_IMG = re.compile(r"<img\b[^>]*>", re.I)
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_SIDE_LINK = re.compile(r"^\s*[-*]\s*\[([^\]]+)\]\(([^)\s]+)\)\s*$")
_SIDE_HEADING = re.compile(r"^\s*(?:\*\*(.+?)\*\*|#+\s+(.+?))\s*$")


def pages_folder():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "wiki")


def user_folder(home=None):
    """Where the installer keeps this user's wiki switch and downloaded pictures."""
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "wiki")


def enabled(pages=None, user=None, isfile=os.path.isfile):
    """True when the Local wiki feature is on for this user and the pages are here to show."""
    return isfile(os.path.join(user or user_folder(), "enabled")) and \
        isfile(os.path.join(pages or pages_folder(), HOME + ".md"))


def plain(name):
    """A page name for comparing: the wiki has one file named with a Unicode hyphen, links use a plain one."""
    return name.replace("‐", "-").replace("%E2%80%90", "-")


def page_file(name, names):
    """The file in `names` that holds the page `name`, or None."""
    want = plain(name).lower()
    for candidate in names:
        if candidate.endswith(".md") and plain(candidate[:-3]).lower() == want:
            return candidate
    return None


def title(name):
    return plain(name).replace("-", " ").replace("  ", " ").strip() or HOME


def link_kind(target):
    """What a clicked link is: ('web', address), ('picture', path), ('anchor', name) or ('page', name, anchor)."""
    target = (target or "").strip()
    if _SCHEME.match(target):
        return ("web", target)
    if target.startswith("#"):
        return ("anchor", target[1:])
    if target.startswith("img/"):
        return ("picture", target)
    name, _, anchor = target.partition("#")
    return ("page", name or HOME, anchor)


def sidebar_entries(text):
    """The sidebar as rows for a list: ('heading', words) and ('page', words, page name), in order. Anything
    that is neither a heading nor a link to a page is left out."""
    rows = []
    for line in (text or "").splitlines():
        link = _SIDE_LINK.match(line)
        if link:
            kind = link_kind(link.group(2))
            if kind[0] == "page":
                rows.append(("page", link.group(1).strip(), kind[1]))
            continue
        heading = _SIDE_HEADING.match(line)
        if heading:
            rows.append(("heading", (heading.group(1) or heading.group(2)).strip()))
    return rows


def row_of(entries, name):
    """The row of the list that shows the page `name`, or -1."""
    want = plain(name).lower()
    for i, row in enumerate(entries):
        if row[0] == "page" and plain(row[2]).lower() == want:
            return i
    return -1


def sidebar_tree(entries):
    """The sidebar as a tree: [(heading words or None, [(words, page name), ...]), ...]. Pages that come before
    any heading sit under None, at the top level."""
    groups = []
    for row in entries:
        if row[0] == "heading":
            groups.append((row[1], []))
        else:
            if not groups:
                groups.append((None, []))
            groups[-1][1].append((row[1], row[2]))
    return groups


def step_over(kinds, was, now):
    """Where the highlight should land when up or down has put it on row `now` of a list whose rows are
    'heading' or 'page' (`kinds`), having been on row `was`. A heading is a label, never a place to stop: the
    highlight carries on the way it was going to the next page, and stays where it was when there is none."""
    if not 0 <= now < len(kinds) or kinds[now] == "page":
        return now
    step = 1 if was is None or now > was else -1
    i = now + step
    while 0 <= i < len(kinds):
        if kinds[i] == "page":
            return i
        i += step
    return was if was is not None and 0 <= was < len(kinds) else now


def block_spacing(heading, in_list, code, first=False):
    """(space above, space below, line height in percent) for one block of a page, in pixels. Headings stand
    clear of what is above them, paragraphs and list rows have air between them, and code keeps its own
    line height so columns line up."""
    if heading:
        return (0 if first else {1: 22, 2: 26, 3: 20}.get(heading, 16), {1: 12, 2: 10}.get(heading, 8), 110)
    if code:
        return (0, 0, 100)
    if in_list:
        return (3, 5, 125)
    return (4, 10, 130)


def prepare(text, have_picture):
    """A page's Markdown made ready to show offline. A picture that is here is kept (without the link to
    itself, which would only open the same file); one that is not becomes a line saying what it shows. A
    picture that lives on another site is never fetched: it becomes a line saying so."""
    def shown(alt, path):
        if path.startswith("img/") and have_picture(path):
            return f"![{alt}]({path})"
        if path.startswith("img/"):
            return f"*[Picture: {alt}]*" if alt else ""
        return "*[A picture on the website]*"
    text = _PICTURE_LINK.sub(lambda m: shown(m.group(1), m.group(2)), text)
    text = _PICTURE.sub(lambda m: shown(m.group(1), m.group(2)), text)
    return _HTML_IMG.sub("*[A picture on the website]*", text)


def with_title(text, name):
    """The page with its name as a heading, unless it already opens with a heading of its own."""
    for line in text.splitlines():
        if line.strip():
            return text if line.lstrip().startswith("# ") else f"# {title(name)}\n\n{text}"
    return f"# {title(name)}\n"


def has_pictures(text):
    """True when a page links any picture of the wiki's own."""
    return any(m.group(2).startswith("img/") for m in _PICTURE.finditer(text))


def fitted(width, height, room):
    """(width, height) of a picture shown no wider than `room`, keeping its shape. Never made larger."""
    if width <= 0 or height <= 0 or room <= 0 or width <= room:
        return width, height
    return room, max(1, round(height * room / width))


def decode_page(raw):
    """A page's bytes as text, and whether they were sound UTF-8. Invalid bytes become the replacement
    character rather than losing the whole page, so a slightly broken file still reads."""
    try:
        return raw.decode("utf-8"), True
    except (UnicodeDecodeError, AttributeError):
        return bytes(raw).decode("utf-8", "replace"), False


def read_page_source(path, opener=open):
    """Read a page from disk, saying plainly what happened: (ok, text, clean). `ok` is False when the file
    could not be read at all, so the caller keeps the page already open and offers a retry; `clean` is False
    when the bytes were read but held invalid UTF-8, shown anyway with the broken bytes replaced."""
    try:
        with opener(path, "rb") as f:
            raw = f.read()
    except OSError:
        return (False, "", True)
    text, clean = decode_page(raw)
    return (True, text, clean)


def match_spans(text, query):
    """Every place `query` is found in `text`, case-insensitively, as (start, length). Empty when the query is
    blank or found nowhere, so the caller can show a plain no-results state. Matches do not overlap."""
    query = (query or "").strip()
    if not query:
        return []
    hay, needle, found, start = (text or "").lower(), query.lower(), [], 0
    while True:
        i = hay.find(needle, start)
        if i < 0:
            return found
        found.append((i, len(needle)))
        start = i + len(needle)


def step_match(count, current, forward=True):
    """The match to land on next: there are `count` of them and we are on match `current` (-1 for none chosen
    yet). Wraps round at either end so Next and Previous never dead-end; -1 when there are no matches at all."""
    if count <= 0:
        return -1
    if current < 0:
        return 0 if forward else count - 1
    return (current + (1 if forward else -1)) % count


class History:
    """The trail of pages read, for Previous and Next. Each stop is (page name, anchor, scroll position). Going
    somewhere new from the middle of the trail drops whatever was ahead, the way a web browser does."""

    def __init__(self):
        self._stops = []
        self._at = -1

    def visit(self, name, anchor="", scroll=0):
        """Record arriving at a page. Arriving where we already are only updates that stop's anchor and scroll
        rather than adding a second copy, so Previous does not land on the same page twice."""
        here = self.current()
        if here and plain(here[0]).lower() == plain(name).lower() and here[1] == (anchor or ""):
            self._stops[self._at] = (here[0], here[1], scroll)
            return
        del self._stops[self._at + 1:]
        self._stops.append((name, anchor or "", scroll))
        self._at = len(self._stops) - 1

    def mark(self, scroll):
        """Remember how far down the current page we had scrolled, before leaving it."""
        if 0 <= self._at < len(self._stops):
            name, anchor, _ = self._stops[self._at]
            self._stops[self._at] = (name, anchor, scroll)

    def back(self):
        """Step to the previous stop and return it, or None when already at the start."""
        if self._at > 0:
            self._at -= 1
            return self._stops[self._at]
        return None

    def forward(self):
        """Step to the next stop and return it, or None when already at the end."""
        if self._at + 1 < len(self._stops):
            self._at += 1
            return self._stops[self._at]
        return None

    def can_back(self):
        return self._at > 0

    def can_forward(self):
        return self._at + 1 < len(self._stops)

    def current(self):
        return self._stops[self._at] if 0 <= self._at < len(self._stops) else None


def build(win):
    """The Wiki page: the list of pages on the left, the page on the right. Qt is imported here."""
    from PyQt6.QtCore import QEvent, QSize, Qt, QTimer, QUrl
    from PyQt6.QtGui import (QBrush, QColor, QFont, QImage, QImageReader, QKeySequence, QShortcut,
                             QTextBlockFormat, QTextCursor, QTextFormat, QTextListFormat)
    from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                                 QSplitter, QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
    from . import iga, style

    pages, user = pages_folder(), user_folder()
    state = {"page": None, "quiet": False, "history": History(), "retrace": False}

    def tokens():
        return style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"]

    def names():
        try:
            return sorted(os.listdir(pages))
        except OSError:
            return []

    def read(file):
        """The text of a page, or "" when it cannot be read. For the sidebar, where a failure is simply an
        empty list; go() reads pages through read_page_source so it can tell a bad read from an empty one."""
        return read_page_source(os.path.join(pages, file))[1]

    # Qt reads WebP through a plug-in (Debian: qt6-image-formats-plugins), which the Wiki pictures feature
    # installs. Without it a picture cannot be drawn, so it is treated as not here.
    can_draw = b"webp" in [bytes(f) for f in QImageReader.supportedImageFormats()]

    def on_disk(path):
        return os.path.isfile(os.path.join(user, path))

    def have_picture(path):
        return can_draw and on_disk(path)

    box = QWidget()
    outer = QVBoxLayout(box)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(4)
    notice = QWidget()
    notice_row = QHBoxLayout(notice)
    notice_row.setContentsMargins(0, 0, 0, 0)
    notice_row.setSpacing(6)
    note = QLabel("")
    note.setWordWrap(True)
    retry_btn = QPushButton("Retry")
    copy_btn = QPushButton("Copy link")
    notice_row.addWidget(note, 1)
    notice_row.addWidget(retry_btn)
    notice_row.addWidget(copy_btn)
    retry_btn.hide()
    copy_btn.hide()
    notice.hide()
    outer.addWidget(notice)

    def show_note(text, retry=False, copy_link=None):
        """The one notice line above the page: a plain message, or one with a Retry (for a failed read) or a
        Copy link (for a web link the system would not open)."""
        note.setText(text)
        retry_btn.setVisible(retry)
        copy_btn.setVisible(bool(copy_link))
        state["copy_link"] = copy_link
        notice.show()

    def hide_note():
        notice.hide()
        retry_btn.hide()
        copy_btn.hide()

    def copy_the_link():
        link = state.get("copy_link")
        if link:
            QApplication.clipboard().setText(link)
            note.setText(f"Copied: {link}")
            copy_btn.hide()
    copy_btn.clicked.connect(copy_the_link)

    bar = QWidget()
    bar_row = QHBoxLayout(bar)
    bar_row.setContentsMargins(0, 0, 0, 0)
    bar_row.setSpacing(6)
    prev_btn = QPushButton("◀ Previous")
    next_btn = QPushButton("Next ▶")
    find_toggle = QPushButton("Find")
    prev_btn.setEnabled(False)
    next_btn.setEnabled(False)
    bar_row.addWidget(prev_btn)
    bar_row.addWidget(next_btn)
    bar_row.addStretch(1)
    bar_row.addWidget(find_toggle)
    outer.addWidget(bar)

    find_bar = QWidget()
    find_row = QHBoxLayout(find_bar)
    find_row.setContentsMargins(0, 0, 0, 0)
    find_row.setSpacing(6)
    find = QLineEdit()
    find.setPlaceholderText("Find on this page")
    find.setClearButtonEnabled(True)
    find_prev = QPushButton("▲")
    find_next = QPushButton("▼")
    find_count = QLabel("")
    find_close = QPushButton("Done")
    for b in (find_prev, find_next):
        b.setFixedWidth(40)
    find_row.addWidget(find, 1)
    find_row.addWidget(find_prev)
    find_row.addWidget(find_next)
    find_row.addWidget(find_count)
    find_row.addWidget(find_close)
    find_bar.hide()
    outer.addWidget(find_bar)

    class Sidebar(QTreeWidget):
        def viewportEvent(self, event):
            # QTreeWidget selects on press, before the window offers a menu on release.
            if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick,
                                QEvent.Type.MouseButtonRelease) and event.button() == Qt.MouseButton.RightButton:
                event.accept()
                return True
            return super().viewportEvent(event)

    split = QSplitter()
    side, page = Sidebar(), QTextBrowser()
    page.setOpenLinks(False)
    page.setOpenExternalLinks(False)
    side.setHeaderHidden(True)
    side.setRootIsDecorated(False)                 # no arrows: every section is always open
    side.setItemsExpandable(False)
    side.setIndentation(INDENT)
    side.setExpandsOnDoubleClick(False)
    side.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    side.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    side.setStyleSheet("QTreeWidget { font-size: 14pt; padding: 6px 4px; } "
                       "QTreeWidget::item { padding-left: 10px; }")
    page.setStyleSheet("QTextBrowser { font-size: 12pt; padding: 6px 14px; }")
    split.addWidget(side)
    split.addWidget(page)
    split.setStretchFactor(0, 0)
    split.setStretchFactor(1, 1)
    split.setSizes([320, 900])
    outer.addWidget(split, 1)
    hint = QLabel(HINT_LIST)
    hint.setStyleSheet("font-size: 10pt;")
    outer.addWidget(hint)

    entries = sidebar_entries(read(SIDEBAR))
    rows = {}                                              # page name, plain and lower case -> its row in the tree
    order = []                                             # every row top to bottom, headings included
    for heading, members in sidebar_tree(entries):
        parent = side.invisibleRootItem()
        if heading is not None:
            parent = QTreeWidgetItem(side, [heading.upper()])
            parent.setFlags(Qt.ItemFlag.ItemIsEnabled)         # a label: shown, never selected, skipped by the D-pad
            parent.setSizeHint(0, QSize(0, HEADING_HEIGHT))
            font = parent.font(0)
            font.setBold(True)
            parent.setFont(0, font)
            parent.setForeground(0, QBrush(QColor(tokens()["accent2"])))
            order.append(parent)
        for words, name in members:
            item = QTreeWidgetItem(parent, [words])
            item.setSizeHint(0, QSize(0, ROW_HEIGHT))
            item.setData(0, Qt.ItemDataRole.UserRole, name)
            rows[plain(name).lower()] = item
            order.append(item)
    side.expandAll()

    def spans(wanted):
        """[(position, length, format)] of the pieces of the page that `wanted` picks. Collected first and
        changed afterwards: changing a piece while walking the page moves the pieces under the walk."""
        found = []
        block = page.document().begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                fmt = frag.charFormat()
                if wanted(fmt):
                    found.append((frag.position(), frag.length(), fmt))
                it += 1
            block = block.next()
        return found

    def restyle(position, length, fmt):
        cur = QTextCursor(page.document())
        cur.setPosition(position)
        cur.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
        cur.setCharFormat(fmt)

    def tint_links():
        """Every link in the theme's second colour. Qt would draw them in its own dark blue, which nobody can
        read on the dark page, and neither the palette nor a style sheet changes that under the app's own
        style sheet, so each link is given its colour in the page itself."""
        ink = QColor(tokens()["accent2"])
        for position, length, fmt in spans(lambda f: f.isAnchor() and not f.isImageFormat()):
            fmt.setForeground(ink)
            fmt.setFontUnderline(False)
            restyle(position, length, fmt)

    def fit_pictures():
        room = max(200, page.viewport().width() - 60)
        for position, length, fmt in spans(lambda f: f.isImageFormat()):
            img = fmt.toImageFormat()
            picture = QImage(os.path.join(user, img.name()))
            if not picture.isNull():
                w, h = fitted(picture.width(), picture.height(), room)
                if os.path.basename(img.name()) != "divider.webp":
                    img.setAnchor(True)
                    img.setAnchorHref("aio-picture:" + img.name())
                img.setWidth(w)
                img.setHeight(h)
                restyle(position, length, img)

    def space_out():
        """Air between the blocks of a page (see block_spacing), bullets set in from the margin with a gap
        before the words, and code on a panel of its own so it reads as something to type."""
        doc = page.document()
        t = tokens()
        blocks, block, first = [], doc.begin(), True
        while block.isValid():
            fmt = block.blockFormat()
            code = bool(fmt.property(QTextFormat.Property.BlockCodeLanguage)) or \
                fmt.hasProperty(QTextFormat.Property.BlockCodeFence) or block.charFormat().fontFixedPitch()
            blocks.append((block.position(), fmt.headingLevel(), block.textList() is not None, code, first))
            if block.text().strip():
                first = False
            block = block.next()
        lists = set()
        for position, heading, in_list, code, is_first in blocks:
            cur = QTextCursor(doc)
            cur.setPosition(position)
            fmt = cur.blockFormat()
            above, below, height = block_spacing(heading, in_list, code, is_first)
            fmt.setTopMargin(above)
            fmt.setBottomMargin(below)
            fmt.setLineHeight(float(height), QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            if code:
                fmt.setBackground(QBrush(QColor(t["field"])))
                fmt.setLeftMargin(14)
                fmt.setRightMargin(14)
            cur.setBlockFormat(fmt)
            if heading in (1, 2):
                cur.select(QTextCursor.SelectionType.BlockUnderCursor)
                ch = cur.charFormat()
                ch.setForeground(QBrush(QColor(t["text"])))
                ch.setFontWeight(QFont.Weight.Bold)
                cur.mergeCharFormat(ch)
            lst = cur.currentList()
            if lst is not None and id(lst) not in lists:
                lists.add(id(lst))
                lf = lst.format()
                lf.setIndent(max(1, lf.indent()))
                lf.setProperty(QTextFormat.Property.ListNumberSuffix, ".")
                if lf.style() in (QTextListFormat.Style.ListDisc, QTextListFormat.Style.ListCircle,
                                  QTextListFormat.Style.ListSquare):
                    lf.setStyle(QTextListFormat.Style.ListSquare if lf.indent() > 1 else QTextListFormat.Style.ListDisc)
                lst.setFormat(lf)
        for table in [f for f in doc.rootFrame().childFrames() if hasattr(f, "rows")]:
            tf = table.format()
            tf.setCellPadding(7)
            tf.setCellSpacing(0)
            tf.setBorder(1)
            tf.setBorderBrush(QBrush(QColor(t["border"])))
            tf.setTopMargin(8)
            tf.setBottomMargin(14)
            table.setFormat(tf)

    def go(name, anchor="", scroll=None, record=True):
        file = page_file(name, names())
        if not file:
            show_note(f"There is no page called {title(name)} in this copy of the wiki.")
            return
        ok, text, clean = read_page_source(os.path.join(pages, file))
        if not ok:
            # The page could not be read at all. Keep whatever was open rather than wiping it to a bare heading,
            # and offer to try again once (a removable drive reappears, a permission is fixed).
            state["retry"] = (name, anchor)
            show_note(f"Could not read {file}. The file may be missing or unreadable.", retry=True)
            return
        if record and state["page"]:
            state["history"].mark(page.verticalScrollBar().value())
        page.document().setBaseUrl(QUrl.fromLocalFile(user + os.sep))
        page.document().setDocumentMargin(10)
        page.setMarkdown(with_title(prepare(text, have_picture), file[:-3]))
        space_out()
        tint_links()
        fit_pictures()
        if record:
            state["history"].visit(file[:-3], anchor, 0)
        state["page"] = file
        update_nav()
        item = rows.get(plain(file[:-3]).lower())
        if item is not None and side.currentItem() is not item:    # reached by a link in a page: the list follows
            state["quiet"] = True
            side.setCurrentItem(item)
            state["quiet"] = False
        if not clean:
            show_note(f"Some characters in {file} could not be read and are shown as �. The page is otherwise "
                      "whole.")
        elif has_pictures(text) and not any(have_picture(m.group(2)) for m in _PICTURE.finditer(text)):
            if any(on_disk(m.group(2)) for m in _PICTURE.finditer(text)):
                show_note("The pictures are here, but this system cannot draw WebP yet. Install the package "
                          "qt6-image-formats-plugins, or add \"Wiki pictures\" again in Settings > Features.")
            else:
                show_note("The pictures are not installed. Add \"Wiki pictures\" in Settings > Features to "
                          "download them once; the pages read the same without them.")
        else:
            hide_note()
        if scroll is not None:
            page.verticalScrollBar().setValue(scroll)
        elif anchor:
            page.scrollToAnchor(anchor)
        else:
            page.verticalScrollBar().setValue(0)
        if find_bar.isVisible():
            run_find(find.text())

    def retry_read():
        name, anchor = state.get("retry", (None, ""))
        if name:
            go(name, anchor)
    retry_btn.clicked.connect(retry_read)

    def update_nav():
        prev_btn.setEnabled(state["history"].can_back())
        next_btn.setEnabled(state["history"].can_forward())

    def retrace(step):
        """Previous or Next: step along the trail and open that stop where it was left, without recording a new
        stop. Scroll is remembered on the current stop first, so Next returns to exactly where Previous left."""
        if state["page"]:
            state["history"].mark(page.verticalScrollBar().value())
        stop = step()
        if stop is not None:
            go(stop[0], stop[1], scroll=stop[2], record=False)
            read_page()

    def show_match():
        spans, at = state.get("matches", []), state.get("match_at", -1)
        if 0 <= at < len(spans):
            start, length = spans[at]
            cur = QTextCursor(page.document())
            cur.setPosition(start)
            cur.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
            page.setTextCursor(cur)
            page.ensureCursorVisible()
            find_count.setText(f"{at + 1} of {len(spans)}")

    def run_find(text):
        """Find within the page the reader sees (not its Markdown source), matching as they type. The count and
        the no-results line come straight from match_spans, so the words on screen and the tests agree."""
        spans = match_spans(page.toPlainText(), text)
        state["matches"] = spans
        if not (text or "").strip():
            state["match_at"] = -1
            find_count.setText("")
            cur = page.textCursor()
            cur.clearSelection()
            page.setTextCursor(cur)
            return
        if not spans:
            state["match_at"] = -1
            find_count.setText("No matches")
            cur = page.textCursor()
            cur.clearSelection()
            page.setTextCursor(cur)
            return
        state["match_at"] = 0
        show_match()

    def find_step(forward):
        spans = state.get("matches", [])
        state["match_at"] = step_match(len(spans), state.get("match_at", -1), forward)
        show_match()

    def open_find():
        find_bar.show()
        run_find(find.text())
        find.setFocus()
        find.selectAll()

    def close_find():
        """Done or Esc in the Find field: hide it and hand focus back to the article where up and down scroll."""
        find_bar.hide()
        read_page()

    prev_btn.clicked.connect(lambda: retrace(state["history"].back))
    next_btn.clicked.connect(lambda: retrace(state["history"].forward))
    find_toggle.clicked.connect(open_find)
    find_close.clicked.connect(close_find)
    find.textChanged.connect(run_find)
    find.returnPressed.connect(lambda: find_step(True))
    find_next.clicked.connect(lambda: find_step(True))
    find_prev.clicked.connect(lambda: find_step(False))
    esc = QShortcut(QKeySequence("Esc"), find_bar)
    esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    esc.activated.connect(close_find)

    def chosen(item, previous=None):
        if state["quiet"] or item is None:
            return
        name = item.data(0, Qt.ItemDataRole.UserRole)
        if not name:                                            # up or down landed on a heading: carry on past it
            kinds = ["page" if it.data(0, Qt.ItemDataRole.UserRole) else "heading" for it in order]
            was = order.index(previous) if previous in order else None
            target = order[step_over(kinds, was, order.index(item))]
            if target is not item:
                QTimer.singleShot(0, lambda: side.setCurrentItem(target))
            return
        go(name)

    def clicked(url):
        if url.scheme() == "aio-picture":
            path = url.path()
            if not re.fullmatch(r"img/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-]+\.webp", path) or not have_picture(path):
                return
            from PyQt6.QtGui import QPixmap
            from PyQt6.QtWidgets import QDialog, QScrollArea
            original = QPixmap(os.path.join(user, path))
            if original.isNull():
                return
            dialog = QDialog(box)
            dialog.setWindowTitle("Wiki picture")
            layout = QVBoxLayout(dialog)
            scroll = QScrollArea()
            label = QLabel()
            scroll.setWidget(label)
            scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(scroll, 1)
            controls = QHBoxLayout()
            def display(scale):
                label.setPixmap(original.scaled(original.size() * scale, Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
                label.adjustSize()
            for title, scale in (("Actual size", 1), ("2×", 2)):
                button = QPushButton(title)
                button.clicked.connect(lambda _, s=scale: display(s))
                controls.addWidget(button)
            close = QPushButton("Close")
            close.clicked.connect(dialog.accept)
            controls.addWidget(close)
            layout.addLayout(controls)
            display(1)
            dialog.setWindowState(Qt.WindowState.WindowMaximized)
            dialog.exec()
            return
        kind = link_kind(url.toString())
        if kind[0] == "web":
            if iga.open_link(QUrl(kind[1])):
                hide_note()
            else:                                                # no browser, or it refused: let them copy it instead
                show_note(f"Could not open {kind[1]} in a browser.", copy_link=kind[1])
        elif kind[0] == "anchor":
            page.scrollToAnchor(kind[1])
        elif kind[0] == "page":
            go(kind[1], kind[2])

    def read_page():
        """A, or Enter on the list: move to the page, where up and down scroll."""
        page.setFocus()
        hint.setText(HINT_PAGE)

    def to_list():
        """Esc or B while reading: back to the list. False when already there."""
        if not page.hasFocus():
            return False
        side.setFocus()
        hint.setText(HINT_LIST)
        return True

    def main_action():
        if page.hasFocus():
            to_list()
        else:
            read_page()

    def current_row():
        """How far down the list the chosen page is, counting pages only: for a test driver."""
        item = side.currentItem()
        return list(rows.values()).index(item) if item in rows.values() else -1

    def article_at(pos):
        item = side.itemAt(pos)
        name = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        state["menu_article"] = (name, item.text(0)) if name else None
        return ("wiki_page", {}) if name else None

    def article_action(action):
        article = state.pop("menu_article", None)
        if article:
            name, caption = article
            if action == "open":
                go(name)
            elif action == "copy":
                win.copy_text(caption, "Title copied.")

    side.viewport().menu_target_at = article_at
    side.viewport().menu_do = article_action
    side.currentItemChanged.connect(chosen)
    side.itemActivated.connect(lambda _item, _col=0: read_page())
    page.anchorClicked.connect(clicked)
    first = rows.get(HOME.lower())
    if first is not None:
        side.setCurrentItem(first)
    if state["page"] is None:
        go(HOME)
    def recolour():
        """Draw the open page again, where it was. Its colours (the code panels, headings, links and table
        borders) are written into the page when it is opened, so a change of theme, contrast or feature colour
        while it is open left them as they were: black code panels and pale headings on the light theme."""
        if state["page"]:
            at = page.verticalScrollBar().value()
            go(state["page"][:-3], scroll=at, record=False)

    box.recolour = recolour
    box.go, box.current, box.current_row = go, (lambda: state["page"]), current_row
    box.main_action, box.back, box.side, box.page = main_action, to_list, side, page
    box.history = state["history"]
    box.previous = lambda: retrace(state["history"].back)
    box.next = lambda: retrace(state["history"].forward)
    box.open_find, box.close_find = open_find, close_find
    box.find, box.find_step = find, find_step
    return box
