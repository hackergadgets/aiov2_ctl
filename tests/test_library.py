"""The offline library: finding books, safe reading, search and "where I left it" (#537). Every book here is made up."""
import os
import time
import zipfile
from types import SimpleNamespace

import pytest

from ops_agent import library, library_pdf, library_zim
from ops_agent.library import BookError

CONTAINER = ('<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
             '<rootfile full-path="OPS/book.opf"/></rootfiles></container>')
OPF = """<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/">
<metadata><dc:title>A Small Book</dc:title></metadata><manifest>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="one" href="text/one.xhtml" media-type="application/xhtml+xml"/>
<item id="two" href="text/two%20b.xhtml" media-type="application/xhtml+xml"/>
<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
<item id="out" href="../../../etc/passwd" media-type="application/xhtml+xml"/>
</manifest><spine toc="ncx"><itemref idref="one"/><itemref idref="two"/><itemref idref="out"/></spine></package>"""
NAV = """<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body>
<nav epub:type="toc"><ol><li><a href="text/one.xhtml">First</a><ol><li><a href="text/two%20b.xhtml#deep">Deeper</a>
</li></ol></li><li><a href="https://example.org/">Away</a></li></ol></nav></body></html>"""
NCX = """<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap><navPoint><navLabel><text>Old first</text></navLabel>
<content src="text/one.xhtml"/><navPoint><navLabel><text>Old deeper</text></navLabel><content src="text/two%20b.xhtml"/>
</navPoint></navPoint></navMap></ncx>"""
ONE = """<html><head><title>x</title><script>steal()</script><style>p{}</style></head><body onload="bad()">
<h1 id="top">One</h1><p style="background:url(http://bad.example/x)">Hello &amp; <a href="two%20b.xhtml#deep">on</a>
<a href="https://bad.example/">away</a> <a href="javascript:bad()">run</a> <a href="../../../../etc/passwd">up</a>
<img src="http://bad.example/p.png" alt="A cat"/><script src="x.js"/> after</p></body></html>"""


def make_epub(path, nav=NAV, ncx=NCX, **extra):
    members = {"META-INF/container.xml": CONTAINER, "OPS/book.opf": OPF, "OPS/nav.xhtml": nav, "OPS/toc.ncx": ncx,
               "OPS/text/one.xhtml": ONE,
               "OPS/text/two b.xhtml": '<body><p id="deep">Two</p>' + "<p>line</p>" * 400 + "</body>", **extra}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in members.items():
            if text is not None:
                z.writestr(name, text)
    return str(path)


# ---- finding books

def test_kinds_go_by_the_file_ending():
    names = ("a.PDF", "a.epub", "a.txt", "a.md", "w.zim", "w.zimaa", "w.zimab", "a.exe")
    assert [library.kind_of(n) for n in names] == [
        "pdf", "epub", "text", "markdown", "zim", "zim", None, None]


def test_scan_finds_books_and_passes_over_the_rest(tmp_path):
    (tmp_path / "b" / "deep").mkdir(parents=True)
    (tmp_path / ".hidden").mkdir()
    for name in ("b/Zebra_guide.pdf", "b/deep/apple.txt", ".hidden/no.pdf", "b/.no.pdf", "b/photo.png"):
        (tmp_path / name).write_text("x")
    (tmp_path / "b" / "folder.pdf").mkdir()
    (tmp_path / "b" / "round").symlink_to(tmp_path)
    (tmp_path / "b" / "same.pdf").symlink_to(tmp_path / "b" / "Zebra_guide.pdf")
    os.mkfifo(tmp_path / "b" / "pipe.pdf")
    books, stopped = library.scan([str(tmp_path / "missing"), str(tmp_path), str(tmp_path / "b")])
    assert len(books) == 2 and not stopped                              # each file once, however it is reached
    assert books[0].title == "apple" and books[0].kind == "text"
    assert library.matching(books, "PDF")[0].size == 1
    assert library.matching(books, "apple pdf") == []


