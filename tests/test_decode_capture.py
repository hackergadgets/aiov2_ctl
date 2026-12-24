"""Scheduled decoders (#480): a stand-in decoder process, a fake clock and temporary folders. No receiver."""
import os
import stat
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import capture_schedule as cs, cli_decode, decode_capture as dc

NOW = 1760000000


@pytest.fixture
def folder(tmp_path, monkeypatch):
    path = tmp_path / "recordings"
    monkeypatch.setattr(dc, "default_roots", lambda: {"recordings": (str(path),)})
    return path


@pytest.fixture
def stand_in(folder, monkeypatch):
    """Run this script in place of the decoder; the returned list has each argument list asked for."""
    script, seen = ["print('[]')"], []
    popen = dc.subprocess.Popen

    def start(argv, **kw):
        seen.append(argv)
        return popen([sys.executable, "-c", script[0]], **kw)

    monkeypatch.setattr(dc.subprocess, "Popen", start)
    return script, seen


def runner(tmp_path, decoder="ais", freq=0, seconds=600):
    schedule = cs.Schedule(str(tmp_path / "jobs.json"))
    job = schedule.add(cs.make_job("decoder", freq, NOW, NOW + seconds, decoder=decoder), NOW)
    run = cs.Runner(schedule, Mock(), wake=Mock())
    run.meteor_ready = True
    return run, job


def settle(run, at=NOW + 1, limit=10):
    end = time.monotonic() + limit
    while run.meteor and time.monotonic() < end:
        run.step(None, at)
        time.sleep(0.02)
    assert not run.meteor


def test_every_decode_kind_can_be_scheduled_and_saved(tmp_path):
    assert set(dc.NAMES) == set(cli_decode.KINDS)
    schedule = cs.Schedule(str(tmp_path / "jobs.json"))
    for i, kind in enumerate(sorted(cli_decode.KINDS)):
        start = NOW + i * 1000
        schedule.add(cs.make_job("decoder", dc.default_mhz(kind), start, start + 60, decoder=kind), NOW)
    again = cs.Schedule(schedule.path).list()
    assert [j.decoder for j in again] == sorted(cli_decode.KINDS)
    ais = next(j for j in again if j.decoder == "ais")
    assert ais.freq_mhz == 0 and "0.000" not in cs.describe(ais) and "AIS ships" in cs.describe(ais)


@pytest.mark.parametrize("decoder, freq, seconds, words", [
    ("nope", 0, 60, "Unknown"), ("", 0, 60, "Unknown"), ("tetra", 390, 200, "3 minutes"),
    ("ais", 0, 3601, "60 minutes"), ("vor", 0, 60, "range"), ("vor", 5000, 60, "range")])
def test_bad_decoder_jobs_are_refused(decoder, freq, seconds, words):
    with pytest.raises(cs.ScheduleError, match=words):
        cs.make_job("decoder", freq, NOW, NOW + seconds, decoder=decoder)
    with pytest.raises(cs.ScheduleError):
        cs.make_job("iq", 100, NOW, NOW + 60, decoder="ais")


def test_a_run_saves_private_readings(tmp_path, folder, stand_in):
    script, seen = stand_in
    script[0] = "print('[{\"mmsi\": 1}]')"
    run, job = runner(tmp_path, "vor", 113.5)
    run.step(Mock(), NOW)                              # the SDR screen has the receiver: nothing is taken from it
    assert not seen and job.state == "pending"
    run.step(None, NOW + 2)
    assert seen[0][-6:] == ["vor", "--seconds", "598", "--json", "--mhz", "113.500000"]
    settle(run)
    job = run.schedule.get(job.id)
    assert job.state == "done" and "saved" in job.note and "mmsi" in open(job.path).read()
    assert stat.S_IMODE(os.stat(job.path).st_mode) == 0o600
    run.notify.assert_called_once_with("VOR bearing capture finished", job.note, "good")


def test_a_quiet_run_is_done_and_says_so(tmp_path, stand_in):
    run, job = runner(tmp_path)
    run.step(None, NOW)
    settle(run)
    job = run.schedule.get(job.id)
    assert job.state == "done" and "heard nothing" in job.note
    assert run.notify.call_args.args[2] == "warn"


def test_a_busy_receiver_fails_with_the_decoders_own_words(tmp_path, folder, stand_in):
    stand_in[0][0] = "import sys; print('Busy: another SDR screen has the dongle', file=sys.stderr); sys.exit(4)"
    run, job = runner(tmp_path)
    run.step(None, NOW)
    settle(run)
    job = run.schedule.get(job.id)
    assert job.state == "failed" and job.note == "Busy: another SDR screen has the dongle"
    assert list(folder.iterdir()) == []                # no empty file is left behind


