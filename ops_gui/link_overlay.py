"""Web links from the terminals: which one, where it goes, and a small IGA browser over the window to open it in.

The person always sees the site's name before anything opens. Google and some other sign-in pages refuse a browser
that is built into an app, and that is their choice to make, so "Open in my browser" is always offered first and IGA
never pretends to be something else.

A sign-in that comes back to http://localhost works from either browser, because both run on the same device as the
tool waiting for it. If it does not come back, the page or the tool gives a code to paste into the terminal.
"""
import importlib.util
from types import SimpleNamespace
from urllib.parse import urlsplit

from . import dialogs, iga, terminal

HERE, BROWSER, COPY = "here", "browser", "copy"


# ---- deciding (pure)
def good_link(url):
    """The address if it is one that may be opened: http or https, a real host, no name or password in it."""
    return iga.external_address(url or "")


def host_of(url):
    """The site to show. Letters from other alphabets are spelled out (xn--), so a look-alike name stands out."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        host.encode("ascii")
    except UnicodeEncodeError:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            host = ascii(host)
    return f"{host}:{parts.port}" if parts.port else host


def short(url, most=60):
    return url if len(url) <= most else url[:most - 3] + "..."


def engine_ready(find=importlib.util.find_spec):
    """True when IGA is switched on and Qt WebEngine is installed. Looks for the module without loading it."""
    try:
        return bool(iga.wanted() and find("PyQt6.QtWebEngineWidgets"))
    except (ImportError, ValueError):
        return False


def choices(here):
    """The ways to open a link, the person's own browser first."""
    rows = [dialogs.MenuOption("Open in my browser", BROWSER)]
    if here:
        rows.append(dialogs.MenuOption("Open here, in IGA", HERE))
    return rows + [dialogs.MenuOption("Copy link", COPY)]


# ---- doing
def copy(url):
    from PyQt6.QtWidgets import QApplication
    QApplication.clipboard().setText(url)


def open_outside(url):
    """Hand it to the desktop's own browser. False when there is none to take it."""
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QDesktopServices
    return QDesktopServices.openUrl(QUrl(url, QUrl.ParsingMode.StrictMode))


def outside_or_copy(parent, url):
    if open_outside(url):
        return True
    copy(url)
    dialogs.info(parent, "No browser took the link, so it has been copied. Paste it into your browser.", "Open link")
    return False


def open_link(win, parent, url):
    """Show where a link goes and open it the way the person picks. Returns the IGA panel when that is the way."""
    url = good_link(url)
    if not url:
        dialogs.info(parent, "Only ordinary web addresses can be opened from here.", "Open link")
        return None
    text = f"{host_of(url)}\n\n{short(url)}"
    if not engine_ready():
        if dialogs.confirm(parent, text, "Open this site in your browser?", yes="Open", default="yes"):
            outside_or_copy(parent, url)
        return None
    pick = dialogs.menu(parent, choices(True), "Open this site?", text)
    if pick == BROWSER:
        outside_or_copy(parent, url)
    elif pick == COPY:
        copy(url)
    elif pick == HERE:
        return show(win, parent, url)
    return None


def open_from(win, parent, urls):
    """Open the only link on the screen, or ask which one, the newest first."""
    urls = [url for url in dict.fromkeys(reversed(list(urls))) if good_link(url)]
    if not urls:
        dialogs.info(parent, "There are no web links on the screen.", "Links")
        return None
    url = urls[0]
    if len(urls) > 1:
        url = dialogs.menu(parent, [dialogs.MenuOption(short(u, 70), u) for u in urls], "Which link?")
    return open_link(win, parent, url) if url else None


def paste_line(parent, put):
    """Type the one line on the clipboard, such as a sign-in code, without pressing Enter."""
    from PyQt6.QtWidgets import QApplication
    data = terminal.typable(QApplication.clipboard().text().strip())
    if data is None:
        dialogs.info(parent, "Copy one line of plain text first, then paste it here.", "Paste")
        return False
    put(data)
    return True


def show(win, parent, url):
    """The panel: IGA in a private session of its own, so it never shares files with the IGA tab and leaves
    nothing behind when it closes."""
    from PyQt6.QtCore import QEvent, Qt
    from PyQt6.QtWidgets import QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
    from . import data, style

    saved = dict(getattr(win, "settings", None) or data.load_settings())
    saved.update(iga_keep_site_data=False, iga_clear_on_close=False, iga_history=False)
    host = SimpleNamespace(theme=getattr(win, "theme", "dark"), settings=saved, iga_fs=0,
                           say=getattr(win, "say", lambda *_: None))

    class Panel(QDialog):
        def __init__(self):
            super().__init__(parent)
            self.setWindowTitle("Web link")
            self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
            self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialogs.opaque_panel(self)
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            card = QFrame()
            card.setObjectName("card")
            outer.addWidget(card)
            lay = QVBoxLayout(card)
            lay.setContentsMargins(6, 6, 6, 6)
            row = QHBoxLayout()
            lay.addLayout(row)
            self.where = QLabel(f"{host_of(url)}  If this page will not sign you in, use your own browser.")
            self.where.setTextFormat(Qt.TextFormat.PlainText)
            self.where.setWordWrap(True)
            row.addWidget(self.where, 1)
            self.outside = QPushButton("Open in my browser")
            self.copy_link = QPushButton("Copy link")
            self.shut = QPushButton("Close")
            for button, slot in ((self.outside, self.go_outside), (self.copy_link, lambda: copy(url)),
                                 (self.shut, self.reject)):
                button.setMinimumHeight(30)
                button.clicked.connect(lambda _=False, do=slot: do())
                row.addWidget(button)
            self.outside.setDefault(True)
            self.page = iga.build(host, initial_url=url)
            lay.addWidget(self.page, 1)
            room = parent.window().size() if parent is not None else self.sizeHint()
            self.resize(max(320, min(1100, room.width() - 40)), max(240, min(700, room.height() - 24)))
            style.crisp_fonts(self)
            self.outside.setFocus()
            QApplication.instance().installEventFilter(self)

        def go_outside(self):
            if outside_or_copy(self, url):
                self.reject()

        def back(self):
            """Escape or the B button: IGA's own step, then the page back to the buttons, then close."""
            step = self.page.escape_plan()
            if step in ("panel", "find", "collapse", "stop"):
                self.page.escape_do(step)
            elif self.in_page():
                self.outside.setFocus()
            else:
                self.reject()

        def in_page(self):
            focus = QApplication.focusWidget()
            return focus is not None and self.page.isAncestorOf(focus)

        def eventFilter(self, obj, event):
            if event.type() in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride) and \
                    QApplication.activeModalWidget() is self and obj is QApplication.focusWidget():
                if event.key() == Qt.Key.Key_Escape:
                    event.accept()
                    if event.type() == QEvent.Type.KeyPress:
                        self.back()
                    return True
                if event.key() == Qt.Key.Key_Down and event.type() == QEvent.Type.KeyPress and not self.in_page():
                    self.page.arrive()
                    return True
            return super().eventFilter(obj, event)

        def done(self, result):
            QApplication.instance().removeEventFilter(self)
            self.page.stop()
            self.page.shutdown_engine()
            super().done(result)

    panel = Panel()
    panel.open()
    return panel
