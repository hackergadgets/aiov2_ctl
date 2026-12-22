"""
The rtl_433 sensor screen backend: weather stations, tyre pressure sensors, doorbells and energy meters
heard on 433 MHz (or 868 / 315 MHz), grouped into devices with their last values and a short history.

It runs `rtl_433 -F json` and reads one JSON object per line. Readings are grouped by model plus id plus
channel, so two identical thermometers on different channels stay apart. Each device keeps the last value
of every field and a capped history of readings. Devices can be given a name and pinned; those choices are
saved to ~/.config/ops-agent/sensors433.json, written atomically. Devices that go silent age out unless
pinned.

The dongle has a single owner. This shares it the same way the SDR tab does: it will not start while
another known SDR program (readsb, rtl_fm, the SDR engine's own rtl_sdr and so on) is running, it reads
rtl_433's stderr through the SDR engine's error rules, and it holds the same per device lock the CLI uses
so two copies of this screen cannot fight over the dongle. Receive only: rtl_433 only listens and nothing
here transmits.

Band presets and the Wireless M-Bus sample rates follow Spectral.
Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
The sample-rate values themselves come from rtl_433's own help text (facts, not code).

Everything above Rtl433Runner is pure (parsing, grouping, ageing, the store), so it can be tested without
a screen or a dongle.
"""
import collections
import fcntl
import stat
import json
import os
import subprocess
import threading
import time

from . import dongles
from .persistence import atomic_write_text, ensure_directory
from .preferences import PREFERENCES_DIR

STORE_PATH = os.path.join(PREFERENCES_DIR, "sensors433.json")

HISTORY_LEN = 120                 # readings kept per device
MAX_DEVICES = 400                 # unpinned devices beyond this are dropped, oldest first
AGE_OUT_S = 30 * 60               # an unpinned device heard nothing for this long is forgotten
STALE_S = 5 * 60                  # shown as quiet after this long
MAX_LINE = 16384                  # longer lines are not rtl_433 JSON; skip them

# Fields that describe the packet rather than the reading, so they are not shown as values.
META_FIELDS = frozenset(("time", "model", "id", "channel", "mic", "mod", "freq", "freq1", "freq2",
                         "rssi", "snr", "noise", "protocol", "subtype"))

# Programs that also want the dongle; matches the SDR engine's list.
SDR_CONFLICTS = ("readsb", "dump1090-fa", "dump1090", "rtl_tcp", "rtl_fm", "rtl_sdr", "sdrpp",
                 "cubic_sdr", "gqrx")

# Band presets for the screen, UK and Europe first: (MHz, label).
BAND_PRESETS = (
    (433.92, "433.92 MHz (UK and Europe ISM: weather, doorbells, tyres)"),
    (868.0, "868 MHz (UK and Europe SRD: weather, alarms)"),
    (868.95, "868.95 MHz (Wireless M-Bus Mode C and T meters)"),
    (868.3, "868.3 MHz (Wireless M-Bus Mode S meters)"),
    (315.0, "315 MHz (US and Japan)"),
    (915.0, "915 MHz (US and Australia ISM)"),
)
DEFAULT_FREQ_MHZ = 433.92

LOCK_NAME = "rtlsdr"              # the per device lock name shared with aiov2_ctl's lock directory

# Friendly labels and units for the fields rtl_433 commonly sends.
FIELD_LABELS = {
    "temperature_C": ("Temperature", "°C"),
    "temperature_F": ("Temperature", "°F"),
    "humidity": ("Humidity", "%"),
    "pressure_hPa": ("Pressure", "hPa"),
    "pressure_kPa": ("Pressure", "kPa"),
    "pressure_PSI": ("Pressure", "PSI"),
    "wind_avg_km_h": ("Wind", "km/h"),
    "wind_max_km_h": ("Gust", "km/h"),
    "wind_avg_m_s": ("Wind", "m/s"),
    "wind_max_m_s": ("Gust", "m/s"),
    "wind_dir_deg": ("Wind direction", "°"),
    "rain_mm": ("Rain", "mm"),
    "battery_ok": ("Battery", ""),
    "power_W": ("Power", "W"),
    "energy_kWh": ("Energy", "kWh"),
    "light_lux": ("Light", "lux"),
    "uv": ("UV", ""),
}


def device_key(reading):
    """Group key 'model|id|channel' for a reading. Missing parts are left empty, so a sensor with no id
    still groups by model."""
    parts = []
    for field in ("model", "id", "channel"):
        value = reading.get(field)
        parts.append("" if value is None else str(value))
    return "|".join(parts)


