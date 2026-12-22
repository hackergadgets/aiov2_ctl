"""
The Terminal tab: a real, interactive terminal inside the app, so you can work in a shell without leaving the
window (or full screen) and without a second terminal program.

It is there only when the installer's 'Terminal' feature is on (an empty file, enabled, in the user's own
~/.local/share/aiov2_ctl/terminal folder). It runs your own login shell ($SHELL, or /bin/bash) in a pseudo
terminal, as you, never as root. A QSocketNotifier watches the pty for output; a pyte screen keeps the on
screen state (the grid, the cursor, colours and scrollback); and a pixel styled monospace widget draws it.
Keys you press are sent straight to the shell, so full screen programs (top, nano, less) work here.

The tab holds sub-tabs, one per terminal: New (+) opens another, each its own independent shell in its own pty
with its own scrollback, and Close (x) closes one and reaps it. Closing the last leaves a fresh terminal, so the
tab is never empty. Which terminals are open, their labels and the current one are kept in TerminalBook (pure).

The sessions outlive showing and hiding: leaving the Terminal tab for another (Home, SDR) and coming back leaves
every shell alive and its scrollback intact. A hidden terminal keeps reading its pty and buffering output; it
just does not repaint (on_output). A session is torn down only when the user closes that sub-tab or the app quits.

Everything above build() is pure, so it can be tested without a screen and without pty or pyte. pty, pyte and
termios are imported lazily inside build(), exactly like the Media tab guards QtMultimedia, so importing this
module and using its helpers works on a machine where they are not present (the test runners, for one).
"""
from collections import namedtuple
import os
import re
import struct
import time

TAB = "Terminal"

# The least a terminal grid can be, so resize maths never asks the shell for a zero or negative size.
MIN_COLS = 20
MIN_ROWS = 4
# How many lines of scrollback the screen keeps above the top of the view.
SCROLLBACK = 2000


# ---- switched on or not (mirrors media.py / ghost.py / iga.py) ---------------------------------------------------

def user_folder(home=None):
    """Where the installer keeps this user's Terminal switch file."""
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "terminal")


