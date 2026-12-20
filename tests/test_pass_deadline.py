"""A clock correction must not extend receiver ownership past a Meteor pass."""
from unittest.mock import Mock

import pytest

from ops_agent import capture_schedule as cs


@pytest.mark.parametrize("delay", [0, 12])
@pytest.mark.parametrize("change", [-3600, 0, 3600])
def test_meteor_obeys_both_stop_clocks(tmp_path, monkeypatch, delay, change):
    start = 1760000000
    schedule = cs.Schedule(str(tmp_path / "captures.json"))
    job = schedule.add(cs.make_job("meteor", 137.9, start, start + 600), start)
    clock = [50.0]
    notify = Mock()
    run = cs.Runner(schedule, notify, mono=lambda: clock[0])
    run.meteor_ready = True
    decoder = Mock(path=str(tmp_path / "pictures"))
    decoder.exited.return_value = None

    def launch(seconds):
        assert seconds == 600 - delay
        clock[0] += 2  # Startup time counts against the pass.
        return decoder

    monkeypatch.setattr(cs.meteor_capture, "Meteor", launch)
    run.step(None, start + delay)
    clock[0] = 50 + 600 - delay - 1
    run.step(None, start + 599 + min(change, 0))
    decoder.stop.assert_not_called()
    if change <= 0:
        clock[0] += 1
    run.step(None, start + 600 + change)
    run.step(None, start + 601 + change)
    decoder.stop.assert_called_once()
    assert run.meteor is None
    assert cs.Schedule(schedule.path).get(job.id).state == "done"
    notify.assert_called_once()
