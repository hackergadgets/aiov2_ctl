"""Synthetic orbit, mock decoder and mock receiver only."""
from pathlib import Path
from unittest.mock import Mock

import pytest

from ops_agent import capture_schedule as cs, meteor_capture as meteor, satlib
from ops_gui import satpass_panel

NOW = 1760000000


@pytest.fixture
def setup(tmp_path, monkeypatch):
    schedule = cs.Schedule(str(tmp_path / "captures.json"))
    job = schedule.add(cs.make_job("meteor", 137.9, NOW, NOW + 600), NOW)
    notify = Mock()
    runner = cs.Runner(schedule, notify, wake=Mock())
    runner.meteor_ready = True
    decoder = Mock(path=str(tmp_path / "pictures"))
    decoder.exited.return_value = None
    monkeypatch.setattr(meteor, "Meteor", Mock(return_value=decoder))
    return runner, job, decoder


def test_cached_orbits_and_padded_pass(tmp_path, monkeypatch):
    path = tmp_path / "weather.tle"
    monkeypatch.setattr(satlib, "TLE_FILE", str(path))
    assert not satpass_panel.cached_meteor(NOW)
    tle = satlib.made_up_tle("Meteor-M2 4", 59051, NOW)
    path.write_text("\n".join(tle))
    assert satpass_panel.cached_meteor(NOW) == [tle]
    assert not satpass_panel.cached_meteor(NOW + 3 * 86400)
    schedule = cs.Schedule(str(tmp_path / "jobs"))
    p = dict(norad=59051, sat=tle[0], aos=NOW + 100, los=NOW + 700, id="weather")
    monkeypatch.setattr(meteor.shutil, "which", lambda tool: tool)
    assert satpass_panel.schedule_pass(schedule, p, NOW, "meteor")[0]
    job, = schedule.list()
    assert (job.start_ts, job.stop_ts, job.freq_mhz) == (NOW + 40, NOW + 760, 137.9)
    for freq, seconds in [(140, 10), (137.9, 1801), (137.9, 0)]:
        with pytest.raises(cs.ScheduleError):
            cs.make_job("meteor", freq, NOW, NOW + seconds)


@pytest.mark.parametrize("missing", ["timeout", "nice", "satdump"])
def test_missing_meteor_tool_still_allows_iq(tmp_path, monkeypatch, missing):
    monkeypatch.setattr(meteor.shutil, "which", lambda tool: None if tool == missing else tool)
    schedule = cs.Schedule(str(tmp_path / "jobs"))
    p = dict(norad=59051, sat="Meteor-M2 4", aos=NOW + 100, los=NOW + 700, id="weather")
    ok, message = satpass_panel.schedule_pass(schedule, p, NOW, "meteor")
    assert not ok and missing in message and "I/Q" in message
    assert not (tmp_path / "jobs").exists()
    assert satpass_panel.schedule_pass(schedule, p, NOW, "iq")[0]


def test_never_displaces_receiver_and_stops_at_deadline(setup):
    runner, job, decoder = setup
    runner.step(Mock(), NOW)
    runner.meteor_ready = False
    runner.step(None, NOW + 1)
    runner.meteor_ready = True
    runner.block_start = True
    runner.step(None, NOW + 2)
    meteor.Meteor.assert_not_called()
    runner.wake.assert_not_called()
    runner.block_start = False
    runner.step(None, NOW + 3)
    meteor.Meteor.assert_called_once_with(597)
    assert job.state == "running"
    runner.step(None, job.stop_ts)
    decoder.stop.assert_called_once()
    assert job.state == "done" and "No output" in job.note
    runner.notify.assert_called_once()


@pytest.mark.parametrize("reason", ["exit", "power", "cancel", "corrupt", "removed", "quit", "timeout"])
def test_cleanup(setup, reason):
    runner, job, decoder = setup
    runner.step(None, NOW)
    if reason == "exit":
        decoder.exited.return_value = 1
    elif reason == "timeout":
        decoder.exited.return_value = 124
    elif reason == "power":
        runner.meteor_ready = False
    elif reason == "cancel":
        runner.finish(None, job, "Cancelled")
    elif reason == "quit":
        runner.stop_meteor("Closing")
    elif reason == "removed":
        cs.Schedule(runner.schedule.path).remove(job.id)
    elif reason == "corrupt":
        Path(runner.schedule.path).write_text("broken")
    if reason == "corrupt":
        with pytest.raises(OSError):
            runner.step(None, NOW + 1)
    else:
        runner.step(None, NOW + 1)
    decoder.stop.assert_called_once()
    assert not runner.meteor
    if reason not in ("removed", "corrupt"):
        assert job.state == ("done" if reason == "timeout" else "failed")


def test_save_fails(setup, monkeypatch):
    runner, _, decoder = setup
    monkeypatch.setattr(runner.schedule, "mark_running", Mock(side_effect=OSError("full")))
    with pytest.raises(OSError):
        runner.step(None, NOW)
    decoder.stop.assert_called_once()


