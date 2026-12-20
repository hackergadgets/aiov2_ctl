"""Decoder runners: argv lists, frequency validation, parsers, privacy and the SDR lock, all mocked."""
import json
import subprocess

import pytest

from ops_agent import decoders as d


def test_validate_mhz_refuses_injection():
    assert d.validate_mhz("404.1", d.SONDE_BAND) == 404.1
    for bad in ("404.1; rm -rf ~", "404.1 $(id)", "404M", "", "399.0", True, None):
        with pytest.raises(ValueError):
            d.validate_mhz(bad, d.SONDE_BAND)


def test_sonde_pipeline_is_argv_lists():
    pipe = d.sonde_command("403.5", "rs41")
    assert all(isinstance(a, list) and all(isinstance(x, str) for x in a) for a in pipe)
    assert pipe[0][:1] == ["rtl_fm"] and "403.5000M" in pipe[0]
    assert pipe[2] == ["rs41mod", "--ptu", "-vx"]
    with pytest.raises(ValueError):
        d.sonde_command("403.5", "bash")


def test_european_defaults():
    a = d.acars_command()[0]
    assert a[0] == "acarsdec" and "131.725" in a and "131.550" not in a
    v = d.vdl2_command()[0]
    assert {"136975000", "136875000", "136775000", "136725000"} <= set(v)
    assert "131.550" in d.acars_command(region="na")[0]
    with pytest.raises(ValueError):
        d.acars_command(channels_mhz=(129.0, 136.0))


def test_pager_command():
    rtl, mm = d.pager_command(153.35, flex=True)
    assert "22050" in rtl and mm[0] == "multimon-ng" and "POCSAG1200" in mm and "FLEX" in mm


def test_parse_acars_and_vdl2():
    ev = d.parse_acars(json.dumps({"timestamp": 1.0, "freq": 131.725, "flight": "BA1234", "tail": ".G-EUPT",
                                   "label": "H1", "text": "HELLO"}))
    assert ev["reg"] == "G-EUPT" and ev["flight"] == "BA1234"
    assert d.parse_acars("not json") is None
    line = json.dumps({"vdl2": {"freq": 136975000, "t": {"sec": 5}, "avlc": {
        "src": {"addr": "4CA123", "type": "Aircraft"}, "dst": {"addr": "1234"},
        "acars": {"flight": "EI123", "reg": ".EI-ABC", "label": "_d", "msg_text": ""}}}})
    ev = d.parse_vdl2(line)
    assert ev["freq_mhz"] == 136.975 and ev["src"] == "4CA123" and ev["reg"] == "EI-ABC"


def test_parse_sonde_text_and_json():
    line = ("[ 4321] (S1234567) Fri 2026-12-18 11:22:33.000  lat: 53.12345  lon: -1.54321  alt: 12345.67  "
            "vH:  9.1  D: 251.3  vV: 5.2  T=-45.2C  RH=12%")
    ev = d.parse_sonde(line)
    assert ev["serial"] == "S1234567" and ev["lat"] == 53.12345 and ev["lon"] == -1.54321
    assert ev["alt"] == 12345.67 and ev["temp_c"] == -45.2 and ev["humidity"] == 12.0
    assert d.parse_sonde("[ 1] (S1234567) no fix") is None
    ev = d.parse_sonde('{"id": "S1", "lat": 53.0, "lon": -1.0, "alt": 100}')
    assert ev["serial"] == "S1"


def test_pager_privacy_and_split():
    text = "POCSAG1200: Address: 1234567  Function: 3  Alpha:   SECRET TEXTPOCSAG512: Address: 42  Function: 0"
    parts = d.split_multimon(text)
    assert len(parts) == 2
    ev = d.parse_pager(parts[0])
    assert ev["address"] == 1234567 and ev["length"] == 11 and "text" not in ev
    assert d.parse_pager(parts[0], keep_text=True)["text"] == "SECRET TEXT"
    assert d.parse_pager(parts[1])["type"] == "tone"
    ev = d.parse_pager("FLEX: 2026-12-18 1600/2/K/A 07.027 [001234567] ALN hello")
    assert ev["address"] == 1234567 and ev["length"] == 5


class FakeProc:
    def __init__(self, lines=()):
        import io
        self.stdout = io.StringIO("".join(lines))
        self.done = False

    def poll(self):
        return 0 if self.done else None

    def terminate(self):
        self.done = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.done = True


