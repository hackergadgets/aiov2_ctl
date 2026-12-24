"""Keep only one copy of the GUI running at a time (ops_gui.app.main).

It is an all-in-one app: a second copy would fight the first over the RTL-SDR dongle and a CPU core, which
showed up as clicking audio and a laggy UI. So the first GUI to start becomes the primary and holds a named
local socket for as long as it runs; a later launch finds that socket, asks the primary to come to the front,
and leaves at once without ever building a second window.

The lock is Qt's standard QLocalServer/QLocalSocket pattern. The socket name is unique to the user (the real
uid), so two people on the one machine do not block each other, and the socket itself lives under
XDG_RUNTIME_DIR, which the session owns and clears on logout. It used to be in the shared temporary folder: a link is
left there so that a program from before an update still finds it. Whoever connects must be the same user. Only the GUI launch takes the lock; the CLI
subcommands and crash-report paths never reach here.

Everything that does not need a screen (the name) is plain Python and is tested on the dev box, which has no
PyQt6. The Qt parts are wrapped so that if QtNetwork is somehow missing or misbehaves, the app still starts
(with a warning) rather than deadlocking; only the normal path has to stop the second window."""
import os
import socket
import stat
import struct
import sys

NAME_PREFIX = "aiov2_ctl_ops_gui"
RAISE_MESSAGE = b"raise\n"
CONNECT_TIMEOUT_MS = 300        # long enough for a running primary to answer, short enough not to stall a launch
WRITE_TIMEOUT_MS = 300


def server_name(uid=None):
    """The local-socket name for this user. Stable across launches and unique per uid, so a second copy for the
    same user finds the first and a different user gets their own. Pure: no screen, no Qt."""
    if uid is None:
        uid = os.getuid() if hasattr(os, "getuid") else os.getpid()
    return f"{NAME_PREFIX}_{uid}"


def old_path(name):
    """Where Qt puts a socket that is given a name and not a path."""
    return os.path.join(os.environ.get("TMPDIR") or "/tmp", name)


def server_path(name):
    """Where the app listens: the session's own folder when there is one that only this user can use, else the old place."""
    base = os.environ.get("XDG_RUNTIME_DIR") or ""
    path = os.path.join(base, name)
    try:
        st = os.stat(base)
        private = os.path.isabs(base) and stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077
    except OSError:
        private = False
    return path if private and len(os.fsencode(path)) < 90 else old_path(name)     # an address has 108 bytes, and Qt adds some


def places(name):
    """Where a running app may be listening, the newest way first."""
    return list(dict.fromkeys((server_path(name), old_path(name))))


def peer_uid(sock):
    """The user at the other end of a connected socket, or None."""
    try:
        return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
    except (OSError, AttributeError, struct.error):
        return None


def ours(conn):
    """Whether the other end of a QLocalSocket is a program of this same user."""
    try:
        with socket.socket(fileno=os.dup(int(conn.socketDescriptor()))) as sock:
            return peer_uid(sock) == os.getuid()
    except (OSError, TypeError, ValueError):
        return False


def signal_existing(name, timeout_ms=CONNECT_TIMEOUT_MS, message=RAISE_MESSAGE, *, require_write=False):
    """Try to reach a primary already listening on `name`. If one answers, send the raise message, flush and
    close, and return True (this launch is a second copy and must exit). Return False when nobody is there
    (become the primary) or when QtNetwork is unavailable (fall through and start normally)."""
    try:
        from PyQt6.QtNetwork import QLocalSocket
    except Exception as exc:                            # QtNetwork missing: cannot check, so start anyway
        print(f"single-instance: QtNetwork unavailable ({exc}); not checking for another copy", file=sys.stderr)
        return False
    sock = QLocalSocket()
    try:
        for path in places(name):
            sock.connectToServer(path)
            if sock.waitForConnected(timeout_ms) and ours(sock):
                break
            sock.abort()
        else:
            return False                                # nobody of ours listening (or a stale name): we are the primary
        # When forwarding from Ops we can retry via the launcher. A second
        # desktop launch must still respect an existing server's ownership.
        written = sock.write(message)
        if require_write and written != len(message):
            sock.abort()
            return False
        sock.flush()
        if sock.bytesToWrite():
            sock.waitForBytesWritten(min(timeout_ms, WRITE_TIMEOUT_MS))
            if require_write and sock.bytesToWrite():
                sock.abort()
                return False
        return True
    except Exception as exc:
        print(f"single-instance: could not signal the running copy ({exc}); starting normally", file=sys.stderr)
        return False
    finally:
        try:
            sock.disconnectFromServer()
        except Exception:
            pass