@pytest.mark.parametrize("reason", ["remove", "power", "quit", "overrun"])
def test_every_early_stop_interrupts_and_cleans_up(tmp_path, folder, stand_in, reason):
    mark, ready = tmp_path / "closed", tmp_path / "ready"
    stand_in[0][0] = ("import time, pathlib\ntry:\n pathlib.Path(%r).touch(); time.sleep(600)\n"
                      "except KeyboardInterrupt:\n pathlib.Path(%r).touch()" % (str(ready), str(mark)))
    run, job = runner(tmp_path)
    run.step(None, NOW)
    proc = run.meteor[1].proc
    until = time.monotonic() + 60
    while not ready.exists() and time.monotonic() < until:
        time.sleep(0.02)                               # its interrupt handler is in place
    if reason == "remove":
        run.finish(None, job, "Removed while recording.")
    elif reason == "power":
        run.meteor_ready = False
        run.step(None, NOW + 1)
    elif reason == "quit":
        run.stop_meteor("App closed during the capture.")
    else:
        run.step(None, job.stop_ts + 5)                # still working through what it heard
        assert run.meteor and proc.poll() is None
        run.step(None, job.stop_ts + dc.FINISH_S)
    assert not run.meteor and proc.poll() is not None and mark.exists()
    assert run.schedule.get(job.id).state == "failed" and list(folder.iterdir()) == []


def test_a_clock_set_back_cannot_keep_the_receiver(tmp_path, stand_in):
    stand_in[0][0] = "import time; time.sleep(60)"
    run, job = runner(tmp_path)
    clock = [0.0]
    run.mono = lambda: clock[0]
    run.step(None, NOW)
    clock[0] = 600 + dc.FINISH_S
    run.step(None, NOW - 3600)
    assert not run.meteor and run.schedule.get(job.id).state == "failed"


def test_a_job_left_running_by_a_closed_app_is_marked_interrupted(tmp_path):
    run, job = runner(tmp_path)
    run.schedule.mark_running(job.id, "/gone.json")
    run.step(None, NOW + 5)
    assert run.schedule.get(job.id).state == "failed"


def test_real_command_starts_and_reports_a_missing_tool(folder, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    run = dc.Decode("sensors", 0, 5)
    assert run.proc.wait(30) == cli_decode.EXIT_MISSING_TOOL
    assert "rtl_433 not found" in run.reason() and not run.heard()
    run.stop()


def test_dialog_adds_a_decoder(tmp_path, monkeypatch):
    qt = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import sdr_panel
    app = qt.QApplication.instance() or qt.QApplication([])
    schedule = cs.Schedule(str(tmp_path / "schedule"))
    monkeypatch.setattr(cs, "Schedule", lambda: schedule)
    panel, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark", res_held={}), qt.QCheckBox)
    panel.sched_timer.stop()
    missing = [["AIS-catcher"]]
    monkeypatch.setattr(cli_decode, "missing_tools", lambda kind: missing[0])

    def exercise(dialog):
        assert dialog.decoder.isHidden()
        dialog.kind.setCurrentIndex(dialog.kind.findData("decoder"))
        assert not dialog.decoder.isHidden()
        dialog.decoder.setCurrentIndex(dialog.decoder.findData("tetra"))
        assert dialog.length.maximum() == 3 and "390 MHz" in dialog.status.text()
        dialog.decoder.setCurrentIndex(dialog.decoder.findData("ais"))
        assert dialog.length.value() == 10             # a shorter limit passed over does not stick
        assert dialog.length.maximum() == 60 and "own channels" in dialog.status.text()
        dialog.add_tuned()
        assert "needs AIS-catcher" in dialog.status.text() and not schedule.list()
        missing[0] = []
        dialog.add_tuned()
        assert [j.decoder for j in schedule.list()] == ["ais"] and "Release idle SDR" in dialog.status.text()
        dialog.decoder.setCurrentIndex(dialog.decoder.findData("vor"))
        panel.sdr = Mock(pending_freq=None, freq_mhz=114.1)
        dialog.start_in.setValue(60)
        dialog.add_tuned()
        assert schedule.list()[1].freq_mhz == 114.1
        panel.sdr = None

    monkeypatch.setattr(qt.QDialog, "exec", exercise)
    panel.open_schedule()
    panel.close()
    app.processEvents()
