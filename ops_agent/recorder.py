# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""I/Q and audio recording for the SDR tab.

Two kinds of recording live side by side in one recordings folder under the preferences directory:

* raw I/Q as cu8 (interleaved unsigned 8 bit I and Q, exactly the bytes rtl_sdr writes), each with a
  small JSON sidecar of the same name holding the frequency, sample rate, gain, upconverter offset and
  start time, so a file can be replayed or decoded later without guessing;
* demodulated audio as 16 bit mono WAV, which any player opens.

Everything here is pure logic over files and numpy arrays, testable without a screen or a dongle. The
writers take bytes or samples handed to them by the SDR reader; nothing here opens the radio, and the
radio is receive only, so nothing here ever transmits.

The I/Q writer can hand its writes to a background thread so a slow SD card never stalls the reader
that also feeds the waterfall. Whether that is enough at 2.4 MS/s on the CM4 can only be measured on
the real uConsole.

The activity envelope (activity, trim_active) and the two pass rtl_433 replay (replay_433) are adapted
from Stephen Paul's iqtrim.py and iqread.py in Spectral. They read our cu8 and sidecar directly, so no
WAV conversion and no file name parsing are needed, and the envelope reads through a numpy memmap.
"""

import io
import json
import math
import os
import queue
import re
import shutil
import stat
import subprocess
import tempfile
import time
import threading
import wave
from datetime import datetime, timezone

import numpy as np

from .persistence import atomic_write_text, ensure_directory, sync_directory
from .preferences import PREFERENCES_DIR

RECORDINGS_DIR = os.path.join(PREFERENCES_DIR, "recordings")
IQ_EXT = ".cu8"
SIDECAR_EXT = ".json"
MAX_SIDECAR_BYTES = 1024 * 1024
WAV_EXT = ".wav"
SIDECAR_FORMAT = "cu8"
IQ_BYTES_PER_SAMPLE = 2  # one byte of I and one of Q
AUDIO_BYTES_PER_SAMPLE = 2  # 16 bit mono
MIN_FREE_BYTES = 500 * 1000 * 1000  # a recording stops when the card has less free than this
FREE_CHECK_BYTES = 16 * 1000 * 1000  # how often (in bytes written) free space is looked at again
MAX_DROP_EVENTS = 200  # drop events kept in the sidecar; later ones are still counted


def free_bytes(folder):
    """Bytes free for an ordinary user on the filesystem holding folder, or None when unknown."""
    try:
        st = os.statvfs(folder)
    except (OSError, AttributeError):
        return None
    return st.f_bavail * st.f_frsize


def recordings_dir(base=None, create=True):
    """The recordings folder, made on first use unless create is False."""
    path = base or RECORDINGS_DIR
    if create:
        os.makedirs(path, exist_ok=True)
    return path


def disk_bytes_per_minute(sample_rate, kind="iq", channels=1):
    """Bytes one minute of recording takes: I/Q at sample_rate S/s, or 16 bit audio at sample_rate Hz."""
    per_sample = IQ_BYTES_PER_SAMPLE if kind == "iq" else AUDIO_BYTES_PER_SAMPLE * int(channels)
    return int(round(float(sample_rate) * per_sample * 60))


def describe_disk_use(sample_rate, kind="iq"):
    """A short human line such as '288 MB per minute' for the record button tooltip."""
    size = disk_bytes_per_minute(sample_rate, kind)
    if size >= 1_000_000_000:
        text = f"{size / 1e9:.1f} GB"
    elif size >= 1_000_000:
        text = f"{size / 1e6:.0f} MB"
    else:
        text = f"{size / 1e3:.0f} kB"
    return f"{text} per minute"


def _stamp(when):
    return when.strftime("%Y%m%d-%H%M%S")


def recording_name(kind, freq_hz, when=None):
    """A sortable file stem such as 'iq-20261218-142233-145.500MHz' (UTC)."""
    when = when or datetime.now(timezone.utc)
    return f"{kind}-{_stamp(when)}-{float(freq_hz) / 1e6:.3f}MHz"


def _unique_path(folder, stem, ext):
    path = os.path.join(folder, stem + ext)
    n = 1
    while os.path.lexists(path) or (ext == IQ_EXT and os.path.lexists(sidecar_path(path))):
        path = os.path.join(folder, f"{stem}-{n}{ext}")
        n += 1
    return path


def sidecar_path(iq_path):
    return os.path.splitext(iq_path)[0] + SIDECAR_EXT


def _lock_recording(stream):
    """Keep deletion and recovery out while a quiet writer still owns the file."""
    import fcntl

    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _write_json_atomic(path, data):
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True), mode=0o600)


def _regular_reader(path, snapshot=None):
    """Open the observed file only, without waiting on a substituted pipe."""
    if snapshot is None:
        snapshot = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(snapshot.st_mode):
        raise FileNotFoundError(path)

    def opener(name, flags):
        return os.open(name, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))

    stream = open(path, "rb", opener=opener)
    try:
        current = os.fstat(stream.fileno())
        if not stat.S_ISREG(current.st_mode) or not os.path.samestat(snapshot, current):
            raise FileNotFoundError(path)
    except BaseException:
        stream.close()
        raise
    return stream


def _load_sidecar(stream):
    """Use the same bounded, unambiguous metadata for listing and recovery."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate recording field")
            result[key] = value
        return result

    def finite(text):
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("non-finite recording field")
        return value

    # Writer metadata is normally a few hundred bytes. Do not read a capture
    # accidentally renamed to .json into memory when opening Media.
    raw = stream.read(MAX_SIDECAR_BYTES + 1)
    if len(raw) > MAX_SIDECAR_BYTES:
        raise ValueError("recording sidecar too large")
    def check_depth(value, depth=0):
        if depth > 32:
            raise ValueError("recording sidecar too deeply nested")
        if isinstance(value, (dict, list)):
            for item in value.values() if isinstance(value, dict) else value:
                check_depth(item, depth + 1)

    data = json.load(io.StringIO(raw.decode("utf-8")), object_pairs_hook=unique,
                     parse_float=finite, parse_constant=finite)
    check_depth(data)
    return data


