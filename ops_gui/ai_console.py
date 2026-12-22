"""Interactive AI CLI sessions, using the same PTY and screen model as Terminal."""
import os
import shutil
import time

from . import terminal

TAB = "AI Console"
ASSISTANTS = {"claude": "Claude Code", "codex": "ChatGPT / Codex"}
INSTALL_HINT = ("No AI assistants are installed on PATH. Install either CLI with npm:\n\n"
                "Claude Code: npm install -g @anthropic-ai/claude-code\n"
                "ChatGPT / Codex: npm install -g @openai/codex\n\n"
                "Restart the app after installation.")


def available_assistants(which=None):
    """Return CLI names and executable paths for the assistants found on PATH."""
    lookup = which if which is not None else shutil.which
    return {name: path for name in ASSISTANTS if (path := lookup(name))}


def build(win):
    """Return an AI console page with explicit launch and stop controls."""
    from PyQt6.QtCore import QEvent, QSize, QSocketNotifier, Qt
    from PyQt6.QtGui import QColor, QFont, QPainter
    from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget
    from . import ace_controls, style

    available = available_assistants()
    if not available:
        return terminal._note_panel(INSTALL_HINT)
    pyte = terminal._load_backends()
    if pyte is None:
        return terminal._note_panel(terminal.NOT_INSTALLED, win, "terminal")
    try:
        import fcntl
        import pty
        import signal
        import termios
    except ImportError:
        return terminal._note_panel(terminal.NO_PTY)

    state = {"pid": None, "fd": None, "notifier": None,
             "screen": None, "stream": None}
    names = {getattr(Qt.Key, "Key_" + name.capitalize()): sequence
             for name, sequence in terminal.KEY_SEQUENCES.items()
             if name not in ("pageup", "pagedown", "backtab")}
    names.update({Qt.Key.Key_PageUp: terminal.KEY_SEQUENCES["pageup"],
                  Qt.Key.Key_PageDown: terminal.KEY_SEQUENCES["pagedown"],
                  Qt.Key.Key_Backtab: terminal.KEY_SEQUENCES["backtab"]})

    def write_pty(data):
        if state["fd"] is not None and data:
            try:
                os.write(state["fd"], data)
            except OSError:
                pass

    class Screen(QWidget):
        def take_dictation(self, text):
            write_pty(text.encode("utf-8"))

        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setProperty("typing_zone", True)
            self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
            font = QFont("Spleen 8x16")
            font.setStyleHint(QFont.StyleHint.TypeWriter)
            font.setFixedPitch(True)
            font.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
            font.setPixelSize(16)
            self.setFont(font)

        def grid(self):
            fm = self.fontMetrics()
            return terminal.grid_size(self.width(), self.height(),
                                      fm.horizontalAdvance("M"), fm.height())

        def sizeHint(self):
            return QSize(640, 320)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            cols, rows = self.grid()
            screen = state["screen"]
            if screen is not None and (cols, rows) != (screen.columns, screen.lines):
                screen.resize(rows, cols)
            if state["fd"] is not None:
                try:
                    fcntl.ioctl(state["fd"], termios.TIOCSWINSZ, terminal.winsize(rows, cols))
                except OSError:
                    pass
            self.update()

        def paintEvent(self, event):
            tokens = style.TOKENS[getattr(win, "theme", style.theme())]
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(tokens["bg"]))
            painter.setFont(self.font())
            fm = self.fontMetrics()
            cell_w, cell_h = fm.horizontalAdvance("M"), fm.height()
            screen = state["screen"]
            if screen is not None:
                for row in range(screen.lines):
                    for col in range(screen.columns):
                        char = screen.buffer[row][col]
                        fg = terminal.term_colour(char.fg, char.bold, tokens["text"])
                        bg = terminal.term_colour(char.bg, False, tokens["bg"])
                        cursor = (state["fd"] is not None and not screen.cursor.hidden
                                  and (row, col) == (screen.cursor.y, screen.cursor.x))
                        if char.reverse != cursor:
                            fg, bg = bg, fg
                        x, y = col * cell_w, row * cell_h
                        if bg != tokens["bg"]:
                            painter.fillRect(x, y, cell_w, cell_h, QColor(bg))
                        if char.data and char.data != " ":
                            painter.setPen(QColor(fg))
                            painter.drawText(x, y + fm.ascent(), char.data)
            painter.end()

        def wheelEvent(self, event):
            screen = state["screen"]
            if screen is not None:
                if event.angleDelta().y() > 0:
                    screen.prev_page()
                elif event.angleDelta().y() < 0:
                    screen.next_page()
                self.update()

        def event(self, event):
            if (event.type() == QEvent.Type.KeyPress
                    and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)):
                self.keyPressEvent(event)
                return True
            return super().event(event)

        def keyPressEvent(self, event):
            key, text = event.key(), event.text()
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
                    text = chr(key)
                control = terminal.ctrl_byte(text)
                if control is not None:
                    write_pty(control)
                    return
            write_pty(names.get(key, text.encode("utf-8")))

    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(6, 6, 6, 6)
    controls = QHBoxLayout()
    layout.addLayout(controls)
    launch_buttons = []
    status = QLabel("Choose an assistant to start a session.")
    status.setWordWrap(True)
    status.setTextFormat(Qt.TextFormat.PlainText)
    layout.addWidget(status)
    card = QWidget()
    card.setObjectName("card")
    frame = QVBoxLayout(card)
    frame.setContentsMargins(6, 6, 6, 6)
    view = Screen()
    frame.addWidget(view)
    layout.addWidget(card, 1)

    def stop_process():
        notifier = state["notifier"]
        if notifier is not None:
            notifier.setEnabled(False)
            notifier.deleteLater()
            state["notifier"] = None
        if state["pid"] is not None:
            terminal.reap_child(state["pid"], os.kill, os.waitpid, time.sleep,
                                signal.SIGHUP, signal.SIGKILL, wnohang=os.WNOHANG)
            state["pid"] = None
        if state["fd"] is not None:
            os.close(state["fd"])
            state["fd"] = None

    def stop(message="Session stopped."):
        stop_process()
        for button in launch_buttons:
            button.setEnabled(True)
        stop_button.setEnabled(False)
        status.setText(message)
        view.update()

    def read_pty():
        if state["fd"] is None:
            return
        try:
            data = os.read(state["fd"], 65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            stop("Session ended. Choose an assistant to start again.")
            return
        state["stream"].feed(data)
        if terminal.on_output(view.isVisible())["repaint"]:
            view.update()

    def launch(name, path):
        if state["pid"] is not None:
            return
        cols, rows = view.grid()
        state["screen"] = pyte.HistoryScreen(cols, rows, history=terminal.SCROLLBACK, ratio=0.5)
        state["screen"].write_process_input = lambda text: write_pty(text.encode("utf-8"))
        state["stream"] = pyte.ByteStream(state["screen"])
        try:
            pid, fd = pty.fork()
        except OSError as error:
            status.setText(f"Could not start {ASSISTANTS[name]}: {error}")
            return
        if pid == 0:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, terminal.winsize(rows, cols))
                os.environ["TERM"] = "linux"
                try:
                    os.chdir(os.path.expanduser("~"))
                except OSError:
                    pass
                os.execv(path, [path])
            except OSError as error:
                try:
                    os.write(2, f"Could not start {ASSISTANTS[name]}: {error}\r\n".encode())
                finally:
                    os._exit(127)
        state["pid"], state["fd"] = pid, fd
        try:
            os.set_blocking(fd, False)
            notifier = QSocketNotifier(fd, QSocketNotifier.Type.Read, view)
            state["notifier"] = notifier
            notifier.activated.connect(read_pty)
        except OSError as error:
            stop(f"Could not open the terminal: {error}")
            return
        for button in launch_buttons:
            button.setEnabled(False)
        stop_button.setEnabled(True)
        status.setText(f"Running {ASSISTANTS[name]}")
        view.setFocus()
        view.update()

    for name, path in available.items():
        button = ace_controls.DepthButton(ASSISTANTS[name])
        button.clicked.connect(lambda checked=False, n=name, p=path: launch(n, p))
        controls.addWidget(button)
        launch_buttons.append(button)
    stop_button = ace_controls.DepthButton("Stop")
    stop_button.setEnabled(False)
    stop_button.clicked.connect(lambda: stop())
    controls.addWidget(stop_button)
    controls.addStretch(1)
    page.main_action = view.setFocus
    page.stop = stop
    page.recolour = view.update
    app = QApplication.instance()
    app.aboutToQuit.connect(stop_process)

    def dispose():
        stop_process()
        app.aboutToQuit.disconnect(stop_process)

    page.destroyed.connect(dispose)
    style.crisp_fonts(page)
    return page