def parse_line(line):
    """One rtl_433 JSON line -> dict, or None for anything that is not a decoded reading (banners,
    blank lines, broken JSON, objects with no model)."""
    if not line:
        return None
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    line = line.strip()
    if not line.startswith("{") or len(line) > MAX_LINE:
        return None
    try:
        data = json.loads(line)
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get("model"):
        return None
    return data


def reading_values(reading):
    """The reading fields worth showing: everything that is not packet metadata, and no nested dicts or
    lists, so odd decoders do not render Python reprs."""
    return {k: v for k, v in reading.items()
            if k not in META_FIELDS and not isinstance(v, (dict, list))}


def format_value(field, value):
    """'Temperature 21.4 °C' style text for one field."""
    label, unit = FIELD_LABELS.get(field, (field.replace("_", " ").capitalize(), ""))
    if field == "battery_ok":
        return f"{label} {'OK' if value else 'low'}"
    if isinstance(value, float):
        value = f"{value:.1f}"
    return f"{label} {value}{(' ' + unit) if unit else ''}"


def age_text(seconds):
    if seconds < 60:
        return f"{int(seconds)}s ago"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    return f"{int(seconds // 3600)}h ago"


class Device:
    """One sensor: its last values and a capped history of (time, values)."""

    def __init__(self, key, model, dev_id, channel, history_len=HISTORY_LEN):
        self.key = key
        self.model = model
        self.id = dev_id
        self.channel = channel
        self.first_seen = None
        self.last_seen = None
        self.count = 0
        self.last = {}
        self.rssi = None
        self.history = collections.deque(maxlen=history_len)

    def add(self, reading, now):
        values = reading_values(reading)
        if self.first_seen is None:
            self.first_seen = now
        self.last_seen = now
        self.count += 1
        self.last.update(values)
        if isinstance(reading.get("rssi"), (int, float)):
            self.rssi = float(reading["rssi"])
        self.history.append((now, values))

    def series(self, field):
        """[(time, number)] for one numeric field, for a small chart."""
        return [(t, float(v[field])) for t, v in self.history
                if isinstance(v.get(field), (int, float)) and not isinstance(v.get(field), bool)]


class SensorStore:
    """Names and pins, saved as JSON: {"names": {key: name}, "pinned": [key, ...]}."""

    def __init__(self, path=STORE_PATH):
        self.path = path
        self.names = {}
        self.pinned = set()
        # Retain the last observed value for each field until its edit is confirmed.
        self._changed_names = {}
        self._changed_pins = {}
        self.save_conflict = False
        self.load()

    def _read(self):
        def regular(path, flags):
            return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

        try:
            with open(self.path, encoding="utf-8", opener=regular) as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise ValueError("Not a sensor settings file")
                data = json.load(handle)
        except FileNotFoundError:
            return {}, set()
        if not isinstance(data, dict):
            raise ValueError("Invalid sensor settings")
        names, pins = data.get("names", {}), data.get("pinned", [])
        if (not isinstance(names, dict) or not all(isinstance(v, str) for v in names.values())
                or not isinstance(pins, list) or not all(isinstance(k, str) for k in pins)):
            raise ValueError("Invalid sensor names or pins")
        return {k: v[:60] for k, v in names.items() if v.strip()}, set(pins)

    def load(self):
        try:
            self.names, self.pinned = self._read()
        except (OSError, ValueError, RecursionError):
            return
        self._changed_names.clear()
        self._changed_pins.clear()
        self.save_conflict = False

    def save(self):
        """Merge only edited fields. Leave damaged stores untouched and retain edits for retry."""
        try:
            folder = os.path.dirname(self.path) or "."
            ensure_directory(folder)
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                # Another window can replace the file. Lock the stable parent
                # without waiting on the UI thread.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                names, pins = self._read()
                conflict = False
                for key, original in self._changed_names.items():
                    if names.get(key) not in (original, self.names.get(key)):
                        conflict = True
                    elif key in self.names:
                        names[key] = self.names[key]
                    else:
                        names.pop(key, None)
                for key, original in self._changed_pins.items():
                    wanted = key in self.pinned
                    if (key in pins) != original:
                        conflict |= (key in pins) != wanted
                    elif wanted:
                        pins.add(key)
                    else:
                        pins.discard(key)
                text = json.dumps({"names": names, "pinned": sorted(pins)}, indent=1)
                atomic_write_text(self.path, text, mode=0o600)
                self.names, self.pinned = names, pins
                self.save_conflict = conflict
                self._changed_names.clear()
                self._changed_pins.clear()
            finally:
                os.close(fd)
            return True
        except (OSError, ValueError, RecursionError):
            return False

    def set_name(self, key, name):
        self._changed_names.setdefault(key, self.names.get(key))
        name = (name or "").strip()[:60]
        if name:
            self.names[key] = name
        else:
            self.names.pop(key, None)
        return self.save()

    def set_pinned(self, key, pinned):
        self._changed_pins.setdefault(key, key in self.pinned)
        if pinned:
            self.pinned.add(key)
        else:
            self.pinned.discard(key)
        return self.save()


