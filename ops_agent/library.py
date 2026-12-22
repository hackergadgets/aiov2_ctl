"""
The offline library (#537): which books are on this device, where each was left, and reading text, Markdown and
EPUB books. PDF pages are in library_pdf.py and Kiwix (ZIM) books in library_zim.py.

Everything here is pure Python with no Qt, and it only ever reads a book. A book is somebody else's file, so it is
never trusted: nothing in it is run, nothing it links to is fetched, no part of it is written to disk, and every
read has a limit so a broken or hostile file gives a plain message instead of filling the memory.
"""
import json
import os
import posixpath
import re
import stat
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib
from html import escape
from html.parser import HTMLParser
from typing import NamedTuple
from urllib.parse import unquote

from .persistence import atomic_write_text, regular_file_opener

KINDS = {".pdf": "pdf", ".epub": "epub", ".txt": "text", ".text": "text", ".md": "markdown", ".markdown": "markdown",
         ".zim": "zim", ".zimaa": "zim"}                # .zimaa: the first piece of a ZIM book split into parts
KIND_NAMES = {"pdf": "PDF", "epub": "EPUB", "text": "Text", "markdown": "Markdown", "zim": "Kiwix book"}
KNOWN_FOLDERS = ("Books", "Documents", "Downloads", "Kiwix", os.path.join(".local", "share", "kiwix"),
                 os.path.join(".local", "share", "kiwix-desktop"))
SCAN_DEPTH = 4                          # folders below a library folder that are looked in
SCAN_BOOKS = 2000                       # enough for a big shelf, and an end to a scan of the wrong folder
SCAN_ENTRIES = 50000                    # files and folders looked at, whether they are books or not

STORE_LIMIT = 2 << 20
MAX_POSITIONS = 500
TEXT_LIMIT = 16 << 20                   # a whole text or Markdown book
MEMBER_LIMIT = 8 << 20                  # one part of an EPUB, once unpacked
MEMBER_COUNT = 20000
PART_CHARS = 60000                      # a long text is shown in parts of about this size, so turning is quick

TEXT_SIZES = (10, 12, 14, 16, 18, 20, 24, 28)
DEFAULT_TEXT_SIZE = 14


class BookError(Exception):
    """Why a book cannot be read, in words that can go straight on the screen."""


# ---- finding books -----------------------------------------------------------------------------------------------

class Book(NamedTuple):
    path: str
    title: str
    kind: str
    size: int
    folder: str


def kind_of(path):
    """'pdf', 'epub', 'text', 'markdown' or 'zim' from the file's ending, or None when it is not a book."""
    return KINDS.get(os.path.splitext(path)[1].lower())


def title_of(path):
    """A readable title from a file name."""
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"[_\s]+", " ", stem).strip() or os.path.basename(path)


def known_folders(home=None):
    home = home or os.path.expanduser("~")
    return [os.path.join(home, name) for name in KNOWN_FOLDERS]


def scan(folders, depth=SCAN_DEPTH, limit=SCAN_BOOKS, entries=SCAN_ENTRIES):
    """(books sorted by title, True when a limit stopped it early). Hidden files and folders inside a library
    folder are passed over, and links to folders are not followed, so a link cannot lead round in a circle. A
    folder that is missing or cannot be read simply holds no books."""
    books, seen_books, seen_folders, looked = [], set(), set(), 0
    todo = [(os.path.abspath(os.path.expanduser(f)), 0) for f in reversed(list(folders))]
    while todo:
        folder, level = todo.pop()
        real = os.path.realpath(folder)
        if real in seen_folders:
            continue
        seen_folders.add(real)
        try:
            with os.scandir(folder) as listing:
                for entry in listing:
                    looked += 1
                    if looked > entries:
                        return _by_title(books), True
                    if entry.name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if level < depth:
                                todo.append((entry.path, level + 1))
                            continue
                        kind = kind_of(entry.name)
                        if kind is None or not entry.is_file():
                            continue
                        size, where = entry.stat().st_size, os.path.realpath(entry.path)
                    except OSError:
                        continue
                    if where in seen_books:
                        continue
                    if len(books) >= limit:
                        return _by_title(books), True
                    seen_books.add(where)
                    books.append(Book(entry.path, title_of(entry.name), kind, size, folder))
        except OSError:
            continue
    return _by_title(books), False


