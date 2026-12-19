"""Tests for the I/Q and audio recorder, with synthetic numpy signals and a temporary folder."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

import numpy as np

from ops_agent import recorder

WHEN = datetime(2026, 12, 18, 14, 22, 33, tzinfo=timezone.utc)


def tone(rate, seconds, hz=1000.0):
    t = np.arange(int(rate * seconds)) / rate
    return (0.8 * np.exp(2j * np.pi * hz * t)).astype(np.complex64)


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "recordings")

    def tearDown(self):
        self.tmp.cleanup()

    def test_disk_use(self):
        self.assertEqual(recorder.disk_bytes_per_minute(2_400_000), 288_000_000)
        self.assertEqual(recorder.describe_disk_use(2_400_000), "288 MB per minute")
        self.assertEqual(recorder.disk_bytes_per_minute(48_000, "audio"), 5_760_000)

    def write_iq(self, rate=10_000, seconds=2.0, threaded=False):
        x = tone(rate, seconds)
        w = recorder.IQWriter(145.5e6, rate, gain=29.7, upconverter_mhz=125.0,
                              folder=self.dir, threaded=threaded, now=WHEN)
        data = recorder.iq_to_cu8(x)
        for i in range(0, len(data), 4000):
            w.write(data[i:i + 4000])
        return w.close(), x

    def test_iq_round_trip_and_sidecar(self):
        for threaded in (False, True):
            path, x = self.write_iq(threaded=threaded)
            meta = recorder.read_sidecar(path)
            self.assertEqual(meta["sample_rate"], 10_000)
            self.assertEqual(meta["frequency_hz"], 145.5e6)
            self.assertEqual(meta["tuned_hz"], 270.5e6)
            self.assertEqual(meta["gain"], 29.7)
            self.assertTrue(meta["complete"])
            self.assertAlmostEqual(meta["duration_s"], 2.0)
            self.assertTrue(meta["start_utc"].startswith("2026-12-18T14:22:33"))
            y = recorder.read_iq(path)
            self.assertEqual(len(y), len(x))
            self.assertLess(np.max(np.abs(y - x)), 0.01)

    def test_unique_names(self):
        a, _ = self.write_iq()
        b, _ = self.write_iq()
        self.assertNotEqual(a, b)

    def test_read_window_and_trim_iq(self):
        path, x = self.write_iq()
        part = recorder.read_iq(path, start_s=0.5, duration_s=0.25)
        self.assertEqual(len(part), 2500)
        self.assertLess(np.max(np.abs(part - x[5000:7500])), 0.01)
        out = recorder.trim(path, 0.5, 1.5)
        y = recorder.read_iq(out)
        self.assertEqual(len(y), 10_000)
        self.assertLess(np.max(np.abs(y - x[5000:15000])), 0.01)
        meta = recorder.read_sidecar(out)
        self.assertAlmostEqual(meta["duration_s"], 1.0)
        self.assertEqual(meta["start_unix"], WHEN.timestamp() + 0.5)
        with self.assertRaises(ValueError):
            recorder.trim(path, 1.5, 1.0)

    def test_dropped_chunks_counted_not_blocking(self):
        w = recorder.IQWriter(100e6, 1000, folder=self.dir, threaded=True, max_queue=1)
        with w._lock:  # hold the worker so the queue fills
            for _ in range(10):
                w.write(b"\x80" * 100)
        w.close()
        meta = recorder.read_sidecar(w.path)
        self.assertGreater(meta["dropped_bytes"], 0)
        self.assertEqual(meta["bytes"] + meta["dropped_bytes"], 1000)

    def test_disk_write_failure_fails_closed_without_hanging(self):
        # An ENOSPC on write must mark the recording failed and must not hang close() on a full queue.
        import errno
        import threading

        class FullDisk:
            def write(self, data):
                raise OSError(errno.ENOSPC, "No space left on device")

            def close(self):
                pass

        w = recorder.IQWriter(100e6, 1000, folder=self.dir, threaded=True, max_queue=1)
        with w._lock:            # swap in the failing handle while the worker cannot touch it
            w._fh = FullDisk()
        for _ in range(20):      # more chunks than the queue can hold
            w.write(b"\x80" * 100)
        done = threading.Event()
        threading.Thread(target=lambda: (w.close(), done.set()), daemon=True).start()
        self.assertTrue(done.wait(5), "close() hung on a full queue after a write failure")
        self.assertEqual(w.stopped, "write_error")
        meta = recorder.read_sidecar(w.path)
        self.assertTrue(meta.get("failed"))
        self.assertEqual(meta.get("stopped"), "write_error")
        self.assertEqual(meta["bytes"], 0)  # nothing is counted as written after the failure

    def test_wav_write_read_trim(self):
        rate = 8000
        t = np.arange(rate * 2) / rate
        audio = 0.5 * np.sin(2 * np.pi * 440 * t)
        with recorder.WavWriter(7.1e6, rate, folder=self.dir, now=WHEN) as w:
            w.write(audio[:rate])
            w.write((audio[rate:] * 32767).astype(np.int16))
        self.assertAlmostEqual(w.seconds, 2.0)
        y, r = recorder.read_wav(w.path)
        self.assertEqual(r, rate)
        self.assertLess(np.max(np.abs(y - audio)), 1e-3)
        out = recorder.trim(w.path, 0.5)
        y2, _ = recorder.read_wav(out)
        self.assertEqual(len(y2), int(1.5 * rate))

    def test_listing_and_delete(self):
        self.assertEqual(recorder.list_recordings(self.dir), [])
        path, _ = self.write_iq()
        with recorder.WavWriter(7.1e6, 8000, folder=self.dir, now=WHEN) as w:
            w.write(np.zeros(8000))
        with open(os.path.join(self.dir, "notes.txt"), "w") as fh:
            fh.write("x")
        items = recorder.list_recordings(self.dir)
        kinds = sorted(e["kind"] for e in items)
        self.assertEqual(kinds, ["audio", "iq"])
        iq = next(e for e in items if e["kind"] == "iq")
        self.assertAlmostEqual(iq["seconds"], 2.0)
        audio = next(e for e in items if e["kind"] == "audio")
        self.assertEqual(audio["frequency_hz"], 7.1e6)
        self.assertTrue(recorder.delete_recording(path))
        self.assertFalse(os.path.exists(recorder.sidecar_path(path)))
        self.assertEqual(len(recorder.list_recordings(self.dir)), 1)

    def test_sidecar_missing_or_bad(self):
        os.makedirs(self.dir)
        p = os.path.join(self.dir, "iq-x-100.000MHz.cu8")
        with open(p, "wb") as fh:
            fh.write(bytes([128, 128] * 10))
        with open(recorder.sidecar_path(p), "w") as fh:
            fh.write("{bad")
        self.assertEqual(recorder.read_sidecar(p), {})
        self.assertEqual(len(recorder.read_iq(p)), 10)
        with self.assertRaises(ValueError):
            recorder.read_iq(p, start_s=1)
        e = recorder.list_recordings(self.dir)[0]
        self.assertEqual(e["frequency_hz"], 100e6)
        self.assertIsNone(e["seconds"])


if __name__ == "__main__":
    unittest.main()


# Envelope and replay tests below are converted from Spectral's test/iqtrim and test/iqread scripts.
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.

import subprocess
import wave

import pytest


def _burst_iq(rate, secs, bursts, amp=0.8, noise=0.005, seed=7):
    rng = np.random.default_rng(seed)
    n = int(rate * secs)
    x = (rng.normal(0, noise, n) + 1j * rng.normal(0, noise, n)).astype(np.complex64)
    t = np.arange(n) / rate
    for t0, t1 in bursts:
        on = (t >= t0) & (t < t1)
        x[on] += amp * np.exp(2j * np.pi * 1000 * t[on])
    return x


def _cu8(tmp_path, rate, samples, **kw):
    w = recorder.IQWriter(433.92e6, rate, folder=str(tmp_path), now=WHEN, **kw)
    w.write(recorder.iq_to_cu8(samples))
    return w.close()


def _wav(path, rate, channels, secs, bursts, amp=12000, noise=60):
    rng = np.random.default_rng(7)
    n = int(rate * secs)
    t = np.arange(n) / rate
    v = np.zeros(n)
    for t0, t1 in bursts:
        on = (t >= t0) & (t < t1)
        v[on] = amp * np.sin(2 * np.pi * 1000 * t[on])
    pcm = np.repeat(v[:, None], channels, axis=1) + rng.integers(-noise, noise + 1, (n, channels))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.clip(pcm, -32768, 32767).astype("<i2").tobytes())
    return str(path)


def test_activity_finds_burst_in_cu8(tmp_path):
    path = _cu8(tmp_path, 48000, _burst_iq(48000, 6.0, [(2.0, 2.6)]))
    r = recorder.activity(path)
    assert r["kind"] == "iq" and abs(r["secs"] - 6.0) < 0.01
    assert r["peak"] - r["floor"] > 20
    assert 1.6 <= r["start_s"] <= 2.05 and 2.55 <= r["end_s"] <= 3.0
    assert 0.6 <= r["keep_secs"] <= 1.4 and r["saves_bytes"] > r["keep_bytes"]
    assert len(r["bars"]) == r["slices"]
    lo, hi = int(r["slices"] * 2.0 / 6), int(r["slices"] * 2.6 / 6)
    assert r["bars"][lo + 1:hi - 1].strip() and not r["bars"][:lo - 2].strip()
    assert not r["bars"][hi + 2:].strip()
    assert r["sampled"] is False


def test_activity_wav_iq_and_audio(tmp_path):
    iq = _wav(tmp_path / "iq.wav", 48000, 2, 6.0, [(2.0, 2.6)])
    r = recorder.activity(iq)
    assert r["kind"] == "iq" and r["channels"] == 2
    assert 1.6 <= r["start_s"] <= 2.05 and 2.55 <= r["end_s"] <= 3.0
    audio = _wav(tmp_path / "a.wav", 16000, 1, 4.0, [(3.0, 3.5)])
    r = recorder.activity(audio)
    assert r["kind"] == "audio" and 2.6 <= r["start_s"] <= 3.05


def test_activity_quiet_file(tmp_path):
    path = _cu8(tmp_path, 48000, _burst_iq(48000, 2.0, []))
    r = recorder.activity(path)
    assert r["all_quiet"] and r["keep_secs"] == 0
    with pytest.raises(recorder.Refused):
        recorder.trim_active(path, free_space=lambda d: None)


def test_activity_clamps_and_samples_long_slices(tmp_path, monkeypatch):
    path = _cu8(tmp_path, 48000, _burst_iq(48000, 6.0, [(2.0, 2.6)]))
    r = recorder.activity(path, over=99, pad_ms=99999)
    assert r["over"] == recorder.OVER_MAX and r["pad_ms"] == recorder.PAD_MAX_MS
    r = recorder.activity(path, over=0, pad_ms=-5)
    assert r["over"] == recorder.OVER_MIN and r["pad_ms"] == 0
    monkeypatch.setattr(recorder, "SLICE_BUDGET", 400)
    r = recorder.activity(path)
    assert r["sampled"] and 1.6 <= r["start_s"] <= 2.1 and 2.5 <= r["end_s"] <= 3.0


def test_activity_refuses_bad_input(tmp_path):
    with pytest.raises(recorder.Refused):
        recorder.activity(str(tmp_path / "gone.cu8"))
    bare = tmp_path / "bare.cu8"
    bare.write_bytes(b"\x80" * 100)
    with pytest.raises(recorder.Refused):
        recorder.activity(str(bare))
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"not a wav at all")
    with pytest.raises(recorder.Refused):
        recorder.activity(str(junk))


def test_trim_active_never_overwrites(tmp_path):
    path = _cu8(tmp_path, 48000, _burst_iq(48000, 6.0, [(2.0, 2.6)]))
    before = os.path.getsize(path)
    out1, look = recorder.trim_active(path, free_space=lambda d: None)
    out2, _ = recorder.trim_active(path, free_space=lambda d: None)
    assert out1 != path and out2 not in (path, out1)
    assert os.path.getsize(path) == before
    meta = recorder.read_sidecar(out1)
    assert abs(meta["trim_start_s"] - look["start_s"]) < 0.01
    with pytest.raises(recorder.Refused):
        recorder.trim_active(path, free_space=lambda d: 10)


def test_free_space_guard_stops_writer(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "FREE_CHECK_BYTES", 1000)
    free = {"n": 10**12}
    w = recorder.IQWriter(1e8, 48000, folder=str(tmp_path), now=WHEN, min_free_bytes=10**6,
                          free_space=lambda d: free["n"])
    w.write(b"\x80" * 2000)
    free["n"] = 10
    w.write(b"\x80" * 2000)
    assert w.stopped == "low_disk"
    w.write(b"\x80" * 2000)
    path = w.close()
    assert os.path.getsize(path) == 4000
    meta = recorder.read_sidecar(path)
    assert meta["stopped"] == "low_disk" and meta["complete"]


def test_drops_counted_with_times(tmp_path):
    w = recorder.IQWriter(1e8, 1000, folder=str(tmp_path), now=WHEN, threaded=True, max_queue=1,
                          free_space=None)
    import threading
    gate = threading.Event()
    real = w._write_now

    def slow(data):
        gate.wait(5)
        real(data)
    w._write_now = slow  # hold the worker so the queue fills
    for _ in range(5):
        w.write(b"\x80" * 100)
    gate.set()
    path = w.close()
    meta = recorder.read_sidecar(path)
    assert meta["dropped_bytes"] > 0
    assert sum(d[1] for d in meta["drops"]) == meta["dropped_bytes"]
    assert meta["bytes"] + meta["dropped_bytes"] == 500


def test_interrupted_and_recover(tmp_path):
    w = recorder.IQWriter(1e8, 1000, folder=str(tmp_path), now=WHEN, free_space=None)
    w.write(b"\x80" * 2001)
    w._fh.flush()  # simulate the process dying: no close
    path = w.path
    entry = recorder.list_recordings(str(tmp_path), now=os.path.getmtime(path) + 60)[0]
    assert entry["interrupted"] and abs(entry["seconds"] - 1.0005) < 1e-6
    assert not recorder.list_recordings(str(tmp_path), now=os.path.getmtime(path))[0]["interrupted"]
    meta = recorder.recover(path)
    assert meta["complete"] and meta["recovered"] and meta["bytes"] == 2000
    assert os.path.getsize(path) == 2000
    w._fh.close()


class _Done:
    def __init__(self, out="", err=""):
        self.stdout, self.stderr, self.returncode = out, err, 0


def test_replay_433_two_passes(tmp_path):
    path = _cu8(tmp_path, 250000, _burst_iq(250000, 0.2, []))
    calls = []

    def runner(cmd, **kw):
        calls.append((cmd, kw))
        assert os.path.exists(os.path.join(kw["cwd"], cmd[2]))
        if "-A" in cmd:
            return _Done(err="Detected OOK package\nAnalyzing pulses...\nDetected OOK package\n")
        line = '{"time":"x","model":"Nice-Flor","id":7,"rssi":-3}'
        return _Done(out=f"banner\n{line}\n{line}\nnot json\n")

    r = recorder.replay_433(path, runner=runner, which=lambda n: "/usr/bin/rtl_433")
    assert len(calls) == 2
    assert calls[0][0][:3] == ["/usr/bin/rtl_433", "-r", "rec_433.92M_250k.cu8"]
    assert "-R" in calls[0][0] and "-F" in calls[1][0]
    assert r["packages"] == 2
    assert r["named"] == [{"model": "Nice-Flor", "id": 7, "count": 2}]
    assert "Nice-Flor" in r["summary"]
    assert not os.path.exists(calls[0][1]["cwd"])


def test_replay_433_refusals(tmp_path, monkeypatch):
    path = _cu8(tmp_path, 250000, _burst_iq(250000, 0.2, []))
    with pytest.raises(recorder.Refused):
        recorder.replay_433(path, which=lambda n: None)
    monkeypatch.setattr(recorder, "REPLAY_MAX_SECS", 0.1)
    with pytest.raises(recorder.Refused):
        recorder.replay_433(path, which=lambda n: "rtl_433", runner=lambda *a, **k: _Done())

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("rtl_433", 1)
    monkeypatch.setattr(recorder, "REPLAY_MAX_SECS", 180.0)
    with pytest.raises(recorder.Refused):
        recorder.replay_433(path, which=lambda n: "rtl_433", runner=boom)