def test_scan_stops_at_its_limits(tmp_path):
    for n in range(6):
        (tmp_path / f"{n}.txt").write_text("x")
    assert library.scan([str(tmp_path)], limit=3)[1] is True
    assert library.scan([str(tmp_path)], entries=3)[1] is True
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "deep.txt").write_text("x")
    assert len(library.scan([str(tmp_path)], depth=1)[0]) == 6


# ---- where it was left

def test_a_place_is_remembered_and_private(tmp_path):
    store = library.Store(str(tmp_path / "c" / "library.json"))
    book = str(tmp_path / "a.txt")
    assert store.position(book)["time"] == 0
    assert store.set_position(book, section=3, fraction=0.5, zoom=1.5, where="A/x", now=9)
    assert library.Store(store.path).position(book) == {
        "section": 3, "fraction": 0.5, "zoom": 1.5, "where": "A/x", "time": 9.0}
    assert os.stat(store.path).st_mode & 0o777 == 0o600
    assert store.add_folder(str(tmp_path)) and store.add_folder(str(tmp_path)) and store.folders() == [str(tmp_path)]
    assert store.set_text_size(18) and not store.set_text_size(17) and store.text_size() == 18
    assert store.position(book)["section"] == 3                         # the other changes left it alone
    assert store.remove_folder(str(tmp_path)) and store.folders() == []


def test_a_spoiled_store_gives_the_start_of_the_book(tmp_path):
    path = tmp_path / "library.json"
    path.write_text('{"positions": {"/a": {"section": -4, "fraction": NaN, "zoom": "big", "where": 3}}, "folders": 7}')
    store = library.Store(str(path))
    assert store.read()["positions"]["/a"] == library.clean_position({})
    assert store.folders() == []
    path.write_text("not json")
    assert store.position("/a") == library.clean_position(None)


def test_only_the_newest_places_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "MAX_POSITIONS", 2)
    store = library.Store(str(tmp_path / "library.json"))
    for n in range(4):
        store.set_position(f"/book{n}", section=n, now=n + 1)
    assert sorted(store.read()["positions"]) == ["/book2", "/book3"]


# ---- text and Markdown

def test_text_from_windows_and_long_text_in_parts(tmp_path):
    book = tmp_path / "a.txt"
    book.write_bytes("caf\u00e9\r\nline".encode("utf-16"))
    assert library.TextBook(str(book)).section(0) == "caf\u00e9\nline"
    assert library.decode(b"caf\xe9") == "caf\u00e9"
    text = ("word " * 30 + "\n\n") * 50
    parts = library.split_text(text, 1000)
    assert "".join(parts) == text and all(len(p) <= 1000 for p in parts) and parts[0].endswith("\n\n")
    assert "".join(library.split_text("x" * 2500, 1000)) == "x" * 2500


def test_text_limits_and_pipes(tmp_path):
    big = tmp_path / "a.txt"
    big.write_bytes(b"x" * 50)
    with pytest.raises(BookError, match="larger than"):
        library.read_text_file(str(big), limit=49)
    os.mkfifo(tmp_path / "p.txt")
    with pytest.raises(BookError):
        library.read_text_file(str(tmp_path / "p.txt"))
    with pytest.raises(BookError):
        library.read_text_file(str(tmp_path / "gone.txt"))


def test_markdown_contents_know_code_from_headings():
    text = "# One\n\n```\n# not a heading\n```\n## [Two](x) `b`\n" + "words\n" * 40 + "# Three\nend"
    parts, contents = library.split_markdown(text, 100)
    assert "\n".join(parts) == text
    assert [(e.title, e.level) for e in contents] == [("One", 1), ("Two b", 2), ("Three", 1)]
    assert contents[1].section == 0 and contents[1].anchor == "heading:1"
    assert contents[2].section > 0
    assert library.markdown_words("a ![cat](http://x/y.png) b") == "a *[Picture: cat]* b"


# ---- EPUB