@pytest.mark.parametrize("busy", [True, False])
def test_lock_and_external_deadline(tmp_path, monkeypatch, busy):
    monkeypatch.setattr(meteor, "default_roots", lambda: {"satpass": (tmp_path,)})
    monkeypatch.setattr(meteor.shutil, "which", lambda name: name)
    popen = Mock()
    monkeypatch.setattr(meteor.subprocess, "Popen", popen)
    cls = meteor.decoders.DecoderRunner
    monkeypatch.setattr(cls, "_conflicts", lambda self: [])
    monkeypatch.setattr(cls, "_take_lock", lambda self: False if busy else setattr(self, "lock_fd", 42) or True)
    monkeypatch.setattr(cls, "_drop_lock", Mock())
    monkeypatch.setattr(cls, "_read", lambda self: None)
    if busy:
        with pytest.raises(OSError, match="Busy"):
            meteor.Meteor(20)
        popen.assert_not_called()
        assert not list(tmp_path.iterdir())
        return
    popen.return_value.poll.return_value = None
    decoder = meteor.Meteor(.0001)
    argv = popen.call_args.args[0]
    assert argv[:4] == ["timeout", "--signal=INT", "--kill-after=1s", "0.001s"]
    assert "meteor_m2-x_lrpt" in argv and "137900000" in argv
    assert popen.call_args.kwargs["pass_fds"] == (42,)
    (Path(decoder.path) / "image.png").touch()
    decoder.stop()
    popen.return_value.send_signal.assert_called_once()
    cls._drop_lock.assert_called_once()
    assert Path(decoder.path).is_dir()


def test_sdr_dialog_without_receiver(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import sdr_panel
    app = qt.QApplication.instance() or qt.QApplication([])
    schedule = cs.Schedule(str(tmp_path / "schedule"))
    monkeypatch.setattr(cs, "Schedule", lambda: schedule)
    win = SimpleNamespace(theme="dark", res_held={})
    panel, _, _ = sdr_panel.build_panel(win, qt.QCheckBox)
    panel.sched_timer.stop()

    def exercise(dialog):
        dialog.kind.setCurrentIndex(dialog.kind.findData("meteor"))
        assert dialog.length.maximum() == 30
        dialog.add_tuned()
        assert schedule.list()[0].kind == "meteor"
        dialog.remove()
        assert not schedule.list()
        panel.sdr = Mock(iq_recorder=object())
        win.res_held["sdr"] = "SDR"
        dialog.release_idle()
        assert win.res_held["sdr"] == "SDR"
        panel.sdr = None

    monkeypatch.setattr(qt.QDialog, "exec", exercise)
    panel.open_schedule()
    panel.close()
    app.processEvents()


def test_replaced_job_during_decoder_start_is_left_alone(setup):
    runner, job, decoder = setup
    other = cs.Schedule(runner.schedule.path)
    replacement = cs.make_job("audio", 100, NOW + 700, NOW + 800, job_id=job.id)

    def replace_during_start(seconds):
        other.remove(job.id)
        other.add(replacement, NOW)
        return decoder

    meteor.Meteor.side_effect = replace_during_start
    with pytest.raises(OSError, match="changed"):
        runner.step(None, NOW)
    decoder.stop.assert_called_once()
    assert runner.meteor is None
    assert other.list() == [replacement]


@pytest.mark.parametrize("kind", ["metadata", "empty", "hidden", "deep", "link", "folder", "picture"])
def test_pass_notification_requires_a_picture(setup, kind):
    from ops_gui import files_panel

    runner, job, decoder = setup
    root = Path(decoder.path)
    root.mkdir()
    (root / "dataset.json").write_text("{}")
    channel = root / "MSU-MR" / "channel" / "composites"
    channel.mkdir(parents=True)
    picture = channel / "weather.PNG"
    if kind == "link":
        picture.symlink_to(root / "dataset.json")
    elif kind == "folder":
        picture.mkdir()
    elif kind == "empty":
        picture.touch()
    elif kind in ("hidden", "deep"):
        folder = (root / ".hidden" if kind == "hidden" else channel / "extra")
        folder.mkdir()
        (folder / picture.name).write_bytes(b"data")
    elif kind == "picture":
        picture.write_bytes(b"data")
        assert files_panel._pictures_under(str(root))[0] == [str(picture)]
    runner.step(None, NOW)
    decoder.exited.return_value = 124
    runner.step(None, job.stop_ts)
    assert job.state == "done"
    assert (root / "dataset.json").is_file()
    expected = "good" if kind == "picture" else "warn"
    runner.notify.assert_called_once_with("Meteor capture finished", job.note, expected)
    assert ("Check Files" if kind == "picture" else "No pictures") in job.note
