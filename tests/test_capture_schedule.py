"""Scheduled captures (#480): the schedule file, pass padding, tick ordering, overlaps, missed starts, and the
runner driving a fake SDR engine through tune, record and stop."""
import inspect
import json
import os
import stat

import pytest

from ops_agent import capture_schedule as cs
from ops_gui import notify, satpass_panel

T0 = 1_000_000.0


def sched(tmp_path):
    return cs.Schedule(str(tmp_path / "state" / "capture_schedule.json"))


def job(start, stop, kind="iq", freq=145.8, **kw):
    return cs.make_job(kind, freq, start, stop, **kw)


def a_pass(aos=T0 + 600, los=T0 + 1200, norad=25544, pid="25544-x"):
    return {"sat": "ISS", "aos": aos, "los": los, "norad": norad, "id": pid, "max_el": 40.0, "az_aos": 10,
            "az_los": 200}


# ---- persistence --------------------------------------------------------------------------------------

def test_jobs_persist_privately_and_reload(tmp_path):
    s = sched(tmp_path)
    j = s.add(job(T0 + 60, T0 + 120, label="beacon"), T0)
    assert stat.S_IMODE(os.stat(s.path).st_mode) == 0o600
    again = sched(tmp_path)
    assert [(x.id, x.label, x.freq_mhz, x.state) for x in again.list()] == [(j.id, "beacon", 145.8, "pending")]
    assert again.remove(j.id) and not again.remove(j.id)
    s.reload_if_changed()
    assert s.list() == []


def test_a_second_schedule_on_the_same_file_sees_edits(tmp_path):
    gui, sat = sched(tmp_path), sched(tmp_path)
    j = sat.add(job(T0 + 60, T0 + 120), T0)
    assert [x.id for x in gui.list()] == [j.id]


def test_a_broken_file_reads_as_empty(tmp_path):
    s = sched(tmp_path)
    os.makedirs(os.path.dirname(s.path))
    with open(s.path, "w") as f:
        f.write("{not json")
    assert sched(tmp_path).list() == []
    with open(s.path, "w") as f:
        json.dump({"jobs": [{"id": "x"}, {"id": "ok", "kind": "iq", "freq_mhz": 1, "start_ts": 1, "stop_ts": 2}]}, f)
    assert [x.id for x in sched(tmp_path).list()] == ["ok"]


def test_bad_jobs_are_refused_with_a_reason():
    for args in (("fm", 1, 0, 1), ("iq", 0, 0, 1), ("iq", 1, 5, 5), ("iq", "x", 0, 1)):
        with pytest.raises(cs.ScheduleError):
            cs.make_job(*args)


def test_a_job_already_over_is_refused(tmp_path):
    with pytest.raises(cs.ScheduleError):
        sched(tmp_path).add(job(T0 - 100, T0 - 10), T0)


# ---- passes -------------------------------------------------------------------------------------------

def test_a_pass_becomes_a_padded_job_on_its_downlink():
    j = cs.jobs_from_pass(a_pass(), 145_800_000, pad_s=60)
    assert (j.start_ts, j.stop_ts, j.freq_mhz, j.label, j.pass_id, j.kind) == \
        (T0 + 540, T0 + 1260, 145.8, "ISS", "25544-x", "iq")
    assert cs.jobs_from_pass(a_pass(), 145_800_000, pad_s=-5).start_ts == T0 + 600
    with pytest.raises(cs.ScheduleError):
        cs.jobs_from_pass(a_pass(), None)


def test_the_satellites_tab_schedules_a_pass_once(tmp_path):
    s = sched(tmp_path)
    ok, msg = satpass_panel.schedule_pass(s, a_pass(), T0)
    assert ok and "ISS" in msg and "145.800" in msg
    ok, msg = satpass_panel.schedule_pass(s, a_pass(), T0)
    assert not ok and "already" in msg
    ok, msg = satpass_panel.schedule_pass(s, a_pass(norad=99999, pid="other"), T0)
    assert not ok and "downlink" in msg


# ---- overlaps and the clock ---------------------------------------------------------------------------

def test_overlapping_jobs_are_refused_but_back_to_back_is_fine(tmp_path):
    s = sched(tmp_path)
    s.add(job(T0 + 100, T0 + 200, label="first"), T0)
    with pytest.raises(cs.ScheduleError, match="first"):
        s.add(job(T0 + 150, T0 + 250), T0)
    s.add(job(T0 + 200, T0 + 300), T0)
    assert len(s.list()) == 2