def _by_title(books):
    return sorted(books, key=lambda b: (b.title.casefold(), b.path))


def matching(books, words):
    """The books whose title or kind holds every word typed."""
    wanted = (words or "").casefold().split()
    return [b for b in books if all(w in f"{b.title} {KIND_NAMES[b.kind]}".casefold() for w in wanted)]


def size_text(size):
    if size < 1 << 20:
        return f"{max(1, round(size / 1024))} KB"
    if size < 1 << 30:
        return f"{size / (1 << 20):.1f} MB"
    return f"{size / (1 << 30):.1f} GB"


# ---- the store: extra folders, text size and where each book was left ----------------------------------------------

def store_path():
    return os.path.join(os.path.expanduser("~"), ".config", "ops_gui", "library.json")


def _number(value, low, high, default):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        return default                                      # NaN fails the comparison too
    return value


def clean_position(raw):
    """One remembered position with every field checked: a store edited by hand must not stop a book opening."""
    raw = raw if isinstance(raw, dict) else {}
    where = raw.get("where")
    return {"section": int(_number(raw.get("section"), 0, 10 ** 7, 0)),
            "fraction": float(_number(raw.get("fraction"), 0, 1, 0.0)),
            "zoom": float(_number(raw.get("zoom"), 0.25, 8, 1.0)),
            "where": where if isinstance(where, str) and len(where) <= 4096 else "",
            "time": float(_number(raw.get("time"), 0, 10 ** 11, 0.0))}


class Store:
    """A small private JSON file. Each change reads it again first, so the Settings card and the Library tab
    cannot undo one another."""

    def __init__(self, path=None):
        self.path = path or store_path()

    def read(self):
        data = {}
        try:
            with open(self.path, "rb", opener=regular_file_opener) as f:
                raw = f.read(STORE_LIMIT + 1)
            if len(raw) <= STORE_LIMIT:
                data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            pass
        data = data if isinstance(data, dict) else {}
        folders = data.get("folders")
        places = data.get("positions")
        size = data.get("text_size")
        return {"folders": [f for f in folders if isinstance(f, str) and os.path.isabs(f)]
                if isinstance(folders, list) else [],
                "text_size": size if size in TEXT_SIZES else DEFAULT_TEXT_SIZE,
                "positions": {k: clean_position(v) for k, v in places.items()} if isinstance(places, dict) else {}}

    def _change(self, change):
        """Apply `change` to what is on disk. True when it was saved."""
        data = self.read()
        change(data)
        keep = sorted(data["positions"].items(), key=lambda kv: kv[1]["time"], reverse=True)[:MAX_POSITIONS]
        data["positions"] = dict(keep)
        try:
            atomic_write_text(self.path, json.dumps(data, indent=1))
        except (OSError, UnicodeEncodeError):               # a file name that is not valid text cannot be kept
            return False
        return True

    def folders(self):
        return self.read()["folders"]

    def add_folder(self, folder):
        folder = os.path.abspath(os.path.expanduser(folder))

        def add(data):
            if folder not in data["folders"]:
                data["folders"].append(folder)
        return self._change(add)

    def remove_folder(self, folder):
        def remove(data):
            data["folders"] = [f for f in data["folders"] if f != folder]
        return self._change(remove)

    def text_size(self):
        return self.read()["text_size"]

    def set_text_size(self, size):
        return size in TEXT_SIZES and self._change(lambda data: data.update(text_size=size))

    def position(self, path):
        """Where this book was left, or the start of it."""
        return self.read()["positions"].get(os.path.realpath(path), clean_position({}))

    def set_position(self, path, now=None, **fields):
        place = clean_position(dict(fields, time=time.time() if now is None else now))
        return self._change(lambda data: data["positions"].update({os.path.realpath(path): place}))


