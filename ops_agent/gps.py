import json
import socket
import time

from .power import debug, log

GPSD_HOST = "127.0.0.1"
GPSD_PORT = 2947
CONNECT_TIMEOUT = 1.0           # a bounded connect, so a dead gpsd cannot wedge the caller (often the Qt thread)
CONNECT_DEADLINE = 10.0         # connected this long with nothing from gpsd means the device is probably not bound
STALL_AFTER = 5.0               # data that stopped flowing this long ago has stalled
FIX_TTL = 5.0                   # a position older than this is "last known", not something to act on
RECONNECT_BASE_SECONDS = 2.0    # the wait before the first reconnect attempt
RECONNECT_CAP_SECONDS = 30.0    # the longest we ever wait between attempts

# The states the panel can tell apart (see get_status for the human text).
STATE_NO_GPSD = "no_gpsd"       # the gpsd socket is not there
STATE_NO_DATA = "no_data"       # connected, but gpsd has sent nothing yet
STATE_NO_FIX = "no_fix"         # data is flowing but there is no position fix
STATE_STALE = "stale"           # data was flowing and has stopped
STATE_LIVE = "live"             # data is flowing and there is a current, valid fix


def reconnect_delay(attempt, base=RECONNECT_BASE_SECONDS, cap=RECONNECT_CAP_SECONDS):
    """Seconds to wait before reconnect attempt `attempt` (1 is the first after a drop).

    The wait doubles each failed attempt and is capped, so a gpsd that will not answer is retried steadily
    rather than in a tight spin. Attempt 0 (a first connection) waits nothing.
    """
    if attempt <= 0:
        return 0.0
    return min(cap, base * (2 ** (attempt - 1)))


def fix_is_valid(tpv):
    """A TPV is a real position when it is a 2D or 3D fix with a latitude and longitude."""
    if not isinstance(tpv, dict):
        return False
    return (tpv.get("mode") or 0) >= 2 and tpv.get("lat") is not None and tpv.get("lon") is not None


def altitude_is_real(tpv):
    """Altitude counts only with a 3D fix; a 2D fix carries no usable height."""
    return isinstance(tpv, dict) and (tpv.get("mode") or 0) >= 3 and tpv.get("alt") is not None