def enabled(user=None, isfile=os.path.isfile):
    """True when the installer's Terminal feature is on for this user: its switch file is there."""
    from . import feature_switch

    return feature_switch.enabled(user or user_folder(), isfile)


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the feature is installed; never otherwise."""
    return enabled(user, isfile)


def disable(user=None):
    """Turn the Terminal feature off for this user by removing the per-user switch file the tab follows, the
    same switch the Features page's Remove takes away. Nothing else is touched; the feature comes back from
    Settings > Features. A switch that is already gone is already off, so a missing file is fine."""
    from . import feature_switch

    feature_switch.disable(user or user_folder())


# ---- the shell to run (pure) -------------------------------------------------------------------------------------

def shell_command(environ=None):
    """The argv for the shell to run: the user's own login shell ($SHELL), or /bin/bash when that is not set.
    A login shell (argv[0] starting '-') so it reads the usual profile. Never runs anything as root."""
    env = environ if environ is not None else os.environ
    shell = (env.get("SHELL") or "").strip() or "/bin/bash"
    name = os.path.basename(shell)
    return [shell, "-" + name]


# ---- resize maths (pure) -----------------------------------------------------------------------------------------

def grid_size(px_w, px_h, cell_w, cell_h, min_cols=MIN_COLS, min_rows=MIN_ROWS):
    """How many columns and rows of `cell_w` x `cell_h` cells fit in a `px_w` x `px_h` area, never below the
    floor. A cell with no width or height falls back to the floor, so bad metrics never divide by zero."""
    cols = int(px_w // cell_w) if cell_w and cell_w > 0 else 0
    rows = int(px_h // cell_h) if cell_h and cell_h > 0 else 0
    return max(min_cols, cols), max(min_rows, rows)


def winsize(rows, cols, xpix=0, ypix=0):
    """The struct winsize bytes for TIOCSWINSZ: (rows, cols, x pixels, y pixels), each an unsigned short."""
    return struct.pack("HHHH", int(rows), int(cols), int(xpix), int(ypix))


# ---- colours: ANSI to the design palette (pure) ------------------------------------------------------------------

# The eight base ANSI colour names, tuned to the app's dark-on-near-black look rather than raw VGA. Red is the
# Debian accent (it needs attention), orange-yellow is a label, cyan reads as a live value, green is fine: the
# meanings in docs/DESIGN.md. Bright variants are used when a cell is bold, or asks for 90-97 directly.
TERM_COLOURS = {
    "black": "#0f1114", "red": "#d70a53", "green": "#26a269", "yellow": "#e95420",
    "blue": "#3584e4", "magenta": "#c061cb", "cyan": "#33c7de", "white": "#e6e8eb",
    "brightblack": "#8b93a1", "brightred": "#ff5c8a", "brightgreen": "#33d17a",
    "brightyellow": "#f6a53d", "brightblue": "#62a0ea", "brightmagenta": "#dc8add",
    "brightcyan": "#5bc8e0", "brightwhite": "#ffffff",
}
_BASE8 = ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")
_HEX = set("0123456789abcdefABCDEF")


def term_colour(name, bold=False, default="#e6e8eb"):
    """A hex colour for one pyte cell attribute. 'default' gives the caller's default (the theme's text or
    background). A base ANSI name on a bold cell brightens, the way most terminals do. A 256-colour or true
    colour cell reaches pyte as six hex digits, which pass straight through. Anything unknown gives default."""
    if not name or name == "default":
        return default
    if bold and name in _BASE8:
        name = "bright" + name
    if name in TERM_COLOURS:
        return TERM_COLOURS[name]
    if len(name) == 6 and all(c in _HEX for c in name):
        return "#" + name
    return default


# ---- keys: what to send the shell for the special ones (pure) ----------------------------------------------------

# The bytes for keys that are not a plain character. Arrow and navigation keys send the usual xterm sequences.
KEY_SEQUENCES = {
    "up": b"\x1b[A", "down": b"\x1b[B", "right": b"\x1b[C", "left": b"\x1b[D",
    "home": b"\x1b[H", "end": b"\x1b[F", "pageup": b"\x1b[5~", "pagedown": b"\x1b[6~",
    "insert": b"\x1b[2~", "delete": b"\x1b[3~",
    "enter": b"\r", "return": b"\r", "tab": b"\t", "backtab": b"\x1b[Z",
    "backspace": b"\x7f", "escape": b"\x1b",
    "f1": b"\x1bOP", "f2": b"\x1bOQ", "f3": b"\x1bOR", "f4": b"\x1bOS",
    "f5": b"\x1b[15~", "f6": b"\x1b[17~", "f7": b"\x1b[18~", "f8": b"\x1b[19~",
    "f9": b"\x1b[20~", "f10": b"\x1b[21~", "f11": b"\x1b[23~", "f12": b"\x1b[24~",
}


def ctrl_byte(ch):
    """The byte for Ctrl + one character (Ctrl-C is 0x03, Ctrl-A is 0x01, and so on), or None when there is no
    control byte for it. Letters fold to their 1-26 code; a small set of symbols map as a terminal does."""
    if not ch or len(ch) != 1:
        return None
    lower = ch.lower()
    if "a" <= lower <= "z":
        return bytes([ord(lower) - ord("a") + 1])
    specials = {" ": 0, "@": 0, "[": 27, "\\": 28, "]": 29, "^": 30, "_": 31, "?": 127}
    if ch in specials:
        return bytes([specials[ch]])
    return None


# ---- text put at the prompt for the person (pure) ----------------------------------------------------------------

READY_MS = 250                       # a new shell this quiet after its first output has drawn its prompt
READY_LIMIT_MS = 3000                # and one that has said nothing at all gets the text anyway
ENTER_GUARD_MS = 600                 # Enter does nothing for this long after text appears, so there is time to look


def typable(text):
    """The bytes for text another page wants at the prompt, or None when it must not be typed. Only one line of
    plain printable characters is accepted. A newline, or any other control character, could run the line or
    press a key in the shell, and running it is for the person to do."""
    if not isinstance(text, str) or not text or not text.isprintable():
        return None
    return text.encode("utf-8")


# ---- web links on the screen (pure) ------------------------------------------------------------------------------

Link = namedtuple("Link", "url cells")
_LINK = re.compile(r"(?<![A-Za-z0-9])https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.IGNORECASE)
_LINK_CHARS = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
WRAP_MARGIN = 4                      # how far from the right edge a program that wraps its own text may stop


def _trimmed(url):
    """The address without the full stop, quote or bracket that belongs to the sentence around it."""
    while url:
        if url[-1] in ".,;:!?'" or (url[-1] == ")" and url.count(")") > url.count("(")) or \
                (url[-1] == "]" and url.count("]") > url.count("[")):
            url = url[:-1]
        else:
            break
    return url


def links_in(rows, columns):
    """Every http or https address in the screen's rows of text, top to bottom, each with the cells it covers.
    pyte does not say which rows were wrapped, so an address that runs to the right edge carries on in the next
    row. One that starts its own row and stops just short of the edge carries on only into a row holding a single
    unbroken piece at the same indent, which is how full screen programs fold a long address."""
    found, taken = [], set()
    for top, text in enumerate(rows):
        for match in _LINK.finditer(text):
            if (top, match.start()) in taken:
                continue
            url, cells = match.group(), [(top, x) for x in range(match.start(), match.end())]
            indent, end, row = match.start(), match.end(), top + 1
            alone = not text[:indent].strip()
            while row < len(rows):
                after = rows[row]
                if end >= columns:
                    start = 0
                elif alone and end >= columns - WRAP_MARGIN and not rows[row - 1][end:].strip() and \
                        len(after) - len(after.lstrip()) == indent and len(after.split()) == 1:
                    start = indent
                else:
                    break
                more = _LINK_CHARS.match(after, start)
                if not more or _LINK.match(after, start) or (start and after[more.end():].strip()):
                    break
                url += more.group()
                cells += [(row, x) for x in range(start, more.end())]
                end, row = more.end(), row + 1
            keep = _trimmed(url)
            cells = cells[:len(keep)]
            if len(keep) > len("https://"):
                taken.update(cells)
                found.append(Link(keep, frozenset(cells)))
    return found


def screen_links(screen):
    """links_in() for a pyte screen, one character to a cell whatever it holds."""
    rows = ["".join((screen.buffer[y][x].data or " ")[0] for x in range(screen.columns)) for y in range(screen.lines)]
    return links_in(rows, screen.columns)


def link_at(links, row, col):
    return next((link.url for link in links if (row, col) in link.cells), None)


# ---- reaping a child shell cleanly (pure) ------------------------------------------------------------------------

def reap_child(pid, kill, waitpid, sleep, sig_hup, sig_kill, tries=20, pause=0.01, wnohang=0):
    """Reap a child pty shell without leaving a zombie and without blocking the interface for long. Ask it to go
    with SIGHUP, then poll waitpid(WNOHANG) a handful of times; if it is still there halfway through, insist with
    SIGKILL and keep polling. Returns True once the child is reaped (or was already gone). Pure: the signal send,
    the reap and the pause are passed in, so it is tested without a real process. The worst case is `tries` x
    `pause` seconds (about a fifth of a second by default), only ever on a terminal the person has just closed or
    at shutdown."""
    try:
        kill(pid, sig_hup)
    except OSError:
        pass
    for i in range(max(1, tries)):
        try:
            done, _status = waitpid(pid, wnohang)
        except OSError:                                    # ECHILD: nothing left to wait for, so it is reaped
            return True
        if done:                                           # waitpid returned the pid: reaped
            return True
        if i == tries // 2:                                # still here halfway: stop asking nicely
            try:
                kill(pid, sig_kill)
            except OSError:
                pass
        sleep(pause)
    try:
        done, _status = waitpid(pid, wnohang)
        return bool(done)
    except OSError:
        return True


# ---- staying alive in the background (pure) ----------------------------------------------------------------------

def on_output(visible):
    """What to do when new output arrives from a terminal's shell. Always keep it, so the screen's buffer (and
    its scrollback) stays complete whether the terminal is on screen or not; repaint only when it is actually
    showing. A backgrounded sub-tab, or the whole Terminal tab while another tab is up, keeps buffering and never
    queues a repaint it cannot show. Nothing is ever torn down or cleared on hide: a session lives until the user
    closes that sub-tab or the app shuts down. Pure, so the rule is tested without a screen."""
    return {"feed": True, "repaint": bool(visible)}


# ---- which terminals are open (pure) -----------------------------------------------------------------------------

class TerminalBook:
    """The Terminal tab's sub-sessions: which terminals are open, their stable labels, which one is current, and
    opening and closing them through a factory. No Qt and no pty live here. The factory makes one session object
    (the on-screen terminal) and a session is closed by calling its .stop(), which reaps its child and frees its
    pty. The book never sits empty: closing the last open terminal opens a fresh one, so the tab is never dead.
    Pure, so all of this is tested without a screen."""

    def __init__(self, factory):
        self._factory = factory              # () -> a session object with a .stop()
        self._order = []                     # session ids, left to right
        self._session = {}                   # id -> session object
        self._label = {}                     # id -> the tab's label
        self._seq = 0                        # ever-increasing, so labels stay put as others come and go
        self._current = None

    def count(self):
        return len(self._order)

    def ids(self):
        return list(self._order)

    def labels(self):
        return [self._label[i] for i in self._order]

    def sessions(self):
        return [self._session[i] for i in self._order]

    def label_of(self, sid):
        return self._label.get(sid)

    def session_of(self, sid):
        return self._session.get(sid)

    def id_of(self, session):
        """The id of a session object, or None: the on-screen layer looks a tab's session back up to its id."""
        for sid, sess in self._session.items():
            if sess is session:
                return sid
        return None

    def index_of(self, sid):
        return self._order.index(sid) if sid in self._order else -1

    @property
    def current(self):
        return self._current

    def open(self):
        """Open a new terminal, make it current, and return its id. The session is made now (lazily, only when a
        terminal is actually opened), never before."""
        self._seq += 1
        sid = self._seq
        self._label[sid] = str(sid)
        self._session[sid] = self._factory()
        self._order.append(sid)
        self._current = sid
        return sid

    def select(self, sid):
        """Make `sid` the current terminal, if it is open. Returns the current id."""
        if sid in self._session:
            self._current = sid
        return self._current

    def close(self, sid):
        """Close one terminal: reap its session and drop it. Closing the current one moves the highlight to a
        neighbour; closing the last open terminal opens a fresh one so the tab stays usable. Returns the id that
        is current afterwards."""
        if sid not in self._session:
            return self._current
        idx = self._order.index(sid)
        _reap_session(self._session.pop(sid))
        self._label.pop(sid, None)
        self._order.remove(sid)
        if not self._order:                                # closed the last one: never leave the tab empty
            return self.open()
        if self._current == sid:
            self._current = self._order[min(idx, len(self._order) - 1)]
        return self._current

    def close_all(self):
        """Reap every open terminal (app shutdown): no zombies, no leaked pty file descriptors left behind."""
        for sid in list(self._order):
            _reap_session(self._session.pop(sid))
            self._label.pop(sid, None)
        self._order.clear()
        self._current = None