def start_server(name):
    """Become the primary: listen on `name` and return the QLocalServer (kept for the app's lifetime). If a
    crashed copy left the name in use, remove the stale socket and listen again so it self-heals. Return None
    when QtNetwork is unavailable or listening fails for good, in which case the app still starts without the
    lock."""
    try:
        from PyQt6.QtNetwork import QLocalServer
    except Exception as exc:
        print(f"single-instance: QtNetwork unavailable ({exc}); running without the single-instance lock",
              file=sys.stderr)
        return None
    server = QLocalServer()
    # Only this user may connect, matching the per-uid name.
    try:
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    except Exception:
        pass
    path = server_path(name)
    for again in (False, True):
        if again:                                       # most likely a stale socket from a crashed copy: remove it
            try:
                QLocalServer.removeServer(path)
            except Exception:
                pass
        if server.listen(path):
            settle_in(path, old_path(name))
            return server
    print(f"single-instance: could not listen on {name!r} ({server.errorString()}); running without the lock",
          file=sys.stderr)
    return None


def settle_in(path, old):
    """Make the new socket this user's alone, and leave a link to it where programs from before an update look."""
    try:
        os.chmod(path, 0o600)
        if path == old:
            return
        if os.path.lexists(old):
            if os.lstat(old).st_uid != os.getuid():
                return                                  # someone else put something there: leave it, nothing of ours trusts it
            os.unlink(old)
        os.symlink(path, old)
    except OSError as exc:
        print(f"single-instance: {exc}", file=sys.stderr)


def raise_window(win):
    """Bring the primary's main window to the front: unminimise, raise, activate, and, so it works under the
    Wayland compositor, request activation on the native window handle too. Safe to call for a fullscreen app:
    it only shows/unminimises and focuses, it does not change the window's size or state otherwise."""
    if win is None:
        return
    try:
        if win.isMinimized():
            win.showNormal()
        elif not win.isVisible():
            win.show()
        win.raise_()
        win.activateWindow()
        handle = win.windowHandle()
        if handle is not None:
            handle.requestActivate()
    except Exception as exc:
        print(f"single-instance: could not raise the window ({exc})", file=sys.stderr)


class Later:
    """A reply on_message can return before it has the words. The connection stays open until send(), and the window
    is left where it is."""

    def __init__(self):
        self.text = self.out = None

    def send(self, text):
        if self.text is None:
            self.text = text
            if self.out is not None:
                self.out(text)

    def attach(self, out):
        self.out = out
        if self.text is not None:
            out(self.text)


def serve_raise_requests(server, win_getter, on_message=None):
    """Wire the primary's server so that each incoming connection (a second launch's raise message) brings the
    window `win_getter()` returns to the front. `win_getter` is a callable so the window can be attached after
    the server starts. `on_message(text)` may answer a request (the kit test); without one, or when it returns
    None, the message is read and discarded. It may also return a Later, to answer when it is ready."""
    if server is None:
        return

    def on_new_connection():
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            if conn is None:
                break
            if not ours(conn):
                conn.abort()
                conn.deleteLater()
                continue

            waiting = []                                # the Later this connection is held open for

            def answer(text, c=conn):
                try:
                    c.write(text.encode() + b"\n")
                    c.flush()
                    c.disconnectFromServer()
                except RuntimeError:                    # the other end left first and Qt has deleted it
                    pass

            def handle(c=conn, waiting=waiting, answer=answer):
                if waiting:
                    return
                try:
                    text = bytes(c.readAll()).decode("utf-8", "replace").strip()
                    reply = on_message(text) if on_message is not None and text else None
                    if isinstance(reply, Later):
                        waiting.append(reply)
                        reply.attach(answer)
                        return
                    if reply is not None:
                        c.write(reply.encode() + b"\n")
                        c.flush()
                except Exception as exc:
                    print(f"single-instance: a request failed ({exc})", file=sys.stderr)
                finally:
                    if not waiting:
                        finish(c)

            def finish(c):
                raise_window(win_getter())
                try:
                    c.disconnectFromServer()
                except Exception:
                    pass
                c.deleteLater()

            conn.readyRead.connect(handle)
            # A tiny message may already be here, or the peer may close before readyRead fires: handle both.
            if conn.bytesAvailable() > 0:
                handle()
            conn.disconnected.connect(lambda c=conn, waiting=waiting: c.deleteLater() if waiting else
                                      raise_window(win_getter()))

    server.newConnection.connect(on_new_connection)