def test_finished_jobs_do_not_block_new_ones(tmp_path):
    s = sched(tmp_path)
    j = s.add(job(T0 + 100, T0 + 200), T0)
    s.mark_failed(j.id, "nope")
    s.add(job(T0 + 150, T0 + 250), T0)


def test_tick_orders_stops_then_missed_then_starts(tmp_path):
    s = sched(tmp_path)
    old = s.add(job(T0 + 10, T0 + 100), T0)
    late = s.add(job(T0 + 100, T0 + 1000), T0)
    nxt = s.add(job(T0 + 1000, T0 + 2000), T0)
    assert s.tick(T0) == []
    assert [(a.kind, a.job.id) for a in s.tick(T0 + 10)] == [("start", old.id)]
    assert [a.kind for a in s.tick(T0 + 11)] == ["start"]          # repeats until marked
    s.mark_running(old.id, "/rec/a.cu8")
    assert s.tick(T0 + 50) == []
    acts = s.tick(T0 + 1000)
    assert [(a.kind, a.job.id) for a in acts] == [("stop", old.id), ("missed", late.id), ("start", nxt.id)]
    assert sched(tmp_path).get(late.id).state == "missed"           # the miss is saved


def test_a_start_within_the_grace_still_begins_and_one_past_it_is_missed(tmp_path):
    s = sched(tmp_path)
    a = s.add(job(T0, T0 + 1000), T0)
    assert [x.kind for x in s.tick(T0 + cs.MISSED_GRACE_S)] == ["start"]
    assert [x.kind for x in s.tick(T0 + cs.MISSED_GRACE_S + 1)] == ["missed"]
    assert s.get(a.id).state == "missed" and s.tick(T0 + 2000) == []


def test_prune_drops_old_finished_jobs_only(tmp_path):
    s = sched(tmp_path)
    a = s.add(job(T0 + 10, T0 + 20), T0)
    b = s.add(job(T0 + 30, T0 + 40), T0)
    s.mark_done(a.id, "/x")
    s.prune(T0 + cs.KEEP_FINISHED_S + 100)
    assert [x.id for x in s.list()] == [b.id]


# ---- the runner with a fake engine --------------------------------------------------------------------

class Rec:
    def __init__(self, path):
        self.path = path


class FakeEngine:
    def __init__(self, freq=100.0):
        self.active, self.freq_mhz, self.pending_freq = True, freq, None
        self.iq_recorder = self.audio_recorder = None
        self.audio_enabled = False
        self.calls = []

    def request_tune(self, mhz, recenter=True):
        self.calls.append(("tune", mhz))
        self.pending_freq = mhz

    def apply(self):
        self.freq_mhz, self.pending_freq = self.pending_freq, None

    def start_audio(self):
        self.calls.append("start_audio")
        self.audio_enabled = True

    def start_iq_recording(self):
        self.calls.append("start_iq")
        self.iq_recorder = Rec("/rec/iq_%.3f.cu8" % self.freq_mhz)
        return self.iq_recorder.path

    def stop_iq_recording(self):
        self.calls.append("stop_iq")
        rec, self.iq_recorder = self.iq_recorder, None
        return rec.path

    def start_audio_recording(self):
        self.calls.append("start_audio_rec")
        self.audio_recorder = Rec("/rec/a.wav")
        return self.audio_recorder.path

    def stop_audio_recording(self):
        self.calls.append("stop_audio_rec")
        rec, self.audio_recorder = self.audio_recorder, None
        return rec.path


def runner(s, **kw):
    notes = []
    r = cs.Runner(s, lambda *a: notes.append(a), **kw)
    return r, notes


def test_runner_tunes_waits_for_the_tune_records_and_stops_with_a_notification(tmp_path):
    s = sched(tmp_path)
    j = s.add(job(T0 + 10, T0 + 100, label="ISS"), T0)
    hunts = []
    r, notes = runner(s, before_tune=lambda: hunts.append(1))
    e = FakeEngine()
    r.step(e, T0 + 10)
    assert e.calls == [("tune", 145.8)] and hunts == [1]
    r.step(e, T0 + 11)                                              # tune queued, not applied: no second tune
    assert e.calls == [("tune", 145.8)]
    e.apply()
    r.step(e, T0 + 12)
    assert e.calls[-1] == "start_iq" and s.get(j.id).state == "running"
    r.step(e, T0 + 50)
    assert e.calls.count("start_iq") == 1
    r.step(e, T0 + 100)
    assert e.calls[-1] == "stop_iq"
    done = s.get(j.id)
    assert (done.state, done.path) == ("done", "/rec/iq_145.800.cu8")
    assert notes == [("Capture finished", "ISS: /rec/iq_145.800.cu8", "good")]