def test_epub_reads_in_order_with_its_contents(tmp_path):
    book = library.EpubBook(make_epub(tmp_path / "a.epub"))
    assert (book.title, len(book)) == ("A Small Book", 2)
    assert book.contents == [library.Entry("First", 1, 0, ""), library.Entry("Deeper", 2, 1, "#deep")]
    assert '<a name="deep"></a>Two' in book.section(1)
    book.close()


@pytest.mark.parametrize("nav", ["<broken", "<html><nav/></html>", '<!DOCTYPE x [<!ENTITY a "b">]><html/>'])
def test_epub_falls_back_to_the_older_contents(tmp_path, nav):
    book = library.EpubBook(make_epub(tmp_path / "a.epub", nav=nav))
    assert [(e.title, e.level, e.section) for e in book.contents] == [("Old first", 1, 0), ("Old deeper", 2, 1)]
    book = library.EpubBook(make_epub(tmp_path / "b.epub", nav=nav, ncx="<no"))
    assert [e.title for e in book.contents] == ["Part 1", "Part 2"]


def test_nothing_in_a_page_can_run_or_be_fetched(tmp_path):
    page = library.EpubBook(make_epub(tmp_path / "a.epub")).section(0)
    for bad in ("script", "steal", "onload", "style", "http", "javascript", "passwd", "src="):
        assert bad not in page, bad
    assert "Hello &amp; " in page and "[Picture: A cat]" in page and " after" in page
    assert 'href="book:1#deep"' in page and page.count("href=") == 1
    for words in ("away", "run", "up"):
        assert words in page                                            # the words of a dead link stay


def test_clean_html_with_awkward_pages():
    assert library.clean_html("<svg><script>x</script><svg>y</svg>z</svg>ok") == "ok"
    assert library.clean_html("<p>a<b>c</p>d") == "<p>a<b>c</b></p>d"
    assert library.clean_html("</p>a</a>") == "a"
    assert library.clean_html("<p>&lt;script&gt;") == "<p>&lt;script&gt;</p>"
    assert library.clean_html('<p id="&quot;><script>">x</p>') == '<p><a name="&quot;&gt;&lt;script&gt;"></a>x</p>'


def test_links_never_leave_the_book():
    assert library.inside("OPS/text/a.html", "../b%20c.html#x") == ("OPS/b c.html", "x")
    assert library.inside("OPS/a.html", "#x") == ("OPS/a.html", "x")
    for href in ("", "/etc/passwd", "../../x", "..", "http://x/", "file:///x", "//host/x", "..\\x", "a%5Cb",
                 "%2e%2e/%2e%2e/x", None):
        assert library.inside("OPS/a.html", href) is None, href


def test_a_hostile_epub_is_refused_plainly(tmp_path, monkeypatch):
    path = tmp_path / "a.epub"
    path.write_bytes(b"not a zip")
    with pytest.raises(BookError, match="not a readable EPUB"):
        library.EpubBook(str(path))
    bomb = OPF.replace("<package", '<!DOCTYPE p [<!ENTITY a "aaaa">]><package', 1)
    with pytest.raises(BookError, match="not safe"):
        library.EpubBook(make_epub(path, **{"OPS/book.opf": bomb}))
    with pytest.raises(BookError, match="where its pages are"):
        library.EpubBook(make_epub(path, **{"META-INF/container.xml": CONTAINER.replace("OPS/", "../../")}))
    with pytest.raises(BookError, match="missing"):
        library.EpubBook(make_epub(path, **{"META-INF/container.xml": None}))
    locked = '<encryption><CipherReference URI="OPS/text/one.xhtml"/></encryption>'
    with pytest.raises(BookError, match="copy protected"):
        library.EpubBook(make_epub(path, **{"META-INF/encryption.xml": locked}))
    fonts = library.EpubBook(make_epub(path, **{"META-INF/encryption.xml": locked.replace("text/one.xhtml", "f.otf")}))
    assert len(fonts) == 2                                              # only a font is locked: the book opens
    big = library.EpubBook(make_epub(path, **{"OPS/text/one.xhtml": "x" * 5000}))
    with pytest.raises(BookError, match="too large"):
        big.member("OPS/text/one.xhtml", limit=4999)
    monkeypatch.setattr(library, "MEMBER_COUNT", 3)
    with pytest.raises(BookError, match="too many"):
        library.EpubBook(make_epub(path))