def _reap_session(session):
    """Stop one session, swallowing anything it raises: closing a terminal must always finish, above all at
    shutdown when several are being torn down in a row."""
    stop = getattr(session, "stop", None)
    if callable(stop):
        try:
            stop()
        except Exception:
            pass


# ---- the tab -----------------------------------------------------------------------------------------------------

def _load_backends():
    """pyte's screen and byte stream, or None when pyte is not installed. Imported here, never at module top
    level, so this module and its helpers load without pyte present (the test runners, CI)."""
    try:
        import pyte
        return pyte
    except Exception:
        return None


def _note_panel(text, win=None, feature=""):
    """A plain panel that says why the terminal is not available. Used when pyte is missing. Given the window
    and an installer feature, it also carries the way to add it: a key that opens that row in Settings > Features."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(16, 16, 16, 16)
    label = QLabel(text)
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignTop)
    lay.addWidget(label)
    if feature and callable(getattr(win, "show_decoder_feature", None)):
        box.add_feature = QPushButton("Open Settings > Features")
        box.add_feature.clicked.connect(lambda: win.show_decoder_feature(feature))
        lay.addWidget(box.add_feature, 0, Qt.AlignmentFlag.AlignLeft)
    lay.addStretch(1)
    box.main_action = lambda: None
    box.stop = lambda: None
    return box


NOT_INSTALLED = ("The terminal needs pyte, which is not installed. Add the Terminal feature in "
                 "Settings > Features to put it in, then restart the app.")
NO_PTY = ("This system has no pseudo terminal support, so the terminal cannot start. Use WINDOW in the "
          "activity drawer for your system's own terminal instead.")


def build(win):
    """The Terminal page: a pyte-backed interactive terminal drawn in the pixel look. pty and pyte are imported
    here, so the module and its helpers load on a machine without them."""
    pyte = _load_backends()
    if pyte is None:
        return _note_panel(NOT_INSTALLED, win, "terminal")
    try:
        import pty  # noqa: F401  (availability check; the real openpty is below)
    except Exception:
        return _note_panel(NO_PTY)

    import fcntl
    import signal
    import termios
    from PyQt6.QtCore import QSize, QSocketNotifier, Qt, QTimer
    from PyQt6.QtGui import QColor, QFont, QPainter
    from PyQt6.QtWidgets import QWidget
    from . import style

    def tokens():
        return style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"]

    class Screen(QWidget):
        """Draws the pyte screen cell by cell and routes keys to the pty. Cheap to draw: one QPainter pass over
        the visible grid, repainted only when new output arrives or the view scrolls."""

        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            # Marked as a place the person types, so the app's single-letter shortcuts and arrow-key navigation
            # leave the keyboard to the shell (the same way the IGA web page claims its keys).
            self.setProperty("typing_zone", True)
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
            font = QFont("Spleen 8x16")
            font.setStyleHint(QFont.StyleHint.TypeWriter)
            font.setFixedPitch(True)
            font.setPixelSize(16)
            self.setFont(font)
            fm = self.fontMetrics()
            self.cell_w = max(1, fm.horizontalAdvance("M"))
            self.cell_h = max(1, fm.height())
            self.ascent = fm.ascent()
            self.screen = pyte.HistoryScreen(80, 24, history=SCROLLBACK, ratio=0.5)
            self.stream = pyte.ByteStream(self.screen)
            self.fd = None
            self.pid = None
            self.notifier = None
            self.pressed_link = None
            self.waiting = b""                                 # typed for the person once the prompt is drawn
            self.enter_held = False                            # an Enter still down from the button that sent us here
            self.enter_after = 0.0
            self.ready = QTimer(self)
            self.ready.setSingleShot(True)
            self.ready.timeout.connect(self.type_waiting)

        # ---- text put at the prompt, never run
        def type_later(self, data):
            self.waiting = data
            self.ready.start(READY_LIMIT_MS)

        def type_waiting(self):
            data, self.waiting = self.waiting, b""
            if data:
                self.enter_held = True
                self.enter_after = time.monotonic() + ENTER_GUARD_MS / 1000
                self.write_pty(data)

        def enter_blocked(self, event):
            """True for an Enter the person did not mean for this line: the tail of the press that opened it."""
            if event.isAutoRepeat() and self.enter_held:
                return True
            if time.monotonic() < self.enter_after:
                return True
            self.enter_held = False
            return False

        # ---- the child shell in its pty
        def start(self, command=None):
            import pty
            self.pid, self.fd = pty.fork()
            if self.pid == 0:                                  # the child: become the shell, as the user
                os.environ["TERM"] = "linux"
                os.environ.setdefault("COLORTERM", "")
                try:
                    os.chdir(os.path.expanduser("~"))
                except OSError:
                    pass
                program, *argv = command or shell_command()
                try:
                    os.execvp(program, argv)
                except OSError:
                    os._exit(127)
            flags = fcntl.fcntl(self.fd, fcntl.F_GETFL)
            fcntl.fcntl(self.fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
            self.notifier = QSocketNotifier(self.fd, QSocketNotifier.Type.Read, self)
            self.notifier.activated.connect(self.read_pty)
            self.apply_size()

        def read_pty(self):
            if self.fd is None:
                return
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                data = b""
            if not data:                                       # the shell has gone: stop listening
                self.stop()
                return
            if self.waiting:
                self.ready.start(READY_MS)
            act = on_output(self.isVisible())
            if act["feed"]:                                    # always: a hidden sub-tab keeps buffering, never
                self.stream.feed(data)                         # loses its scrollback, and is never torn down
            if act["repaint"]:                                 # only when showing: no repaint it cannot show
                self.update()

        def take_dictation(self, text):
            self.write_pty(text.encode("utf-8"))

        # ---- web links: tap one, or Ctrl+Shift+O (and the link button) for those on the screen
        def open_links(self):
            from . import link_overlay
            link_overlay.open_from(win, self.window(), [link.url for link in screen_links(self.screen)])

        def paste(self):
            from . import link_overlay
            link_overlay.paste_line(self.window(), self.write_pty)

        def link_under(self, event):
            at = event.position()
            return link_at(screen_links(self.screen), int(at.y() // self.cell_h), int(at.x() // self.cell_w))

        def mousePressEvent(self, event):
            self.pressed_link = self.link_under(event) if event.button() == Qt.MouseButton.LeftButton else None
            if self.pressed_link is None:
                super().mousePressEvent(event)

        def mouseReleaseEvent(self, event):
            url, self.pressed_link = self.pressed_link, None
            if url is not None and url == self.link_under(event):
                from . import link_overlay
                link_overlay.open_link(win, self.window(), url)
            else:
                super().mouseReleaseEvent(event)

        def write_pty(self, data):
            if self.fd is None or not data:
                return
            try:
                os.write(self.fd, data)
            except OSError:
                pass

        # ---- size
        def apply_size(self):
            cols, rows = grid_size(self.width(), self.height(), self.cell_w, self.cell_h)
            if (cols, rows) != (self.screen.columns, self.screen.lines):
                self.screen.resize(rows, cols)
            if self.fd is not None:
                try:
                    fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                                winsize(rows, cols, cols * self.cell_w, rows * self.cell_h))
                except OSError:
                    pass

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.apply_size()
            self.update()

        def sizeHint(self):
            return QSize(self.cell_w * 80, self.cell_h * 24)

        # ---- scrollback
        def wheelEvent(self, event):
            step = event.angleDelta().y()
            if step > 0:
                self.screen.prev_page()
            elif step < 0:
                self.screen.next_page()
            self.update()

        # ---- drawing
        def paintEvent(self, _event):
            t = tokens()
            bg_default = t["bg"]
            fg_default = t["text"]
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(bg_default))
            painter.setFont(self.font())
            buffer = self.screen.buffer
            linked = frozenset().union(*(link.cells for link in screen_links(self.screen)))
            display_cursor = not self.screen.cursor.hidden
            cy, cx = self.screen.cursor.y, self.screen.cursor.x
            for row in range(self.screen.lines):
                line = buffer[row]
                y = row * self.cell_h
                for col in range(self.screen.columns):
                    char = line[col]
                    data = char.data or " "
                    reverse = char.reverse
                    fg = term_colour(char.fg, char.bold, fg_default)
                    bg = term_colour(char.bg, False, bg_default)
                    if display_cursor and row == cy and col == cx:
                        reverse = not reverse
                    if reverse:
                        fg, bg = bg, fg
                    x = col * self.cell_w
                    if bg != bg_default:
                        painter.fillRect(x, y, self.cell_w, self.cell_h, QColor(bg))
                    elif reverse:
                        painter.fillRect(x, y, self.cell_w, self.cell_h, QColor(bg))
                    if data != " ":
                        painter.setPen(QColor(fg))
                        painter.drawText(x, y + self.ascent, data)
                    if (row, col) in linked:
                        painter.fillRect(x, y + self.cell_h - 1, self.cell_w, 1, QColor(fg))
            painter.end()

        # ---- keys
        def event(self, e):
            # Tab and Backtab would otherwise move focus out of the widget; the shell wants them.
            from PyQt6.QtCore import QEvent
            if e.type() == QEvent.Type.KeyPress and e.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                self.keyPressEvent(e)
                return True
            return super().event(e)

        def keyPressEvent(self, event):
            key = event.key()
            text = event.text()
            mods = event.modifiers()
            if self.waiting or (key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.enter_blocked(event)):
                return
            ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            name = _KEY_NAMES.get(key)
            if ctrl and mods & Qt.KeyboardModifier.ShiftModifier and key in (Qt.Key.Key_O, Qt.Key.Key_V):
                self.open_links() if key == Qt.Key.Key_O else self.paste()
                return
            if ctrl and text and len(text) == 1:
                b = ctrl_byte(text)
                if b is not None:
                    self.write_pty(b)
                    return
            if ctrl and name is None and Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
                self.write_pty(ctrl_byte(chr(key).lower()))
                return
            if name is not None and name in KEY_SEQUENCES:
                self.write_pty(KEY_SEQUENCES[name])
                return
            if text:
                self.write_pty(text.encode("utf-8"))

        def recolour(self):
            self.update()

        def stop(self):
            """Close the pty and end the child shell cleanly. Safe to call more than once."""
            self.ready.stop()
            self.waiting = b""
            if self.notifier is not None:
                self.notifier.setEnabled(False)
                self.notifier.deleteLater()
                self.notifier = None
            if self.pid:
                reap_child(self.pid, os.kill, os.waitpid, time.sleep,
                           signal.SIGHUP, signal.SIGKILL, wnohang=os.WNOHANG)
                self.pid = None
            if self.fd is not None:
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None

    # Named keys we translate, resolved here so the pure helper stays free of Qt. Filled on first build.
    _KEY_NAMES = {
        Qt.Key.Key_Up: "up", Qt.Key.Key_Down: "down", Qt.Key.Key_Left: "left", Qt.Key.Key_Right: "right",
        Qt.Key.Key_Home: "home", Qt.Key.Key_End: "end", Qt.Key.Key_PageUp: "pageup",
        Qt.Key.Key_PageDown: "pagedown", Qt.Key.Key_Insert: "insert", Qt.Key.Key_Delete: "delete",
        Qt.Key.Key_Return: "enter", Qt.Key.Key_Enter: "enter", Qt.Key.Key_Tab: "tab",
        Qt.Key.Key_Backtab: "backtab", Qt.Key.Key_Backspace: "backspace", Qt.Key.Key_Escape: "escape",
        Qt.Key.Key_F1: "f1", Qt.Key.Key_F2: "f2", Qt.Key.Key_F3: "f3", Qt.Key.Key_F4: "f4",
        Qt.Key.Key_F5: "f5", Qt.Key.Key_F6: "f6", Qt.Key.Key_F7: "f7", Qt.Key.Key_F8: "f8",
        Qt.Key.Key_F9: "f9", Qt.Key.Key_F10: "f10", Qt.Key.Key_F11: "f11", Qt.Key.Key_F12: "f12",
    }

    from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget as _QWidget
    from .foldertabs import FolderTabWidget

    launch = {"command": None}                             # what the next session runs in place of the login shell

    def make_session():
        """One independent terminal: a shell in its own pty, drawn by its own Screen, wrapped in a chamfered
        'card' frame so it sits in the app's pixel look. The session's .stop() reaps the child and frees the
        pty; the book calls it when the sub-tab is closed or the app shuts down."""
        screen = Screen()
        page = _QWidget()
        page.setObjectName("card")
        pl = QVBoxLayout(page)
        pl.setContentsMargins(6, 6, 6, 6)
        pl.addWidget(screen)
        page.screen = screen
        page.stop = screen.stop
        command, launch["command"] = launch["command"], None
        screen.start(command)
        return page

    book = TerminalBook(make_session)

    # The sub-tabs: the app's own folder tabs, one per open terminal, in the compact 16px sub-tab look (style.py
    # keys the smaller tabs off the 'subtabs' object name). The pane under them is transparent: each terminal
    # carries its own card frame.
    tabs = FolderTabWidget()
    tabs.setObjectName("subtabs")
    tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def focus_current():
        page = book.session_of(book.current)
        if page is not None:
            page.screen.setFocus()

    def refresh_tabs():
        """Bring the tab strip in line with the book: drop tabs whose terminal is gone, add tabs for any new
        terminal, and highlight the current one. The book is the single source of truth; the strip only mirrors
        it, so open, switch and close never drift apart."""
        tabs.blockSignals(True)
        want = book.sessions()
        for i in reversed(range(tabs.count())):
            page = tabs.widget(i)
            if page not in want:                           # its terminal has been closed and reaped already
                tabs.removeTab(i)
                page.setParent(None)
                page.deleteLater()
        for idx, sid in enumerate(book.ids()):
            page = book.session_of(sid)
            if tabs.indexOf(page) == -1:
                tabs.insertTab(idx, page, book.label_of(sid))
        ci = book.index_of(book.current)
        if ci >= 0:
            tabs.setCurrentIndex(ci)
        tabs.blockSignals(False)
        focus_current()

    def on_tab_changed(i):
        if i < 0:
            return
        sid = book.id_of(tabs.widget(i))
        if sid is not None:
            book.select(sid)
        focus_current()

    def open_terminal():
        book.open()
        refresh_tabs()

    def open_with(command):
        """Open a new terminal running `command` (program, argv[0], then the rest) in place of the login shell."""
        launch["command"] = list(command)
        open_terminal()

    def type_text(text):
        """Put one line at the prompt of a new terminal and leave it there. Nothing here ever sends Enter. A new
        terminal, because the open one may be busy with a program that acts on single keys. False when the text
        is not something that may be typed (see typable) or the shell did not start."""
        data = typable(text)
        if data is None:
            return False
        open_terminal()
        screen = book.session_of(book.current).screen
        if screen.fd is None:
            return False
        screen.type_later(data)
        return True

    def close_current():
        if book.current is not None:
            book.close(book.current)
            refresh_tabs()

    def open_links():
        page = book.session_of(book.current)
        if page is not None:
            page.screen.open_links()

    tabs.currentChanged.connect(on_tab_changed)

    # The controls, in the corner of the tab strip: a clearly tappable New (+) and Close (x), sized for the
    # uConsole's small touchscreen and trackball rather than a cramped per-tab cross.
    controls = _QWidget()
    ch = QHBoxLayout(controls)
    ch.setContentsMargins(6, 0, 2, 0)
    ch.setSpacing(4)
    link_btn = QPushButton("Links")
    new_btn = QPushButton("+")
    close_btn = QPushButton("×")
    for b, tip, slot in ((link_btn, "Open a web link on the screen (Ctrl+Shift+O)", open_links),
                         (new_btn, "New terminal", open_terminal),
                         (close_btn, "Close this terminal", close_current)):
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setMinimumSize(40, 30)
        b.setToolTip(tip)
        b.setAccessibleName(tip)
        b.clicked.connect(lambda *_a, s=slot: s())
        ch.addWidget(b)
    tabs.setCornerWidget(controls, Qt.Corner.TopRightCorner)

    book.open()                                            # the tab opens with one terminal, ready to type in
    refresh_tabs()
    style.crisp_fonts(tabs)

    def recolour_all():
        for page in book.sessions():
            page.screen.recolour()

    tabs.open_with, tabs.type_text = open_with, type_text
    tabs.main_action = focus_current
    tabs.stop = book.close_all
    tabs.recolour = recolour_all
    return tabs