def test_runner_wakes_a_sleeping_receiver_but_not_every_second(tmp_path):
    s = sched(tmp_path)
    s.add(job(T0, T0 + 100), T0)
    clock = [0.0]
    wakes = []
    r, _ = runner(s, wake=lambda: wakes.append(1), wake_s=15, mono=lambda: clock[0])
    for t in range(5):
        clock[0] = t
        r.step(None, T0 + t)
    assert wakes == [1]
    clock[0] = 20
    r.step(None, T0 + 20)
    assert wakes == [1, 1]


def test_audio_turns_listen_on_first(tmp_path):
    s = sched(tmp_path)
    s.add(job(T0, T0 + 100, kind="audio", freq=100.0), T0)
    r, _ = runner(s)
    e = FakeEngine(freq=100.0)
    r.step(e, T0)
    assert e.calls == ["start_audio"]
    r.step(e, T0 + 1)
    assert e.calls == ["start_audio", "start_audio_rec"]


def test_a_recording_stopped_by_hand_finishes_the_job_early(tmp_path):
    s = sched(tmp_path)
    j = s.add(job(T0, T0 + 100, freq=100.0), T0)
    r, notes = runner(s)
    e = FakeEngine()
    r.step(e, T0)
    e.stop_iq_recording()                                           # a retune or the REC key ended it
    r.step(e, T0 + 5)
    assert s.get(j.id).state == "failed" and "Ended early" in s.get(j.id).note
    assert notes[0][0] == "Capture interrupted"


def test_a_busy_receiver_fails_the_job_and_a_missed_one_notifies(tmp_path):
    s = sched(tmp_path)
    busy = s.add(job(T0, T0 + 100, freq=100.0), T0)
    gone = s.add(job(T0 + 100, T0 + 200), T0)
    r, notes = runner(s)
    e = FakeEngine()
    e.iq_recorder = Rec("/rec/mine.cu8")
    r.step(e, T0)
    assert s.get(busy.id).state == "failed" and e.calls == []
    r.step(None, T0 + 400)
    assert s.get(gone.id).state == "missed"
    assert [n[0] for n in notes] == ["Capture not started", "Capture missed"]


# ---- wiring -------------------------------------------------------------------------------------------

def test_capture_notifications_have_their_own_switch():
    assert "capture" in dict(notify.SOURCES) and notify.DEFAULTS["capture"] is True


def test_the_sdr_tab_runs_the_schedule_and_lists_it():
    pytest.importorskip("numpy")
    from ops_gui import sdr_panel
    body = inspect.getsource(sdr_panel.build_panel)
    assert "class CaptureList(CardDialog)" in body
    assert "self.sched_timer.start(SCHEDULE_TICK_MS)" in body and sdr_panel.SCHEDULE_TICK_MS == 1000
    assert 'win.notify_user("capture"' in body
    assert "Key_Delete" in body


def test_other_recording_prevents_scheduled_retune(tmp_path):
    s = sched(tmp_path)
    j = s.add(job(T0, T0+30), T0)
    e = FakeEngine()
    e.start_audio_recording()
    r, _ = runner(s)
    r.step(e, T0)
    assert e.calls == ["start_audio_rec"]
    assert s.get(j.id).state == "failed"