class GPS:
    def __init__(self):
        self.sock = None
        self.buffer = ""
        self.connected = False
        self.last_message_time = None
        self.message_count = 0
        self.sky_sats = 0
        self.sky_data = []
        self.sky_quality = {}
        self.last_tpv = None            # the last position seen; kept across a drop as "last known"
        self.last_fix_time = None       # when the last valid (2D/3D) fix arrived, tracked apart from gpsd traffic
        self.connection_time = time.time()
        self.reconnect_attempt = 0
        self.next_connect_time = 0.0
        self._connect()

    # ---- connection lifecycle
    def _connect(self):
        """Open the gpsd socket. Idempotent: any existing socket is closed first. A bounded connect timeout
        keeps a dead gpsd from wedging the caller. A failed attempt schedules a backed-off retry."""
        self._close_socket()
        self.buffer = ""
        self.message_count = 0
        self.last_message_time = None
        self.connection_time = time.time()
        try:
            sock = socket.create_connection((GPSD_HOST, GPSD_PORT), timeout=CONNECT_TIMEOUT)
            sock.sendall(b'?WATCH={"enable":true,"json":true}\n')
            sock.setblocking(False)
            self.sock = sock
            self.connected = True
            self.reconnect_attempt = 0
            self.next_connect_time = 0.0
            debug("gpsd socket connected")
            log(f"gpsd socket connected on {GPSD_HOST}:{GPSD_PORT}")
        except Exception as e:
            self._close_socket()
            self.reconnect_attempt += 1
            self.next_connect_time = time.time() + reconnect_delay(self.reconnect_attempt)
            debug(f"gpsd connect failed: {e}")
            log(f"gpsd connection failed: {e}")

    def _close_socket(self):
        """Close the socket if there is one. Safe to call when there is none, and twice."""
        sock, self.sock = self.sock, None
        self.connected = False
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def close(self):
        """Close the connection. Safe to call more than once."""
        self._close_socket()

    def _on_disconnect(self):
        """The socket dropped or returned nothing: let go of it and schedule a backed-off reconnect. The last
        known position is kept so the panel can still show it, marked as such."""
        self._close_socket()
        self.reconnect_attempt += 1
        self.next_connect_time = time.time() + reconnect_delay(self.reconnect_attempt)

    def _ensure_connected(self, now):
        """Reconnect if we have no socket and the backoff has elapsed. A first connection that failed, or a
        connection that later dropped, both come back this way."""
        if self.sock is not None:
            return
        if now < self.next_connect_time:
            return
        self._connect()

    # ---- state the panel can tell apart
    def state(self, now=None):
        """Which situation we are in, as one of the STATE_* constants."""
        now = time.time() if now is None else now
        if not self.connected or self.sock is None:
            return STATE_NO_GPSD
        if self.message_count == 0 or self.last_message_time is None:
            return STATE_NO_DATA
        if now - self.last_message_time > STALL_AFTER:
            return STATE_STALE
        if self.has_live_fix(now):
            return STATE_LIVE
        return STATE_NO_FIX

    def fix_age(self, now=None):
        """Seconds since the last valid fix, or None if there has never been one."""
        if self.last_fix_time is None:
            return None
        now = time.time() if now is None else now
        return max(0.0, now - self.last_fix_time)

    def has_live_fix(self, now=None):
        """True only with a current, valid 2D/3D fix: the condition for acting on the position (copy, save,
        check in). An old fix left on screen does not count."""
        if not fix_is_valid(self.last_tpv) or self.last_fix_time is None:
            return False
        now = time.time() if now is None else now
        return (now - self.last_fix_time) <= FIX_TTL

    def get_status(self):
        """Return a diagnostic status string matching the current state."""
        now = time.time()
        st = self.state(now)
        if st == STATE_NO_GPSD:
            if self.next_connect_time > now:
                return f"gpsd unavailable, retrying in {int(self.next_connect_time - now) + 1}s"
            return "gpsd socket unavailable"
        if st == STATE_NO_DATA:
            elapsed = now - self.connection_time
            if elapsed > CONNECT_DEADLINE:
                return f"gpsd connected but no data for {int(elapsed)}s (device not bound?)"
            return "gpsd connected, waiting for data..."
        if st == STATE_STALE:
            since = int(now - self.last_message_time)
            return f"gpsd data stalled ({since}s ago, {self.message_count} msgs total)"
        if st == STATE_NO_FIX:
            return f"gpsd receiving data, no fix yet ({self.message_count} msgs, {self.sky_sats} sats)"
        age = self.fix_age(now)
        return f"gpsd live fix ({self.message_count} msgs, {self.sky_sats} sats, fix {int(age)}s old)"

    # ---- reading
    def read(self):
        now = time.time()
        self._ensure_connected(now)
        if not self.sock:
            return None

        try:
            data = self.sock.recv(4096).decode(errors="ignore")
        except BlockingIOError:
            return None
        except Exception as e:
            debug(f"gpsd read error: {e}")
            self._on_disconnect()
            return None

        if not data:
            # an empty read means gpsd closed the socket; drop it and let the next read reconnect
            debug("gpsd returned no data; connection closed")
            self._on_disconnect()
            return None

        self.buffer += data
        if "\n" not in self.buffer:
            return None

        complete, self.buffer = self.buffer.rsplit("\n", 1)

        tpv_result = None

        for line in complete.splitlines():
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue

            msg_class = msg.get("class")

            # Count any JSON message as activity
            if msg_class:
                self.message_count += 1
                self.last_message_time = time.time()

            # Track satellite visibility from SKY messages
            if msg_class == "SKY":
                sats = msg.get("satellites", [])
                self.sky_data = []
                for sat in sats:
                    self.sky_data.append(
                        {
                            "prn": sat.get("PRN") or sat.get("gnssid") or sat.get("svid"),
                            "az": sat.get("az"),
                            "el": sat.get("el"),
                            "ss": sat.get("ss"),
                            "used": bool(sat.get("used", False)),
                        }
                    )
                self.sky_sats = len([s for s in sats if s.get("used", False)])
                self.sky_quality = {
                    "visible": len(sats),
                    "used": self.sky_sats,
                    "hdop": msg.get("hdop"),
                    "vdop": msg.get("vdop"),
                    "pdop": msg.get("pdop"),
                    "gdop": msg.get("gdop"),
                    "tdop": msg.get("tdop"),
                }
                debug(f"GPS SKY: {len(sats)} visible, {self.sky_sats} used")

            # Return TPV data for display
            if msg_class == "TPV":
                debug("GPS TPV update")
                tpv_result = {
                    "lat": msg.get("lat"),
                    "lon": msg.get("lon"),
                    "alt": msg.get("alt"),
                    "mode": msg.get("mode"),
                    "time": msg.get("time"),
                    "speed": msg.get("speed"),
                    "track": msg.get("track"),
                    "climb": msg.get("climb"),
                    "epx": msg.get("epx"),
                    "epy": msg.get("epy"),
                    "epv": msg.get("epv"),
                    "eps": msg.get("eps"),
                    "epc": msg.get("epc"),
                }
                self.last_tpv = tpv_result
                # a position fix is tracked apart from general traffic, so a live fix can be told from a stale one
                if fix_is_valid(tpv_result):
                    self.last_fix_time = time.time()

        return tpv_result
