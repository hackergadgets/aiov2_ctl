"""Timed jobs against real file writers and a simulated receiver."""
import os
import pytest

from ops_agent import recorder
from tests.test_capture_schedule import FakeEngine, T0, job, runner, sched


@pytest.mark.parametrize("kind,amount,drops", [
    ("audio", 0, 0), ("iq", 0, 0), ("iq", 8, 4), ("iq", 3, 0), ("iq", 8, 0), ("audio", 8, 0),
])
def test_capture_reports_actual_writer_outcome(tmp_path, kind, amount, drops):
    schedule = sched(tmp_path)
    entry = schedule.add(job(T0, T0 + 30, kind=kind, freq=100), T0)
    engine = FakeEngine()
    engine.audio_enabled = True
    run, notes = runner(schedule)
    writer = (recorder.IQWriter(100e6, 8000, folder=tmp_path, min_free_bytes=0) if kind == "iq"
              else recorder.WavWriter(100e6, 8000, folder=tmp_path))

    def start():
        setattr(engine, kind + "_recorder", writer)
        return writer.path

    def stop():
        setattr(engine, kind + "_recorder", None)
        if amount:
            writer.write(bytes(amount) if kind == "iq" else [0.0] * amount)
        if drops:
            writer._note_drop(drops)
        return writer.close()

    setattr(engine, "start_" + kind + "_recording", start)
    setattr(engine, "stop_" + kind + "_recording", stop)
    try:
        run.step(engine, T0)
        run.step(engine, T0 + 30)
        run.step(engine, T0 + 31)
        saved = sched(tmp_path).get(entry.id)
        notice, = notes
        assert saved.path == writer.path and os.path.isfile(saved.path)
        if not amount:
            assert saved.state == "failed" and "no samples" in saved.note.lower()
            assert notice[2] == "warn"
        elif kind == "iq" and amount % 2:
            assert saved.state == "failed" and "incomplete sample" in saved.note
            assert notice[2] == "warn"
        elif drops:
            assert saved.state == "done" and "4 bytes" in saved.note
            assert notice[2] == "warn" and saved.note in notice[1]
        else:
            assert saved.state == "done" and not saved.note and notice[2] == "good"
    finally:
        writer.close()
