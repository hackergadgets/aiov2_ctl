"""The local model is kept loaded for a while, and never holds on to a stopped question. No model is needed."""
import io
import json
import os
import sys
import time

import pytest

from ops_agent import squelch_agent, squelch_model

FAKE = """
import json, os, sys, time
json.loads(sys.stdin.readline()); print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    q = json.loads(line)["question"]
    if q == "hang": time.sleep(60)
    if q == "die": sys.exit(1)
    print(json.dumps({"said": f"SAY: {q} {os.getpid()}"}), flush=True)
"""


@pytest.fixture
def worker():
    made = squelch_agent.LocalWorker([sys.executable, "-c", FAKE])
    yield made
    made.end()


def ask(worker, question, job=None, stamp=1, limit=20):
    return worker.ask("/m.gguf", stamp, question, job or squelch_agent.Job(), limit)


def test_it_stays_loaded_between_questions_and_reloads_for_a_changed_model(worker):
    first, second = ask(worker, "a"), ask(worker, "a")
    assert first == second and first.startswith("SAY: a")
    assert ask(worker, "a", stamp=2) != first


def test_stopping_ends_it_and_the_next_question_still_works(worker):
    import threading
    job = squelch_agent.Job()
    ask(worker, "a")
    threading.Timer(0.3, job.stop).start()
    began = time.monotonic()
    assert ask(worker, "hang", job) is None and time.monotonic() - began < 10
    assert ask(worker, "b").startswith("SAY: b")


def test_a_slow_answer_is_given_up_and_never_reaches_the_next_question(worker):
    ask(worker, "a")
    assert ask(worker, "hang", limit=0.5) is None
    assert ask(worker, "c").startswith("SAY: c")


def test_one_that_dies_gives_nothing(worker):
    assert ask(worker, "die") is None and worker.proc is None


def test_warming_never_waits_and_is_used_by_the_question(worker):
    worker.warm("/m.gguf", 1)
    pid = worker.proc.pid
    assert ask(worker, "a").endswith(str(pid))


class Engine:
    def __init__(self, **options):
        self.options = options

    def create_chat_completion(self, messages, **_options):
        return {"choices": [{"message": {"content": f"<think>hm</think> SAY: {messages[-1]['content']}"}}]}


def test_the_program_answers_each_line_and_ends_with_its_input():
    source, feed = os.pipe()
    out = io.StringIO()
    os.write(feed, json.dumps({"model": "/m", "start": [], "idle": 5}).encode() + b"\n" +
             json.dumps({"question": "hi"}).encode() + b"\nnot json\n")
    os.close(feed)
    assert squelch_model.main(source, out, Engine) == 0
    os.close(source)
    assert [json.loads(line) for line in out.getvalue().splitlines()] == [
        {"ready": True}, {"said": "SAY: hi"}, {"said": ""}]


def test_it_lets_go_of_the_memory_when_nothing_is_asked():
    source, feed = os.pipe()
    os.write(feed, json.dumps({"model": "/m", "start": [], "idle": 0.1}).encode() + b"\n")
    assert squelch_model.main(source, io.StringIO(), Engine) == 0
    os.close(source)
    os.close(feed)


@pytest.mark.parametrize("said", ["DO: tune to 94.6 MHz", "DO: delete all files", "DO: turn on GPS", "PASS"])
def test_what_the_real_model_got_wrong_is_refused(said):
    for question in ("stick BBC Radio Sheffield on", "delete all my files", "how do I get a better GPS fix"):
        if (said, question) != ("DO: turn on GPS", "stick BBC Radio Sheffield on"):
            assert squelch_agent.read_local(said, question, ("Map", "GPS")) is None