def read_sidecar(iq_path):
    """The sidecar dict for an I/Q file, or {} when it is missing or unreadable."""
    try:
        with _regular_reader(sidecar_path(iq_path)) as fh:
            data = _load_sidecar(fh)
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


class IQWriter:
    """Appends raw cu8 bytes to a file and keeps a JSON sidecar beside it.

    freq_hz is the real frequency the user tuned (before the upconverter offset is added), so a
    recording made through a Ham It Up still says 7.1 MHz. With threaded=True writes go through a
    bounded queue to a worker thread; if the card cannot keep up, chunks are dropped and counted
    rather than blocking the caller, and the sidecar records how many bytes were lost and when
    (as seconds into the recording) so a trim view can mark the gaps.

    Free space is checked every FREE_CHECK_BYTES; when it falls below min_free_bytes the writer
    stops taking data, sets stopped to "low_disk" and finalises the sidecar on close. The caller
    should poll stopped and end the recording. free_space can be swapped for tests.
    """

    def __init__(self, freq_hz, sample_rate, gain=None, upconverter_mhz=0.0, folder=None,
                 threaded=False, max_queue=64, now=None, min_free_bytes=MIN_FREE_BYTES,
                 free_space=free_bytes, center_hz=None):
        self.folder = recordings_dir(folder, create=False)
        ensure_directory(self.folder)
        self.start = now or datetime.now(timezone.utc)
        self.path = _unique_path(self.folder, recording_name("iq", freq_hz, self.start), IQ_EXT)
        self.meta = {
            "format": SIDECAR_FORMAT,
            "frequency_hz": float(freq_hz),
            "center_hz": float(center_hz if center_hz is not None else freq_hz),
            "sample_rate": int(sample_rate),
            "gain": gain,
            "upconverter_mhz": float(upconverter_mhz or 0.0),
            "tuned_hz": float(freq_hz) + float(upconverter_mhz or 0.0) * 1e6,
            "start_utc": self.start.isoformat(),
            "start_unix": self.start.timestamp(),
            "bytes": 0,
            "dropped_bytes": 0,
            "complete": False,
        }
        self.min_free_bytes = min_free_bytes
        self._free_space = free_space
        self._since_check = 0
        self.stopped = None
        self.meta["drops"] = []
        self._close_error = None
        self._fh = open(self.path, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
        self._lock = threading.Lock()
        self._drop_lock = threading.Lock()  # its own lock, so a drop never waits on a slow write
        self._closed = False
        if self._low_on_space():
            self.stopped = "low_disk"
            self.meta["stopped"] = "low_disk"
        self._queue = None
        self._thread = None
        try:
            _lock_recording(self._fh)
            _write_json_atomic(sidecar_path(self.path), self.meta)
        except Exception:
            self._fh.close()
            raise
        if threaded:
            self._queue = queue.Queue(maxsize=max_queue)
            self._thread = threading.Thread(target=self._drain, name="iq-recorder", daemon=True)
            self._thread.start()

    def _low_on_space(self):
        if not self.min_free_bytes or self._free_space is None:
            return False
        free = self._free_space(self.folder)
        return free is not None and free < self.min_free_bytes

    def _note_drop(self, nbytes):
        """Count a lost chunk; the caller holds _drop_lock. bytes is read without the write lock, so the
        time is approximate to one chunk."""
        self.meta["dropped_bytes"] += nbytes
        drops = self.meta["drops"]
        if len(drops) < MAX_DROP_EVENTS:
            rate = self.meta["sample_rate"]
            at = self.meta["bytes"] / (IQ_BYTES_PER_SAMPLE * rate) if rate else 0.0
            drops.append([round(at, 3), nbytes])

    def _write_now(self, data):
        with self._lock:
            if self._fh is None or self.stopped:
                return
            try:
                if self._fh.write(data) != len(data):
                    raise OSError("short recording write")
            except OSError:
                # A disk-write failure (such as ENOSPC) fails closed: stop the recording, mark it
                # failed, and keep the worker alive so close() never blocks on a full queue.
                self.stopped = "write_error"
                self.meta["stopped"] = "write_error"
                self.meta["failed"] = True
                return
            self.meta["bytes"] += len(data)
            self._since_check += len(data)
            if self._since_check >= FREE_CHECK_BYTES:
                self._since_check = 0
                if self._low_on_space():
                    self.stopped = "low_disk"
                    self.meta["stopped"] = "low_disk"

    def _drain(self):
        while True:
            data = self._queue.get()
            if data is None:
                break
            self._write_now(data)

    def write(self, data):
        """Hand over one chunk of cu8 bytes; never blocks when threaded."""
        if self._closed or self.stopped or not data:
            return
        data = bytes(data)
        if self._queue is None:
            self._write_now(data)
            return
        try:
            self._queue.put_nowait(data)
        except queue.Full:
            with self._drop_lock:
                self._note_drop(len(data))

    @property
    def seconds(self):
        rate = self.meta["sample_rate"]
        return self.meta["bytes"] / (IQ_BYTES_PER_SAMPLE * rate) if rate else 0.0

    def close(self):
        """Flush, stop the worker and finalise the sidecar. Safe to call twice."""
        if self._closed:
            if self._close_error is not None:
                raise self._close_error
            return self.path
        self._closed = True
        if self._thread is not None:
            self._queue.put(None)
            self._thread.join()
        with self._lock:
            try:
                try:
                    if hasattr(self._fh, "fileno"):
                        self._fh.flush()
                        os.fsync(self._fh.fileno())
                finally:
                    self._fh.close()
            except OSError:
                # A buffered write only hits ENOSPC when the buffer is flushed, which can be here at
                # close. Mark the recording failed rather than let the error skip finalising the sidecar.
                self.stopped = self.stopped or "write_error"
                self.meta["stopped"] = self.meta.get("stopped") or "write_error"
                self.meta["failed"] = True
            self._fh = None
            self.meta["duration_s"] = self.seconds
            self.meta["complete"] = True
            with self._drop_lock:
                meta = dict(self.meta, drops=list(self.meta["drops"]))
        try:
            _write_json_atomic(sidecar_path(self.path), meta)
        except OSError as exc:
            self._close_error = exc
            raise
        return self.path

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _to_int16(samples):
    a = np.asarray(samples)
    if a.dtype == np.int16:
        return a
    if np.issubdtype(a.dtype, np.integer):
        return np.clip(a, -32768, 32767).astype(np.int16)
    return (np.clip(a.astype(np.float32), -1.0, 1.0) * 32767.0).astype(np.int16)


class WavWriter:
    """Writes demodulated mono audio to a 16 bit WAV. Floats are taken as -1 to 1, ints as int16."""

    def __init__(self, freq_hz, sample_rate, folder=None, now=None, mode=None):
        self.folder = recordings_dir(folder, create=False)
        ensure_directory(self.folder)
        self.start = now or datetime.now(timezone.utc)
        self.sample_rate = int(sample_rate)
        self.mode = mode
        self.path = _unique_path(self.folder, recording_name("audio", freq_hz, self.start), WAV_EXT)
        self.frames = 0
        self._lock = threading.Lock()
        if self.sample_rate <= 0 or self.sample_rate > 0xffffffff // AUDIO_BYTES_PER_SAMPLE:
            raise ValueError("invalid WAV sample rate")
        self._close_error = None
        self._output = open(self.path, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
        try:
            _lock_recording(self._output)
            self._wav = wave.open(self._output, "wb")
        except Exception:
            self._output.close()
            raise
        self._wav.setnchannels(1)
        self._wav.setsampwidth(AUDIO_BYTES_PER_SAMPLE)
        self._wav.setframerate(self.sample_rate)

    def write(self, samples):
        pcm = _to_int16(samples)
        with self._lock:
            if self._wav is None:
                return
            self._wav.writeframes(pcm.tobytes())
            self.frames += len(pcm)

    @property
    def seconds(self):
        return self.frames / self.sample_rate if self.sample_rate else 0.0

    def close(self):
        with self._lock:
            if self._close_error is not None:
                raise OSError(self._close_error)
            if self._wav is not None:
                writer, self._wav = self._wav, None
                try:
                    with self._output as output:
                        writer.close()  # Finish the header before syncing its file.
                        output.flush()
                        os.fsync(output.fileno())
                    sync_directory(self.folder)
                except Exception as exc:
                    self._close_error = str(exc)
                    raise
        return self.path

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def read_wav(path):
    """(samples as float32 -1 to 1, sample_rate) from a 16 bit mono WAV."""
    with wave.open(path, "rb") as w:
        rate = w.getframerate()
        raw = w.readframes(w.getnframes())
        width, channels = w.getsampwidth(), w.getnchannels()
    if width != 2:
        raise ValueError("only 16 bit WAV is supported")
    pcm = np.frombuffer(raw, dtype="<i2")
    if channels > 1:
        pcm = pcm.reshape(-1, channels)[:, 0]
    return pcm.astype(np.float32) / 32767.0, rate


def read_iq(path, start_s=0.0, duration_s=None, sample_rate=None):
    """Complex64 samples from a cu8 file, centred on zero and scaled to about -1 to 1.

    The sample rate comes from the sidecar unless given. start_s and duration_s pick a window
    without reading the whole file, which matters for long recordings on the Pi.
    """
    rate = sample_rate or read_sidecar(path).get("sample_rate")
    offset = count = None
    if start_s or duration_s is not None:
        if not rate:
            raise ValueError("sample rate unknown: no sidecar and none given")
        offset = int(max(0.0, start_s) * rate) * IQ_BYTES_PER_SAMPLE
        if duration_s is not None:
            count = int(max(0.0, duration_s) * rate) * IQ_BYTES_PER_SAMPLE
    with open(path, "rb") as fh:
        if offset:
            fh.seek(offset)
        raw = fh.read() if count is None else fh.read(count)
    raw = raw[: len(raw) - (len(raw) % 2)]
    u8 = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
    u8 -= 127.5
    u8 /= 127.5
    return (u8[0::2] + 1j * u8[1::2]).astype(np.complex64)


def iq_to_cu8(samples):
    """Complex samples scaled about -1 to 1 back to interleaved cu8 bytes."""
    x = np.asarray(samples)
    out = np.empty(len(x) * 2, dtype=np.float32)
    out[0::2] = x.real
    out[1::2] = x.imag
    return np.clip(np.round(out * 127.5 + 127.5), 0, 255).astype(np.uint8).tobytes()


def _window(start_s, end_s, total_s):
    start = max(0.0, float(start_s or 0.0))
    end = total_s if end_s is None else min(float(end_s), total_s)
    if end <= start:
        raise ValueError("the trim leaves nothing: end must be after start")
    return start, end


def trim_iq(path, start_s, end_s=None, out_path=None):
    """Copy the start_s to end_s slice of an I/Q recording to a new file with an updated sidecar.

    Bytes are copied in blocks so a long recording never has to fit in memory. Returns the new path.
    """
    meta = read_sidecar(path)
    rate = meta.get("sample_rate")
    if type(rate) is not int or not 0 < rate <= 1_000_000_000:
        raise ValueError("cannot trim without a sidecar sample rate")
    samples = os.path.getsize(path) // IQ_BYTES_PER_SAMPLE
    total_s = samples / rate
    start, end = _window(start_s, end_s, total_s)
    first = int(start * rate) * IQ_BYTES_PER_SAMPLE
    # A round trip through seconds can round the last whole sample down.
    stop = samples if end == total_s else int(end * rate)
    length = stop * IQ_BYTES_PER_SAMPLE - first
    if length <= 0:
        raise ValueError("the trim leaves no complete samples")
    if out_path is None:
        stem = os.path.splitext(path)[0]
        out_path = _unique_path(os.path.dirname(path), f"{os.path.basename(stem)}-trim", IQ_EXT)
    start = first / (IQ_BYTES_PER_SAMPLE * rate)
    new = dict(meta)
    new["bytes"] = length
    new["duration_s"] = length / (IQ_BYTES_PER_SAMPLE * rate)
    new["trimmed_from"] = os.path.basename(path)
    new["trim_start_s"] = start
    if "start_unix" in meta:
        unix = float(meta["start_unix"]) + start
        new["start_unix"] = unix
        new["start_utc"] = datetime.fromtimestamp(unix, timezone.utc).isoformat()
    new["complete"] = True
    with open(path, "rb") as src:
        src.seek(first)
        if os.path.lexists(sidecar_path(out_path)):
            raise FileExistsError(sidecar_path(out_path))
        output = open(out_path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600))
        created = os.fstat(output.fileno())
        try:
            with output:
                left = length
                while left:
                    block = src.read(min(left, 1 << 20))
                    if not block:
                        raise ValueError("I/Q recording ended before the selected interval")
                    output.write(block)
                    left -= len(block)
                output.flush()
                os.fsync(output.fileno())
            _write_json_atomic(sidecar_path(out_path), new)
        except Exception:
            # Directory sync can fail after both files are visible. Retain the
            # pair in that case, and never unlink another writer's replacement.
            if not os.path.lexists(sidecar_path(out_path)):
                try:
                    if os.path.samestat(created, os.lstat(out_path)):
                        os.unlink(out_path)
                except FileNotFoundError:
                    pass
            raise
    return out_path


def _available_wav_frames(stream, reader):
    """Call just after wave.open, when the stream points at the first data byte."""
    # The header can outlive the end of a file. Use the actual data offset
    # (including optional chunks) and never count a torn frame or trailing tags.
    available = max(0, os.fstat(stream.fileno()).st_size - stream.tell())
    return min(reader.getnframes(), available // (reader.getnchannels() * reader.getsampwidth()))


def trim_wav(path, start_s, end_s=None, out_path=None):
    """Copy the start_s to end_s slice of a WAV to a new WAV. Returns the new path."""
    with open(path, "rb") as stream, wave.open(stream, "rb") as src:
        params = src.getparams()
        if not params.framerate:
            raise Refused("that WAV has no sample rate")
        available = _available_wav_frames(stream, src)
        if available < params.nframes and end_s is not None and float(end_s) > available / params.framerate:
            raise ValueError("audio recording ended before the selected interval")
        total_s = available / params.framerate
        start, end = _window(start_s, end_s, total_s)
        first = int(start * params.framerate)
        # A duration converted back to frames can round just below the last frame.
        last = available if end == total_s else int(end * params.framerate)
        remaining = last - first
        if remaining <= 0:
            raise ValueError("the trim leaves no complete frames")
        src.setpos(first)
        if out_path is None:
            stem = os.path.splitext(os.path.basename(path))[0]
            out_path = _unique_path(os.path.dirname(path), f"{stem}-trim", WAV_EXT)
        # Keep even a long cut out of Media until its final WAV header and samples are durable.
        directory = os.path.dirname(out_path) or "."
        output = tempfile.NamedTemporaryFile(dir=directory, prefix=".wav-cut-", delete=False)
        try:
            with output:
                with wave.open(output, "wb") as dst:
                    dst.setparams(params)
                    dst.setnframes(remaining)
                    frame_bytes = params.nchannels * params.sampwidth
                    while remaining:
                        frames = src.readframes(min(remaining, 65536))
                        if not frames or len(frames) % frame_bytes:
                            raise ValueError("audio recording ended before the selected interval")
                        dst.writeframesraw(frames)
                        remaining -= len(frames) // frame_bytes
                output.flush()
                os.fsync(output.fileno())
            # Unlike replace, link refuses a name taken while the cut was being written.
            os.link(output.name, out_path)
        finally:
            os.unlink(output.name)
        sync_directory(directory)
    return out_path


def trim(path, start_s, end_s=None, out_path=None):
    """Trim either kind, chosen by extension."""
    if path.lower().endswith(WAV_EXT):
        return trim_wav(path, start_s, end_s, out_path)
    return trim_iq(path, start_s, end_s, out_path)


_FREQ_RE = re.compile(r"-(\d+\.\d+)MHz")


INTERRUPTED_AFTER_S = 30.0  # an incomplete cu8 untouched this long is taken as cut short, not live


def list_recordings(folder=None, now=None):
    """Every recording, newest first, as dicts with path, kind, size, seconds, frequency and start.

    Sidecars themselves are not listed. A cu8 with no sidecar still appears, with what the name tells.
    An I/Q file whose sidecar never reached complete, and which has not been written to for
    INTERRUPTED_AFTER_S, is marked interrupted; its length still comes from the file size, and
    recover() can finalise it.
    """
    now = time.time() if now is None else now
    folder = folder or RECORDINGS_DIR
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    out = []
    for name in names:
        path = os.path.join(folder, name)
        lower = name.lower()
        if not lower.endswith((IQ_EXT, WAV_EXT)):
            continue
        try:
            snapshot = os.stat(path, follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISREG(snapshot.st_mode):
            continue
        size = snapshot.st_size
        m = _FREQ_RE.search(name)
        freq = float(m.group(1)) * 1e6 if m else None
        entry = {"path": path, "name": name, "size": size, "frequency_hz": freq,
                 "seconds": None, "start_utc": None, "mtime": snapshot.st_mtime}
        if lower.endswith(IQ_EXT):
            meta = read_sidecar(path)
            rate = meta.get("sample_rate")
            if type(rate) is not int or not 0 < rate <= 1_000_000_000:
                rate = None
            entry.update(kind="iq", sample_rate=rate, gain=meta.get("gain"),
                         upconverter_mhz=meta.get("upconverter_mhz", 0.0),
                         complete=meta.get("complete", False),
                         dropped_bytes=meta.get("dropped_bytes", 0),
                         stopped=meta.get("stopped"))
            entry["interrupted"] = bool(meta) and not entry["complete"] and \
                now - entry["mtime"] > INTERRUPTED_AFTER_S
            if type(meta.get("frequency_hz")) in (int, float) and 0 < meta["frequency_hz"] < 1e12:
                entry["frequency_hz"] = meta["frequency_hz"]
            entry["start_utc"] = meta["start_utc"] if isinstance(meta.get("start_utc"), str) else None
            if rate:
                entry["seconds"] = size / (IQ_BYTES_PER_SAMPLE * rate)
        elif lower.endswith(WAV_EXT):
            entry["kind"] = "audio"
            try:
                stream = _regular_reader(path, snapshot)
            except OSError:
                continue
            try:
                with stream, wave.open(stream, "rb") as w:
                    if not w.getframerate():
                        raise wave.Error("missing sample rate")
                    entry["sample_rate"] = w.getframerate()
                    frames = _available_wav_frames(stream, w)
                    entry["seconds"] = frames / w.getframerate()
                    if frames < w.getnframes():
                        entry["truncated"] = True
            except (wave.Error, EOFError, OSError, RuntimeError):  # invalid RIFF chunk seek
                entry["sample_rate"] = None
        else:
            continue
        out.append(entry)
    out.sort(key=lambda e: (e["start_utc"] or "", e["mtime"]), reverse=True)
    return out


def delete_recording(path):
    """Remove a recording and its sidecar, if any. Returns True when the main file went."""
    def identity(name):
        try:
            info = os.lstat(name)
        except FileNotFoundError:
            return None
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    path = os.fspath(path)
    note = sidecar_path(path) if path.lower().endswith(IQ_EXT) else None
    try:
        capture = identity(path)
        if capture is None:
            return False
        metadata = identity(note) if note else None
        with _regular_reader(path) as stream:
            _lock_recording(stream)
            if identity(path) != capture:
                return False
            os.remove(path)
    except OSError:
        return False
    if metadata is not None:
        try:
            # A writer can reuse the same name as soon as the capture is gone.
            if identity(note) == metadata and identity(path) is None:
                os.remove(note)
        except OSError:
            pass  # The recording itself was removed.
    return True


def total_size(folder=None):
    return sum(e["size"] for e in list_recordings(folder))


def recover(path):
    """Finalise the sidecar of an interrupted I/Q recording from the file on disk.

    Drops a trailing half sample, sets bytes and duration from the size and marks it complete and
    recovered. Returns the updated sidecar, or raises Refused when there is nothing to recover.
    """

    path = os.fsdecode(path)
    if not path.lower().endswith(IQ_EXT):
        raise Refused("expected a cu8 recording")
    side = sidecar_path(path)
    folder = os.path.dirname(path) or "."

    def snapshot(name):
        try:
            info = os.lstat(name)
        except OSError as exc:
            raise Refused("missing or inaccessible recording or sidecar") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Refused("recording and sidecar must be regular files without links")
        return info

    def check(name, expected, stream):
        for current in (os.fstat(stream.fileno()), snapshot(name)):
            if (not os.path.samestat(expected, current) or current.st_size != expected.st_size
                    or current.st_mtime_ns != expected.st_mtime_ns or current.st_ctime_ns != expected.st_ctime_ns):
                raise Refused("recording or sidecar changed during recovery")

    def opener(name, flags):
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    raw, header = snapshot(path), snapshot(side)
    with open(side, "rb", opener=opener) as source:
        check(side, header, source)
        try:
            meta = _load_sidecar(source)
        except (ValueError, RecursionError) as exc:
            raise Refused("invalid recording sidecar") from exc
        rate = meta.get("sample_rate") if isinstance(meta, dict) else None
        if type(rate) is not int or not 0 < rate <= 1_000_000_000:
            raise Refused("there is no sidecar sample rate to recover that recording with")
        if meta.get("format", SIDECAR_FORMAT) != SIDECAR_FORMAT:
            raise Refused("expected a cu8 sidecar")
        size = raw.st_size - raw.st_size % IQ_BYTES_PER_SAMPLE
        mode = "r+b" if size != raw.st_size and not meta.get("complete") else "rb"
        with open(path, mode, opener=opener) as samples:
            check(side, header, source)
            check(path, raw, samples)
            if meta.get("complete") is True:
                return meta
            if meta.get("complete", False) is not False:
                raise Refused("invalid completion flag")
            meta.update(bytes=size, duration_s=size / (IQ_BYTES_PER_SAMPLE * rate), complete=True,
                        recovered=True)
            # Check the final pretty-printed size before discarding a partial sample.
            if len(json.dumps(meta, indent=2, sort_keys=True)) > MAX_SIDECAR_BYTES:
                raise Refused("recovered sidecar would be too large")
            check(side, header, source)
            check(path, raw, samples)
            if size != raw.st_size:
                samples.truncate(size)
                raw = os.fstat(samples.fileno())
                if raw.st_size != size:
                    raise Refused("recording size changed during recovery")
            os.fsync(samples.fileno())
            # Stage privately so a replacement during either sync is detected before publication.
            with tempfile.TemporaryDirectory(dir=folder, prefix=".recover-") as work:
                staged = os.path.join(work, "sidecar.json")
                _write_json_atomic(staged, meta)
                check(path, raw, samples)
                check(side, header, source)
                os.replace(staged, side)
                sync_directory(folder)
    return meta


# ---------------------------------------------------------------------------------------------------
# Activity envelope. Adapted from iqtrim.py in Spectral by Stephen Paul (MIT): the slice count, the
# floor as the 20th percentile of the file's own slices, the threshold over it, the padding and the
# text bars are his. This version reads cu8 as well as 16 bit WAV, and reads through a memmap with a
# fixed sample budget per slice, so a long recording costs the same as a short one on the CM4's card.
# ---------------------------------------------------------------------------------------------------

SLICES = 240
MIN_SLICES = 24
OVER_DB = 6.0
OVER_MIN, OVER_MAX = 3.0, 30.0
PAD_MS = 250
PAD_MAX_MS = 2000
MIN_KEEP_S = 0.05
SLICE_BUDGET = 65536  # frames read per slice at most, spread over SLICE_BLOCKS short blocks
SLICE_BLOCKS = 8
BARS = " \u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"


class Refused(ValueError):
    """The file cannot be read, or the action will not be taken. Nothing is written."""


def _wav_layout(path):
    """(data offset, data length, channels, sample width, rate) of a PCM WAV, from its RIFF chunks."""
    with open(path, "rb") as fh:
        head = fh.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise Refused("that is not a WAV file")
        fmt = None
        while True:
            hdr = fh.read(8)
            if len(hdr) < 8:
                raise Refused("that WAV has no data")
            cid, clen = hdr[:4], int.from_bytes(hdr[4:], "little")
            if cid == b"fmt ":
                body = fh.read(min(clen, 16))
                if len(body) < 16:
                    raise Refused("that WAV header is broken")
                channels = int.from_bytes(body[2:4], "little")
                rate = int.from_bytes(body[4:8], "little")
                width = int.from_bytes(body[14:16], "little") // 8
                fmt = (channels, width, rate)
                fh.seek(clen - 16 + clen % 2, os.SEEK_CUR)
            elif cid == b"data":
                if fmt is None:
                    raise Refused("that WAV header is broken")
                start = fh.tell()
                length = min(clen, os.path.getsize(path) - start)
                return (start, length) + fmt
            else:
                fh.seek(clen + (clen % 2), os.SEEK_CUR)


def _open_samples(path):
    """(memmap of samples, channels, rate, centre, full scale, kind) for a cu8 or 16 bit WAV."""
    if path.lower().endswith(WAV_EXT):
        start, length, channels, width, rate = _wav_layout(path)
        if width != 2:
            raise Refused("only 16 bit recordings can be measured")
        if not channels:
            raise Refused("that WAV has no audio channels")
        frames = length // (2 * channels)
        if not rate or not frames:
            raise Refused("that recording is empty")
        mm = np.memmap(path, dtype="<i2", mode="r", offset=start, shape=(frames * channels,))
        return mm, channels, rate, 0.0, 32768.0, ("iq" if channels == 2 else "audio")
    rate = read_sidecar(path).get("sample_rate")
    if not rate:
        raise Refused("the sidecar does not give a sample rate")
    frames = os.path.getsize(path) // IQ_BYTES_PER_SAMPLE
    if not frames:
        raise Refused("that recording is empty")
    mm = np.memmap(path, dtype=np.uint8, mode="r", shape=(frames * 2,))
    return mm, 2, int(rate), 127.5, 128.0, "iq"


def _slice_db(mm, channels, centre, full, n, fps):
    """dBFS per slice, reading at most SLICE_BUDGET frames of each in SLICE_BLOCKS spaced blocks."""
    if fps <= SLICE_BUDGET:
        offsets = np.zeros(1, dtype=np.int64)
        block = fps
    else:
        block = SLICE_BUDGET // SLICE_BLOCKS
        offsets = (np.arange(SLICE_BLOCKS, dtype=np.int64) * (fps - block)) // (SLICE_BLOCKS - 1)
    db = np.empty(n)
    for i in range(n):
        acc = 0.0
        count = 0
        for off in offsets:
            a = (i * fps + int(off)) * channels
            x = np.asarray(mm[a:a + block * channels], dtype=np.float64)
            if centre:
                x -= centre
            acc += float(np.dot(x, x))
            count += len(x)
        rms = (acc / count) ** 0.5 / full if count else 0.0
        db[i] = round(20 * np.log10(rms), 1) if rms > 0 else -140.0
    return db, fps > SLICE_BUDGET


def activity(path, over=OVER_DB, pad_ms=PAD_MS, slices=SLICES):
    """The energy envelope of a recording and the cut it suggests. Reads the file; writes nothing.

    Works on our cu8 (rate from the sidecar) and on 16 bit WAV, mono audio or 2 channel I/Q. It
    only finds where the energy is: it does not look at frequency, so a strong unwanted signal in
    the same window counts as activity. Returns a dict with db per slice, bars, floor, peak, the
    suggested start_s and end_s, keep and save sizes, and all_quiet.
    """
    if not os.path.isfile(path):
        raise Refused("that recording is gone")
    over = max(OVER_MIN, min(OVER_MAX, float(over)))
    pad = max(0, min(PAD_MAX_MS, int(pad_ms))) / 1000.0
    size = os.path.getsize(path)
    mm, channels, rate, centre, full, kind = _open_samples(path)
    frames = len(mm) // channels
    secs = frames / float(rate)
    n = max(MIN_SLICES, min(int(slices), frames))
    fps = max(1, frames // n)
    n = max(1, frames // fps)
    db, sampled = _slice_db(mm, channels, centre, full, n, fps)
    del mm
    floor = float(np.sort(db)[max(0, int(n * 0.2) - 1)])
    peak = float(db.max())
    hot = np.nonzero(db >= floor + over)[0]
    slice_secs = fps / float(rate)
    if len(hot):
        t0 = max(0.0, hot[0] * slice_secs - pad)
        t1 = min(secs, (hot[-1] + 1) * slice_secs + pad)
    else:
        t0 = t1 = 0.0
    span = max(1e-9, peak - floor)
    top = len(BARS) - 1
    bars = "".join(BARS[max(0, min(top, int((v - floor) / span * top + 0.5)))] for v in db)
    keep = max(0.0, t1 - t0)
    return {"name": os.path.basename(path), "kind": kind, "rate": rate, "channels": channels,
            "secs": round(secs, 3), "bytes": size, "slices": n, "slice_secs": slice_secs,
            "floor": floor, "peak": peak, "over": over, "pad_ms": int(pad * 1000),
            "sampled": sampled, "active": int(len(hot)), "db": [float(v) for v in db],
            "bars": bars, "start_s": round(t0, 3), "end_s": round(t1, 3),
            "keep_secs": round(keep, 3), "keep_bytes": int(size * keep / secs) if secs else 0,
            "saves_bytes": int(size * (1 - keep / secs)) if secs else 0, "all_quiet": not len(hot)}


def _check_space(folder, need, free_space=free_bytes):
    free = free_space(folder) if free_space else None
    if free is not None and free < need * 1.2 + MIN_FREE_BYTES:
        raise Refused("not enough space left for the trimmed copy")


def trim_active(path, over=OVER_DB, pad_ms=PAD_MS, free_space=free_bytes):
    """Trim a recording to the active part activity() finds. Returns (new path, the activity dict).

    Refuses when nothing stands out, when the cut would be shorter than MIN_KEEP_S, or when the
    card has too little room. The original is never touched.
    """
    look = activity(path, over=over, pad_ms=pad_ms)
    if look["all_quiet"]:
        raise Refused("nothing stands out above the noise floor in that recording")
    if look["end_s"] - look["start_s"] < MIN_KEEP_S:
        raise Refused(f"that is too short to keep (under {MIN_KEEP_S:g} s)")
    _check_space(os.path.dirname(path) or ".", look["keep_bytes"], free_space)
    return trim(path, look["start_s"], look["end_s"]), look


# ---------------------------------------------------------------------------------------------------
# rtl_433 replay. Adapted from iqread.py in Spectral by Stephen Paul (MIT): two passes over one file,
# the pulse analyser (-R 0 -A) and then every named decoder, with size and length caps and a temporary
# folder that always goes. Ours reads the cu8 we already wrote, so no conversion and no file name
# parsing: the rate and tuned frequency come from the sidecar. rtl_433 is optional and only ever
# reads a file here; no radio is opened.
# ---------------------------------------------------------------------------------------------------

RTL433 = "rtl_433"
REPLAY_MAX_SECS = 180.0
REPLAY_MAX_BYTES = 1500 * 1000 * 1000
REPLAY_TIMEOUT = 300
_PACKAGE_RE = re.compile(r"Detected (OOK|FSK) package", re.I)
_DROP_KEYS = ("time", "mod", "freq", "freq1", "freq2", "rssi", "snr", "noise")


def rtl433_name(tuned_hz, sample_rate):
    """A bare file name whose tags tell rtl_433 the format, centre and rate, e.g. rec_433.92M_250k.cu8."""
    return f"rec_{float(tuned_hz) / 1e6:.6g}M_{float(sample_rate) / 1e3:g}k{IQ_EXT}"


def replay_analyser_cmd(name, rtl433=RTL433):
    return [rtl433, "-r", name, "-R", "0", "-A", "-Y", "autolevel", "-Y", "squelch",
            "-M", "level", "-M", "protocol"]


def replay_decoder_cmd(name, rtl433=RTL433):
    return [rtl433, "-r", name, "-F", "json", "-M", "level"]


def dedupe_decodes(named):
    """One row per distinct decode with a count: a burst repeats the same frame several times."""
    out, index = [], {}
    for n in named:
        key = tuple(sorted((k, str(v)) for k, v in n.items() if k != "count"))
        if key in index:
            out[index[key]]["count"] += 1
            continue
        index[key] = len(out)
        row = dict(n)
        row["count"] = 1
        out.append(row)
    return out


def replay_summary(secs, freq_hz, packages, named):
    """One line for the screen."""
    parts = [f"{secs:.2f} s at {freq_hz / 1e6:g} MHz" if freq_hz else f"{secs:.2f} s",
             f"{packages} package{'' if packages == 1 else 's'}"]
    if named:
        parts.append("named: " + ", ".join(sorted({str(n.get("model")) for n in named})[:3]))
    elif not packages:
        parts.append("nothing found")
    return "; ".join(parts)


def replay_433(path, rtl433=RTL433, timeout=REPLAY_TIMEOUT, runner=subprocess.run,
               which=shutil.which):
    """Run rtl_433 twice over a cu8 recording: the pulse analyser, then every named decoder.

    Returns {"file", "analyser" (its text), "packages", "named" (deduplicated JSON decodes),
    "summary"}. Raises Refused when rtl_433 is missing, the sidecar lacks a rate, or the recording
    is over REPLAY_MAX_SECS or REPLAY_MAX_BYTES.
    """
    if not os.path.isfile(path) or not path.lower().endswith(IQ_EXT):
        raise Refused("there is no such I/Q recording")
    exe = which(rtl433) if which else rtl433
    if not exe:
        raise Refused("rtl_433 is not installed, so recordings cannot be decoded")
    meta = read_sidecar(path)
    rate = meta.get("sample_rate")
    if not rate:
        raise Refused("the sidecar does not give a sample rate")
    tuned = meta.get("tuned_hz") or meta.get("frequency_hz")
    if not tuned:
        raise Refused("the sidecar does not give a frequency")
    size = os.path.getsize(path)
    secs = size / (IQ_BYTES_PER_SAMPLE * rate)
    if size > REPLAY_MAX_BYTES:
        raise Refused(f"that recording is {size / 1e9:.1f} GB; this reads up to "
                      f"{REPLAY_MAX_BYTES / 1e9:.1f} GB")
    if secs > REPLAY_MAX_SECS:
        raise Refused(f"that recording is {secs:.0f} s; this reads up to {REPLAY_MAX_SECS:.0f} s")
    folder = tempfile.mkdtemp(prefix="ops-replay-")
    try:
        name = rtl433_name(tuned, rate)
        link = os.path.join(folder, name)
        try:
            os.symlink(os.path.abspath(path), link)
        except OSError:
            shutil.copyfile(path, link)
        # rtl_433 reads format tags from the whole path, folders included, so it is run inside the
        # folder with the bare name (found in Spectral: a random temp name can carry a stray tag).
        try:
            a = runner(replay_analyser_cmd(name, exe), capture_output=True, text=True,
                       timeout=timeout, cwd=folder)
            text = (a.stdout or "") + "\n" + (a.stderr or "")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Refused(f"rtl_433 could not read it: {str(exc)[:60]}") from exc
        named = []
        try:
            b = runner(replay_decoder_cmd(name, exe), capture_output=True, text=True,
                       timeout=timeout, cwd=folder)
            for line in (b.stdout or "").splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    j = json.loads(line)
                except ValueError:
                    continue
                if isinstance(j, dict) and j.get("model"):
                    named.append({k: v for k, v in j.items()
                                  if k not in _DROP_KEYS and v is not None})
        except (OSError, subprocess.TimeoutExpired):
            pass
        named = dedupe_decodes(named)
        packages = len(_PACKAGE_RE.findall(text))
        freq = meta.get("frequency_hz") or tuned
        return {"file": {"path": path, "secs": round(secs, 3), "rate": rate, "tuned_hz": tuned,
                         "frequency_hz": freq, "bytes": size},
                "analyser": text.strip(), "packages": packages, "named": named,
                "summary": replay_summary(secs, freq, packages, named)}
    finally:
        shutil.rmtree(folder, ignore_errors=True)
