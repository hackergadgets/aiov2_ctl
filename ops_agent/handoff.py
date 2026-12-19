"""
Swap between the native app and the terminal console (ops.py) on a desktop.

A private readiness exchange keeps the source alive until the destination has acquired both GPS/LoRa
leases and its UI reports ready. Actual old-radio cleanup precedes release; a failed or slow destination
is cancelled and the source recovers ownership. The console keeps --no-prompts so rail states stay as found.
Pure helpers, so they can be tested without a screen.
"""
import os
import shlex
import sys
import shutil
import subprocess
import socket
import json
import time
import tempfile
import threading
import weakref
import stat
import signal
import secrets

SWAP_DELAY_SECONDS = 1.5

# (program, argv template). {cmd} is a shell command, {shell_cmd} wraps it for a parsed -e string,
# and {dir} is the install folder.
TERMINALS = [
    ("lxterminal", ["lxterminal", "--no-remote", "--working-directory={dir}", "-e", "{shell_cmd}"]),
    ("x-terminal-emulator", ["x-terminal-emulator", "-e", "sh", "-c", "{cmd}"]),
    ("foot", ["foot", "sh", "-c", "{cmd}"]),
    ("alacritty", ["alacritty", "-e", "sh", "-c", "{cmd}"]),
    ("xterm", ["xterm", "-e", "sh", "-c", "{cmd}"]),
]