# ---- PDF

PDFINFO = b"Title: x\nPages:           3\nEncrypted:       no\nPage    2 size:  200 x 100 pts\nPage    2 rot:   90\n"


class FakePoppler:
    def __init__(self, info=PDFINFO, png=b"PNG", code=0, err=b""):
        self.calls, self.info, self.png, self.code, self.err = [], info, png, code, err

    def __call__(self, argv, **options):
        assert isinstance(argv, list) and not options.get("shell") and options["timeout"]
        self.calls.append(argv)
        out = self.info if argv[0] == "pdfinfo" else self.png
        return SimpleNamespace(returncode=self.code, stdout=out, stderr=self.err)


def test_pdf_pages_are_asked_for_by_argument_list(tmp_path):
    run = FakePoppler()
    book = library_pdf.PdfBook(str(tmp_path / "-r; rm.pdf"), run=run, found=lambda: True)
    assert len(book) == 3
    assert book.draw(1, 400, 2.0) == b"PNG"
    argv = run.calls[-1]
    assert argv[0] == "pdftoppm" and argv[-1] == str(tmp_path / "-r; rm.pdf")
    assert argv[argv.index("-f") + 1] == "2"
    assert argv[argv.index("-scale-to-x"):-1] == ["-scale-to-x", "800", "-scale-to-y", "1600"]    # turned on its side
    book.draw(99, 400)
    assert run.calls[-1][run.calls[-1].index("-f") + 1] == "3"


def test_pdf_sizes_zoom_and_limits():
    page = library_pdf.PageSize(100, 200)
    assert library_pdf.pixel_size(page, 500, 1.0) == (500, 1000)
    for odd in (library_pdf.PageSize(1, 900000), library_pdf.PageSize(900000, 1), page):
        w, h = library_pdf.pixel_size(odd, 4000, 4.0)
        assert 1 <= w <= library_pdf.MAX_SIDE and 1 <= h <= library_pdf.MAX_SIDE
        assert w * h <= library_pdf.MAX_PIXELS * 1.01
    assert library_pdf.step_zoom(1.0, True) == 1.25 and library_pdf.step_zoom(1.0, False) == 1.0
    assert library_pdf.step_zoom(4.0, True) == 4.0 and library_pdf.step_zoom(1.25, False) == 1.0


def test_pdf_trouble_is_said_plainly():
    with pytest.raises(BookError, match="poppler-utils"):
        library_pdf.PdfBook("/a.pdf", found=lambda: False)
    with pytest.raises(BookError, match="password"):
        library_pdf.PdfBook("/a.pdf", run=FakePoppler(code=1, err=b"Command Line Error: Incorrect password"),
                            found=lambda: True)
    with pytest.raises(BookError, match="damaged"):
        library_pdf.PdfBook("/a.pdf", run=FakePoppler(code=1), found=lambda: True)
    with pytest.raises(BookError, match="no pages"):
        library_pdf.PdfBook("/a.pdf", run=FakePoppler(info=b"Pages: 0\n"), found=lambda: True)

    def slow(argv, **options):
        raise library_pdf.subprocess.TimeoutExpired(argv, 1)
    with pytest.raises(BookError, match="too long"):
        library_pdf.PdfBook("/a.pdf", run=slow, found=lambda: True)


# ---- Kiwix books, with a stand-in for libzim

ARTICLES = {
    "home": ("Home", "text/html", '<p>Start <a href="Knots">knots</a></p>'),
    "Knots": ("Knots and ropes", "text/html",
              '<h1>Knots</h1><script>bad()</script><p>A bowline holds. <a href="./home#a">home</a>'
              '<a href="https://x.example/">web</a></p>' + "<p>rope</p>" * 300),
    "pic": ("Picture", "image/png", "x"),
}


