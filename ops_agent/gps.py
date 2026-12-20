from datetime import datetime, timezone
import json
import math
import socket
import time

from .power import debug, log
from . import handoff

GPSD_HOST = "127.0.0.1"
GPSD_PORT = 2947
CONNECT_TIMEOUT = 1.0           # a bounded connect, so a dead gpsd cannot wedge the caller (often the Qt thread)
CONNECT_DEADLINE = 10.0         # connected this long with nothing from gpsd means the device is probably not bound
STALL_AFTER = 5.0               # data that stopped flowing this long ago has stalled
FIX_TTL = 5.0                   # a position older than this is "last known", not something to act on
CLOCK_RESET_S = 60.0           # match the late-report window in ops_gui.position.reading_step
RECONNECT_BASE_SECONDS = 2.0    # the wait before the first reconnect attempt
RECONNECT_CAP_SECONDS = 30.0    # the longest we ever wait between attempts

# Bounds on what comes off gpsd (issue #257). gpsd normally sends one JSON object per line; a buffer that grows
# past the limit without a newline is a runaway (a stuck or hostile peer), and a single line longer than the limit
# is malformed. Either is dropped rather than kept growing in memory.
MAX_BUFFER_BYTES = 65536
MAX_LINE_BYTES = 16384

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
    delay = min(cap, base)
    if delay <= 0:
        return delay
    for _ in range(attempt - 1):
        if delay >= cap:
            break
        delay = min(cap, delay * 2)
    return delay


def fix_is_valid(tpv):
    """A TPV is a real position when it is a 2D or 3D fix with a latitude and longitude."""
    if not isinstance(tpv, dict):
        return False
    return (tpv.get("mode") in (2, 3) and _in_range(tpv.get("lat"), -90, 90)
            and _in_range(tpv.get("lon"), -180, 180))


def altitude_is_real(tpv):
    """Altitude counts only with a 3D fix; a 2D fix carries no usable height."""
    return isinstance(tpv, dict) and tpv.get("mode") == 3 and _in_range(tpv.get("alt"), -1000, 100000)


def _in_range(value, lo, hi):
    """True when value is a finite number within [lo, hi]."""
    if isinstance(value, bool):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(number) and lo <= number <= hi


def _measurement(value, lo=-math.inf, hi=math.inf):
    """Return only numbers that can safely reach the panel's arithmetic and formatting."""
    if not _in_range(value, lo, hi):
        return None
    return float(value) if isinstance(value, str) else value


def tpv_is_sane(msg):
    """A light schema check on a TPV before it is trusted (issue #257). A field that is absent is fine: a no-fix
    TPV legitimately carries no latitude or longitude. A field that is present but not a finite number in range
    means the reading is malformed, and the reading is dropped rather than letting a nonsense position through.
    Latitude -90..90, longitude -180..180, altitude -1000..100000 m."""
    if not isinstance(msg, dict):
        return False
    if msg.get("mode") is not None and (type(msg["mode"]) is not int or msg["mode"] not in range(4)):
        return False
    for key, lo, hi in (("lat", -90.0, 90.0), ("lon", -180.0, 180.0), ("alt", -1000.0, 100000.0)):
        if msg.get(key) is not None and not _in_range(msg.get(key), lo, hi):
            return False
    return True


