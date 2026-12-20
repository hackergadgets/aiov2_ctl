"""rtl_433 sensor screen backend: parsing, grouping, ageing, the name and pin store, and the runner
with rtl_433 and ps mocked."""
import io
import json
import os
import time

from ops_agent import sensors433 as s

LINES = [
    "rtl_433 version 23.11 branch  at 202311281352",
    '{"time":"2026-12-18 10:00:00","model":"Nexus-TH","id":211,"channel":1,"battery_ok":1,'
    '"temperature_C":21.4,"humidity":48,"rssi":-7.2}',
    '{"time":"2026-12-18 10:00:30","model":"Nexus-TH","id":211,"channel":2,"temperature_C":5.0}',
    '{"time":"2026-12-18 10:01:00","model":"Nexus-TH","id":211,"channel":1,"temperature_C":21.6,'
    '"humidity":47}',
    '{"time":"2026-12-18 10:01:05","model":"Schrader-EG53MA4","id":"00ABCDEF","pressure_kPa":230.0}',
    "{broken",
    '{"no_model":true}',
    "",
]


def tracker(tmp_path, **kw):
    return s.SensorTracker(store=s.SensorStore(str(tmp_path / "store.json")), **kw)


def test_parse_and_group(tmp_path):
    t = tracker(tmp_path)
    for i, line in enumerate(LINES):
        t.add_line(line, now=1000 + i)
    assert set(t.devices) == {"Nexus-TH|211|1", "Nexus-TH|211|2", "Schrader-EG53MA4|00ABCDEF|"}
    d = t.devices["Nexus-TH|211|1"]
    assert d.count == 2 and d.last["temperature_C"] == 21.6 and d.last["battery_ok"] == 1
    assert d.rssi == -7.2 and "time" not in d.last and "model" not in d.last
    assert d.series("temperature_C") == [(1001, 21.4), (1003, 21.6)]


def test_history_capped(tmp_path):
    t = tracker(tmp_path, history_len=5)
    for i in range(20):
        t.add_reading({"model": "X", "id": 1, "temperature_C": i}, now=i)
    assert len(t.devices["X|1|"].history) == 5
    assert t.devices["X|1|"].count == 20


def test_age_out_keeps_pinned(tmp_path):
    t = tracker(tmp_path, age_out_s=60)
    t.add_reading({"model": "A", "id": 1}, now=0)
    t.add_reading({"model": "B", "id": 2}, now=0)
    t.store.set_pinned("B|2|", True)
    assert t.age_out(now=61) == ["A|1|"]
    assert list(t.devices) == ["B|2|"]


def test_max_devices_drops_oldest_unpinned(tmp_path):
    t = tracker(tmp_path, max_devices=2)
    t.store.set_pinned("P|0|", True)
    t.add_reading({"model": "P", "id": 0}, now=0)
    t.add_reading({"model": "A", "id": 1}, now=1)
    t.add_reading({"model": "B", "id": 2}, now=2)
    assert set(t.devices) == {"P|0|", "B|2|"}


def test_store_round_trip_and_rows(tmp_path):
    path = str(tmp_path / "sub" / "store.json")
    store = s.SensorStore(path)
    store.set_name("Nexus-TH|211|1", "Garden")
    store.set_pinned("Nexus-TH|211|1", True)
    assert not os.path.exists(path + ".tmp")
    again = s.SensorStore(path)
    assert again.names == {"Nexus-TH|211|1": "Garden"} and again.pinned == {"Nexus-TH|211|1"}
    t = s.SensorTracker(store=again)
    for i, line in enumerate(LINES):
        t.add_line(line, now=1000 + i)
    rows = t.rows(now=1010)
    assert rows[0]["name"] == "Garden" and rows[0]["pinned"]
    assert "Temperature 21.6 °C" in rows[0]["values"] and "Battery OK" in rows[0]["values"]
    assert rows[1]["model"] == "Schrader-EG53MA4"      # most recent unpinned next
    assert t.name("Nexus-TH|211|2") == "Nexus-TH 211 ch2"
    store.set_name("Nexus-TH|211|1", "")
    assert "Nexus-TH|211|1" not in s.SensorStore(path).names


