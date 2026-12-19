"""A small rigctld style TCP server so other programs can tune the receiver.

Gqrx-style clients, logging software and the ops console speak the hamlib rigctl text protocol. This
module answers the subset they use: f/F (frequency), m/M (mode and passband), l (levels, read only),
\\dump_state, \\chk_vfo and q. The long names (\\get_freq, \\set_freq, \\get_mode, \\set_mode,
\\get_level) are accepted too.

It drives a small callback interface rather than sdr.py, so the protocol is pure logic, testable without
a screen or a dongle, and the app decides what a tune actually does. It binds to 127.0.0.1 by default and
is off until something starts it. The RTL-SDR is receive only and nothing here ever transmits: there is
no PTT command, and \\dump_state reports no transmit ranges.

Also answered, for Gpredict, SDR++ and Gqrx remote clients that probe them: L SQL and L AF (set),
u/U RECORD, RDS and DSP, p RDS_PI, RDS_PS_NAME and RDS_RADIOTEXT, s, AOS, LOS, \\get_powerstat and _.
WFM_ST and WFM_ST_OIRT are taken as WFM with stereo on, AMS as AM. At most MAX_CLIENTS connect at once,
which keeps thread count bounded on a CM4.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
The client cap, the per line guard for "F inf" and the extra command set follow his RigServer in
share/digi-listen.py, adapted to the callback backend and Hamlib's negative return codes here.
"""

import socket
import socketserver
import threading

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 4532
GQRX_PORT = 7356                  # Gqrx's default, for clients that assume it
MAX_CLIENTS = 4

# hamlib return codes.
RPRT_OK = 0
RPRT_EINVAL = -1
RPRT_ENIMPL = -4
RPRT_ENAVAIL = -11

MODES = ("AM", "FM", "WFM", "USB", "LSB", "CW", "CWR", "RTTY", "RTTYR", "PKTUSB", "PKTLSB", "PKTFM")
DEFAULT_PASSBAND_HZ = {"AM": 10000, "FM": 12500, "WFM": 160000, "USB": 2800, "LSB": 2800,
                       "CW": 500, "CWR": 500, "RTTY": 2400, "RTTYR": 2400,
                       "PKTUSB": 2800, "PKTLSB": 2800, "PKTFM": 12500}
READABLE_LEVELS = ("STRENGTH", "RAWSTR", "SQL", "AF", "RF")
SETTABLE_LEVELS = ("SQL", "AF")
FUNCS = ("RECORD", "RDS", "DSP")
PARAMS = ("RDS_PI", "RDS_PS_NAME", "RDS_RADIOTEXT")
# Mode names some clients send that map on to ours: (mode, stereo or None for no change).
MODE_ALIASES = {"WFM_ST": ("WFM", True), "WFM_ST_OIRT": ("WFM", True), "AMS": ("AM", None)}

MIN_FREQ_HZ = 24_000_000
MAX_FREQ_HZ = 1_766_000_000


class RigBackend:
    """What the server calls. Subclass it or pass any object with these methods.

    get_frequency() returns Hz. set_frequency(hz) returns True when the tune was taken.
    get_mode() returns (mode, passband_hz). set_mode(mode, passband_hz) returns True when taken;
    a passband of 0 means the default for that mode. get_level(name) returns a number, or None
    when the level is not available.
    """

    def get_frequency(self):
        raise NotImplementedError

    def set_frequency(self, hz):
        raise NotImplementedError

    def get_mode(self):
        raise NotImplementedError

    def set_mode(self, mode, passband_hz):
        raise NotImplementedError

    def get_level(self, name):
        return None

    # Optional extras. Returning None (or False for a setter) means not available.
    def set_level(self, name, value):
        """SQL and AF arrive in Hamlib's Gqrx units: SQL in dB (Gqrx shows level minus 80), AF in dB."""
        return False

    def get_func(self, name):
        return None

    def set_func(self, name, on):
        return False

    def get_param(self, name):
        return None

    def set_stereo(self, on):
        return False