class SensorTracker:
    """Every device heard, grouped by model plus id plus channel."""

    def __init__(self, store=None, history_len=HISTORY_LEN, age_out_s=AGE_OUT_S, max_devices=MAX_DEVICES,
                 clock=time.time):
        self.store = store if store is not None else SensorStore()
        self.history_len = history_len
        self.age_out_s = age_out_s
        self.max_devices = max_devices
        self.clock = clock
        self.devices = {}
        self.lock = threading.Lock()

    def add_line(self, line, now=None):
        reading = parse_line(line)
        if reading is None:
            return None
        return self.add_reading(reading, now)

    def add_reading(self, reading, now=None):
        now = self.clock() if now is None else now
        key = device_key(reading)
        with self.lock:
            device = self.devices.get(key)
            if device is None:
                device = Device(key, str(reading.get("model")), reading.get("id"), reading.get("channel"),
                                self.history_len)
                self.devices[key] = device
            device.add(reading, now)
            self._trim()
        return device

    def _trim(self):
        spare = [d for d in self.devices.values() if d.key not in self.store.pinned]
        extra = len(self.devices) - self.max_devices
        if extra > 0:
            for device in sorted(spare, key=lambda d: d.last_seen)[:extra]:
                del self.devices[device.key]

    def age_out(self, now=None):
        """Forget unpinned devices silent for longer than age_out_s. Returns the keys removed."""
        now = self.clock() if now is None else now
        with self.lock:
            gone = [k for k, d in self.devices.items()
                    if k not in self.store.pinned and now - d.last_seen > self.age_out_s]
            for key in gone:
                del self.devices[key]
        return gone

    def name(self, key):
        device = self.devices.get(key)
        default = device.model if device else key.split("|", 1)[0]
        if device and device.id is not None:
            default += f" {device.id}"
        if device and device.channel is not None:
            default += f" ch{device.channel}"
        return self.store.names.get(key, default)

    def rows(self, now=None):
        """Display rows, pinned first then most recently heard:
        [{"key", "name", "model", "pinned", "age_s", "stale", "count", "rssi", "values": [text]}]"""
        now = self.clock() if now is None else now
        with self.lock:
            devices = list(self.devices.values())
        devices.sort(key=lambda d: (d.key not in self.store.pinned, -(d.last_seen or 0)))
        rows = []
        for d in devices:
            age = max(0.0, now - d.last_seen)
            rows.append({
                "key": d.key, "name": self.name(d.key), "model": d.model,
                "pinned": d.key in self.store.pinned, "age_s": age, "age": age_text(age),
                "stale": age > STALE_S, "count": d.count, "rssi": d.rssi,
                "values": [format_value(f, v) for f, v in sorted(d.last.items())],
            })
        return rows


_RATE_HZ = {"1000k": 1_000_000, "1024k": 1_024_000, "1200k": 1_200_000}


def sample_rate_for(mhz):
    """rtl_433 -s value a frequency needs, or None for the default (250k). rtl_433's help gives Wireless
    M-Bus Mode C and T as 868.95M at 1200k and Mode S as 868.3M at 1000k; anything else above 800 MHz
    drifts more, so a wider 1024k window."""
    mhz = float(mhz)
    if abs(mhz - 868.95) < 0.02:
        return "1200k"
    if abs(mhz - 868.3) < 0.02:
        return "1000k"
    if mhz > 800:
        return "1024k"
    return None


def sample_rate_for_all(freqs_mhz):
    """When hopping, the widest rate any of the frequencies needs (one -s applies to them all)."""
    rates = [r for r in (sample_rate_for(f) for f in freqs_mhz) if r]
    return max(rates, key=_RATE_HZ.get) if rates else None


def is_wmbus(mhz):
    return abs(float(mhz) - 868.95) < 0.02 or abs(float(mhz) - 868.3) < 0.02


def rtl433_command(freqs_mhz=(DEFAULT_FREQ_MHZ,), ppm=0, gain_db=None, hop_s=None):
    """argv for rtl_433 emitting one JSON object per line. Several frequencies hop every hop_s."""
    argv = ["rtl_433", "-F", "json", "-M", "level", "-M", "protocol"]
    rate = sample_rate_for_all(freqs_mhz)
    if rate:
        argv += ["-s", rate]
    for mhz in freqs_mhz:
        argv += ["-f", f"{float(mhz):.3f}M"]
    if len(freqs_mhz) > 1:
        argv += ["-H", str(int(hop_s or 30))]
    if ppm:
        argv += ["-p", str(int(ppm))]
    if gain_db is not None:
        argv += ["-g", f"{float(gain_db):.1f}"]
    return argv


