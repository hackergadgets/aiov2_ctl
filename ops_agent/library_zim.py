"""
Kiwix books (ZIM files) for the offline library (#537), read through libzim (Debian: python3-libzim).

This is a thin layer: libzim finds the articles and searches them, and an article's page then goes through the same
cleaning as an EPUB's, so its scripts and its links to the web never reach the screen. No page server is started.
libzim is looked for only when a book is opened, and tests hand in a small stand-in for it.
"""
from types import SimpleNamespace

from .library import MEMBER_LIMIT, BookError, clean_html, decode, inside, title_of

PACKAGE = "python3-libzim"
MISSING = f"Kiwix books need the package {PACKAGE}. Add \"Offline library\" in Settings > Features."
RESULTS = 50
PREFIX = "article:"


def load_libzim():
    """The parts of libzim used here, or None when it is not installed."""
    try:
        from libzim.reader import Archive
        from libzim.search import Query, Searcher
        from libzim.suggestion import SuggestionSearcher
    except Exception:                       # not installed, or built for another Python: either way it cannot be used
        return None
    return SimpleNamespace(Archive=Archive, Query=Query, Searcher=Searcher, SuggestionSearcher=SuggestionSearcher)


def available(load=load_libzim):
    return load() is not None


class ZimBook:
    form = "articles"
    contents = ()

    def __init__(self, path, load=load_libzim):
        self.lib = load()
        if self.lib is None:
            raise BookError(MISSING)
        try:
            self.zim = self.lib.Archive(path)
        except Exception as exc:                            # libzim raises plain RuntimeErrors
            raise BookError("This Kiwix book could not be opened. The file may be incomplete.") from exc
        self.title = self._title() or title_of(path)
        self.full_text = bool(getattr(self.zim, "has_fulltext_index", False))

    def _title(self):
        try:
            return " ".join(bytes(self.zim.get_metadata("Title")).decode("utf-8", "replace").split())
        except Exception:
            return ""

    def close(self):
        self.zim = None

    def main(self):
        """The address of the book's front page, or '' when it has none."""
        try:
            return self.zim.main_entry.get_item().path if self.zim.has_main_entry else ""
        except Exception:
            return ""

    def search(self, words, full_text=False, limit=RESULTS):
        """[(address, title)] of the articles whose titles, or whose words, match."""
        words = " ".join((words or "").split())
        if not words:
            return []
        if full_text and not self.full_text:
            raise BookError("This book has no full text index, so only its titles can be searched.")
        try:
            if full_text:
                found = self.lib.Searcher(self.zim).search(self.lib.Query().set_query(words))
            else:
                found = self.lib.SuggestionSearcher(self.zim).suggest(words)
            paths = list(found.getResults(0, limit))
        except Exception as exc:
            raise BookError("The search did not work in this book.") from exc
        if not full_text:                                   # libzim leaves out a title that is also its address
            for title in dict.fromkeys((words, words[:1].upper() + words[1:], words.lower(), words.title())):
                try:
                    path = self.zim.get_entry_by_title(title).path
                except Exception:
                    continue
                paths = [path] + [other for other in paths if other != path]
                break
        rows = []
        for path in paths[:limit]:
            try:
                title = self.zim.get_entry_by_path(path).title
            except Exception:
                title = ""
            rows.append((path, title or path))
        return rows

    def article(self, path):
        """(address, title, safe HTML) of one article. The address is where it really is, after any redirect, so
        that its own links are followed from the right place."""
        try:
            entry = self.zim.get_entry_by_path(path)
            item = entry.get_item()
            size, kind, where, title = item.size, item.mimetype, item.path, item.title or entry.title
        except Exception as exc:
            raise BookError("That article is not in this book.") from exc
        if not kind.startswith(("text/html", "text/plain", "application/xhtml")):
            raise BookError("That is not an article: it is a picture or another kind of file.")
        if size > MEMBER_LIMIT:
            raise BookError("That article is too large to open safely.")
        try:
            text = decode(bytes(item.content))
        except Exception as exc:
            raise BookError("That article could not be read. The book may be damaged.") from exc
        if kind.startswith("text/plain"):
            from html import escape
            return where, title, f"<pre>{escape(text)}</pre>"

        def link(href):
            target = inside(where, href)
            return f"{PREFIX}{target[0]}#{target[1]}" if target else None
        return where, title, clean_html(text, link)


def article_link(address):
    """(article address, '#anchor' or '') for a link in an article, or None."""
    if not address.startswith(PREFIX):
        return None
    path, _, anchor = address[len(PREFIX):].rpartition("#")
    return path, "#" + anchor if anchor else ""
