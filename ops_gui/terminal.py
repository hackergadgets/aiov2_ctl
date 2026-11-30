"""
The Terminal tab: a real, interactive terminal inside the app, so you can work in a shell without leaving the
window (or full screen) and without a second terminal program.

It is there only when the installer's 'Terminal' feature is on (an empty file, enabled, in the user's own
~/.local/share/aiov2_ctl/terminal folder). It runs your own login shell ($SHELL, or /bin/bash) in a pseudo
terminal, as you, never as root. A QSocketNotifier watches the pty for output; a pyte screen keeps the on
screen state (the grid, the cursor, colours and scrollback); and a pixel styled monospace widget draws it.
Keys you press are sent straight to the shell, so full screen programs (top, nano, less) work here.

Everything above build() is pure, so it can be tested without a screen and without pty or pyte. pty, pyte and
termios are imported lazily inside build(), exactly like the Media tab guards QtMultimedia, so importing this
module and using its helpers works on a machine where they are not present (the test runners, for one).
"""
import os
import struct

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
    return isfile(os.path.join(user or user_folder(), "enabled"))


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the feature is installed; never otherwise."""
    return enabled(user, isfile)


def disable(user=None):
    """Turn the Terminal feature off for this user by removing the per-user switch file the tab follows, the
    same switch the Features page's Remove takes away. Nothing else is touched; the feature comes back from
    Settings > Features. A switch that is already gone is already off, so a missing file is fine."""
    import contextlib
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(user or user_folder(), "enabled"))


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


# ---- the tab -----------------------------------------------------------------------------------------------------

def _load_backends():
    """pyte's screen and byte stream, or None when pyte is not installed. Imported here, never at module top
    level, so this module and its helpers load without pyte present (the test runners, CI)."""
    try:
        import pyte
        return pyte
    except Exception:
        return None


def _note_panel(text):
    """A plain panel that says why the terminal is not available. Used when pyte is missing."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(16, 16, 16, 16)
    label = QLabel(text)
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignTop)
    lay.addWidget(label)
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
        return _note_panel(NOT_INSTALLED)
    try:
        import pty  # noqa: F401  (availability check; the real openpty is below)
    except Exception:
        return _note_panel(NO_PTY)

    import fcntl
    import signal
    import termios
    from PyQt6.QtCore import QSize, QSocketNotifier, Qt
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

        # ---- the child shell in its pty
        def start(self):
            import pty
            self.pid, self.fd = pty.fork()
            if self.pid == 0:                                  # the child: become the shell, as the user
                os.environ["TERM"] = "linux"
                os.environ.setdefault("COLORTERM", "")
                try:
                    os.chdir(os.path.expanduser("~"))
                except OSError:
                    pass
                argv = shell_command()
                try:
                    os.execvp(argv[0], argv)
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
            self.stream.feed(data)
            self.update()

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
            ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            name = _KEY_NAMES.get(key)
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
            if self.notifier is not None:
                self.notifier.setEnabled(False)
                self.notifier.deleteLater()
                self.notifier = None
            if self.pid:
                try:
                    os.kill(self.pid, signal.SIGHUP)
                except OSError:
                    pass
                try:
                    os.waitpid(self.pid, os.WNOHANG)
                except OSError:
                    pass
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

    from PyQt6.QtWidgets import QVBoxLayout, QWidget as _QWidget

    screen = Screen()

    # A chamfered 'card' frame around the terminal, so it sits in the app's pixel look (the custom paint fills
    # the inner area itself). The frame is drawn by the stylesheet's border-image, like every other panel.
    box = _QWidget()
    box.setObjectName("card")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(6, 6, 6, 6)
    lay.addWidget(screen)
    style.crisp_fonts(box)
    screen.start()

    box.main_action = lambda: screen.setFocus()
    box.stop = screen.stop
    box.recolour = screen.recolour
    return box