class MemoryBackend(RigBackend):
    """A plain in-memory rig, for tests and for running the server before the radio is up."""

    def __init__(self, hz=100_000_000, mode="WFM", passband_hz=0, levels=None):
        self.hz = int(hz)
        self.mode = mode
        self.passband_hz = passband_hz or DEFAULT_PASSBAND_HZ.get(mode, 0)
        self.levels = dict(levels or {})
        self.funcs = {}
        self.params = {}
        self.stereo = False

    def get_frequency(self):
        return self.hz

    def set_frequency(self, hz):
        self.hz = int(hz)
        return True

    def get_mode(self):
        return self.mode, self.passband_hz

    def set_mode(self, mode, passband_hz):
        self.mode = mode
        self.passband_hz = passband_hz or DEFAULT_PASSBAND_HZ.get(mode, 0)
        return True

    def get_level(self, name):
        return self.levels.get(name)

    def set_level(self, name, value):
        self.levels[name] = value
        return True

    def get_func(self, name):
        return self.funcs.get(name, False)

    def set_func(self, name, on):
        self.funcs[name] = bool(on)
        return True

    def get_param(self, name):
        return self.params.get(name)

    def set_stereo(self, on):
        self.stereo = bool(on)
        return True


def dump_state(min_hz=MIN_FREQ_HZ, max_hz=MAX_FREQ_HZ):
    """The \\dump_state reply: protocol 0 layout, receive ranges only, no transmit ranges."""
    mode_mask = "0x1ff"
    lines = [
        "0",  # protocol version
        "2",  # rig model (hamlib NET rigctl dummy)
        "2",  # ITU region
        f"{min_hz:.6f} {max_hz:.6f} {mode_mask} -1 -1 0x10000003 0x3",
        "0 0 0 0 0 0 0",  # end of receive ranges
        "0 0 0 0 0 0 0",  # end of transmit ranges (none, receive only)
        f"{mode_mask} 1",
        f"{mode_mask} 0",
        "0 0",  # end of tuning steps
        f"{mode_mask} 12000",
        f"{mode_mask} 2400",
        "0 0",  # end of filters
        "0",  # max RIT
        "0",  # max XIT
        "0",  # max IF shift
        "0",  # announces
        "0 0 0 0 0 0 0 0",  # preamp
        "0 0 0 0 0 0 0 0",  # attenuator
        "0x0",  # has get func
        "0x0",  # has set func
        "0x40000000",  # has get level (STRENGTH)
        "0x0",  # has set level
        "0x0",  # has get parm
        "0x0",  # has set parm
    ]
    return "\n".join(lines) + "\n"


def _rprt(code):
    return f"RPRT {code}\n"