def detect_conflicts(ps_output):
    """Names from `ps -eo comm=` output that already hold the dongle."""
    found = []
    for line in (ps_output or "").splitlines():
        name = line.strip()
        if name in SDR_CONFLICTS and name not in found:
            found.append(name)
    return found


def _lock_path():
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not (base and os.path.isdir(base)):
        import tempfile
        base = os.path.join(tempfile.gettempdir(), f"aiov2_ctl-{os.getuid()}")
        os.makedirs(base, mode=0o700, exist_ok=True)
    return os.path.join(base, f"aiov2_ctl-{LOCK_NAME}.lock")


class Rtl433Runner:
    """Runs rtl_433 in a reader thread and feeds a SensorTracker. start() returns (ok, message)."""

    def __init__(self, tracker, popen=subprocess.Popen, run=subprocess.run):
        self.tracker = tracker
        self.popen = popen
        self.run = run
        self.proc = None
        self.thread = None
        self.stderr_thread = None
        self.lock_fd = None
        self.status = "Stopped"
        self.error_kind = None
        self._stderr_tail = collections.deque(maxlen=20)

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def _conflicts(self):
        try:
            out = self.run(["ps", "-eo", "comm="], capture_output=True, text=True, timeout=1).stdout
        except Exception:
            return []
        return detect_conflicts(out)

    def _take_lock(self):
        import fcntl
        try:
            fd = os.open(_lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return False          # cannot open the lock file: refuse rather than assume the dongle is free
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return False          # held by another screen, or the lock call failed: refuse either way
        self.lock_fd = fd
        return True

    def _drop_lock(self):
        if self.lock_fd is not None:
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None

    def start(self, freqs_mhz=(433.92,), hop_s=None):
        if self.running():
            return True, self.status
        conflicts = self._conflicts()
        if conflicts:
            self.status = f"Busy: {', '.join(conflicts[:3])} has the dongle"
            return False, self.status
        if not self._take_lock():
            self.status = "Busy: another sensor screen has the dongle"
            return False, self.status
        from . import sdr
        mode, db = sdr.load_rf_gain()
        argv = rtl433_command(freqs_mhz, ppm=sdr.load_ppm(), gain_db=None if mode == "auto" else db,
                              hop_s=hop_s)
        try:
            self.proc = self.popen(dongles.with_device(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   errors="replace", bufsize=1)
        except FileNotFoundError:
            self._drop_lock()
            self.status = "rtl_433 not found (apt install rtl-433)"
            return False, self.status
        except OSError as exc:
            self._drop_lock()
            self.status = f"Could not start rtl_433: {exc}"
            return False, self.status
        self.status = "Listening on " + ", ".join(f"{float(f):.2f} MHz" for f in freqs_mhz)
        self.error_kind = None
        self.thread = threading.Thread(target=self._read, args=(self.proc,), daemon=True)
        self.thread.start()
        self.stderr_thread = threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True)
        self.stderr_thread.start()
        return True, self.status

    def _read(self, proc):
        try:
            for line in proc.stdout:
                self.tracker.add_line(line)
        except (OSError, ValueError):
            pass
        code = proc.poll()
        if code is None:
            try:
                code = proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                return
        if self.proc is proc and code not in (0, None, -15):
            self._explain_exit(code)
        elif self.proc is proc:
            self._drop_lock()     # clean exit still releases the dongle so a restart can relock

    def _read_stderr(self, proc):
        try:
            for line in proc.stderr:
                self._stderr_tail.append(line.rstrip())
        except (OSError, ValueError, AttributeError):
            pass

    def _explain_exit(self, code):
        from . import sdr
        kind, message = sdr.classify_rtl_error("\n".join(self._stderr_tail), sdr.dvb_driver_loaded())
        self.error_kind = kind
        self.status = message or f"rtl_433 exited (code {code})"
        self._drop_lock()

    def stop(self):
        proc, self.proc = self.proc, None
        thread, stderr_thread = self.thread, self.stderr_thread
        self.thread = self.stderr_thread = None
        if proc is not None:
            from . import sdr
            sdr.terminate_process(proc)
        # Join the reader threads so a delayed reader cannot attach to a replacement process on restart.
        for t in (thread, stderr_thread):
            if t is not None and t is not threading.current_thread():
                t.join(timeout=2)
        self._drop_lock()
        self.status = "Stopped"