def fake_libzim(full=True):
    class Entry:
        def __init__(self, path):
            self.path = path
            self.title, self.mimetype, text = ARTICLES[path]
            self.content = memoryview(text.encode())
            self.size = len(self.content)

        def get_item(self):
            return self

    class Archive:
        has_main_entry, has_fulltext_index = True, full
        main_entry = Entry("home")

        def __init__(self, path):
            if not str(path).endswith(".zim"):
                raise RuntimeError("bad")

        def get_metadata(self, name):
            return b"Survival notes"

        def get_entry_by_path(self, path):
            return Entry(path)

        def get_entry_by_title(self, title):
            return next(Entry(path) for path, a in ARTICLES.items() if a[0] == title)

    class Query:
        def set_query(self, words):
            self.words = words
            return self

    def results(test):
        rows = [p for p, a in ARTICLES.items() if test(a)]
        return SimpleNamespace(getResults=lambda start, count: rows[start:start + count])
    return SimpleNamespace(
        Archive=Archive, Query=Query,
        Searcher=lambda zim: SimpleNamespace(search=lambda q: results(lambda a: q.words.lower() in a[2].lower())),
        SuggestionSearcher=lambda zim: SimpleNamespace(suggest=lambda w: results(lambda a: w.lower() in a[0].lower())))


def test_a_title_libzim_leaves_out_is_still_found():
    """The real libzim does not suggest a title that is the same as its address, such as Dipole."""
    lib = fake_libzim()
    lib.SuggestionSearcher = lambda zim: SimpleNamespace(suggest=lambda w: SimpleNamespace(getResults=lambda a, b: ["home"]))
    book = library_zim.ZimBook("/a.zim", load=lambda: lib)
    assert [path for path, _ in book.search("nothing like it")] == ["home"]
    assert [path for path, _ in book.search("knots and ropes")] == ["Knots", "home"]
    assert [path for path, _ in book.search("Knots and ropes")] == ["Knots", "home"]
    assert [path for path, _ in book.search("Knots and ropes", limit=1)] == ["Knots"]


def test_zim_titles_full_text_and_articles():
    book = library_zim.ZimBook("/a.zim", load=fake_libzim)
    assert book.title == "Survival notes" and book.main() == "home"
    assert book.search(" knots ") == [("Knots", "Knots and ropes")]
    assert book.search("bowline") == [] and book.search("") == []
    assert book.search("bowline", full_text=True) == [("Knots", "Knots and ropes")]
    where, title, page = book.article("Knots")
    assert (where, title) == ("Knots", "Knots and ropes")
    assert "bad" not in page and "https" not in page and 'href="article:home#a"' in page
    assert library_zim.article_link("article:home#a") == ("home", "#a")
    assert library_zim.article_link("http://x") is None


def test_zim_trouble_is_said_plainly(monkeypatch):
    with pytest.raises(BookError, match="python3-libzim"):
        library_zim.ZimBook("/a.zim", load=lambda: None)
    with pytest.raises(BookError, match="could not be opened"):
        library_zim.ZimBook("/a.txt", load=fake_libzim)
    book = library_zim.ZimBook("/a.zim", load=lambda: fake_libzim(full=False))
    with pytest.raises(BookError, match="full text"):
        book.search("x", full_text=True)
    with pytest.raises(BookError, match="not in this book"):
        book.article("nowhere")
    with pytest.raises(BookError, match="picture"):
        book.article("pic")
    monkeypatch.setattr(library_zim, "MEMBER_LIMIT", 3)
    with pytest.raises(BookError, match="too large"):
        book.article("home")


# ---- the installer's feature