class RigctlSession:
    """Turns rigctl command lines into replies for one client. Pure logic, no sockets."""

    def __init__(self, backend, min_hz=MIN_FREQ_HZ, max_hz=MAX_FREQ_HZ, lock=None):
        self.backend = backend
        self.min_hz = min_hz
        self.max_hz = max_hz
        self.lock = lock or threading.Lock()
        self.closed = False

    def handle_line(self, line):
        """Return the reply text for one command line ('' for a blank line)."""
        parts = line.strip().split()
        if not parts:
            return ""
        cmd, args = parts[0], parts[1:]
        # Extended response prefix '+' and other separators are not offered; strip a lone leading '+'.
        if cmd.startswith("+") and len(cmd) > 1:
            cmd = cmd[1:]
        try:
            with self.lock:
                return self._dispatch(cmd, args)
        except Exception:  # a backend fault must not kill the client connection
            return _rprt(RPRT_EINVAL)

    def _dispatch(self, cmd, args):
        if cmd in ("q", "Q", "\\quit"):
            self.closed = True
            return ""
        if cmd in ("f", "\\get_freq"):
            return f"{int(self.backend.get_frequency())}\n"
        if cmd in ("F", "\\set_freq"):
            return self._set_freq(args)
        if cmd in ("m", "\\get_mode"):
            mode, passband = self.backend.get_mode()
            return f"{mode}\n{int(passband)}\n"
        if cmd in ("M", "\\set_mode"):
            return self._set_mode(args)
        if cmd in ("l", "\\get_level"):
            return self._get_level(args)
        if cmd in ("L", "\\set_level"):
            return self._set_level(args)
        if cmd in ("u", "\\get_func"):
            return self._get_func(args)
        if cmd in ("U", "\\set_func"):
            return self._set_func(args)
        if cmd in ("p", "\\get_param"):
            return self._get_param(args)
        if cmd in ("s", "\\get_split_vfo"):
            return "0\nVFOA\n"
        if cmd in ("\\set_split_vfo", "AOS", "LOS"):
            return _rprt(RPRT_OK)  # Gpredict pass start and end: nothing to do
        if cmd == "\\get_powerstat":
            return "1\n"
        if cmd == "_":
            return "uConsole Ops receiver (receive only)\n"
        if cmd == "\\dump_state":
            return dump_state(self.min_hz, self.max_hz)
        if cmd == "\\chk_vfo":
            return "0\n"
        if cmd in ("v", "\\get_vfo"):
            return "VFOA\n"
        if cmd in ("V", "\\set_vfo"):
            return _rprt(RPRT_OK)
        if cmd in ("t", "\\get_ptt"):
            return "0\n"  # never transmitting
        if cmd in ("T", "\\set_ptt"):
            return _rprt(RPRT_ENAVAIL)
        return _rprt(RPRT_ENIMPL)

    def _set_freq(self, args):
        if len(args) != 1:
            return _rprt(RPRT_EINVAL)
        try:
            hz = int(round(float(args[0])))
        except (ValueError, OverflowError):  # "F nan" raises ValueError, "F inf" OverflowError
            return _rprt(RPRT_EINVAL)
        if not self.min_hz <= hz <= self.max_hz:
            return _rprt(RPRT_EINVAL)
        return _rprt(RPRT_OK if self.backend.set_frequency(hz) else RPRT_EINVAL)

    def _set_mode(self, args):
        if not args:
            return _rprt(RPRT_EINVAL)
        mode = args[0].upper()
        mode, stereo = MODE_ALIASES.get(mode, (mode, None))
        if mode not in MODES:
            return _rprt(RPRT_EINVAL)
        passband = 0
        if len(args) > 1:
            try:
                passband = int(args[1])
            except ValueError:
                return _rprt(RPRT_EINVAL)
            if passband < 0:  # -1 means "no change" in hamlib
                passband = self.backend.get_mode()[1]
        if not self.backend.set_mode(mode, passband):
            return _rprt(RPRT_EINVAL)
        if mode == "WFM":
            self.backend.set_stereo(bool(stereo))  # plain WFM is mono, WFM_ST is stereo
        return _rprt(RPRT_OK)

    def _set_level(self, args):
        if len(args) != 2:
            return _rprt(RPRT_EINVAL)
        name = args[0].upper()
        if name == "?":
            return " ".join(SETTABLE_LEVELS) + "\n"
        if name not in SETTABLE_LEVELS:
            return _rprt(RPRT_EINVAL)
        try:
            value = float(args[1])
        except ValueError:
            return _rprt(RPRT_EINVAL)
        if value != value or value in (float("inf"), float("-inf")):
            return _rprt(RPRT_EINVAL)
        return _rprt(RPRT_OK if self.backend.set_level(name, value) else RPRT_ENAVAIL)

    def _get_func(self, args):
        if len(args) != 1:
            return _rprt(RPRT_EINVAL)
        name = args[0].upper()
        if name == "?":
            return " ".join(FUNCS) + "\n"
        if name not in FUNCS:
            return _rprt(RPRT_EINVAL)
        value = self.backend.get_func(name)
        if value is None:
            return _rprt(RPRT_ENAVAIL)
        return f"{1 if value else 0}\n"

    def _set_func(self, args):
        if len(args) != 2 or args[1] not in ("0", "1"):
            return _rprt(RPRT_EINVAL)
        name = args[0].upper()
        if name not in FUNCS:
            return _rprt(RPRT_EINVAL)
        return _rprt(RPRT_OK if self.backend.set_func(name, args[1] == "1") else RPRT_ENAVAIL)

    def _get_param(self, args):
        if len(args) != 1:
            return _rprt(RPRT_EINVAL)
        name = args[0].upper()
        if name == "?":
            return " ".join(PARAMS) + "\n"
        if name not in PARAMS:
            return _rprt(RPRT_EINVAL)
        value = self.backend.get_param(name)
        if value is None:
            return _rprt(RPRT_ENAVAIL)
        return f"{value}\n"

    def _get_level(self, args):
        if len(args) != 1:
            return _rprt(RPRT_EINVAL)
        name = args[0].upper()
        if name == "?":
            return " ".join(READABLE_LEVELS) + "\n"
        if name not in READABLE_LEVELS:
            return _rprt(RPRT_EINVAL)
        value = self.backend.get_level(name)
        if value is None:
            return _rprt(RPRT_ENAVAIL)
        if name in ("STRENGTH", "RAWSTR"):
            return f"{int(round(value))}\n"
        return f"{float(value):.6f}\n"


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        session = RigctlSession(self.server.backend, self.server.min_hz, self.server.max_hz,
                                self.server.backend_lock)
        while not session.closed:
            raw = self.rfile.readline(1024)
            if not raw:
                break
            reply = session.handle_line(raw.decode("ascii", "replace"))
            if reply:
                self.wfile.write(reply.encode("ascii"))
                self.wfile.flush()