def test_store_ignores_bad_file(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("[1,2")
    assert s.SensorStore(str(p)).names == {}


def test_command_and_conflicts():
    assert s.rtl433_command() == ["rtl_433", "-F", "json", "-M", "level", "-M", "protocol",
                                  "-f", "433.920M"]
    argv = s.rtl433_command((433.92, 868.3), ppm=3, gain_db=40, hop_s=20)
    assert argv[-6:] == ["-H", "20", "-p", "3", "-g", "40.0"]
    assert s.detect_conflicts("bash\nreadsb\nrtl_sdr\nreadsb\n") == ["readsb", "rtl_sdr"]


def test_868_sample_rates():
    # Rules from Spectral (Stephen Paul), values from rtl_433's help text.
    assert s.sample_rate_for(433.92) is None
    assert s.sample_rate_for(868.95) == "1200k"
    assert s.sample_rate_for(868.3) == "1000k"
    assert s.sample_rate_for(868.0) == "1024k"
    assert s.sample_rate_for(915.0) == "1024k"
    argv = s.rtl433_command((868.95,))
    assert argv[argv.index("-s") + 1] == "1200k"
    assert "-s" not in s.rtl433_command((433.92, 315.0))
    hop = s.rtl433_command((433.92, 868.3, 868.95), hop_s=30)
    assert hop[hop.index("-s") + 1] == "1200k"   # widest needed wins
    assert s.sample_rate_for_all((433.92, 868.3)) == "1000k"
    assert s.is_wmbus(868.95) and s.is_wmbus(868.3) and not s.is_wmbus(868.0)


def test_band_presets_uk_first():
    mhz = [m for m, _ in s.BAND_PRESETS]
    assert mhz[0] == s.DEFAULT_FREQ_MHZ == 433.92
    assert {868.0, 868.95, 868.3, 315.0, 915.0} <= set(mhz)
    for _, label in s.BAND_PRESETS:
        assert "\u2014" not in label and "\u2013" not in label


def test_nested_values_skipped():
    vals = s.reading_values({"model": "X", "temperature_C": 20.5, "data": {"a": 1}, "codes": [1, 2]})
    assert vals == {"temperature_C": 20.5}


class FakeProc:
    def __init__(self, out, err="", code=0):
        self.stdout = io.StringIO(out)
        self.stderr = io.StringIO(err)
        self.stdin = None
        self.pid = 1
        self.code = code
        self.terminated = False

    def poll(self):
        return self.code if self.stdout.tell() == len(self.stdout.getvalue()) else None

    def wait(self, timeout=None):
        return self.code

    def terminate(self):
        self.terminated = True


class Ps:
    def __init__(self, out=""):
        self.stdout = out


def runner(tmp_path, monkeypatch, proc, ps=""):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    from ops_agent import sdr
    monkeypatch.setattr(sdr, "load_rf_gain", lambda: ("auto", 49.6))
    monkeypatch.setattr(sdr, "load_ppm", lambda: 0)
    calls = []

    def popen(argv, **kw):
        calls.append(argv)
        return proc
    return s.Rtl433Runner(tracker(tmp_path), popen=popen, run=lambda *a, **k: Ps(ps)), calls


def test_runner_feeds_tracker(tmp_path, monkeypatch):
    r, calls = runner(tmp_path, monkeypatch, FakeProc("\n".join(LINES) + "\n"))
    ok, msg = r.start()
    assert ok and "433.92 MHz" in msg and calls[0][:3] == ["rtl_433", "-F", "json"]
    r.thread.join(2)
    assert len(r.tracker.devices) == 3
    r.stop()
    assert r.status == "Stopped" and r.lock_fd is None


def test_runner_refuses_when_busy(tmp_path, monkeypatch):
    r, calls = runner(tmp_path, monkeypatch, FakeProc(""), ps="readsb\n")
    ok, msg = r.start()
    assert not ok and "readsb" in msg and not calls


def test_runner_lock_blocks_second(tmp_path, monkeypatch):
    first, _ = runner(tmp_path, monkeypatch, FakeProc(""))
    assert first._take_lock()
    second, calls = runner(tmp_path, monkeypatch, FakeProc(""))
    ok, msg = second.start()
    assert not ok and "another sensor screen" in msg and not calls
    first._drop_lock()


def test_runner_explains_exit(tmp_path, monkeypatch):
    from ops_agent import sdr
    monkeypatch.setattr(sdr, "dvb_driver_loaded", lambda: False)
    r, _ = runner(tmp_path, monkeypatch, FakeProc("", err="usb_claim_interface error -6\n", code=1))
    r._stderr_tail.append("usb_claim_interface error -6")
    r.start()
    r.thread.join(2)
    assert r.error_kind == "busy" and "busy" in r.status.lower()


def test_take_lock_fails_closed_on_open_error(tmp_path, monkeypatch):
    r, _ = runner(tmp_path, monkeypatch, FakeProc(""))
    monkeypatch.setattr(s.os, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
    assert r._take_lock() is False and r.lock_fd is None


def test_clean_exit_releases_lock(tmp_path, monkeypatch):
    r, _ = runner(tmp_path, monkeypatch, FakeProc("", code=0))
    ok, _ = r.start()
    assert ok
    r.thread.join(2)
    assert r.lock_fd is None          # the dongle lock is freed even on a clean exit, so a restart can relock


def test_runner_missing_binary(tmp_path, monkeypatch):
    r, _ = runner(tmp_path, monkeypatch, None)

    def boom(argv, **kw):
        raise FileNotFoundError
    r.popen = boom
    ok, msg = r.start()
    assert not ok and "apt install rtl-433" in msg and r.lock_fd is None


def test_other_window_pin_does_not_erase_newer_name(tmp_path):
    path = str(tmp_path / "store.json")
    first, other = s.SensorStore(path), s.SensorStore(path)
    key = "Nexus-TH|211|1"
    assert first.set_name(key, "Garden")
    assert other.set_pinned(key, True)
    assert s.SensorStore(path).names == {key: "Garden"}
    assert first.set_name(key, "Shed")
    assert s.SensorStore(path).pinned == {key}
    assert other.set_pinned(key, False)
    assert s.SensorStore(path).names == {key: "Shed"}


def test_store_keeps_damaged_file_and_session_edits(tmp_path):
    path = tmp_path / "store.json"
    damaged = b'{"names":{"B|2|":"Kitchen"},"pinned":['
    path.write_bytes(damaged)
    store = s.SensorStore(str(path))
    assert not store.set_name("A|1|", "Garden")
    assert not store.set_pinned("A|1|", True)
    assert store.names == {"A|1|": "Garden"} and store.pinned == {"A|1|"}
    assert path.read_bytes() == damaged


def test_store_staging_is_private_and_failed_sync_keeps_saved_names(tmp_path, monkeypatch):
    path = tmp_path / "store.json"
    unrelated = tmp_path / "unrelated"
    unrelated.write_text("untouched")
    (tmp_path / "store.json.tmp").symlink_to(unrelated)
    store = s.SensorStore(str(path))
    assert store.set_name("A|1|", "Garden")
    assert unrelated.read_text() == "untouched"
    assert path.is_file() and not path.is_symlink() and path.stat().st_mode & 0o777 == 0o600

    def full(_fd):
        raise OSError("storage full")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", full)
        assert not store.set_pinned("A|1|", True)
    assert not s.SensorStore(path).pinned
    assert store.set_name("B|2|", "Shed")
    assert s.SensorStore(path).pinned == {"A|1|"}
    assert s.SensorStore(path).names == {"A|1|": "Garden", "B|2|": "Shed"}


def test_busy_store_leaves_pending_pin_for_retry(tmp_path):
    import fcntl

    path = tmp_path / "store.json"
    store = s.SensorStore(path)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert not store.set_pinned("A|1|", True)
        assert not path.exists()
    finally:
        os.close(fd)
    assert store.save()
    assert s.SensorStore(path).pinned == {"A|1|"}


def test_retry_respects_newer_rename_and_removal(tmp_path, monkeypatch):
    path = tmp_path / "store.json"
    first = s.SensorStore(path)
    key, second = "A|1|", "B|2|"
    assert first.set_name(key, "Garden")
    assert first.set_name(second, "Desk")
    other = s.SensorStore(path)
    with monkeypatch.context() as patch:
        patch.setattr(first, "save", lambda: False)
        assert not first.set_name(key, "")
        assert not first.set_name(second, "Window")
    assert other.set_name(key, "Balcony")
    assert other.set_name(second, "")
    assert first.set_pinned(key, True)
    saved = s.SensorStore(path)
    assert saved.names == first.names == {key: "Balcony"}
    assert saved.pinned == {key}
    assert first.save_conflict
    assert first.set_name(key, "Patio")
    assert not first.save_conflict
    assert s.SensorStore(path).names == {key: "Patio"}


def test_cancelled_pending_pin_does_not_undo_another_window(tmp_path, monkeypatch):
    path = tmp_path / "store.json"
    first, other = s.SensorStore(path), s.SensorStore(path)
    key = "A|1|"
    with monkeypatch.context() as patch:
        patch.setattr(first, "save", lambda: False)
        assert not first.set_pinned(key, True)
        assert not first.set_pinned(key, False)
    assert other.set_pinned(key, True)
    assert first.set_name(key, "Garden")
    assert s.SensorStore(path).pinned == first.pinned == {key}
    assert first.save_conflict