def _run(ps=""):
    return lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=ps)


def test_runner_refuses_missing_and_busy(monkeypatch, tmp_path):
    monkeypatch.setattr("ops_agent.acars_setup.local_binary", lambda: None)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    r = d.DecoderRunner(d.acars(), which=lambda p: None, run=_run())
    assert r.start() == (False, "Not installed: acarsdec")
    r = d.DecoderRunner(d.acars(), which=lambda p: "/x", run=_run("readsb\n"))
    ok, msg = r.start()
    assert not ok and "readsb" in msg


def test_take_lock_fails_closed_on_open_error(monkeypatch, tmp_path):
    import os
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    r = d.DecoderRunner(d.acars(), which=lambda p: "/x", run=_run())
    monkeypatch.setattr(os, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
    assert r._take_lock() is False and r.lock_fd is None


class ExitedProc(FakeProc):
    def poll(self):
        return 0                  # reports the process has exited cleanly


def test_decoder_exit_releases_lock(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    # Check ownership while starting each stage. The reader can finish and
    # release the lock before start() returns, especially with StringIO.
    locked = []

    def popen(argv, **kw):
        locked.append(r.lock_fd is not None)
        return ExitedProc(["POCSAG1200: Address: 99  Function: 1  Alpha:   hi\n"]
                          if argv[0] == "multimon-ng" else [])
    r = d.DecoderRunner(d.pager(153.35), popen=popen, which=lambda p: "/x", run=_run())
    assert r.start()[0]
    assert locked == [True, True]
    r.thread.join(1)
    assert not r.thread.is_alive() and r.status == "Stopped"
    assert r.lock_fd is None and not r.procs    # pipeline torn down and lock freed on exit


def test_runner_lock_pipeline_and_events(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    started = []

    def popen(argv, **kw):
        assert isinstance(argv, list) and "shell" not in kw
        started.append(argv)
        return FakeProc(["POCSAG1200: Address: 99  Function: 1  Alpha:   hi\n"] if argv[0] == "multimon-ng" else [])
    got = []
    r = d.DecoderRunner(d.pager(153.35), on_event=got.append, popen=popen, which=lambda p: "/x", run=_run())
    assert r.start()[0]
    r.thread.join(1)
    assert [a[0] for a in started] == ["rtl_fm", "multimon-ng"]
    assert got and got[0]["address"] == 99 and "text" not in got[0]
    other = d.DecoderRunner(d.acars(), popen=popen, which=lambda p: "/x", run=_run())
    assert other.start() == (False, "Busy: another screen has the dongle")
    r.stop()
    assert r.lock_fd is None and other.start()[0]
    other.stop()


@pytest.mark.parametrize("source", ["path", "local", "missing"])
@pytest.mark.parametrize("program", ["rs41mod", "dumpvdl2", "acarsdec"])
def test_runner_resolves_once_without_changing_commands(monkeypatch, tmp_path, source, program):
    if program == "rs41mod":
        from ops_agent import rs41_setup as setup
        decoder = d.sonde(403.5)
        expected = d.sonde_command(403.5)
    elif program == "dumpvdl2":
        from ops_agent import vdl2_setup as setup
        decoder = d.vdl2()
        expected = d.vdl2_command()
    else:
        from ops_agent import acars_setup as setup
        decoder = d.acars()
        expected = d.acars_command()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    local = str(tmp_path / "local build" / program)
    lookups, started = [], []

    def which(name):
        return None if name == program and source != "path" else "/system/" + name

    def lookup():
        lookups.append(True)
        return local if source == "local" else None

    def popen(argv, **kw):
        started.append(argv)
        return ExitedProc()

    monkeypatch.setattr(setup, "local_binary", lookup)
    assert decoder.missing(which) == ([program] if source == "missing" else [])
    lookups.clear()
    runner = d.DecoderRunner(decoder, popen=popen, which=which, run=_run())
    ok, message = runner.start()
    assert lookups == ([] if source == "path" else [True])
    assert decoder.pipeline == expected
    if source == "missing":
        assert not ok and message == f"Not installed: {program}"
        assert not started and runner.lock_fd is None
    else:
        assert ok
        runner.thread.join(1)
        if source == "local":
            expected[-1][0] = local
        assert started == expected
        assert not runner.thread.is_alive() and runner.lock_fd is None