def test_the_feature_is_optional_and_a_pdf_reader_does_not_wait_for_libzim():
    from aio_controller import install
    row = install.feature_row("library")
    assert install.feature_tier("library") == "optional" and "library" not in install.default_features()
    assert set(row["apt"]) == {"poppler-utils", "python3-libzim", "kiwix-tools"}
    state = {"installed": set(), "unavailable": {"python3-libzim"}, "user": "u", "home": "/home/u"}
    plan = install.install_plan(["library"], {}, state)
    notes = [s["detail"] for s in plan if s["id"].startswith("library.apt-missing")]
    assert len(notes) == 1 and "Kiwix books cannot be opened" in notes[0]


# ---- the page

@pytest.fixture
def page(tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QImage
    from PyQt6.QtWidgets import QApplication
    from ops_gui import library_panel
    image = QImage(600, 2000, QImage.Format.Format_RGB32)
    image.fill(0xffffffff)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    poppler = FakePoppler(png=bytes(buffer.data()))
    shelf = tmp_path / "shelf"
    shelf.mkdir()
    make_epub(shelf / "novel.epub")
    (shelf / "notes.md").write_text("# One\n" + "words\n\n" * 200 + "## Two\n[link](http://x.example/)\n"
                                    + "end\n\n" * 200)
    (shelf / "manual.pdf").write_text("x")
    (shelf / "wiki.zim").write_text("x")
    (shelf / "broken.epub").write_text("x")

    def opener(book):
        if book.kind == "pdf":
            return library_pdf.PdfBook(book.path, run=poppler, found=lambda: True)
        if book.kind == "zim":
            return library_zim.ZimBook(book.path, load=fake_libzim)
        return library_panel.open_reader(book)

    made = []

    def make():
        widget = library_panel.build(SimpleNamespace(theme="dark"), store=library.Store(str(tmp_path / "store.json")),
                                     folders=[str(shelf)], opener=opener)
        widget.resize(1240, 600)
        widget.show()
        made.append(widget)
        wait(lambda: widget.list.count() == 5)
        return widget

    def wait(test):
        end = time.monotonic() + 10
        while not test():
            assert time.monotonic() < end, "nothing happened"
            QApplication.processEvents()
            time.sleep(0.005)

    def open_named(widget, title):
        row = next(i for i in range(widget.list.count()) if widget.list.item(i).text().startswith(title))
        widget.list.setCurrentRow(row)
        widget.open_b.click()
        wait(lambda: widget.ready)
    yield SimpleNamespace(make=make, wait=wait, open=open_named, poppler=poppler)
    for widget in made:
        widget.close()
        widget.deleteLater()
    QApplication.processEvents()


def test_a_book_opens_where_it_was_left(page):
    first = page.make()
    page.open(first, "novel")
    assert "Hello" in first.view.toPlainText()
    first.next_b.click()
    page.wait(lambda: first.ready and first.section == 1)
    bar = first.view.verticalScrollBar()
    assert bar.maximum() > 500
    bar.setValue(bar.maximum() // 2)
    first.shelf_b.click()
    assert first.currentIndex() == 0 and "left at part 2" in first.list.currentItem().text()
    again = page.make()
    page.open(again, "novel")
    assert again.section == 1 and abs(again.fraction() - 0.5) < 0.02
    again.larger_b.click()                                              # the place holds when the words grow
    page.wait(lambda: again.ready)
    assert again.size_pt == 16 and abs(again.fraction() - 0.5) < 0.02


def test_contents_and_links_go_to_the_right_place(page):
    from PyQt6.QtCore import QUrl
    widget = page.make()
    page.open(widget, "notes")
    assert not widget.contents_b.isHidden() and widget.side.count() == 2
    widget.side_chosen(widget.side.item(1))
    page.wait(lambda: widget.ready and widget.fraction() > 0.3)
    assert "x.example" not in widget.view.toHtml()
    widget.shelf_b.click()
    page.open(widget, "novel")
    widget.follow(QUrl("book:1#deep"))
    page.wait(lambda: widget.ready and widget.section == 1)
    widget.follow(QUrl("http://x.example/"))
    assert widget.section == 1
    assert widget.view.loadResource(2, QUrl("file:///etc/hostname")) is None
    assert widget.view.loadResource(2, QUrl("http://x.example/p.png")) is None


def test_pdf_page_zoom_and_dark_page(page):
    widget = page.make()
    page.open(widget, "manual")
    assert widget.view.picture.pixelColor(1, 1).lightness() == 0         # the dark app opens a dark page
    widget.dark_b.click()
    assert widget.view.picture.pixelColor(1, 1).lightness() == 255
    page.wait(lambda: widget.ready)
    widget.larger_b.click()
    page.wait(lambda: widget.ready and widget.zoom == 1.25)
    widget.page_no.setValue(3)
    page.wait(lambda: widget.ready and widget.section == 2)
    assert not widget.next_b.isEnabled() and widget.back_b.isEnabled()
    widget.shelf_b.click()
    page.open(widget, "manual")
    assert (widget.section, widget.zoom, widget.page_no.value()) == (2, 1.25, 3)


def test_kiwix_search_read_and_back(page):
    widget = page.make()
    page.open(widget, "wiki")
    assert "Start" in widget.view.toPlainText()
    widget.words.setText("bowline")
    widget.text_b.click()
    page.wait(lambda: widget.side.count() == 1)
    widget.side_chosen(widget.side.item(0))
    page.wait(lambda: widget.ready and widget.where == "Knots")
    assert "bowline" in widget.view.toPlainText()
    widget.back_b.click()
    page.wait(lambda: widget.ready and widget.where == "home")
    widget.words.setText("zebra")
    widget.titles_b.click()
    page.wait(lambda: "Nothing found" in widget.reader_note.text())
    widget.show_article("Knots")
    page.wait(lambda: widget.ready and widget.where == "Knots")
    widget.shelf_b.click()
    page.open(widget, "wiki")
    assert widget.where == "Knots"


def test_a_broken_book_leaves_the_shelf_with_a_reason(page):
    widget = page.make()
    row = next(i for i in range(5) if widget.list.item(i).text().startswith("broken"))
    widget.open_row(widget.list.item(row))
    page.wait(lambda: "not a readable EPUB" in widget.note.text())
    assert widget.currentIndex() == 0 and widget.open_b.isEnabled()
    widget.filter.setText("novel")
    assert widget.list.count() == 1 and widget.note.text().startswith("1 of 5 books.")


def test_the_shelf_names_the_missing_package():
    from ops_gui import library_panel
    books = [library.Book("/a.pdf", "a", "pdf", 1, "/"), library.Book("/b.zim", "b", "zim", 1, "/")]
    notes = library_panel.missing_notes(books, False, False)
    assert "poppler-utils" in notes[0] and "python3-libzim" in notes[1]
    assert library_panel.missing_notes(books, True, True) == [] == library_panel.missing_notes([], False, False)
    assert "Settings > Platform" in library_panel.shelf_note([], 0, False, [])


def test_the_tab_is_off_until_asked_for_and_the_wiki_keeps_its_place():
    from ops_gui import data, library_panel, settings_sections
    assert not library_panel.wanted({}) and library_panel.wanted({"library_on": True})
    assert "Library" not in data.tab_names({}, False, wiki=True)
    names = data.tab_names({}, False, wiki=True, library=True)
    assert names[names.index("Wiki") + 1] == "Library"
    assert "library_on" in [key for key, _, _ in settings_sections.PLATFORM_TOGGLES]


def test_folders_are_added_and_removed_in_settings(tmp_path, monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import library_panel
    host = widgets.QWidget()
    store = library.Store(str(tmp_path / "store.json"))
    monkeypatch.setattr(widgets.QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path))
    chosen, add_b, remove_b = library_panel.build_folder_rows(
        widgets.QVBoxLayout(host), lambda v, title, hint, w: v.addWidget(w),
        lambda text, small=False: widgets.QLabel(text),
        widgets.QPushButton, store=store)
    assert not remove_b.isEnabled()
    add_b.click()
    assert store.folders() == [str(tmp_path)] and chosen.count() == 1
    remove_b.click()
    assert store.folders() == [] and not remove_b.isEnabled()