def step_size(size, up):
    """The next text size up or down, stopping at the ends."""
    at = TEXT_SIZES.index(size) if size in TEXT_SIZES else TEXT_SIZES.index(DEFAULT_TEXT_SIZE)
    return TEXT_SIZES[max(0, min(len(TEXT_SIZES) - 1, at + (1 if up else -1)))]


def left_at(kind, place):
    """A few words for the shelf on where a book was left, or '' when it has not been opened."""
    if not place or not place["time"]:
        return ""
    if kind == "zim":
        return "opened before"
    return f"left at {'page' if kind == 'pdf' else 'part'} {place['section'] + 1}"


def last_open(positions):
    """(state, summary) for the book opened most recently, from the saved places."""
    path, place = max(positions.items(), key=lambda kv: kv[1]["time"], default=("", None))
    if not place or not place["time"]:
        return "Idle", "No book opened yet"
    where = left_at(kind_of(path), place)
    return "Last read", title_of(os.path.basename(path)) + (f", {where.removeprefix('left at ')}"
                                                            if where.startswith("left at ") else "")


# ---- safe HTML ---------------------------------------------------------------------------------------------------

_KEEP = frozenset("p div h1 h2 h3 h4 h5 h6 ul ol li dl dt dd blockquote pre code tt kbd samp em i cite dfn var b "
                  "strong u s small big sub sup table thead tbody tfoot tr td th caption".split())
_VOID = frozenset(("br", "hr"))
_BLOCKS = frozenset(("section", "article", "main", "header", "footer", "aside", "figure", "figcaption", "address"))
_DROP = frozenset("script style head svg math iframe object embed applet audio video canvas form button select "
                  "textarea template noscript".split())


class _Cleaner(HTMLParser):
    """Rebuild a page from a short list of harmless tags. What is not on the list is left out rather than what
    looks dangerous being taken out, so something nobody thought of is left out too. No attribute survives except
    a link the caller vouches for and the name a link inside the book can point at."""

    def __init__(self, link):
        super().__init__(convert_charrefs=True)
        self.link, self.out, self.open, self.dropping, self.depth = link, [], [], None, 0

    def handle_starttag(self, tag, attrs):
        if self.dropping:
            self.depth += tag == self.dropping
            return
        if tag in _DROP:
            self.dropping, self.depth = tag, 1
            return
        self.element(tag, dict(attrs))

    def handle_startendtag(self, tag, attrs):               # <script src="x"/> has nothing inside it to drop
        if self.dropping or tag in _DROP:
            return
        self.element(tag, dict(attrs))
        if tag not in _VOID:
            self.handle_endtag(tag)

    def element(self, tag, attrs):
        name = attrs.get("id") or (attrs.get("name") if tag == "a" else None)
        tag = "div" if tag in _BLOCKS else tag
        anchor = f'<a name="{escape(name)}"></a>' if name else ""
        if tag in _VOID:
            self.out.append(anchor + f"<{tag}>")
        elif tag in ("img", "image"):
            words = (attrs.get("alt") or "").strip()
            self.out.append(anchor + f"<i>[Picture{': ' + escape(words) if words else ''}]</i>")
        elif tag == "a":
            target = self.link(attrs.get("href") or "") if attrs.get("href") else None
            self.out.append(anchor)
            if target:
                self.out.append(f'<a href="{escape(target)}">')
                self.open.append("a")
            else:
                self.open.append("")                        # its closing tag has nothing to close
        elif tag in _KEEP:
            # A name between a table's rows would be thrown out of the table, so only cells carry one.
            table = tag in ("table", "thead", "tbody", "tfoot", "tr", "ul", "ol", "dl")
            if tag in ("table", "ul", "ol", "dl"):
                self.out.append(f"{anchor}<{tag}>")
            else:
                self.out.append(f"<{tag}>" if table else f"<{tag}>{anchor}")
            self.open.append(tag)
        elif anchor:
            self.out.append(anchor)

    def handle_endtag(self, tag):
        if self.dropping:
            if tag == self.dropping:
                self.depth -= 1
                if not self.depth:
                    self.dropping = None
            return
        tag = "div" if tag in _BLOCKS else tag
        if tag == "a":
            for i in range(len(self.open) - 1, -1, -1):
                if self.open[i] in ("a", ""):
                    if self.open.pop(i):
                        self.out.append("</a>")
                    return
        elif tag in self.open:
            while True:                                     # close what was left open inside it as well
                last = self.open.pop()
                if last:
                    self.out.append(f"</{last}>")
                if last == tag:
                    return

    def handle_data(self, data):
        if not self.dropping:
            self.out.append(escape(data, quote=False))


