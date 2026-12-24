"""Interactive AI CLI sessions, using the same PTY and screen model as Terminal, with a card for each assistant that
takes somebody from nothing installed to a session: install it, sign in with its own sign-in, start it."""
import os
import threading
import time
from types import SimpleNamespace

from ops_agent import assistants
from . import terminal

TAB = "AI Console"
ASSISTANTS = {name: tool.title for name, tool in assistants.KNOWN.items()}
OFFERED = "ai_controls_offered"             # settings: the assistants whose offer of the controls has been made
RECHECK_SECONDS = 60
CARD = {                                    # state: (what the card says, what its main button does)
    "checking": ("Checking...", None),
    "missing": ("Not installed yet.", "install"),
    "signed-out": ("Installed. Sign in next.", "sign-in"),
    "ready": ("Signed in and ready.", "start"),
    "unknown": ("Installed. Its sign-in could not be checked.", "start"),
}
VERBS = {"install": "Install", "sign-in": "Sign in to", "start": "Start"}
SIGN_IN_HELP = {
    "claude": ("Sign in in your browser. If it did not open, press Links. If the page gives you a code, copy it, "
               "come back, press Paste, then Enter."),
    "codex": ("Sign in in your browser. If it did not open, press Links. This page carries on by itself afterwards. "
              "If it does not, press Stop, then Use a code."),
    "code": ("Press Links to open the page, then type in the code shown here. Codes must be allowed in your ChatGPT "
             "security settings first."),
}


def wanted():
    """The tab is always there: with neither assistant installed it is where you install one."""
    return True


def available_assistants(which=None):
    """Return CLI names and executable paths for the assistants found on this device."""
    lookup = which if which is not None else assistants.path
    return {name: path for name in ASSISTANTS if (path := lookup(name))}


def should_offer(name, state, offered):
    """Whether to offer the uConsole's controls: once for each assistant, and only when it is signed in."""
    return state == "ready" and name not in (offered or ())


