"""The rail can be switched off while a background gpsd read is unfinished."""
import json
import threading
from types import SimpleNamespace

import pytest

from ops_gui import position


def report(lat):
    return json.dumps({"class": "TPV", "mode": 3, "lat": lat, "lon": 1})


def test_rail_loss_during_query_invalidates_worker_and_shared_cache(monkeypatch):
    started, finish = threading.Event(), threading.Event()
    answers = [report(51), report(52)]

    def query():
        line = answers.pop(0)
        started.set()
        assert finish.wait(3)
        return [line]

    source = position.GpsdLines(query)
    monkeypatch.setattr(position, "_GPSD", source)
    held = position.Position()
    win = SimpleNamespace(snap={"rails": {"GPS": "off"}}, position=held)
    worker = threading.Thread(target=held.poll, kwargs={"background": False})
    worker.start()
    try:
        assert started.wait(2)
        assert position.current(win) is None
    finally:
        finish.set()
        worker.join(3)
    assert not worker.is_alive() and not held.busy
    assert held.current() is None
    assert held.poll(background=False)
    assert held.current()["lat"] == 52


def test_forget_also_expires_an_already_cached_answer(monkeypatch):
    answers = [report(51), report(52)]
    monkeypatch.setattr(position, "_GPSD", position.GpsdLines(lambda: [answers.pop(0)]))
    held = position.Position()
    assert held.poll(background=False)
    assert held.current()["lat"] == 51
    held.forget()
    assert held.poll(background=False)
    assert held.current()["lat"] == 52


@pytest.mark.parametrize("bad", [{"lat": True}, {"lat": float("nan")}, {"lon": 181}, {"mode": 4},
                                  {"mode": "2"}, {"mode": 2.0}, {"lat": "40"}, {"lon": 10**500}])
def test_bad_position_does_not_qualify_as_a_fix(bad):
    assert not position.good_fix({"lat": 51, "lon": 1, "mode": 3, **bad})


def test_no_fix_with_unchanged_timestamp_withdraws_live_position():
    held = position.Position(wall=lambda: 100)
    stamp = "1970-01-01T00:01:40Z"
    held.take({"mode": 3, "lat": 51, "lon": 1, "time": stamp})
    held.take({"mode": 1, "time": stamp})
    assert not position.good_fix(held.current())
    held.take({"mode": 3, "lat": 52, "lon": 1, "time": "1970-01-01T00:01:41Z"})
    assert held.current()["lat"] == 52