def clean_html(text, link=lambda href: None):
    """A book's page as plain, safe HTML. `link` is given each link's address and answers with the address to use
    or None to leave only its words. Pictures become their description."""
    # HTMLParser reads <title/> and <script/> as open to the end of the page only when they are not closed; a
    # page with no </script> therefore loses its remainder, which is the safe way round.
    cleaner = _Cleaner(link)
    cleaner.feed(text)
    cleaner.close()
    cleaner.out.extend(f"</{tag}>" for tag in reversed(cleaner.open) if tag)
    return "".join(cleaner.out)


_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def inside(base, href):
    """(member path, anchor) for a link from the file `base` to another file of the same book, or None when it
    leads anywhere else: another site, an absolute path, or up and out of the book."""
    href = (href or "").strip()
    if not href or _SCHEME.match(href) or href.startswith(("/", "\\")):
        return None
    path, _, anchor = href.partition("#")
    path, anchor = unquote(path.partition("?")[0]), unquote(anchor)
    if not path:
        return base, anchor
    whole = posixpath.normpath(posixpath.join(posixpath.dirname(base), path))
    if "\\" in whole or "\0" in whole or whole.startswith(("/", "../")) or whole in ("..", "."):
        return None
    return whole, anchor


# ---- books that flow: text, Markdown and EPUB --------------------------------------------------------------------

class Entry(NamedTuple):
    """One line of a book's contents. `anchor` is '#name' for a named place or 'heading:N' for the Nth heading of
    that part, or '' for the start of the part."""
    title: str
    level: int
    section: int
    anchor: str


def decode(raw):
    """Bytes as text. Files made on Windows are often UTF-16 with a mark at the front, or Windows-1252."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def read_text_file(path, limit=TEXT_LIMIT):
    try:
        with open(path, "rb", opener=_book_opener) as f:
            raw = f.read(limit + 1)
    except OSError as exc:
        raise BookError(f"This book could not be read: {exc.strerror or exc}.") from exc
    if len(raw) > limit:
        raise BookError(f"This file is larger than {size_text(limit)}, which is more than the reader opens as text.")
    return decode(raw).replace("\r\n", "\n").replace("\r", "\n")


def _book_opener(path, flags):
    """Open a book without waiting for ever on a pipe that has been given a book's name."""
    fd = os.open(path, flags | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("it is not an ordinary file")
    return fd


def split_text(text, size=PART_CHARS):
    """A long text in parts of about `size`, broken between paragraphs where there is one, else between lines."""
    parts, at = [], 0
    while len(text) - at > size:
        end = at + size
        for mark in ("\n\n", "\n", " "):
            cut = text.rfind(mark, at + size // 2, end)
            if cut >= 0:
                end = cut + len(mark)
                break
        parts.append(text[at:end])
        at = end
    parts.append(text[at:])
    return parts


_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_MD_PICTURE = re.compile(r"!\[([^\]\n]*)\](?:\([^)\n]*\)|\[[^\]\n]*\])")
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\([^)\n]*\)")


def split_markdown(text, size=PART_CHARS):
    """(parts, contents). Parts break at a heading once they are long enough; the contents are every heading of
    the first three levels. Headings are the '#' kind, and a '#' line inside a code block is not one."""
    parts, contents, current, length, headings, fence = [], [], [], 0, 0, ""
    for line in text.split("\n"):
        mark = _FENCE.match(line)
        if mark:
            run = mark.group(1)
            if not fence:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence):
                fence = ""
        heading = None if fence or mark else _HEADING.match(line)
        if length >= size and (heading or (not fence and not line.strip()) or length >= 2 * size):
            parts.append("\n".join(current))
            current, length, headings = [], 0, 0
            if fence:                                       # a very long code block carries on as code
                current.append(fence)
        if heading:
            words = _MD_LINK.sub(r"\1", heading.group(2)).replace("`", "").replace("*", "").strip()
            if words and len(heading.group(1)) <= 3:
                contents.append(Entry(words, len(heading.group(1)), len(parts), f"heading:{headings}"))
            headings += 1
        current.append(line)
        length += len(line) + 1
    parts.append("\n".join(current))
    return parts, contents