def test_failed_save_stops_capture(tmp_path, monkeypatch):
    s = sched(tmp_path)
    s.add(job(T0, T0+30, freq=100), T0)
    e = FakeEngine()
    r, _ = runner(s)

    def full(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(cs, "atomic_write_text", full)
    with pytest.raises(OSError, match="disk full"):
        r.step(e, T0)
    assert e.calls == ["start_iq", "stop_iq"]
    assert s.list()[0].state == "pending"


def test_damaged_schedule_cannot_leave_recording_running(tmp_path):
    s = sched(tmp_path)
    s.add(job(T0, T0+30, freq=100), T0)
    e = FakeEngine()
    r, _ = runner(s)
    r.step(e, T0)
    with open(s.path, "w") as f:
        f.write("{broken")
    with pytest.raises(OSError):
        r.step(e, T0+30)
    assert e.iq_recorder is None
    with open(s.path) as f:
        assert f.read() == "{broken"


def test_busy_radio_skips_wake_and_retune(tmp_path):
    s = sched(tmp_path)
    s.add(job(T0, T0+30), T0)
    e = FakeEngine()
    r, _ = runner(s, wake=lambda: pytest.fail("woke busy receiver"))
    r.block_start = True
    r.step(None, T0)
    r.step(e, T0+1)
    assert not e.calls


@pytest.mark.parametrize("kind", ["iq", "audio"])
@pytest.mark.parametrize("damage", ["deleted", "damaged"])
def test_other_panel_edit_during_start_cannot_orphan_capture(tmp_path, monkeypatch, kind, damage):
    schedule = sched(tmp_path)
    current = schedule.add(job(T0, T0 + 30, kind=kind, freq=100), T0)
    engine = FakeEngine()
    engine.audio_enabled = True
    run, notifications = runner(schedule)
    method = "start_" + kind + "_recording"
    start = getattr(engine, method)

    def start_during_edit():
        path = start()
        sched(tmp_path).add(job(T0 + 90, T0 + 120), T0)
        return path

    monkeypatch.setattr(engine, method, start_during_edit)
    run.step(engine, T0)
    assert schedule.get(current.id).state == "running"
    if damage == "deleted":
        os.unlink(schedule.path)
        run.step(engine, T0 + 30)
        assert not os.path.exists(schedule.path)
    else:
        with open(schedule.path, "w") as stream:
            stream.write("{broken")
        with pytest.raises(OSError):
            run.step(engine, T0 + 30)
        with open(schedule.path) as stream:
            assert stream.read() == "{broken"
    assert engine.iq_recorder is None and engine.audio_recorder is None
    assert not run.owned
    assert len(notifications) == 1 and notifications[0][2] == "warn"


def test_close_without_a_confirmed_path_never_reports_success(tmp_path, monkeypatch):
    schedule = sched(tmp_path)
    current = schedule.add(job(T0, T0 + 30, freq=100), T0)
    engine = FakeEngine()
    run, notifications = runner(schedule)
    run.step(engine, T0)

    def unconfirmed():
        engine.iq_recorder = None
        return None

    monkeypatch.setattr(engine, "stop_iq_recording", unconfirmed)
    run.step(engine, T0 + 30)
    assert schedule.get(current.id).state == "failed"
    assert len(notifications) == 1 and notifications[0][0] == "Capture interrupted"


def test_replacement_job_cannot_inherit_recording_during_start(tmp_path, monkeypatch):
    schedule = sched(tmp_path)
    first = schedule.add(job(T0, T0 + 30, freq=100), T0)
    engine = FakeEngine()
    run, _ = runner(schedule)
    start = engine.start_iq_recording
    replacement = job(T0 + 90, T0 + 120, kind="audio", job_id=first.id)

    def start_during_replacement():
        path = start()
        other = sched(tmp_path)
        other.remove(first.id)
        other.add(replacement, T0)
        return path

    monkeypatch.setattr(engine, "start_iq_recording", start_during_replacement)
    with pytest.raises(OSError, match="changed"):
        run.step(engine, T0)
    assert engine.calls == ["start_iq", "stop_iq"]
    assert not run.owned and sched(tmp_path).list() == [replacement]


def test_wall_clock_rollback_cannot_extend_recording_past_remaining_duration(tmp_path):
    schedule = sched(tmp_path)
    current = schedule.add(job(T0, T0 + 60, freq=100), T0)
    clock = [500]
    run, notes = runner(schedule, mono=lambda: clock[0])
    engine = FakeEngine()
    run.step(engine, T0 + 10)
    clock[0] += 50
    run.step(engine, T0 - 200)
    assert engine.calls == ["start_iq", "stop_iq"]
    assert schedule.get(current.id).state == "done"
    assert len(notes) == 1


@pytest.mark.parametrize("kind", ["iq", "audio"])
def test_removal_from_another_panel_stops_on_next_tick(tmp_path, kind):
    schedule = sched(tmp_path)
    current = schedule.add(job(T0, T0 + 600, kind=kind, freq=100), T0)
    run, notes = runner(schedule)
    engine = FakeEngine()
    engine.audio_enabled = True
    run.step(engine, T0)
    assert sched(tmp_path).remove(current.id)
    run.step(engine, T0 + 1)
    assert engine.iq_recorder is engine.audio_recorder is None
    assert not run.owned and not schedule.list()
    assert len(notes) == 1 and notes[0][2] == "warn"


def test_unrenderable_or_boolean_timestamps_never_enter_the_list():
    for start, stop in ((1, 1e300), (True, 10), (10, 10**400)):
        with pytest.raises(cs.ScheduleError):
            job(start, stop)


def test_duplicate_job_ids_are_never_started_or_rewritten(tmp_path):
    s = sched(tmp_path)
    first = s.add(job(T0, T0 + 20), T0)
    second = job(T0 + 30, T0 + 40, job_id=first.id)
    raw = json.dumps({"jobs": [vars(first), vars(second)]})
    with open(s.path, "w") as f:
        f.write(raw)
    with pytest.raises(OSError, match="damaged"):
        s.tick(T0)
    with open(s.path) as f:
        assert f.read() == raw


def test_stale_save_cannot_erase_another_panels_job(tmp_path):
    old = sched(tmp_path)
    old.jobs.append(job(T0, T0 + 30))
    other = sched(tmp_path)
    new = other.add(job(T0 + 60, T0 + 90), T0)
    with pytest.raises(OSError, match="changed"):
        old.save()
    assert old.list() == sched(tmp_path).list() == [new]


def test_start_error_cannot_fail_a_replacement_job(tmp_path, monkeypatch):
    s = sched(tmp_path)
    first = s.add(job(T0, T0 + 30, freq=100), T0)
    replacement = job(T0 + 90, T0 + 120, kind="audio", job_id=first.id)
    engine = FakeEngine()

    def failed_start():
        other = sched(tmp_path)
        other.remove(first.id)
        other.add(replacement, T0)
        raise OSError("full")

    monkeypatch.setattr(engine, "start_iq_recording", failed_start)
    run, _ = runner(s)
    run.step(engine, T0)
    assert sched(tmp_path).list() == [replacement]


def test_edit_before_final_save_never_reports_success(tmp_path, monkeypatch):
    s = sched(tmp_path)
    first = s.add(job(T0, T0 + 30, freq=100), T0)
    replacement = job(T0 + 90, T0 + 120, kind="audio", job_id=first.id)
    engine = FakeEngine()
    run, notices = runner(s)
    run.step(engine, T0)
    done = s.mark_done

    def replace_and_finish(*args, **kwargs):
        other = sched(tmp_path)
        other.remove(first.id)
        other.add(replacement, T0)
        return done(*args, **kwargs)

    monkeypatch.setattr(s, "mark_done", replace_and_finish)
    run.step(engine, T0 + 30)
    assert sched(tmp_path).list() == [replacement]
    assert notices[-1][2] == "warn"


def test_competing_writer_does_not_block_the_sdr_or_drop_jobs(tmp_path):
    import fcntl
    s = sched(tmp_path)
    first = s.add(job(T0, T0 + 30), T0)
    with open(s.path + ".lock", "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            s.remove(first.id)
        assert s.list() == [first]
    assert s.remove(first.id)


@pytest.mark.parametrize("kind", ["iq", "audio", "meteor"])
@pytest.mark.parametrize("changed", [False, True])
def test_final_save_retries_only_the_original_capture(tmp_path, monkeypatch, kind, changed):
    import fcntl
    from unittest.mock import Mock

    schedule = sched(tmp_path)
    engine = FakeEngine()
    engine.audio_enabled = True
    run, notes = runner(schedule)
    freq = 100
    if kind == "meteor":
        freq = 137.9
        engine = None
        run.meteor_ready = True
        pictures = tmp_path / "pass"
        pictures.mkdir()
        (pictures / "weather.png").write_bytes(b"preview")
        decoder = Mock(path=str(pictures))
        decoder.exited.return_value = 124
        monkeypatch.setattr(cs.meteor_capture, "Meteor", lambda seconds: decoder)
    first = schedule.add(job(T0, T0 + 30, kind=kind, freq=freq), T0)
    run.step(engine, T0)
    assert first.state == "running"
    with open(schedule.path + ".lock", "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for seconds in (30, 31):
            with pytest.raises(BlockingIOError):
                run.step(engine, T0 + seconds)
            assert not notes
            assert sched(tmp_path).get(first.id).state == "running"
    other = sched(tmp_path)
    if changed:
        other.remove(first.id)
    later = job(T0 + 90, T0 + 120, job_id=first.id if changed else "later")
    other.add(later, T0 + 32)
    run.step(engine, T0 + 32)
    run.step(engine, T0 + 33)
    if kind == "meteor":
        decoder.stop.assert_called_once()
    else:
        assert engine.calls.count("stop_iq" if kind == "iq" else "stop_audio_rec") == 1
    assert sched(tmp_path).get(later.id) == later
    notice, = notes
    if changed:
        assert notice[2] == "warn"
    else:
        saved = sched(tmp_path).get(first.id)
        assert saved.state == "done" and saved.path == first.path
        assert notice[2] == "good"
        assert notice[0] == ("Meteor capture finished" if kind == "meteor" else "Capture finished")