def has_display(env=None):
    env = os.environ if env is None else env
    return bool(env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"))


def install_dir():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _environment_prefix(handoff_env):
    if not handoff_env:
        return ""
    return "env " + " ".join(shlex.quote(f"{k}={v}") for k, v in sorted(handoff_env.items())) + " "


def _handoff_python(folder):
    # Menu launches can start outside an activated venv. Keep the wheel's interpreter.
    if os.path.isdir(os.path.join(folder, "ops_gui", "_assets", "img")):
        return shlex.quote(sys.executable)
    return "/usr/bin/python3"


def console_command(folder, handoff_env=None):
    return f"cd {shlex.quote(folder)} && exec {_environment_prefix(handoff_env)}{_handoff_python(folder)} ops.py --no-prompts"


def app_command(folder, tab="", handoff_env=None):
    tab_arg = f" --tab {shlex.quote(tab)}" if tab else ""
    return f"cd {shlex.quote(folder)} && exec {_environment_prefix(handoff_env)}{_handoff_python(folder)} -m ops_gui{tab_arg}"


def _ordered_terminals(env=None):
    """The terminals to try, the system's own preference first: $TERMINAL, then Debian's
    x-terminal-emulator alternative, then the known ones."""
    env = os.environ if env is None else env
    chosen = (env.get("TERMINAL") or "").strip()
    out = []
    if chosen and "/" not in chosen and not chosen.startswith("-"):
        known = dict(TERMINALS)
        out.append((chosen, known.get(chosen) or [chosen, "-e", "sh", "-c", "{cmd}"]))
    known = dict(TERMINALS)
    out.append(("x-terminal-emulator", known["x-terminal-emulator"]))
    out += [t for t in TERMINALS if t[0] not in ("x-terminal-emulator", chosen)]
    return out


# These terminals require DISPLAY, including Debian's lxterm wrapper around xterm. A GTK3 lxterminal,
# foot or Alacritty can use the Wayland session directly. Check the resolved alternative, not its alias.
X11_ONLY_TERMINALS = frozenset(("xterm", "lxterm", "uxterm", "rxvt", "urxvt", "aterm"))


def _available_terminals(which, env, resolve):
    env = os.environ if env is None else env
    wayland_only = bool(env.get("WAYLAND_DISPLAY")) and not env.get("DISPLAY")
    for program, template in _ordered_terminals(env):
        path = which(program)
        if not path:
            continue
        if wayland_only and (program in X11_ONLY_TERMINALS or os.path.basename(resolve(path)) in X11_ONLY_TERMINALS):
            continue
        yield program, template


def terminal_argv(folder, which=shutil.which, env=None, handoff_env=None, resolve=os.path.realpath):
    """A usable terminal, respecting preferences while skipping X11-only launchers without DISPLAY."""
    cmd = console_command(folder, handoff_env)
    for program, template in _available_terminals(which, env, resolve):
        # LXTerminal parses its single -e string into argv; it does not interpret cd, && or exec itself.
        shell_cmd = "sh -c " + shlex.quote(cmd)
        return [part.format(cmd=cmd, shell_cmd=shell_cmd, dir=folder) for part in template]
    return None


def plain_terminal_argv(folder, which=shutil.which, env=None, resolve=os.path.realpath):
    """A usable plain terminal window; it follows the same display-aware preference as the console."""
    for program, template in _available_terminals(which, env, resolve):
        argv = []
        for part in template:
            if part in ("-e", "sh") or "{cmd}" in part or "{shell_cmd}" in part:
                break
            argv.append(part.format(dir=folder))
        return argv
    return None


def delayed(argv_or_shell, delay=SWAP_DELAY_SECONDS):
    """Wrap a command so it starts after `delay` seconds, as a single sh -c argv."""
    if isinstance(argv_or_shell, (list, tuple)):
        inner = " ".join(shlex.quote(a) for a in argv_or_shell)
    else:
        inner = argv_or_shell
    return ["sh", "-c", f"sleep {delay}; {inner}"]


def launch_detached(argv):
    """Start a command that outlives this process. Returns True if it started."""
    try:
        subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def with_shift_aliases(bindings):
    """Let every "shift+letter" binding also answer to the capital letter.

    Terminals send Shift+G as a plain "G", and Textual does not treat that as "shift+g", so the
    shifted bindings (Open app, Chan -, Ring - and the rest) never fired. The alias fixes them all.
    """
    out = []
    for binding in bindings:
        key = binding[0]
        parts = key.split(",")
        extra = [p.split("+", 1)[1].upper() for p in parts
                 if p.startswith("shift+") and len(p) == 7 and p[6].isalpha() and p[6].isascii()]
        if extra:
            key = ",".join(parts + [e for e in extra if e not in parts])
        out.append((key,) + tuple(binding[1:]))
    return out


# The two application modes share these leases. Ordinary library/test users are unchanged until a mode
# explicitly enters ownership. No root helper, service change or power command participates in a handover.
HANDOFF_TIMEOUT_SECONDS = 20.0
RECOVERY_TIMEOUT_SECONDS = 2.0
SOCKET_ENV = "AIOV2_HANDOFF_SOCKET"
TOKEN_ENV = "AIOV2_HANDOFF_TOKEN"
LOCK_ENV = "AIOV2_RADIO_LOCK_DIR"
_owner = None
_destination = None


class HandoffError(RuntimeError):
    pass


def _private_directory(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise HandoffError("The handoff directory must be private and owned by this user")
    return path


def radio_directory():
    # GUI, SSH and sudo-preserved environments must all rendezvous on the same real-UID path.
    return _private_directory(os.path.join("/tmp", f"aiov2-radios-{os.getuid()}"))


class RadioOwner:
    """Exclusive app/console ownership of GPS and LoRa, released together after actual cleanup."""
    def __init__(self, role, directory=None):
        self.role = role
        self.directory = _private_directory(directory or radio_directory())
        self.fds = []
        self.paused = False
        self.radios = weakref.WeakKeyDictionary()
        self.operations = 0
        self.lock = threading.Lock()

    @property
    def held(self):
        return len(self.fds) == 2

    def acquire(self):
        import fcntl
        if self.held:
            return True
        opened = []
        try:
            for name in ("GPS", "LORA"):
                path = os.path.join(self.directory, name.lower() + ".lock")
                fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                    os.close(fd)
                    raise HandoffError("Unsafe radio ownership file")
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                    raise HandoffError(f"{name} is owned by another app or console")
                opened.append(fd)
            self.fds = opened
            return True
        except Exception:
            for fd in opened:
                os.close(fd)
            raise

    def release(self):
        import fcntl
        fds, self.fds = self.fds, []
        for fd in fds:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def register(self, kind, engine):
        with self.lock:
            self.radios[engine] = kind

    def drain(self, timeout, extra_busy=None):
        """Close registered interfaces and wait for uninterruptible LoRa work before releasing ownership."""
        self.paused = True
        result = SimpleDrain()
        def work():
            try:
                deadline = time.monotonic() + timeout
                # An already-running GPS connect/query may still complete after pause. Let it finish before
                # closing its registered engine, so its late socket cannot escape the release pass.
                while True:
                    with self.lock:
                        busy = self.operations > 0
                    busy = busy or (extra_busy is not None and extra_busy())
                    if not busy:
                        break
                    if time.monotonic() >= deadline:
                        result.error = "GPS work is still finishing; ownership was kept by this window"
                        return
                    time.sleep(0.02)
                with self.lock:
                    engines = list(self.radios.items())
                for engine, _kind in engines:
                    engine.close()
                while True:
                    busy = any(kind == "LORA" and engine.snapshot().get("lifecycle_busy")
                                       for engine, kind in engines)
                    if not busy:
                        result.ok = True
                        return
                    if time.monotonic() >= deadline:
                        result.error = "LoRa is still closing; GPS/LoRa ownership was kept by this window"
                        return
                    time.sleep(0.02)
            except Exception as exc:
                result.error = f"Radio release failed: {str(exc)[:160]}"
            finally:
                result.done.set()
        threading.Thread(target=work, name="handoff-release", daemon=True).start()
        return result


class SimpleDrain:
    def __init__(self):
        self.done = threading.Event()
        self.ok = False
        self.error = ""


def register_radio(kind, engine):
    if _owner is not None:
        _owner.register(kind, engine)


def radio_available(kind):
    return _owner is None or (_owner.held and not _owner.paused)


class RadioOperation:
    def __init__(self, kind):
        self.owner = _owner
        self.allowed = False

    def __enter__(self):
        if self.owner is None:
            self.allowed = True
        else:
            with self.owner.lock:
                self.allowed = self.owner.held and not self.owner.paused
                if self.allowed:
                    self.owner.operations += 1
        return self.allowed

    def __exit__(self, *_):
        if self.owner is not None and self.allowed:
            with self.owner.lock:
                self.owner.operations -= 1


def radio_operation(kind):
    return RadioOperation(kind)


def mode_owner():
    return _owner


def _send(sock, **message):
    sock.sendall((json.dumps(message, separators=(",", ":")) + "\n").encode())


def _receive_line(sock):
    data = bytearray()
    while len(data) <= 4096:
        part = sock.recv(1)
        if not part:
            raise HandoffError("The other window exited before readiness was confirmed")
        if part == b"\n":
            result = json.loads(data)
            if not isinstance(result, dict):
                break
            return result
        data.extend(part)
    raise HandoffError("Invalid handoff response")


class Destination:
    def __init__(self, role, endpoint, token):
        self.role, self.token = role, token
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(HANDOFF_TIMEOUT_SECONDS)
        try:
            self.socket.connect(endpoint)
            _send(self.socket, state="prepared", token=token, role=role, pid=os.getpid())
            message = _receive_line(self.socket)
            if message.get("state") != "released":
                raise HandoffError(message.get("error") or "The source cancelled the handoff")
        except Exception:
            self.socket.close()
            raise

    def ready(self):
        try:
            _send(self.socket, state="ready", pid=os.getpid())
            message = _receive_line(self.socket)
            if message.get("state") != "commit":
                raise HandoffError(message.get("error") or "The source cancelled the handoff")
        except Exception as exc:
            raise HandoffError(str(exc) or "Readiness confirmation failed") from exc
        finally:
            self.socket.close()


def enter_mode(role):
    """Called before either UI constructs a radio. A handoff child waits for explicit source release."""
    global _owner, _destination
    endpoint, token = os.environ.get(SOCKET_ENV), os.environ.get(TOKEN_ENV)
    if endpoint or token:
        if not endpoint or not token:
            raise HandoffError("Incomplete handoff request")
        _destination = Destination(role, endpoint, token)
    owner = RadioOwner(role, os.environ.get(LOCK_ENV) if _destination is not None else None)
    try:
        owner.acquire()
    except Exception:
        if _destination is not None:
            _destination.socket.close()
        raise
    _owner = owner
    # The ticket belongs only to this startup, never to apps launched later from this mode.
    for key in (SOCKET_ENV, TOKEN_ENV, LOCK_ENV):
        os.environ.pop(key, None)
    return owner


def destination_pending():
    return _destination is not None


def destination_failed(error):
    global _destination
    ticket, _destination = _destination, None
    if ticket is not None:
        try:
            _send(ticket.socket, state="error", error=str(error)[:300])
        except OSError:
            pass
        ticket.socket.close()


def destination_ready():
    global _destination
    ticket, _destination = _destination, None
    if ticket is not None:
        ticket.ready()


class SourceTransfer:
    """Non-blocking readiness state machine, polled by the source UI's existing event loop.

    The source stays alive until the target owns GPS/LoRa and reports a running UI. A failed target is
    cancelled before ownership is recovered; a stuck old radio never loses its lease to the target.
    """
    def __init__(self, target, argv_factory, release, owner=None, timeout=HANDOFF_TIMEOUT_SECONDS):
        self.owner = owner or mode_owner()
        if self.owner is None or not self.owner.held:
            raise HandoffError("This window does not own GPS/LoRa; reopen it before handing over")
        self.target, self.argv_factory, self.release = target, argv_factory, release
        self.timeout, self.deadline = timeout, time.monotonic() + timeout
        self.directory = tempfile.mkdtemp(prefix="handoff-", dir=self.owner.directory)
        self.endpoint = os.path.join(self.directory, "ready.sock")
        self.token = secrets.token_hex(24)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.listener.bind(self.endpoint)
            self.listener.listen(1)
            self.listener.setblocking(False)
        except Exception:
            self.listener.close()
            shutil.rmtree(self.directory, ignore_errors=True)
            raise
        self.peer, self.pid, self.buffer = None, None, bytearray()
        self.pidfd = None
        self.retired = False
        self.process, self.drain = None, None
        self.state, self.error, self.recovered = "starting", "", False

    def start(self):
        ticket_env = {SOCKET_ENV: self.endpoint, TOKEN_ENV: self.token, LOCK_ENV: self.owner.directory}
        env = dict(os.environ, **ticket_env)
        try:
            argv = self.argv_factory(ticket_env)
            if not argv:
                raise HandoffError("No terminal is available for the console")
            self.process = subprocess.Popen(argv, env=env, start_new_session=True,
                                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)
        except Exception as exc:
            self._fail(f"Could not launch {self.target}: {str(exc)[:180]}")
        return self

    def _messages(self):
        if self.peer is None:
            try:
                self.peer, _ = self.listener.accept()
                self.peer.setblocking(False)
            except BlockingIOError:
                return []
        try:
            part = self.peer.recv(4096)
        except BlockingIOError:
            return []
        if not part:
            raise HandoffError(f"The {self.target} exited before its UI was ready")
        self.buffer.extend(part)
        if len(self.buffer) > 8192:
            raise HandoffError("Invalid handoff response")
        lines = []
        while b"\n" in self.buffer:
            line, _, self.buffer = self.buffer.partition(b"\n")
            lines.append(json.loads(line))
        return lines

    def poll(self):
        if self.state in ("done", "failed"):
            return self.state
        if self.state == "recovering":
            if self.drain is not None and (not self.drain.done.is_set() or not self.drain.ok):
                if self.drain.done.is_set() or time.monotonic() >= self.deadline:
                    self.state = "failed"
                    self.error += "; radio cleanup is not complete, so ownership remains paused"
                    self._finish()
                return self.state
            try:
                self.owner.acquire()
                self.owner.paused = False
                self.recovered = True
                self.state = "failed"
                self._finish()
            except HandoffError:
                if time.monotonic() >= self.deadline:
                    self.state = "failed"
                    self.error += "; the destination still holds GPS/LoRa, so this window will not reopen them"
                    self._finish()
            return self.state
        try:
            if time.monotonic() >= self.deadline:
                raise HandoffError(f"Timed out waiting for {self.target} readiness")
            for message in self._messages():
                if not isinstance(message, dict):
                    raise HandoffError("Invalid handoff response")
                if message.get("state") == "error":
                    raise HandoffError(message.get("error") or "The destination could not initialise")
                if self.state == "starting" and message.get("state") == "prepared":
                    if message.get("token") != self.token or message.get("role") != self.target:
                        raise HandoffError("The handoff response did not match this request")
                    pid = message.get("pid")
                    if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
                        raise HandoffError("Invalid destination process")
                    # Verify the connected process, not the terminal server's launcher PID.
                    if hasattr(socket, "SO_PEERCRED"):
                        import struct
                        actual, uid, _gid = struct.unpack("3i", self.peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                        if actual != pid or uid != os.getuid():
                            raise HandoffError("The handoff peer identity could not be verified")
                    self.pid = pid
                    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
                        self.pidfd = os.pidfd_open(pid)
                    self.retired = True
                    self.owner.paused = True
                    try:
                        extra_busy = self.release()
                    except Exception:
                        # Even a failing UI/SDR release callback must retire old GPS/LoRa before recovery.
                        self.drain = self.owner.drain(max(0.0, self.deadline - time.monotonic()))
                        raise
                    self.drain = self.owner.drain(max(0.0, self.deadline - time.monotonic()), extra_busy)
                    self.state = "releasing"
                elif self.state == "waiting" and message.get("state") == "ready" and message.get("pid") == self.pid:
                    _send(self.peer, state="commit")
                    self.state = "done"
                    self._finish()
                    return self.state
                else:
                    raise HandoffError("Unexpected handoff readiness response")
            if self.state == "releasing" and self.drain.done.is_set():
                if not self.drain.ok:
                    raise HandoffError(self.drain.error or "Radio release did not complete")
                self.owner.release()
                _send(self.peer, state="released")
                self.state = "waiting"
            if self.state == "starting" and self.process is not None:
                code = self.process.poll()
                if code is not None and code != 0:
                    raise HandoffError(f"The {self.target} launcher exited with status {code}")
        except Exception as exc:
            self._fail(str(exc))
        return self.state

    def _fail(self, error):
        self.error = error
        if self.peer is not None:
            try:
                _send(self.peer, state="cancel", error=error)
            except OSError:
                pass
        # Kill only the peer whose kernel credentials matched this session; never the terminal server.
        if self.pid is not None:
            try:
                if self.pidfd is not None:
                    signal.pidfd_send_signal(self.pidfd, signal.SIGTERM)
                else:
                    # Kernels without pidfds: a live connected peer is required before using its verified PID.
                    if self.peer is not None:
                        os.kill(self.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        if self.owner.held and self.drain is None:
            self.recovered = True
            self.owner.paused = False
            self.state = "failed"
            self._finish()
        else:
            self.state = "recovering"
            self.deadline = time.monotonic() + RECOVERY_TIMEOUT_SECONDS

    def cancel(self):
        if self.state not in ("done", "failed"):
            self._fail("Handoff cancelled; this window was kept open")

    def _finish(self):
        if self.peer is not None:
            self.peer.close()
            self.peer = None
        self.listener.close()
        if self.pidfd is not None:
            os.close(self.pidfd)
            self.pidfd = None
        shutil.rmtree(self.directory, ignore_errors=True)