def markdown_words(text):
    """Markdown with each picture turned into its description, so the reader never goes looking for a file."""
    return _MD_PICTURE.sub(lambda m: f"*[Picture{': ' + m.group(1) if m.group(1) else ''}]*", text)


class TextBook:
    """A plain text file."""
    form = "text"

    def __init__(self, path):
        self.title = title_of(path)
        self.parts = split_text(read_text_file(path))
        count = len(self.parts)
        self.contents = [Entry(f"Part {n + 1}", 1, n, "") for n in range(count)] if count > 1 else []

    def __len__(self):
        return len(self.parts)

    def section(self, n):
        return self.parts[n]

    def close(self):
        pass


class MarkdownBook(TextBook):
    form = "markdown"

    def __init__(self, path):
        self.title = title_of(path)
        self.parts, self.contents = split_markdown(read_text_file(path))

    def section(self, n):
        return markdown_words(self.parts[n])


def _tag(element):
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


def _all(root, name):
    return [e for e in root.iter() if _tag(e) == name]


def _words(element):
    return " ".join("".join(element.itertext()).split())


class EpubBook:
    """An EPUB: a zip of web pages with a list of the order to read them in. Members are read into memory one at a
    time and never unpacked to disk, so a member's name cannot write anywhere."""
    form = "html"

    def __init__(self, path):
        self.title = title_of(path)
        try:
            self.file = open(path, "rb", opener=_book_opener)
        except OSError as exc:
            raise BookError(f"This book could not be read: {exc.strerror or exc}.") from exc
        try:
            self.zip = zipfile.ZipFile(self.file)
        except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError) as exc:
            self.file.close()
            raise BookError("This is not a readable EPUB book.") from exc
        try:
            if len(self.zip.infolist()) > MEMBER_COUNT:
                raise BookError("This EPUB has too many parts to be a real book.")
            self._names = set(self.zip.namelist())
            self._open()
        except BaseException:
            self.close()
            raise

    def close(self):
        self.zip.close()
        self.file.close()                                   # ZipFile leaves a file it was handed open

    def member(self, name, limit=MEMBER_LIMIT):
        """The bytes of one part. The size a zip states can be a lie, so the limit is on what is really read."""
        if name not in self._names:
            raise BookError("Part of this EPUB is missing.")
        info = self.zip.getinfo(name)
        if info.flag_bits & 1:
            raise BookError("This EPUB is locked with a password.")
        try:
            with self.zip.open(info) as f:
                raw = f.read(limit + 1)
        except (OSError, EOFError, zipfile.BadZipFile, zlib.error, RuntimeError, ValueError) as exc:
            raise BookError("Part of this EPUB is damaged.") from exc
        if len(raw) > limit:
            raise BookError("Part of this EPUB is too large to open safely.")
        return raw

    def xml(self, name):
        """A part as XML. One that defines its own entities is refused: a few lines of those can unpack to
        gigabytes, and no real book list needs them."""
        text = decode(self.member(name))
        if "<!ENTITY" in text:
            raise BookError("This EPUB has a contents file that is not safe to read.")
        try:
            return ET.fromstring(text)
        except (ET.ParseError, ValueError, LookupError) as exc:
            raise BookError("This EPUB has a damaged contents file.") from exc

    def _open(self):
        roots = [e.get("full-path") for e in _all(self.xml("META-INF/container.xml"), "rootfile") if e.get("full-path")]
        opf = inside("", roots[0]) if roots else None
        if opf is None:
            raise BookError("This EPUB does not say where its pages are.")
        opf = opf[0]
        package = self.xml(opf)
        titles = [_words(e) for e in _all(package, "title")]
        self.title = next((t for t in titles if t), self.title)
        items = {}
        for e in _all(package, "item"):
            where = inside(opf, e.get("href"))
            if e.get("id") and where:
                items[e.get("id")] = (where[0], e.get("media-type") or "", (e.get("properties") or "").split())
        self.sections = []
        for ref in _all(package, "itemref"):
            name, kind, _ = items.get(ref.get("idref"), ("", "", ()))
            if name in self._names and name not in self.sections and "html" in kind:
                self.sections.append(name)
        if not self.sections:
            raise BookError("This EPUB has no pages that can be read.")
        if self._locked():
            raise BookError("This EPUB is copy protected, so it cannot be opened here.")
        self._index = {name: n for n, name in enumerate(self.sections)}
        self.contents = self._contents(items, package) or [
            Entry(f"Part {n + 1}", 1, n, "") for n in range(len(self.sections))]

    def _locked(self):
        """True when the pages themselves are encrypted. Many open books encrypt only their fonts."""
        if "META-INF/encryption.xml" not in self._names:
            return False
        names = {unquote(e.get("URI") or "") for e in _all(self.xml("META-INF/encryption.xml"), "CipherReference")}
        return bool(names & set(self.sections))

    def _contents(self, items, package):
        """The book's own contents: the EPUB 3 list, or the older NCX one. A damaged list is not a reason to
        refuse the book, so it falls back to numbered parts."""
        nav = next((name for name, _, properties in items.values() if "nav" in properties), None)
        toc = next((e.get("toc") for e in _all(package, "spine") if e.get("toc")), None)
        ncx = items[toc][0] if toc in items else next(
            (name for name, kind, _ in items.values() if kind == "application/x-dtbncx+xml"), None)
        for name, read in ((nav, self._nav), (ncx, self._ncx)):
            if name:
                try:
                    found = read(name)
                except (BookError, RecursionError):
                    continue
                if found:
                    return found
        return []

    def _entry(self, base, href, words, level):
        where = inside(base, href)
        if where is None or where[0] not in self._index or not words:
            return []
        return [Entry(words, level, self._index[where[0]], "#" + where[1] if where[1] else "")]

    def _nav(self, name):
        lists = _all(self.xml(name), "nav")
        kind = "{http://www.idpf.org/2007/ops}type"
        chosen = next((n for n in lists if "toc" in (n.get(kind) or "").split()), lists[0] if lists else None)
        found = []

        def walk(element, level):
            for child in element:
                if _tag(child) == "a":
                    found.extend(self._entry(name, child.get("href"), _words(child), level))
                else:
                    walk(child, level + (_tag(child) == "ol"))
        if chosen is not None:
            walk(chosen, 0)
        return found

    def _ncx(self, name):
        found = []

        def walk(element, level):
            for point in element:
                if _tag(point) != "navPoint":
                    continue
                words = next((_words(e) for e in point if _tag(e) == "navLabel"), "")
                href = next((e.get("src") for e in point if _tag(e) == "content"), None)
                found.extend(self._entry(name, href, words, level))
                walk(point, level + 1)
        for tree in _all(self.xml(name), "navMap"):
            walk(tree, 1)
        return found

    def __len__(self):
        return len(self.sections)

    def section(self, n):
        name = self.sections[n]

        def link(href):
            where = inside(name, href)
            if where is None or where[0] not in self._index:
                return None                                 # another site, or a part that is not a page: words only
            return f"book:{self._index[where[0]]}#{where[1]}"
        return clean_html(decode(self.member(name)), link)


def book_link(address):
    """(part number, '#anchor' or '') for a link clean_html made in an EPUB, or None."""
    m = re.fullmatch(r"book:(\d{1,7})#(.*)", address, re.S)
    return (int(m.group(1)), "#" + m.group(2) if m.group(2) else "") if m else None


FLOWING = {"text": TextBook, "markdown": MarkdownBook, "epub": EpubBook}


def open_flowing(book):
    return FLOWING[book.kind](book.path)