class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True
    max_clients = MAX_CLIENTS

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._clients = 0
        self._clients_lock = threading.Lock()
        self._requests = set()               # the live client sockets, so stop() can close them

    def verify_request(self, request, client_address):
        with self._clients_lock:
            if self._clients >= self.max_clients:
                return False  # the socket is closed by the caller
            self._clients += 1
            return True

    def process_request(self, request, client_address):
        # Register the socket in the accepting thread, before the handler thread is started, so a stop()
        # that races a brand new connection cannot miss a socket that was just accepted and verified.
        with self._clients_lock:
            self._requests.add(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._clients_lock:
                self._clients -= 1
                self._requests.discard(request)

    def close_all_clients(self):
        """Close every connected client socket, so a client loses tuning control when the server stops."""
        with self._clients_lock:
            requests = list(self._requests)
        for request in requests:
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                request.close()
            except OSError:
                pass


class RigctlServer:
    """Owns the listening socket and its thread. start() then stop(); port 0 picks a free port."""

    def __init__(self, backend, host=DEFAULT_HOST, port=DEFAULT_PORT,
                 min_hz=MIN_FREQ_HZ, max_hz=MAX_FREQ_HZ, max_clients=MAX_CLIENTS):
        self.max_clients = max_clients
        self.backend = backend
        self.host = host
        self.port = port
        self.min_hz = min_hz
        self.max_hz = max_hz
        self._server = None
        self._thread = None

    @property
    def address(self):
        return self._server.server_address if self._server else None

    @property
    def running(self):
        return self._server is not None

    def start(self):
        if self._server:
            return self.address
        server = _Server((self.host, self.port), _Handler)
        server.backend = self.backend
        server.max_clients = self.max_clients
        server.backend_lock = threading.Lock()
        server.min_hz = self.min_hz
        server.max_hz = self.max_hz
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, name="rigctld", daemon=True)
        self._thread.start()
        return self.address

    def stop(self):
        if not self._server:
            return
        self._server.shutdown()
        self._server.close_all_clients()        # drop existing clients so they lose tuning control
        self._server.server_close()
        self._thread.join(timeout=2)
        self._server = None
        self._thread = None