def build(win):
    """Return an AI console page: the assistants' cards, and the session once one is started."""
    from PyQt6 import sip
    from PyQt6.QtCore import QEvent, QObject, QSize, QSocketNotifier, Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QColor, QFont, QPainter
    from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget
    from . import ace_controls, data as app_data, dialogs, link_overlay, style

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
             "screen": None, "stream": None, "running": None}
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
            self.pressed_link = None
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

        # Web links: tap one, or Ctrl+Shift+O (and the Links button) for those on the screen.
        def links(self):
            return terminal.screen_links(state["screen"]) if state["screen"] is not None else []

        def open_links(self):
            link_overlay.open_from(win, self.window(), [link.url for link in self.links()])

        def paste(self):
            link_overlay.paste_line(self.window(), write_pty)

        def link_under(self, event):
            fm, at = self.fontMetrics(), event.position()
            return terminal.link_at(self.links(), int(at.y() // fm.height()),
                                    int(at.x() // fm.horizontalAdvance("M")))

        def mousePressEvent(self, event):
            self.pressed_link = self.link_under(event) if event.button() == Qt.MouseButton.LeftButton else None
            if self.pressed_link is None:
                super().mousePressEvent(event)

        def mouseReleaseEvent(self, event):
            url, self.pressed_link = self.pressed_link, None
            if url is not None and url == self.link_under(event):
                link_overlay.open_link(win, self.window(), url)
            else:
                super().mouseReleaseEvent(event)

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
                linked = frozenset().union(*(link.cells for link in self.links()))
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
                        if (row, col) in linked:
                            painter.fillRect(x, y + cell_h - 1, cell_w, 1, QColor(fg))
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
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier and key in (Qt.Key.Key_O, Qt.Key.Key_V):
                    self.open_links() if key == Qt.Key.Key_O else self.paste()
                    return
                if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
                    text = chr(key)
                control = terminal.ctrl_byte(text)
                if control is not None:
                    write_pty(control)
                    return
            write_pty(names.get(key, text.encode("utf-8")))

    class Bridge(QObject):
        """Carries what the background threads find back to the interface."""
        checked = pyqtSignal(dict)
        progress = pyqtSignal(str)
        finished = pyqtSignal(str, str, str)                   # job, assistant, error ('' when it worked)

    bridge = Bridge()

    def in_background(work):
        def run():
            try:
                work()
            except RuntimeError:                               # the page went away while this was working
                if not sip.isdeleted(bridge):
                    raise
        threading.Thread(target=run, name="ai-console", daemon=True).start()

    class Page(QWidget):
        def showEvent(self, event):
            super().showEvent(event)
            if state["running"] is None and time.monotonic() - setup["checked"] > RECHECK_SECONDS:
                refresh()
            QTimer.singleShot(0, make_offer)

    setup = {"states": dict.fromkeys(ASSISTANTS, "checking"), "checked": float("-inf"), "checking": False,
             "again": False, "busy": None, "offer": None, "asking": False}
    page = Page()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(6, 6, 6, 6)
    chooser = QWidget()
    shelf = QHBoxLayout(chooser)
    shelf.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(chooser)
    cards = {}
    for name, title in ASSISTANTS.items():
        box = QFrame()
        box.setObjectName("card")
        line = QHBoxLayout(box)
        line.setContentsMargins(10, 6, 10, 6)
        note = QLabel()
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        line.addWidget(note, 1)
        extra, main = ace_controls.DepthButton(""), ace_controls.DepthButton("")
        extra.clicked.connect(lambda checked=False, n=name: second_action(n))
        main.clicked.connect(lambda checked=False, n=name: main_action(n))
        line.addWidget(extra)
        line.addWidget(main)
        shelf.addWidget(box, 1)
        cards[name] = SimpleNamespace(box=box, note=note, main=main, extra=extra)
    controls = QHBoxLayout()
    layout.addLayout(controls)
    status = QLabel("Choose an assistant to start a session.")
    status.setWordWrap(True)
    status.setTextFormat(Qt.TextFormat.PlainText)
    controls.addWidget(status, 1)
    card = QWidget()
    card.setObjectName("card")
    frame = QVBoxLayout(card)
    frame.setContentsMargins(6, 6, 6, 6)
    view = Screen()
    frame.addWidget(view)
    layout.addWidget(card, 1)

    # ---- the cards
    def draw_cards():
        idle = state["running"] is None and setup["busy"] is None
        chooser.setVisible(state["running"] is None)
        for name, parts in cards.items():
            now = setup["states"][name]
            words, action = CARD[now]
            parts.note.setText(f"{ASSISTANTS[name]}\n{words}")
            parts.main.setText(f"{VERBS[action]} {ASSISTANTS[name]}" if action else ASSISTANTS[name])
            parts.main.setEnabled(idle and action is not None)
            code = name == "codex" and now in ("signed-out", "unknown")
            parts.extra.setText("Use a code" if code else "Sign in" if now == "unknown" else "Connect controls")
            parts.extra.setToolTip("Sign in with a one-time code" if code else "" if now == "unknown" else
                                   "Let this assistant use the uConsole's controls")
            parts.extra.setVisible(code or now in ("ready", "unknown"))
            parts.extra.setEnabled(idle)

    def refresh():
        """Ask each tool where it stands, away from the interface: they take a second or so to start."""
        if setup["checking"]:
            setup["again"] = True
            return
        setup["checking"] = True

        def work():
            found = {}
            for name in ASSISTANTS:
                try:
                    found[name] = assistants.state(name)
                except Exception:
                    found[name] = "unknown"
            bridge.checked.emit(found)
        in_background(work)

    def on_checked(found):
        if sip.isdeleted(page):
            return
        setup["checking"], setup["checked"] = False, time.monotonic()
        if setup["again"]:
            setup["again"] = False
            refresh()
            return
        setup["states"].update(found)
        draw_cards()
        if setup["offer"] and state["running"] is None and setup["states"][setup["offer"]] != "ready":
            status.setText(f"{ASSISTANTS[setup['offer']]} is not signed in yet. Sign in again when you are ready.")
            setup["offer"] = None
        make_offer()
        carry_on()

    def run_job(job, name, work):
        setup["busy"] = job
        draw_cards()

        def run():
            error = ""
            try:
                work()
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            bridge.finished.emit(job, name, error)
        in_background(run)

    def on_finished(job, name, error):
        if sip.isdeleted(page):
            return
        setup["busy"] = None
        title = ASSISTANTS[name]
        if error:
            status.setText(error)
        elif job == "install":
            status.setText(f"{title} is installed. Sign in next.")
        else:
            status.setText(f"{title} can use the uConsole's controls from its next session.")
        draw_cards()
        if job == "install":
            refresh()

    def install(name):
        plan = "\n\n".join(f"{i}. {step}" for i, step in enumerate(assistants.install_plan(name), 1))
        if dialogs.confirm(page.window(), plan, f"Install {ASSISTANTS[name]}?", yes="Install", scroll_text=True) and \
                dialogs.confirm(page.window(), assistants.download_question(name), "Big download", yes="Download"):
            status.setText(f"Installing {ASSISTANTS[name]}...")
            run_job("install", name, lambda: assistants.install(name, bridge.progress.emit))

    def connect_controls(name):
        """Always asks first. Being asked once is enough, so an answer of any kind ends the automatic offer."""
        saved = app_data.load_settings()
        offered = sorted(set(saved.get(OFFERED) or ()) | {name})
        app_data.save_settings(dict(saved, **{OFFERED: offered}))
        if isinstance(getattr(win, "settings", None), dict):
            win.settings[OFFERED] = offered
        if dialogs.confirm(page.window(), f"This lets {ASSISTANTS[name]} read this uConsole's status and use the controls "
                           "the app offers it. It adds one entry, named aio, to that tool's own settings for you only.\n\n"
                           f"To undo it later: {assistants.KNOWN[name].remove}",
                           "Connect the uConsole's controls?", yes="Connect"):
            status.setText("Connecting the controls...")
            run_job("connect", name, lambda: assistants.connect(name))

    def make_offer():
        name = setup["offer"]
        if name is None or sip.isdeleted(page) or not page.isVisible() or setup["checking"] or setup["busy"] or \
                setup["asking"] or state["running"] is not None:
            return
        setup["offer"] = None
        if should_offer(name, setup["states"][name], app_data.load_settings().get(OFFERED)):
            setup["asking"] = True
            try:
                connect_controls(name)
            finally:
                setup["asking"] = False

    def main_action(name):
        action = CARD[setup["states"][name]][1]
        if action == "install":
            install(name)
        elif action == "sign-in":
            sign_in(name)
        elif action == "start":
            launch(name, [assistants.path(name) or name])

    def set_up(name):
        """Asked for elsewhere in the app: install it or sign in to it, whichever comes next, once its state is known."""
        setup["wanted"] = name
        status.setText(f"Checking {ASSISTANTS[name]}...")
        refresh()

    def carry_on():
        name = setup.get("wanted")
        if name is None or setup["checking"] or setup["busy"] or state["running"] is not None:
            return
        setup["wanted"] = None
        now = setup["states"][name]
        if now == "ready":
            status.setText(f"{ASSISTANTS[name]} is ready.")
        elif now == "missing":
            main_action(name)
        else:
            sign_in(name)

    def second_action(name):
        now = setup["states"][name]
        if now == "ready":
            connect_controls(name)
        else:
            sign_in(name, with_code=name == "codex")

    def sign_in(name, with_code=False):
        setup["offer"] = name
        launch(name, assistants.sign_in_command(name, with_code), SIGN_IN_HELP["code" if with_code else name])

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

    def stop(message="Session stopped.", check=True):
        had_session, state["running"] = state["running"], None
        stop_process()
        for button in session_buttons:
            button.setEnabled(False)
        status.setText(message)
        draw_cards()
        view.update()
        if had_session and check:
            refresh()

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
            stop("Session ended. Choose an assistant to start again." if state["running"] == "session" else
                 "The sign-in has finished.")
            return
        state["stream"].feed(data)
        if terminal.on_output(view.isVisible())["repaint"]:
            view.update()

    def launch(name, argv, message=None):
        if state["pid"] is not None:
            return
        chooser.hide()
        layout.activate()                                      # so the session starts at the size it will keep
        cols, rows = view.grid()
        state["screen"] = pyte.HistoryScreen(cols, rows, history=terminal.SCROLLBACK, ratio=0.5)
        state["screen"].write_process_input = lambda text: write_pty(text.encode("utf-8"))
        state["stream"] = pyte.ByteStream(state["screen"])
        try:
            pid, fd = pty.fork()
        except OSError as error:
            status.setText(f"Could not start {ASSISTANTS[name]}: {error}")
            draw_cards()
            return
        if pid == 0:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, terminal.winsize(rows, cols))
                os.environ["TERM"] = "linux"
                folder = os.path.dirname(argv[0])
                if folder and folder not in os.environ.get("PATH", "").split(os.pathsep):
                    os.environ["PATH"] = os.pathsep.join(filter(None, (folder, os.environ.get("PATH"))))
                try:
                    os.chdir(os.path.expanduser("~"))
                except OSError:
                    pass
                os.execvp(argv[0], argv)
            except OSError as error:
                try:
                    os.write(2, f"Could not start {ASSISTANTS[name]}: {error}\r\n".encode())
                finally:
                    os._exit(127)
        state["pid"], state["fd"], state["running"] = pid, fd, "sign-in" if message else "session"
        try:
            os.set_blocking(fd, False)
            notifier = QSocketNotifier(fd, QSocketNotifier.Type.Read, view)
            state["notifier"] = notifier
            notifier.activated.connect(read_pty)
        except OSError as error:
            stop(f"Could not open the terminal: {error}")
            return
        draw_cards()
        for button in session_buttons:
            button.setEnabled(True)
        status.setText(message or f"Running {ASSISTANTS[name]}")
        view.setFocus()
        view.update()

    session_buttons = []
    for text, tip, slot in (("Links", "Open a web link on the screen (Ctrl+Shift+O)", view.open_links),
                            ("Paste", "Type the line you have copied (Ctrl+Shift+V)", view.paste),
                            ("Stop", "End this session", stop)):
        button = ace_controls.DepthButton(text)
        button.setToolTip(tip)
        button.setEnabled(False)
        button.clicked.connect(lambda checked=False, do=slot: do())
        controls.addWidget(button)
        session_buttons.append(button)
    bridge.checked.connect(on_checked)
    bridge.progress.connect(lambda text: None if sip.isdeleted(status) else status.setText(text))
    bridge.finished.connect(on_finished)
    draw_cards()

    def main_focus():
        """The session if there is one, else the first card with something to press."""
        ready = [parts.main for parts in cards.values() if parts.main.isEnabled()]
        (view if state["running"] or not ready else ready[0]).setFocus()

    page.main_action = main_focus
    page.set_up = set_up
    page.stop = lambda: stop(check=False)
    page.recolour = view.update
    app = QApplication.instance()

    def dispose():
        stop_process()
        try:
            app.aboutToQuit.disconnect(dispose)
        except TypeError:                                       # the app is closing and has let go already
            pass

    # The app holds dispose itself, so its names are still there when the page is collected with everything it knew.
    app.aboutToQuit.connect(dispose)
    page.destroyed.connect(dispose)
    style.crisp_fonts(page)
    return page