def _fix_stamp(value):
    """Normalise receiver time without relying on the computer's time zone."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate gpsd field")
    return fields


def _elapsed(now: float, start: float, tick: float) -> float:
    """Never let a clock correction prolong a timeout or make a fix younger."""
    return max(0.0, now - start, time.monotonic() - tick)


class GPS:
    def __init__(self):
        self.sock = None
        self.buffer = b""
        self._discard_line = False
        self.connected = False
        self.last_message_time = None
        self.message_count = 0
        self._clear_sky()
        self.last_tpv = None            # the latest TPV, including reports that the receiver has lost its fix
        self.last_valid_tpv = None      # retained even when the receiver reports that its fix was lost
        self._connection_has_fix = False
        self._receiver_stamp = None
        self._reset_candidate = None
        self._fix_tick = None
        self.last_fix_time = None       # when the last valid (2D/3D) fix arrived, tracked apart from gpsd traffic
        self.connection_time = time.time()
        self._stream_tick = time.monotonic()
        self._retry_tick = 0.0
        self.reconnect_attempt = 0
        self.next_connect_time = 0.0
        self.disconnect_reason = None
        self.readings_rejected = 0       # lines or readings dropped as oversized, unparseable or out of range
        handoff.register_radio("GPS", self)
        self._connect()

    # ---- connection lifecycle
    def _connect(self):
        """Open the gpsd socket. Idempotent: any existing socket is closed first. A bounded connect timeout
        keeps a dead gpsd from wedging the caller. A failed attempt schedules a backed-off retry."""
        with handoff.radio_operation("GPS") as allowed:
            if not allowed:
                self._close_socket()
                self.disconnect_reason = "GPS is reserved for the other app or console"
                return
            self._close_socket()
            self.buffer = b""
            self._discard_line = False
            self.message_count = 0
            self.last_message_time = None
            self._connection_has_fix = False
            self.connection_time = time.time()
            self._stream_tick = time.monotonic()
            try:
                self.sock = socket.create_connection((GPSD_HOST, GPSD_PORT), timeout=CONNECT_TIMEOUT)
                self.sock.sendall(b'?WATCH={"enable":true,"json":true}\n')
                self.sock.setblocking(False)
                self.connected = True
                self.next_connect_time = self._retry_tick = 0.0
                self.disconnect_reason = None
                debug("gpsd socket connected")
                log(f"gpsd socket connected on {GPSD_HOST}:{GPSD_PORT}")
            except Exception as e:
                self._close_socket()
                self._schedule_retry()
                debug(f"gpsd connect failed: {e}")
                log(f"gpsd connection failed: {e}")

    def _clear_sky(self):
        self.last_sky_time = None
        self._sky_tick = None
        self.sky_sats = 0
        self.sky_data = []
        self.sky_quality = {}

    def _close_socket(self):
        """Close the socket if there is one. Safe to call when there is none, and twice."""
        sock, self.sock = self.sock, None
        self.connected = False
        self._reset_candidate = None
        self._clear_sky()
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def close(self):
        """Close the connection. Safe to call more than once."""
        self._close_socket()

    def _on_disconnect(self, reason=None):
        """The socket dropped or returned nothing: let go of it and schedule a backed-off reconnect. The last
        known position is kept so the panel can still show it, marked as such."""
        self._close_socket()
        self.disconnect_reason = reason
        self._schedule_retry()

    def _schedule_retry(self) -> None:
        self.reconnect_attempt += 1
        delay = reconnect_delay(self.reconnect_attempt)
        self.next_connect_time = time.time() + delay
        self._retry_tick = time.monotonic() + delay

    def _retry_remaining(self, now: float) -> float:
        return max(0.0, min(self.next_connect_time - now, self._retry_tick - time.monotonic()))

    def _stream_age(self, now: float) -> float:
        start = self.last_message_time if self.last_message_time is not None else self.connection_time
        return _elapsed(now, start, self._stream_tick)

    def _expire_idle(self):
        """Recycle a silent stream after giving queued messages a chance to arrive.

        Partial or malformed input does not extend the deadline. Ordinary no-fix messages do.
        """
        if self.sock is None:
            return
        now = time.time()
        # A healthy position stream does not prove that the satellite list is current.
        if self.last_sky_time is not None and (
                now < self.last_sky_time or _elapsed(now, self.last_sky_time, self._sky_tick) > STALL_AFTER):
            self._clear_sky()
        if self.last_message_time is None:
            if self._stream_age(now) > CONNECT_DEADLINE:
                self._on_disconnect("gpsd connected but no data (device not bound?)")
        elif self._stream_age(now) > STALL_AFTER:
            self._on_disconnect("gpsd data stalled")

    def _ensure_connected(self, now):
        """Reconnect if we have no socket and the backoff has elapsed. A first connection that failed, or a
        connection that later dropped, both come back this way."""
        if self.sock is not None:
            return
        if self._retry_remaining(now):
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
        if self._stream_age(now) > STALL_AFTER:
            return STATE_STALE
        if self.has_live_fix(now):
            return STATE_LIVE
        return STATE_NO_FIX

    def fix_age(self, now=None):
        """Seconds since the last valid fix, or None if there has never been one."""
        if self.last_fix_time is None:
            return None
        now = time.time() if now is None else now
        return _elapsed(now, self.last_fix_time, self._fix_tick)

    def has_live_fix(self, now=None):
        """True only with a current, valid 2D/3D fix: the condition for acting on the position (copy, save,
        check in). An old fix left on screen does not count."""
        if (not self.connected or self.sock is None or not self._connection_has_fix
                or not fix_is_valid(self.last_tpv) or self.last_fix_time is None):
            return False
        now = time.time() if now is None else now
        # GPS itself can step the system clock. A wall-clock adjustment
        # must not extend the lifetime of a previously acquired position.
        return (0 <= now - self.last_fix_time <= FIX_TTL
                and self._fix_tick is not None and 0 <= time.monotonic() - self._fix_tick <= FIX_TTL)

    def current_fix(self, now=None):
        """A fresh position for an action, or None. A 2D fix never supplies an altitude."""
        if not self.has_live_fix(now):
            return None
        position = dict(self.last_tpv)
        position["lat"] = float(position["lat"])
        position["lon"] = float(position["lon"])
        if position.get("mode") != 3:
            for key in ("alt", "altMSL", "altHAE", "climb"):
                if key in position:
                    position[key] = None
        else:
            position["alt"] = position.get("altMSL", position.get("alt"))
        return position

    def get_status(self):
        """Return a diagnostic status string matching the current state."""
        now = time.time()
        st = self.state(now)
        if st == STATE_NO_GPSD:
            reason = self.disconnect_reason or "gpsd unavailable"
            remaining = self._retry_remaining(now)
            if remaining:
                return f"{reason}, retrying in {math.ceil(remaining)}s"
            return self.disconnect_reason or "gpsd socket unavailable"
        if st == STATE_NO_DATA:
            elapsed = self._stream_age(now)
            if elapsed > CONNECT_DEADLINE:
                return f"gpsd connected but no data for {int(elapsed)}s (device not bound?)"
            return "gpsd connected, waiting for data..."
        if st == STATE_STALE:
            since = int(self._stream_age(now))
            return f"gpsd data stalled ({since}s ago, {self.message_count} msgs total)"
        sky = f"{self.sky_sats} sats" if self.sky_quality else "no current sky report"
        if st == STATE_NO_FIX:
            return f"gpsd receiving data, no fix ({self.message_count} msgs, {sky})"
        age = self.fix_age(now)
        return f"gpsd live fix ({self.message_count} msgs, {sky}, fix {int(age)}s old)"

    # ---- reading
    def read(self):
        now = time.time()
        self._ensure_connected(now)
        if not self.sock:
            return None

        try:
            data = self.sock.recv(4096)
        except BlockingIOError:
            self._expire_idle()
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

        # A read can split a UTF-8 character. Decode only complete lines, never
        # deleting damaged bytes which could silently change a coordinate.
        if self._discard_line:
            _, newline, data = data.partition(b"\n")
            if not newline:
                self._expire_idle()
                return None
            self._discard_line = False
        *complete, self.buffer = (self.buffer + data).split(b"\n")
        if len(self.buffer) > MAX_BUFFER_BYTES:
            self.buffer = b""
            self._discard_line = True
            self.readings_rejected += 1

        tpv_result = None
        for line in complete:
            if len(line) > MAX_LINE_BYTES:
                self.readings_rejected += 1
                continue
            try:
                msg = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_fields)
            except (ValueError, RecursionError):
                self.readings_rejected += 1
                continue
            if not isinstance(msg, dict):                # gpsd sends objects; anything else is not a reading
                self.readings_rejected += 1
                continue

            msg_class = msg.get("class")

            if not isinstance(msg_class, str) or not msg_class:
                self.readings_rejected += 1
                continue
            if msg_class == "TPV" and not tpv_is_sane(msg):
                # A rejected report (including loss of fix with NaN coordinates)
                # cannot leave a previous position actionable, even in the same read.
                self._connection_has_fix = False
                self._reset_candidate = None
                tpv_result = None
                self.readings_rejected += 1
                debug("gpsd: dropped a TPV with an out-of-range value")
                continue

            if msg_class == "SKY":
                entries = msg.get("satellites")
                sats = [s for s in entries if isinstance(s, dict)] if isinstance(entries, list) else []
                if not sats and entries != []:
                    self._clear_sky()
                    self.readings_rejected += 1
                    continue

            # Only a usable classified message proves that this connection is working.
            self.message_count += 1
            self.last_message_time = time.time()
            self._stream_tick = time.monotonic()
            self.reconnect_attempt = 0

            # Track satellite visibility from SKY messages
            if msg_class == "SKY":
                self.last_sky_time = self.last_message_time
                self._sky_tick = self._stream_tick
                self.sky_data = []
                for sat in sats:
                    self.sky_data.append(
                        {
                            "prn": sat.get("PRN") or sat.get("gnssid") or sat.get("svid"),
                            "az": _measurement(sat.get("az"), 0, 360),
                            "el": _measurement(sat.get("el"), -90, 90),
                            "ss": _measurement(sat.get("ss"), 0, 255),
                            "used": sat.get("used") is True,
                        }
                    )
                self.sky_sats = sum(s["used"] for s in self.sky_data)
                self.sky_quality = {
                    "visible": len(sats),
                    "used": self.sky_sats,
                    "hdop": _measurement(msg.get("hdop"), 0),
                    "vdop": _measurement(msg.get("vdop"), 0),
                    "pdop": _measurement(msg.get("pdop"), 0),
                    "gdop": _measurement(msg.get("gdop"), 0),
                    "tdop": _measurement(msg.get("tdop"), 0),
                }
                debug(f"GPS SKY: {len(sats)} visible, {self.sky_sats} used")

            # Return TPV data for display
            if msg_class == "TPV":
                debug("GPS TPV update")
                stamp = _fix_stamp(msg.get("time"))
                # Keep the last accepted time across reconnects. A delayed fix
                # must not move the compass, enter the track or renew either clock.
                candidate, self._reset_candidate = self._reset_candidate, None
                if (stamp is not None and self._receiver_stamp is not None
                        and stamp < self._receiver_stamp and fix_is_valid(msg)):
                    if (self._receiver_stamp - stamp).total_seconds() <= CLOCK_RESET_S:
                        continue
                    # A receiver can correct its clock by days. Withdraw the live
                    # fix until two readings advance together on this connection.
                    tick = time.monotonic()
                    if (candidate is None or not 0 <= tick - candidate[1] <= FIX_TTL
                            or not 0 < (stamp - candidate[0]).total_seconds() <= FIX_TTL):
                        self._reset_candidate = stamp, tick
                        self._connection_has_fix = False
                        tpv_result = None
                        continue
                repeated = stamp is not None and stamp == self._receiver_stamp
                if repeated and fix_is_valid(msg) and (not self.has_live_fix() or
                                                       msg.get("mode") <= self.last_tpv["mode"]):
                    # gpsd can repeat a cached TPV, even after reconnecting.
                    # It proves traffic, but cannot refresh a fix or undo a loss.
                    continue
                tpv_result = {
                    "lat": _measurement(msg.get("lat")),
                    "lon": _measurement(msg.get("lon")),
                    "alt": _measurement(msg.get("alt")),
                    "mode": msg.get("mode"),
                    "time": msg.get("time") if isinstance(msg.get("time"), str) else None,
                    "speed": _measurement(msg.get("speed"), 0),
                    "track": _measurement(msg.get("track"), 0, 360),
                    "climb": _measurement(msg.get("climb")),
                    "epx": _measurement(msg.get("epx"), 0),
                    "epy": _measurement(msg.get("epy"), 0),
                    "epv": _measurement(msg.get("epv"), 0),
                    "eps": _measurement(msg.get("eps"), 0),
                    "epc": _measurement(msg.get("epc"), 0),
                }
                # Preserve the diagnostic reading. Only action copies normalise height.
                for key in ("altMSL", "altHAE"):
                    if key in msg:
                        tpv_result[key] = _measurement(msg[key], -1000, 100000)
                self.last_tpv = tpv_result
                # a position fix is tracked apart from general traffic, so a live fix can be told from a stale one
                if fix_is_valid(tpv_result):
                    self.last_valid_tpv = dict(tpv_result)
                    self._connection_has_fix = True
                    if repeated:
                        # A 3D upgrade in the same fix cycle can add height
                        # without restarting either clock.
                        continue
                    if stamp is not None:
                        self._receiver_stamp = stamp
                    self._fix_tick = time.monotonic()
                    self.last_fix_time = time.time()

        self._expire_idle()
        return tpv_result
